"""Issue 029 — Persona System (spec MD + Mongo instance profile).

Composes each agent's system prompt from a static persona (the agent type's
behavior, in ``agents/specs/<type>.md``) + a per-instance profile pulled from
MongoDB (this hospital's/center's/donor's data).

Hard constraints (see Issue 029):

* Persona text lives in ``agents/specs/<type>.md`` (editable without code changes).
* No secret/DB required at import; missing Mongo → dry-run/default profile.
* Pure/deterministic; no LLM dependency.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from lifelink.persistence.repositories import LifeLinkRepositories

logger = logging.getLogger(__name__)

# Default path to agent specs directory
SPECS_DIR = Path(__file__).parent.parent.parent.parent / "agents" / "specs"


@dataclass
class Persona:
    """A composed agent persona.

    Attributes
    ----------
    agent_type
        The type of agent (e.g., ``"hospital"``, ``"center"``, ``"donor"``).
    instance_id
        The specific instance identifier (e.g., ``"hosp-1"``, ``"center-1"``).
    system_prompt
        The composed system prompt with instance profile fields substituted.
    allowed_tools
        List of tool names this agent is allowed to call (from the spec MD).
    """

    agent_type: str
    instance_id: str
    system_prompt: str
    allowed_tools: list[str]


def _parse_spec_md(agent_type: str) -> tuple[str, list[str]]:
    """Parse a spec MD file to extract system prompt and allowed tools.

    Args
    ----
    agent_type
        The agent type (e.g., ``"hospital"``, ``"center"``, ``"donor"``).

    Returns
    -------
    tuple[str, list[str]]
        A tuple of (system_prompt_text, allowed_tools_list).

    Raises
    ------
    FileNotFoundError
        If the spec file does not exist.
    ValueError
        If the System Prompt section or tools block is missing.
    """
    spec_path = SPECS_DIR / f"{agent_type}.md"
    if not spec_path.exists():
        raise FileNotFoundError(f"Agent spec file not found: {spec_path}")

    content = spec_path.read_text()

    # Extract the ## System Prompt section
    system_prompt_match = re.search(
        r"## System Prompt\s*\n(.*?)(?=\n##|\Z)", content, re.DOTALL
    )
    if not system_prompt_match:
        raise ValueError(f"Missing '## System Prompt' section in {spec_path}")
    system_prompt = system_prompt_match.group(1).strip()

    # Extract the ```tools block
    tools_match = re.search(r"```tools\s*\n(.*?)```", content, re.DOTALL)
    if not tools_match:
        raise ValueError(f"Missing '```tools' block in {spec_path}")
    tools_block = tools_match.group(1).strip()
    allowed_tools = [line.strip() for line in tools_block.split("\n") if line.strip()]

    return system_prompt, allowed_tools


def _load_instance_profile(
    agent_type: str, instance_id: str, repos: LifeLinkRepositories | None
) -> dict:
    """Load an instance profile from MongoDB with dry-run fallback.

    Args
    ----
    agent_type
        The agent type (``"hospital"``, ``"center"``, ``"donor"``).
    instance_id
        The specific instance identifier.
    repos
        The repositories bundle; if None, returns a dry-run default profile.

    Returns
    -------
    dict
        The instance profile as a dict (field names → values).
    """
    if repos is None:
        # Dry-run default profiles
        if agent_type == "hospital":
            return {
                "hospital_name": "UCSF Medical Center",
                "location": "San Francisco, CA",
                "par_levels": {},
                "stock": {},
            }
        elif agent_type == "center":
            return {
                "center_name": "Bay Area Blood Center",
                "location": "San Francisco, CA",
                "merchant_config": {},
                "sla_config": {},
            }
        elif agent_type == "donor":
            return {
                "donor_label": "Donor One",
                "blood_type": "O+",
                "last_donation": None,
                "deferrals": [],
                "available": True,
                "max_distance_miles": 10.0,
                "emergency_optin": False,
                "auto_accept": True,
            }
        else:
            return {}

    # Load from MongoDB
    try:
        if agent_type == "hospital":
            hospital = repos.hospitals.get(instance_id)
            if hospital:
                return {
                    "hospital_name": hospital.name,
                    "location": hospital.location,
                    "par_levels": hospital.par_levels,
                    "stock": hospital.stock,
                }
        elif agent_type == "center":
            center = repos.centers.get(instance_id)
            if center:
                return {
                    "center_name": center.name,
                    "location": center.location,
                    "merchant_config": center.merchant_config,
                    "sla_config": center.sla_config,
                }
        elif agent_type == "donor":
            donor = repos.donors.get(instance_id)
            if donor:
                return {
                    "donor_label": donor.id,
                    "blood_type": donor.blood_type.value,
                    "last_donation": (
                        donor.last_donation.isoformat()
                        if donor.last_donation
                        else None
                    ),
                    "deferrals": donor.deferrals,
                    "available": donor.available,
                    "max_distance_miles": donor.max_distance_miles,
                    "emergency_optin": donor.emergency_optin,
                    "auto_accept": donor.auto_accept,
                }
    except Exception as e:
        logger.warning(f"Failed to load instance profile for {agent_type}/{instance_id}: {e}")

    # Fallback to dry-run defaults if not found or error
    return _load_instance_profile(agent_type, instance_id, None)


def _format_kv(mapping: dict | None, empty: str = "none on record") -> str:
    """Render a ``{key: value}`` mapping as a compact ``"k: v, k: v"`` string."""
    if not mapping:
        return empty
    return ", ".join(f"{k}: {v}" for k, v in mapping.items())


def _enrich_profile(agent_type: str, profile: dict) -> dict:
    """Add human-readable, instance-specific identity fields to a profile.

    The base profile holds raw structures (``par_levels``, ``stock``,
    ``sla_config`` ...). This derives flat, prompt-friendly strings so each
    agent's system prompt can state *who it is* (its real stock, pricing, and
    rules) instead of only its name + location.
    """
    enriched = dict(profile)
    if agent_type == "hospital":
        enriched["par_summary"] = _format_kv(profile.get("par_levels"), "no par levels set")
        enriched["stock_summary"] = _format_kv(profile.get("stock"), "no on-hand stock recorded")
    elif agent_type == "center":
        sla = profile.get("sla_config") or {}
        tiers = []
        for tier_name, cfg in sla.items():
            price = (cfg or {}).get("price_per_unit")
            if price is not None:
                tiers.append(f"{tier_name} @ ${price}/unit")
        enriched["pricing_summary"] = ", ".join(tiers) if tiers else "pricing not configured"
        merchant = profile.get("merchant_config") or {}
        enriched["merchant_id"] = merchant.get("merchant_id", "unset")
    elif agent_type == "donor":
        rules = []
        if profile.get("emergency_optin"):
            rules.append("opted in to emergencies")
        if profile.get("auto_accept"):
            rules.append("auto-accepts eligible requests")
        max_dist = profile.get("max_distance_miles")
        if max_dist is not None:
            rules.append(f"travels up to {max_dist} miles")
        enriched["rules_summary"] = "; ".join(rules) if rules else "no auto-rules set"
        enriched["last_donation"] = profile.get("last_donation") or "no prior donation on record"
    return enriched


def _render_system_prompt(template: str, profile: dict) -> str:
    """Render a system prompt template by substituting {{field}} placeholders.

    Args
    ----
    template
        The system prompt template with {{field}} placeholders.
    profile
        The instance profile dict with field values.

    Returns
    -------
    str
        The rendered system prompt with placeholders substituted.
    """
    result = template
    for key, value in profile.items():
        placeholder = f"{{{{{key}}}}}"
        result = result.replace(placeholder, str(value))
    return result


def load_persona(
    agent_type: str, instance_id: str, repos: LifeLinkRepositories | None = None
) -> Persona:
    """Load and compose a persona for a specific agent instance.

    Args
    ----
    agent_type
        The agent type (e.g., ``"hospital"``, ``"center"``, ``"donor"``).
    instance_id
        The specific instance identifier.
    repos
        The repositories bundle; if None, uses dry-run default profiles.

    Returns
    -------
    Persona
        The composed persona with system prompt and allowed tools.
    """
    # Parse the spec MD
    system_prompt_template, allowed_tools = _parse_spec_md(agent_type)

    # Load the instance profile
    profile = _load_instance_profile(agent_type, instance_id, repos)

    # Derive human-readable identity fields (real stock/pricing/rules) so the
    # prompt states who this specific instance is, not just its name + city.
    profile = _enrich_profile(agent_type, profile)

    # Render the system prompt
    system_prompt = _render_system_prompt(system_prompt_template, profile)

    return Persona(
        agent_type=agent_type,
        instance_id=instance_id,
        system_prompt=system_prompt,
        allowed_tools=allowed_tools,
    )


def seed_instance_profiles(repos: LifeLinkRepositories) -> None:
    """Seed demo hospital/center/donor profiles in MongoDB.

    This helper upserts the default demo profiles used in the MVP so agents
    have instance data to load without manual DB setup.

    Args
    ----
    repos
        The repositories bundle to write to.
    """
    from lifelink.domain.models import BloodType, Center, Donor, Hospital

    # Seed hospital profiles
    for config in [
        {
            "id": "hosp-1",
            "name": "UCSF Medical Center",
            "location": "San Francisco, CA",
            "par_levels": {},
            "stock": {},
        },
        {
            "id": "hosp-2",
            "name": "Stanford Medical Center",
            "location": "Stanford, CA",
            "par_levels": {},
            "stock": {},
        },
    ]:
        hospital = Hospital(**config)
        repos.hospitals.upsert(hospital)

    # Seed center profiles
    for config in [
        {
            "id": "center-1",
            "name": "Bay Area Blood Center",
            "location": "San Francisco, CA",
            "donor_ids": [],
            "merchant_config": {},
            "sla_config": {},
        },
        {
            "id": "center-2",
            "name": "Golden Gate Blood Bank",
            "location": "San Francisco, CA",
            "donor_ids": [],
            "merchant_config": {},
            "sla_config": {},
        },
        {
            "id": "center-3",
            "name": "Pacific Donor Center",
            "location": "San Francisco, CA",
            "donor_ids": [],
            "merchant_config": {},
            "sla_config": {},
        },
    ]:
        center = Center(**config)
        repos.centers.upsert(center)

    # Seed donor profiles
    for config in [
        {
            "id": "donor-1",
            "blood_type": BloodType.O_POS,
            "last_donation": None,
            "deferrals": [],
            "available": True,
            "max_distance_miles": 10.0,
            "emergency_optin": False,
            "auto_accept": True,
        },
        {
            "id": "donor-2",
            "blood_type": BloodType.A_POS,
            "last_donation": None,
            "deferrals": [],
            "available": True,
            "max_distance_miles": 10.0,
            "emergency_optin": False,
            "auto_accept": True,
        },
        {
            "id": "donor-3",
            "blood_type": BloodType.B_POS,
            "last_donation": None,
            "deferrals": [],
            "available": True,
            "max_distance_miles": 10.0,
            "emergency_optin": False,
            "auto_accept": True,
        },
    ]:
        donor = Donor(**config)
        repos.donors.upsert(donor)