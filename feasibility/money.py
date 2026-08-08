"""Money helpers. All money in this project is integer cents.

``round_half_up`` exists because ASSIGNMENT.md §3 requires half-up rounding and
Python's builtin ``round`` is half-to-*even*: ``round(2.5) == 2``. The Decimal
detour via ``str`` also sidesteps binary-float drift, which would otherwise bite
on inputs like ``0.2675 * 10000``.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def round_half_up(value: float | int | Decimal) -> int:
    """Round to the nearest integer; a ``.5`` always rounds away from zero."""
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def pct_of_cents(pct: float, cents: int) -> int:
    """``round(pct * cents)`` in exact decimal arithmetic, rounded half-up."""
    return round_half_up(Decimal(str(pct)) * Decimal(cents))
