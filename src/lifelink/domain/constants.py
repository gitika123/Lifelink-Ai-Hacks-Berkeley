"""Domain constants shared across LifeLink rules.

These encode the non-negotiable medical/commercial decisions from the PRD so the
allocation, eligibility, and payment logic never hardcode magic numbers inline.
"""

from __future__ import annotations

# Whole-blood donors can donate at most once every 56 days.
WHOLE_BLOOD_INTERVAL_DAYS: int = 56

# Donated blood must be tested before transfusion. Assume a fixed 24h lead.
# (Verified in PRD: NHS up to 72h, Red Cross results within 24h.)
TESTING_LEAD_HOURS: float = 24.0

# Extra safety margin on top of testing lead + delivery before a fresh donation
# may be preferred over consuming scarce tested stock.
SAFETY_BUFFER_HOURS: float = 6.0

# Agent-native marketplace facilitation fee (center -> platform), FET rail.
# Recorded as a placeholder for the dual-rail economy story.
FET_FACILITATION_FEE_RATE: float = 0.02

# Only whole blood is supported for the MVP live logic.
SUPPORTED_COMPONENTS: tuple[str, ...] = ("whole",)

# --- Courier (cold-chain logistics) service fee, paid in testnet FET ---------
# (Issue 012). This is a LOGISTICS service payment to a courier agent for
# transporting allocated units — it is NOT a donor payment. Blood donation
# stays free and voluntary; FET only pays a logistics service provider.
# Small, fixed amounts so a funded testnet wallet can sustain many demo runs.
COURIER_BASE_FEE_FET: float = 0.5
COURIER_PER_UNIT_FEE_FET: float = 0.1
COURIER_DEFAULT_ETA_MINUTES: int = 30

# --- Lab / cross-match expedited testing service fee (Issue 021) -------------
# The Center pays the Lab agent a small testnet FET amount to expedite testing /
# cross-match of fresh donation units. This is a B2B LABORATORY service payment
# — NOT a donor payment. Blood donation stays free and voluntary.
LAB_BASE_FEE_FET: float = 0.3
LAB_PER_UNIT_FEE_FET: float = 0.05
# Expedited testing turnaround the Lab agent quotes (minutes).
LAB_EXPEDITED_TURNAROUND_MINUTES: int = 45

# --- Emergency Broadcast / Network Coordinator service fee (Issue 021) -------
# The Hospital pays the Broadcast agent a small testnet FET amount to fan out an
# emergency RFQ to all centers. This is a B2B NETWORK COORDINATION service
# payment — NOT a donor payment.
BROADCAST_BASE_FEE_FET: float = 0.4
BROADCAST_PER_CENTER_FEE_FET: float = 0.05
