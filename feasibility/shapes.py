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

# Per step placement: how many level assignments to keep, and how much search to
# spend finding them. Levels ascend, so these keep the lowest ones — the vectors the
# objective wants — while bounding a range that is ``offer_total / k`` wide.
_MAX_LEVEL_VECTORS = 6
_MAX_LEVEL_NODES = 3000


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


def _floor_runs(floors: list[int]) -> tuple[int, ...]:
    """Run lengths of equal floors — the placement the floor vector itself needs.

    Whenever ``sum(floors) == offer_total`` every payment is pinned to its floor and
    the floor vector is the only legal schedule, so this placement must never be
    dropped by the composition budget.
    """
    runs: list[int] = []
    previous: int | None = None
    for floor in floors:
        if floor == previous:
            runs[-1] += 1
        else:
            runs.append(1)
        previous = floor
    return tuple(runs)


def _compositions(
    k: int, max_parts: int, floors: list[int] | None = None
) -> list[tuple[int, ...]]:
    """Run-length tuples summing to ``k``, most useful first.

    A staircase is fully described by its run lengths plus one level per run, so
    enumerating these enumerates every possible step placement — the single-run
    tuple being the flat line.

    Order matters because the count grows as ``2**(k-1)`` and the tail is dropped
    once the budget runs out. The placements the objective most wants therefore go
    first and can never be dropped:

    * the flat line;
    * the floors' own equal-value runs, which is the only placement able to produce
      the floor vector;
    * "singleton runs, then one tail run" for each permitted part count, the family
      that lets the early payments each sit on their own floor.

    Everything after that is the exhaustive enumeration, in ascending part count.
    """
    parts_max = min(max_parts, k)
    out: list[tuple[int, ...]] = []
    seen: set[tuple[int, ...]] = set()

    def add(runs: tuple[int, ...]) -> None:
        if runs not in seen:
            seen.add(runs)
            out.append(runs)

    add((k,))
    if floors is not None:
        pinned = _floor_runs(floors)
        if len(pinned) <= parts_max:
            add(pinned)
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


def _run_floors(runs: tuple[int, ...], floors: list[int]) -> list[int]:
    """The binding floor inside each run. Non-decreasing, since ``floors`` is."""
    out: list[int] = []
    position = 0
    for length in runs:
        out.append(max(floors[position : position + length]))
        position += length
    return out


def _levels_for(
    runs: tuple[int, ...], total: int, floors: list[int]
) -> list[list[int]]:
    """Lowest level assignments for one step placement, lexicographically ascending.

    Searches levels directly rather than deriving them, because exact-sum
    divisibility does not always allow the *minimal* level assignment. With runs
    ``(1, 2, 2)``, floors ``[100, 300, 300, 400, 400]`` and a total of 1801, the
    minimal first level of 100 leaves an odd remainder that a 2-payment run can
    never absorb, whatever the levels after it — the only way through is to lift
    the *first* level to 101. An earlier version nudged only the last free level
    and so reported such offers infeasible.

    Levels ascend, so the vectors come out lexicographically smallest first, which
    is what the objective wants: the lowest early payments leave the most cash for
    the fee. Several are kept rather than only the first, because the lex-smallest
    assignment is not always the one the *cash* admits — a lower first level forces
    a larger tail, which a thin late balance may not cover.
    """
    m = len(runs)
    run_floors = _run_floors(runs, floors)
    found: list[list[int]] = []
    nodes = 0

    def min_rest(index: int, level: int) -> int:
        """Cheapest way to finish from ``index`` on, given a level of ``level``."""
        return sum(runs[j] * max(run_floors[j], level) for j in range(index, m))

    def search(index: int, lower: int, remaining: int, levels: list[int]) -> None:
        nonlocal nodes
        if len(found) >= _MAX_LEVEL_VECTORS or nodes >= _MAX_LEVEL_NODES:
            return
        nodes += 1
        floor_here = max(run_floors[index], lower)

        if index == m - 1:
            length = runs[index]
            if remaining % length == 0 and remaining // length >= floor_here:
                found.append(levels + [remaining // length])
            return

        level = floor_here
        while min_rest(index, level) <= remaining:
            search(index + 1, level, remaining - runs[index] * level, levels + [level])
            if len(found) >= _MAX_LEVEL_VECTORS or nodes >= _MAX_LEVEL_NODES:
                return
            level += 1

    search(0, 0, total, [])

    out: list[list[int]] = []
    for levels in found:
        vector: list[int] = []
        for length, level in zip(runs, levels):
            vector.extend([level] * length)
        out.append(vector)
    return out


def _staircase(total: int, k: int, rules: CreditorRules) -> list[list[int]]:
    """Every step placement permitted by ``max_segments``, at its lowest levels."""
    floors = payment_floors(k, rules)
    out: list[list[int]] = []
    for runs in _compositions(k, rules.max_segments, floors):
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
