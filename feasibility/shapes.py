"""Floors, and the candidate creditor-payment vectors for each shape.

Nothing here knows about dates or cash. These functions answer one question:
which payment vectors does the creditor's rulebook permit? Choosing between them
is the caller's job, and it is decided by simulation, not by anything here.

The objective — bank the program fee as early as possible — pushes every early
creditor payment down onto its floor, because a cent not paid to the creditor on
an early date is a cent available to us on that date. So each generator hugs the
floors for as long as the shape allows and defers the bulk.
"""

from __future__ import annotations

from feasibility.models import CreditorRules

# Guard against a rulebook with a large max_segments and a long horizon, where the
# number of step placements grows as 2**(k-1). Compositions are generated with the
# fewest parts first, so a truncation drops the most elaborate staircases and keeps
# the simple ones.
_MAX_COMPOSITIONS = 4000


def max_creditor_payments(rules: CreditorRules) -> int:
    return min(rules.max_payments, rules.max_terms)


def payment_floors(k: int, rules: CreditorRules) -> list[int]:
    """The minimum allowed size of each of ``k`` payments, 1-based positions.

    Three stacked sources, per ASSIGNMENT.md §5.4:

    * the base ``min_payment_cents``;
    * ``min_payment_tiers`` step-ups, which apply from their payment number on;
    * the token-pay cap. Because payments are non-decreasing, the ones sitting
      *at* the base minimum are always a prefix — so "at most ``max_token_pays``
      may equal the base" becomes "position ``max_token_pays + 1`` onward must
      strictly exceed it", i.e. a floor of ``base + 1``. A position already lifted
      above the base by a tier is unaffected.
    """
    base = rules.min_payment_cents
    floors: list[int] = []
    for position in range(1, k + 1):
        floor = base
        for from_payment, min_cents in rules.min_payment_tiers:
            if position >= from_payment:
                floor = max(floor, min_cents)
        if position > rules.max_token_pays and floor == base:
            floor = base + 1
        floors.append(floor)

    # Odd rulebooks (a tier below the base) could dent monotonicity; a floor that
    # dropped would let a later payment undercut an earlier one.
    for i in range(1, k):
        floors[i] = max(floors[i], floors[i - 1])
    return floors


def shape_for(rules: CreditorRules) -> str:
    """Which shape the flags select.

    ``even_pays`` wins outright (§5.7 — ballooning is irrelevant then). Otherwise
    a permitted balloon is always taken, because deferring the bulk to a single
    final payment dominates any staircase on the fee-earliness objective.
    """
    if rules.even_pays:
        return "even"
    if rules.is_ballooning_allowed:
        return "balloon"
    return "staircase"


def is_valid(payments: list[int], total: int, rules: CreditorRules) -> bool:
    """Check a vector against §5.2-5.4 and §5.9 independently of how it was built."""
    if not payments or sum(payments) != total:
        return False
    if any(b < a for a, b in zip(payments, payments[1:])):
        return False
    if any(p < f for p, f in zip(payments, payment_floors(len(payments), rules))):
        return False
    if sum(1 for p in payments if p == rules.min_payment_cents) > rules.max_token_pays:
        return False
    if not (rules.even_pays or rules.is_ballooning_allowed):
        if len(set(payments)) > rules.max_segments:
            return False
    return True


def _as_equal_as_possible(total: int, k: int) -> list[int]:
    """§5.7: remainder cents onto the *latest* payments, keeping it non-decreasing."""
    quotient, remainder = divmod(total, k)
    return [quotient] * (k - remainder) + [quotient + 1] * remainder


def _even(total: int, k: int, rules: CreditorRules) -> list[list[int]]:
    return [_as_equal_as_possible(total, k)]


def _balloon(total: int, k: int, rules: CreditorRules) -> list[list[int]]:
    """Every payment but the last on its floor; the last absorbs the remainder.

    This is where token pays and tiers meet the balloon: the early payments are
    exactly the floor sequence, so the token allowance is spent first, then the
    ``base + 1`` floor takes over, then any tier step-ups — and whatever is left
    lands on the final payment. ``max_segments`` does not apply (§4).
    """
    floors = payment_floors(k, rules)
    head = floors[: k - 1]
    return [head + [total - sum(head)]]


