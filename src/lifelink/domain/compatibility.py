"""Deterministic whole-blood / RBC ABO+Rh compatibility.

This is the medical matrix that decides whether a donor's blood type can be
transfused to a recipient. It is a pure lookup — never an LLM — per the PRD's
non-negotiable design decisions.

The matrix models RBC (red-cell) compatibility, which is the donor-direction
ABO+Rh rule used for whole-blood/packed-cell matching:

* O- is the universal donor (can give to everyone).
* AB+ is the universal recipient (can receive from everyone).
* Rh- recipients may only receive Rh- blood; Rh+ recipients may receive either.
"""

from __future__ import annotations

from .enums import BloodType, Component

# For each recipient, the set of donor blood types they may safely receive.
_RECIPIENT_CAN_RECEIVE: dict[BloodType, frozenset[BloodType]] = {
    BloodType.O_NEG: frozenset({BloodType.O_NEG}),
    BloodType.O_POS: frozenset({BloodType.O_NEG, BloodType.O_POS}),
    BloodType.A_NEG: frozenset({BloodType.O_NEG, BloodType.A_NEG}),
    BloodType.A_POS: frozenset(
        {BloodType.O_NEG, BloodType.O_POS, BloodType.A_NEG, BloodType.A_POS}
    ),
    BloodType.B_NEG: frozenset({BloodType.O_NEG, BloodType.B_NEG}),
    BloodType.B_POS: frozenset(
        {BloodType.O_NEG, BloodType.O_POS, BloodType.B_NEG, BloodType.B_POS}
    ),
    BloodType.AB_NEG: frozenset(
        {BloodType.O_NEG, BloodType.A_NEG, BloodType.B_NEG, BloodType.AB_NEG}
    ),
    BloodType.AB_POS: frozenset(set(BloodType)),
}


def _coerce(value: BloodType | str) -> BloodType:
    return value if isinstance(value, BloodType) else BloodType(value)


def is_compatible(
    donor_type: BloodType | str,
    recipient_type: BloodType | str,
    component: Component | str = Component.WHOLE,
) -> bool:
    """Return ``True`` if ``donor_type`` blood may be transfused to ``recipient_type``.

    ``component`` is accepted for forward compatibility; only whole blood is
    supported in the MVP and any other component raises ``ValueError``.
    """
    comp = component if isinstance(component, Component) else Component(component)
    if comp is not Component.WHOLE:
        raise ValueError(f"Unsupported component for MVP compatibility: {comp!r}")

    donor = _coerce(donor_type)
    recipient = _coerce(recipient_type)
    return donor in _RECIPIENT_CAN_RECEIVE[recipient]


def compatible_donor_types(
    recipient_type: BloodType | str,
    component: Component | str = Component.WHOLE,
) -> frozenset[BloodType]:
    """Return the set of donor blood types compatible with ``recipient_type``."""
    comp = component if isinstance(component, Component) else Component(component)
    if comp is not Component.WHOLE:
        raise ValueError(f"Unsupported component for MVP compatibility: {comp!r}")
    return _RECIPIENT_CAN_RECEIVE[_coerce(recipient_type)]
