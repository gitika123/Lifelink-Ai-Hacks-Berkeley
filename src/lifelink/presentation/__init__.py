"""LifeLink presentation layer — branded markdown cards per stage (Issue 009).

This subpackage is **presentation only**. It renders polished, branded markdown
"cards" for each stage of the Normal SLA and Emergency QSLA flows so every
ASI:One reply looks like a coherent product surface. No business logic lives
here: renderers take already-computed results and turn them into strings.

The single public surface is :mod:`lifelink.presentation.cards`, which exposes
one renderer per stage plus a small set of style constants.
"""

from .cards import (
    BRAND_BANNER,
    ROLE_EMOJI,
    STAGE_TITLES,
    render_allocated,
    render_complete,
    render_custody,
    render_negotiating,
    render_partial_escalation,
    render_payment,
    render_received,
)

__all__ = [
    "BRAND_BANNER",
    "ROLE_EMOJI",
    "STAGE_TITLES",
    "render_received",
    "render_negotiating",
    "render_allocated",
    "render_payment",
    "render_custody",
    "render_complete",
    "render_partial_escalation",
]