def _compositions(k: int, max_parts: int) -> list[tuple[int, ...]]:
    """Run-length tuples summing to ``k``, most useful first.

    A staircase is fully described by its run lengths plus one level per run, so
    enumerating these enumerates every possible step placement — the single-run
    tuple being the flat line.

    Order matters because the count grows as ``2**(k-1)`` and the tail is dropped
    once the budget runs out. The placements the objective most wants therefore go
    first and can never be dropped: the flat line, then "singleton runs, then one
    tail run" for each permitted part count. That family is what lets the early
    payments each sit on their own floor, and at ``max_parts >= k`` its last member
    is the all-singleton placement — the only one that can produce the floor vector
    itself, which is the sole legal schedule whenever ``sum(floors) == offer_total``.
    """
    parts_max = min(max_parts, k)
    out: list[tuple[int, ...]] = []
    seen: set[tuple[int, ...]] = set()

    def add(runs: tuple[int, ...]) -> None:
        if runs not in seen:
            seen.add(runs)
            out.append(runs)

    add((k,))
    for parts in range(2, parts_max + 1):
        add((1,) * (parts - 1) + (k - parts + 1,))

    for parts in range(2, parts_max + 1):
        if len(out) >= _MAX_COMPOSITIONS:
            break
        rest: list[tuple[int, ...]] = []
        _extend(rest, (), k, parts, _MAX_COMPOSITIONS - len(out))
        for runs in rest:
            add(runs)
    return out


def _extend(
    out: list[tuple[int, ...]],
    prefix: tuple[int, ...],
    remaining: int,
    parts_left: int,
    budget: int,
) -> None:
    if len(out) >= budget:
        return
    if parts_left == 1:
        out.append(prefix + (remaining,))
        return
    for length in range(1, remaining - parts_left + 2):
        _extend(out, prefix + (length,), remaining - length, parts_left - 1, budget)


def _close(
    runs: tuple[int, ...], free_levels: list[int], run_floors: list[int], total: int
) -> list[int] | None:
    """Force the final level to whatever makes the sum exact, or give up.

    Returns ``None`` when the remainder does not divide evenly across the last run,
    or when the level it implies would break monotonicity or its own floor.
    """
    used = sum(length * level for length, level in zip(runs, free_levels))
    remainder = total - used
    last_length = runs[-1]
    if remainder <= 0 or remainder % last_length:
        return None
    last = remainder // last_length
    previous = free_levels[-1] if free_levels else 0
    if last < max(previous, run_floors[-1]):
        return None

    vector: list[int] = []
    for length, level in zip(runs, free_levels):
        vector.extend([level] * length)
    vector.extend([last] * last_length)
    return vector


def _levels_for(
    runs: tuple[int, ...], total: int, floors: list[int]
) -> list[list[int]]:
    """One vector per step placement: levels as low as the rules allow.

    Each level sits on the highest floor inside its run, or on the previous level
    where that binds — the lowest the objective can push it. The final level then
    absorbs whatever makes the sum exact. Where that does not divide evenly, the
    last free level is nudged up a cent at a time; at most ``runs[-1]`` tries are
    needed, since each nudge shifts the remainder by a fixed step and the residues
    cycle with that period.
    """
    run_floors: list[int] = []
    position = 0
    for length in runs:
        run_floors.append(max(floors[position : position + length]))
        position += length

    minimal: list[int] = []
    previous = 0
    for i in range(len(runs) - 1):
        previous = max(previous, run_floors[i])
        minimal.append(previous)

    for nudge in range(runs[-1] + 1):
        levels = list(minimal)
        if nudge:
            if not levels:
                break  # a single run has no free level to nudge
            levels[-1] += nudge
        vector = _close(runs, levels, run_floors, total)
        if vector is not None:
            return [vector]
    return []


def _staircase(total: int, k: int, rules: CreditorRules) -> list[list[int]]:
    """Every step placement permitted by ``max_segments``, at its lowest levels."""
    floors = payment_floors(k, rules)
    out: list[list[int]] = []
    for runs in _compositions(k, rules.max_segments):
        out.extend(_levels_for(runs, total, floors))
    return out


_GENERATORS = {"even": _even, "balloon": _balloon, "staircase": _staircase}


def candidates(total: int, rules: CreditorRules, max_dates: int) -> list[list[int]]:
    """Every permitted payment vector for the selected shape, over every valid ``k``.

    ``max_dates`` is how many cadence dates actually fit before the horizon — a
    second, independent cap on ``k`` alongside ``max_payments``/``max_terms``.
    """
    generate = _GENERATORS[shape_for(rules)]
    k_max = min(max_creditor_payments(rules), max_dates)
    seen: set[tuple[int, ...]] = set()
    out: list[list[int]] = []
    for k in range(1, k_max + 1):
        for payments in generate(total, k, rules):
            key = tuple(payments)
            if key in seen:
                continue
            seen.add(key)
            if is_valid(payments, total, rules):
                out.append(payments)
    return out
