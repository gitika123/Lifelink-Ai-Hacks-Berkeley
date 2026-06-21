"""Donor Personal Agent — one class, 3 instances from config.

Wraps the existing ``DonorPersonalAgent`` from ``lifelink.orchestrator.donor_agent``
with a message-based interface. Uses the SAME eligibility logic — no reinvention.

In uAgents mode, this runs as a standalone agent. In direct mode, the
Orchestrator calls the same methods directly.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from lifelink.agent_messages import DonorRequestMessage, DonorResponseMessage
from lifelink.domain.enums import BloodType, Component, OrderMode
from lifelink.domain.models import BloodRequest
from lifelink.orchestrator.donor_agent import DonorPersonalAgent as DomainDonorAgent
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log


class DonorAgentWrapper:
    """Wraps the domain DonorPersonalAgent with a message interface."""

    def __init__(self, donor_id: str, center_id: str, repos: LifeLinkRepositories) -> None:
        self.donor_id = donor_id
        self.center_id = center_id
        self._repos = repos
        self._domain_agent: DomainDonorAgent | None = None
        self._init_agent()

    def _init_agent(self) -> None:
        donor = self._repos.donors.get(self.donor_id)
        if donor is not None:
            self._domain_agent = DomainDonorAgent(donor, self.center_id)

    @property
    def name(self) -> str:
        return f"DonorAgent({self.donor_id})"

    def handle_donor_request(self, msg: DonorRequestMessage) -> DonorResponseMessage:
        """Evaluate a fresh-donation request and return accept/decline."""
        agent_log(self.name, f"Received fresh-donation request: "
                f"{msg.units_needed}u {msg.blood_type} for order {msg.order_id}")

        # Issue 032: Route through LLMAgent when LLM mode is enabled
        try:
            from lifelink.llm.flags import llm_donor_enabled

            if llm_donor_enabled():
                return self._handle_donor_request_with_llm(msg)
        except ImportError:
            # llm module not available, fall through to deterministic path
            pass

        return self._handle_donor_request_deterministic(msg)

    def _build_request_and_now(
        self, msg: DonorRequestMessage
    ) -> tuple[BloodRequest, datetime]:
        """Reconstruct the BloodRequest + reference time from message fields."""
        now = datetime.fromisoformat(msg.now_iso) if msg.now_iso else datetime.now(timezone.utc)
        deadline = datetime.fromisoformat(msg.deadline_iso) if msg.deadline_iso else now
        request = BloodRequest(
            hospital_id="",  # Not needed for eligibility check.
            blood_type=BloodType(msg.blood_type),
            component=Component.WHOLE,
            units_needed=msg.units_needed,
            deadline=deadline,
            mode=OrderMode.NORMAL,
        )
        return request, now

    def _parse_accept_decision(self, response: str) -> dict:
        """Tolerantly extract the LLM's ``{"accept": bool, "rationale": str}`` reply."""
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

    def _handle_donor_request_with_llm(self, msg: DonorRequestMessage) -> DonorResponseMessage:
        """Decide accept/decline via the donor LLM persona, grounded by eligibility.

        Eligibility is ALWAYS deterministic (the LLM can never make an ineligible
        donor eligible or invent medical facts). For an *eligible* request the LLM
        — acting as the donor's autonomous agent — decides whether to accept,
        based only on the donor's stored preferences/auto-rules. A booking is only
        ever committed through the grounded ``request_accept`` path, and only when
        the LLM accepts, so there are no duplicate side effects. Any LLM failure
        falls back to the full deterministic decision.
        """
        if self._domain_agent is None:
            self._init_agent()
        if self._domain_agent is None:
            return self._handle_donor_request_deterministic(msg)

        try:
            request, now = self._build_request_and_now(msg)

            # Grounded eligibility — NO side effects (evaluate, not request_accept).
            eligibility = self._domain_agent.evaluate(request, now)
            if not eligibility.eligible:
                # Hard medical rule: the LLM cannot override ineligibility.
                agent_log(self.name, "Ineligible (grounded) — declining; LLM not consulted.")
                return DonorResponseMessage(
                    order_id=msg.order_id,
                    donor_id=self.donor_id,
                    center_id=self.center_id,
                    eligible=False,
                    auto_accepted=False,
                    reasons=list(eligibility.reasons),
                )

            from lifelink.llm import LLMAgent

            llm_agent = LLMAgent(
                agent_type="donor",
                instance_id=self.donor_id,
                repos=self._repos,
            )
            prompt = (
                f"A blood center asks whether you will donate {msg.units_needed} unit(s) "
                f"of {msg.blood_type} for order {msg.order_id}. You have ALREADY passed "
                "medical eligibility for this request (confirmed by tools). Based ONLY on "
                "your stored preferences and auto-rules, decide whether to accept. You may "
                "decline, but you may NOT claim ineligibility or invent medical facts. "
                'Reply with ONLY a JSON object: {"accept": true|false, '
                '"rationale": "one short sentence"}.'
            )
            response = llm_agent.handle(f"conv-{self.donor_id}-{msg.order_id}", prompt)
            decision = self._parse_accept_decision(response)

            if "accept" not in decision:
                agent_log(self.name, "LLM gave no usable decision; using deterministic path.")
                return self._handle_donor_request_deterministic(msg)

            rationale = str(decision.get("rationale", "")).strip()

            if not bool(decision["accept"]):
                # LLM declines an eligible request — no booking is committed.
                agent_log(self.name, f"LLM DECLINED (eligible). rationale: {rationale}")
                reasons = ["llm_declined"]
                if rationale:
                    reasons.append(f"llm: {rationale}")
                return DonorResponseMessage(
                    order_id=msg.order_id,
                    donor_id=self.donor_id,
                    center_id=self.center_id,
                    eligible=True,
                    auto_accepted=False,
                    reasons=reasons,
                )

            # LLM accepts: commit through the grounded path (books iff the donor's
            # own auto-rules allow it — the LLM cannot force a booking against policy).
            grounded = self._handle_donor_request_deterministic(msg)
            if rationale:
                grounded.reasons.append(f"llm: {rationale}")
            agent_log(
                self.name,
                f"LLM ACCEPTED; grounded auto_accepted={grounded.auto_accepted}. "
                f"rationale: {rationale}",
            )
            return grounded

        except Exception as e:
            agent_log(self.name, f"LLM agent error, falling back to deterministic: {e}")
            return self._handle_donor_request_deterministic(msg)

    def _handle_donor_request_deterministic(self, msg: DonorRequestMessage) -> DonorResponseMessage:
        """Deterministic donor request handling (extracted from handle_donor_request)."""
        if self._domain_agent is None:
            self._init_agent()
        if self._domain_agent is None:
            agent_log(self.name, "Donor not found in repos — declining.")
            return DonorResponseMessage(
                order_id=msg.order_id,
                donor_id=self.donor_id,
                center_id=self.center_id,
                eligible=False,
                auto_accepted=False,
                reasons=["donor_not_found"],
            )

        # Reconstruct BloodRequest from message fields.
        request, now = self._build_request_and_now(msg)

        decision = self._domain_agent.request_accept(request, msg.order_id, now, self._repos)

        status = "ACCEPTED" if decision.auto_accepted else "DECLINED"
        reasons_str = f" ({', '.join(decision.reasons)})" if decision.reasons else ""
        agent_log(self.name, f"{status}{reasons_str}")

        return DonorResponseMessage(
            order_id=msg.order_id,
            donor_id=self.donor_id,
            center_id=self.center_id,
            eligible=decision.eligible,
            auto_accepted=decision.auto_accepted,
            reasons=list(decision.reasons),
            notification_id=decision.notification_id,
        )
