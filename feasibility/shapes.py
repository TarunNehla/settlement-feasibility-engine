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


def _staircase(total: int, k: int, rules: CreditorRules) -> list[list[int]]:
    """Low run at the floor, then a step up; at most ``max_segments`` levels.

    For each possible length ``j`` of the low run we take the *lowest* level the
    floors allow, then the tail is whatever makes the sum exact. The tail has to
    be uniform to stay inside two levels, which needs
    ``(total - j * low) % (k - j) == 0``; the smallest qualifying ``low`` is found
    by nudging it up at most ``k - j`` cents, since the congruence repeats with
    that period. When a third level is available we can instead keep ``low`` at
    its floor and split the tail as-equal-as-possible.

    Every candidate is returned; which ``j`` actually serves the objective best is
    settled by simulation.
    """
    floors = payment_floors(k, rules)
    out: list[list[int]] = []

    if total % k == 0:
        out.append([total // k] * k)

    if rules.max_segments < 2:
        return out

    for j in range(1, k):
        rest = k - j
        low_floor = max(floors[:j])
        tail_floor = max(max(floors[j:]), low_floor)
        # low <= total // k is exactly the condition for tail >= low.
        cap = total // k
        if low_floor <= cap:
            for low in range(low_floor, min(cap, low_floor + rest - 1) + 1):
                remaining = total - j * low
                if remaining % rest:
                    continue
                tail = remaining // rest
                # tail shrinks as low grows, so a short tail here stays short.
                if tail >= tail_floor:
                    out.append([low] * j + [tail] * rest)
                break

        if rules.max_segments >= 3:
            remaining = total - j * low_floor
            if remaining >= rest * tail_floor:
                tail = _as_equal_as_possible(remaining, rest)
                if tail[0] >= tail_floor:
                    out.append([low_floor] * j + tail)

    return out


_GENERATORS = {"even": _even, "balloon": _balloon, "staircase": _staircase}


def candidates(total: int, rules: CreditorRules, max_dates: int) -> list[list[int]]:
    """Every permitted payment vector for the selected shape, over every valid ``k``.

    ``max_dates`` is how many cadence dates actually fit before the horizon — a
    second, independent cap on ``k`` alongside ``max_payments``/``max_terms``.
    """
    generate = _GENERATORS[shape_for(rules)]
    k_max = min(max_creditor_payments(rules), max_dates)
    out: list[list[int]] = []
    for k in range(1, k_max + 1):
        for payments in generate(total, k, rules):
            if is_valid(payments, total, rules):
                out.append(payments)
    return out
