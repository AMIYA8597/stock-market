"""Canonical HMM/market regime labels shared across the backend.

Single source of truth for mapping integer regime state indices to labels:
    0 -> sideways
    1 -> bull
    2 -> bear
    3 -> crisis
"""

from __future__ import annotations

from enum import IntEnum


class RegimeStateEnum(IntEnum):
    SIDEWAYS = 0
    BULL = 1
    BEAR = 2
    CRISIS = 3


REGIME_LABELS: dict[int, str] = {
    RegimeStateEnum.SIDEWAYS: "sideways",
    RegimeStateEnum.BULL: "bull",
    RegimeStateEnum.BEAR: "bear",
    RegimeStateEnum.CRISIS: "crisis",
}

REGIME_LABELS_UPPER: dict[int, str] = {k: v.upper() for k, v in REGIME_LABELS.items()}

REGIME_STATE_INDEX: dict[str, int] = {v: int(k) for k, v in REGIME_LABELS.items()}

REGIME_STATES_ORDERED: tuple[str, ...] = ("sideways", "bull", "bear", "crisis")
REGIME_STATES_UPPER_ORDERED: tuple[str, ...] = ("SIDEWAYS", "BULL", "BEAR", "CRISIS")


def regime_label_from_index(index: int | None, default: str = "sideways") -> str:
    """Return canonical lowercase regime label for an integer state index."""
    if index is None:
        return default
    return REGIME_LABELS.get(int(index), default)


def regime_index_from_label(label: str | None, default: int = int(RegimeStateEnum.SIDEWAYS)) -> int:
    """Return canonical integer state index for a regime label (case-insensitive)."""
    if not label:
        return default
    return REGIME_STATE_INDEX.get(label.strip().lower(), default)
