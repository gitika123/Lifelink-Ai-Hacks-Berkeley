"""Center Agent — one class, 3 instances from config.

Each Center Agent owns its static merchant metadata, pricing, and SLA config.
It receives offer requests with an inventory snapshot from the Orchestrator and
returns UCP-style offer SKUs. It also accepts checkout requests and returns
checkout receipts.

In uAgents mode, this runs as a standalone agent. In direct mode, the
Orchestrator calls the same methods directly.

Issue 015: also handles donor intake submissions from the Donor Personal Agent.
"""

from __future__ import annotations

import json
import re
import uuid

from lifelink.agent_messages import (
    CheckoutReceiptMessage,
    CheckoutRequestMessage,
    DonorIntakeSubmission,
    DonorRegistered,
    IntakeRejected,
    OfferRequestMessage,
    OfferResponseMessage,
)
from lifelink.domain.compatibility import compatible_donor_types
from lifelink.domain.enums import BloodType, SLATier
from lifelink.domain.models import Center, Donor, UcpCheckout
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log


class CenterAgent:
    """One center's agent — configured by center_id, owns static pricing/SLA."""

    def __init__(self, center_id: str, repos: LifeLinkRepositories) -> None:
        self.center_id = center_id
        self._repos = repos
        self._center = repos.centers.get(center_id)

    @property
    def name(self) -> str:
        return f"CenterAgent({self.center_id})"

    def handle_offer_request(self, msg: OfferRequestMessage) -> OfferResponseMessage:
        """Build UCP-style offer SKUs from static config + inventory snapshot."""
        agent_log(self.name, f"Received offer request: {msg.units_needed}u "
                f"{msg.blood_type} mode={msg.mode}")

        # Issue 032: Route through LLMAgent when LLM mode is enabled
        try:
            from lifelink.llm.flags import llm_center_enabled

            if llm_center_enabled():
                return self._handle_offer_with_llm(msg)
        except ImportError:
            # llm module not available, fall through to deterministic path
            pass

        return self._handle_offer_deterministic(msg)

    def _handle_offer_with_llm(self, msg: OfferRequestMessage) -> OfferResponseMessage:
        """Handle an RFQ via the Center LLM persona, grounded by tools.

        The LLM reasons about the request using its persona (identity + pricing),
        but every number stays grounded: the structured SKU menu is computed
        deterministically from real inventory + the center's pricing config, and
        the LLM may only (a) choose which of those grounded SKUs to present and
        (b) discount a SKU down to — never below — a configured price floor. It
        may never raise a price, change units/ETAs, or invent a SKU. Any LLM
        failure or unusable output falls back to the full deterministic offer.
        """
        # Grounded menu first (tool/config-sourced; never hallucinated).
        grounded = self._handle_offer_deterministic(msg)
        if not grounded.skus:
            # Nothing to offer — no point invoking the LLM.
            return grounded

        try:
            from lifelink.llm import LLMAgent

            llm_agent = LLMAgent(
                agent_type="center",
                instance_id=self.center_id,
                repos=self._repos,
            )

            menu_json = json.dumps(grounded.skus, default=str)
            prompt = (
                f"A hospital sent an RFQ for {msg.units_needed} units of "
                f"{msg.blood_type} in {msg.mode} mode (order {msg.order_id}).\n\n"
                "Your grounded offer menu (computed from real inventory and your "
                f"pricing config) is:\n{menu_json}\n\n"
                "Decide which of these SKUs to present to the hospital. You MAY "
                "drop a tier you don't want to offer, and you MAY lower a SKU's "
                "price down to (but never below) its price floor. You may NOT "
                "raise a price, change units or ETAs, or invent a SKU. Reply with "
                "ONLY a JSON object of the form: "
                '{"skus": ["<sku id>", ...], "discounts": {"<sku id>": <new price>}, '
                '"rationale": "one short sentence"}.'
            )

            response = llm_agent.handle(f"conv-{self.center_id}-{msg.order_id}", prompt)
            decision = self._parse_offer_decision(response)
            selected = self._apply_offer_decision(grounded.skus, decision)

            if not selected:
                agent_log(self.name, "LLM produced no usable selection; using deterministic offer.")
                return grounded

            agent_log(
                self.name,
                f"LLM offer: {len(selected)}/{len(grounded.skus)} SKUs | "
                f"rationale: {decision.get('rationale', '')}",
            )
            return OfferResponseMessage(
                order_id=msg.order_id,
                center_id=self.center_id,
                skus=selected,
                can_use_donors=grounded.can_use_donors,
                merchant_id=grounded.merchant_id,
            )

        except Exception as e:
            agent_log(self.name, f"LLM agent error, falling back to deterministic: {e}")
            return grounded

    def _parse_offer_decision(self, response: str) -> dict:
        """Tolerantly extract the LLM's JSON offer decision from its reply.

        Returns an empty dict when no JSON object can be parsed, which makes the
        caller fall back to the full deterministic offer.
        """
        if not response:
            return {}
        match = re.search(r"\{.*\}", response, re.DOTALL)
        if not match:
            return {}
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _sku_price_floor(self, sku: dict) -> float:
        """Return the configured price floor for a SKU, defaulting to its price.

        Discounts are only permitted down to an *explicitly configured* floor in
        the center's ``sla_config`` (so we never sell below a known cost). When
        no floor is configured the floor equals the listed price (no discount).
        """
        listed = float(sku.get("price_per_unit", 0.0))
        sku_id = str(sku.get("sku", ""))
        # SKU id is "{center_id}-{tier}-{blood_type}"; both center_id and blood
        # type can contain '-' (e.g. "center-1", "O-"), so match the tier keyword
        # rather than splitting by '-'.
        tier = next((t for t in ("normal", "quick", "fresh") if f"-{t}-" in sku_id), "")
        if self._center is not None:
            cfg = (self._center.sla_config or {}).get(tier, {}) or {}
            floor = cfg.get("price_floor")
            if floor is not None:
                try:
                    return float(floor)
                except (TypeError, ValueError):
                    return listed
        return listed

    def _apply_offer_decision(self, grounded_skus: list[dict], decision: dict) -> list[dict]:
        """Build the final SKU list from grounded SKUs + a validated LLM decision.

        Only grounded SKUs may be presented; discounts are clamped to
        ``[floor, listed]``. Invalid/unknown entries are ignored.
        """
        by_id = {str(s.get("sku")): s for s in grounded_skus}
        requested_ids = decision.get("skus")
        if not isinstance(requested_ids, list) or not requested_ids:
            # No explicit selection — present the full grounded menu.
            requested_ids = list(by_id.keys())

        discounts = decision.get("discounts") or {}
        if not isinstance(discounts, dict):
            discounts = {}

        selected: list[dict] = []
        for sku_id in requested_ids:
            base = by_id.get(str(sku_id))
            if base is None:
                continue  # ignore invented/unknown SKUs
            sku = dict(base)
            listed = float(sku.get("price_per_unit", 0.0))
            proposed = discounts.get(str(sku_id))
            if proposed is not None:
                try:
                    new_price = float(proposed)
                    floor = self._sku_price_floor(sku)
                    # Clamp: never below floor, never above listed price.
                    sku["price_per_unit"] = max(floor, min(new_price, listed))
                except (TypeError, ValueError):
                    pass
            selected.append(sku)
        return selected

    def _handle_offer_deterministic(self, msg: OfferRequestMessage) -> OfferResponseMessage:
        """Deterministic offer handling (extracted from handle_offer_request)."""
        if self._center is None:
            self._center = self._repos.centers.get(self.center_id)
        if self._center is None:
            agent_log(self.name, "Center not found in repos — returning empty offer.")
            return OfferResponseMessage(order_id=msg.order_id, center_id=self.center_id)

        sla = self._center.sla_config
        normal_cfg = sla.get("normal", {})
        quick_cfg = sla.get("quick", {})
        fresh_cfg = sla.get("fresh")

        # Count available tested stock from the snapshot, but ONLY units whose
        # blood type can actually serve the requested recipient. A center must
        # never offer incompatible stock (e.g. A+/B+ for an A- recipient), so we
        # restrict the count to the recipient's compatible donor types.
        try:
            compatible = {t.value for t in compatible_donor_types(BloodType(msg.blood_type))}
        except (ValueError, KeyError):
            compatible = {msg.blood_type}
        available_units = sum(
            u.get("units", 0)
            for u in msg.inventory_snapshot
            if u.get("state") == "AVAILABLE"
            and u.get("tested", True)
            and u.get("blood_type") in compatible
        )

        skus: list[dict] = []

        # Normal SLA SKU.
        if available_units > 0:
            skus.append({
                "sku": f"{self.center_id}-normal-{msg.blood_type}",
                "blood_type": msg.blood_type,
                "sla_tier": SLATier.NORMAL.value,
                "units_available": available_units,
                "price_per_unit": float(normal_cfg.get("price_per_unit", 0.0)),
                "eta_minutes": int(float(normal_cfg.get("eta_hours", 0.0)) * 60),
                "tested": True,
            })

        # Quick SLA SKU (same pool, different price/ETA).
        if available_units > 0:
            skus.append({
                "sku": f"{self.center_id}-quick-{msg.blood_type}",
                "blood_type": msg.blood_type,
                "sla_tier": SLATier.QUICK.value,
                "units_available": available_units,
                "price_per_unit": float(quick_cfg.get("price_per_unit", 0.0)),
                "eta_minutes": int(quick_cfg.get("eta_minutes", 0)),
                "tested": True,
            })

        # Fresh donation SKU (if center has donor capability).
        can_use_donors = len(self._center.donor_ids) > 0
        if can_use_donors:
            fresh_price = (
                float(fresh_cfg.get("price_per_unit", 0.0))
                if fresh_cfg and "price_per_unit" in fresh_cfg
                else round(float(normal_cfg.get("price_per_unit", 0.0)) * 0.9, 2)
            )
            skus.append({
                "sku": f"{self.center_id}-fresh-{msg.blood_type}",
                "blood_type": msg.blood_type,
                "sla_tier": SLATier.NORMAL.value,
                "units_available": available_units,
                "price_per_unit": fresh_price,
                "eta_minutes": int(float(normal_cfg.get("eta_hours", 0.0)) * 60),
                "tested": False,
            })

        merchant_id = self._center.merchant_config.get("merchant_id", "")
        agent_log(self.name, f"Returning {len(skus)} SKUs, can_use_donors={can_use_donors}")

        return OfferResponseMessage(
            order_id=msg.order_id,
            center_id=self.center_id,
            skus=skus,
            can_use_donors=can_use_donors,
            merchant_id=merchant_id,
        )

    def handle_checkout(self, msg: CheckoutRequestMessage) -> CheckoutReceiptMessage:
        """Process a UCP checkout request and return a receipt."""
        agent_log(self.name, f"Checkout request: allocation={msg.allocation_id} "
                f"amount=${msg.total_amount}")

        receipt = {
            "receipt_id": f"ucp-receipt-{uuid.uuid4().hex[:8]}",
            "merchant_id": (
                self._center.merchant_config.get("merchant_id", "")
                if self._center else ""
            ),
            "order_id": msg.order_id,
            "allocation_id": msg.allocation_id,
            "total_amount": msg.total_amount,
            "skus": msg.skus,
            "status": "confirmed",
        }

        # Persist the checkout record.
        checkout = UcpCheckout(
            id=f"ucp-{msg.allocation_id}",
            order_id=msg.order_id,
            center_id=self.center_id,
            checkout_request={
                "allocation_id": msg.allocation_id,
                "skus": msg.skus,
                "total_amount": msg.total_amount,
            },
            checkout_receipt=receipt,
            status="confirmed",
        )
        self._repos.ucp_checkouts.replace(checkout)

        agent_log(self.name, f"Checkout confirmed: {receipt['receipt_id']}")

        return CheckoutReceiptMessage(
            order_id=msg.order_id,
            center_id=self.center_id,
            allocation_id=msg.allocation_id,
            receipt=receipt,
            status="confirmed",
        )

    def handle_intake_submission(
        self, msg: DonorIntakeSubmission
    ) -> tuple[DonorRegistered | IntakeRejected, bool]:
        """Process a donor intake submission and return registration or rejection.

        This is the in-process handler used by the intake_protocol module's
        ``run_intake_in_process`` fallback. It validates the submission,
        persists the donor record, and returns the appropriate response.

        Returns (response, success) where response is either DonorRegistered or
        IntakeRejected, and success indicates whether registration succeeded.
        """
        agent_log(self.name, f"Intake submission: blood_type={msg.donor_blood_type} "
                f"session={msg.session_id}")

        try:
            # Validate blood type
            try:
                blood_type = BloodType(msg.donor_blood_type)
            except ValueError:
                response = IntakeRejected(
                    session_id=msg.session_id,
                    reason=f"Invalid blood type: {msg.donor_blood_type}",
                    details=None,
                )
                return response, False

            # Parse last donation date
            from datetime import datetime
            last_donation = None
            if msg.last_donation_date:
                try:
                    last_donation = datetime.fromisoformat(msg.last_donation_date)
                except ValueError:
                    # Try US format
                    try:
                        month, day, year = map(int, msg.last_donation_date.split("/"))
                        last_donation = datetime(year, month, day)
                    except (ValueError, AttributeError):
                        pass

            # Generate a human-readable donor ID (Issue 008)
            center_code = self.center_id.upper().replace("-", "")[:4]
            donor_id = (
                f"DNR-{center_code}-{datetime.now().strftime('%Y%m%d')}-"
                f"{len(self._repos.donors.list()) + 1:04d}"
            )

            # Create the Donor record
            donor = Donor(
                id=donor_id,
                blood_type=blood_type,
                last_donation=last_donation,
                available=True,
                auto_accept=True,
            )

            # Persist the donor
            self._repos.donors.replace(donor)

            # Add donor ID to the center
            if self._center is None:
                self._center = self._repos.centers.get(self.center_id)
            if self._center is not None:
                updated_donor_ids = list(self._center.donor_ids)
                if donor_id not in updated_donor_ids:
                    updated_donor_ids.append(donor_id)
                    updated_center = Center(
                        id=self._center.id,
                        name=self._center.name,
                        location=self._center.location,
                        donor_ids=updated_donor_ids,
                        merchant_config=self._center.merchant_config,
                        sla_config=self._center.sla_config,
                        lat=self._center.lat,
                        lng=self._center.lng,
                    )
                    self._repos.centers.replace(updated_center)

            response = DonorRegistered(
                session_id=msg.session_id,
                donor_id=donor_id,
                center_id=self.center_id,
                message=f"Successfully registered as donor {donor_id} at {self.center_id}",
            )
            agent_log(self.name, f"Intake registered: donor_id={donor_id}")
            return response, True

        except Exception as e:
            agent_log(self.name, f"Intake processing error: {e}")
            response = IntakeRejected(
                session_id=msg.session_id,
                reason=f"Registration failed: {str(e)}",
                details=None,
            )
            return response, False
