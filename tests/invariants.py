"""Independent checks that a returned schedule satisfies every rule in §5.

Deliberately re-derives things rather than importing the solver's own helpers:
floors and the cadence are recomputed here, and balances are replayed from the
ledger. A shared bug in ``feasibility.shapes`` or ``feasibility.sim`` would
otherwise hide from these assertions. Only ``feasibility.models`` is trusted,
since it ships with the skeleton.
"""

from __future__ import annotations

from datetime import date

from feasibility.models import (
    Client,
    CreditorRules,
    Offer,
    default_first_payment_date,
    monthly_payment_dates,
    offer_total_cents,
    program_fee_cents,
)


def expected_floors(k: int, rules: CreditorRules) -> list[int]:
    """Recomputed from the spec text, not imported from feasibility.shapes."""
    floors = []
    for position in range(1, k + 1):
        floor = rules.min_payment_cents
        for from_payment, min_cents in rules.min_payment_tiers:
            if position >= from_payment:
                floor = max(floor, min_cents)
        if position > rules.max_token_pays and floor == rules.min_payment_cents:
            floor += 1
        floors.append(floor)
    return floors


def expected_cadence(client: Client, offer: Offer) -> list[date]:
    if (
        offer.first_payment_date is not None
        and offer.first_payment_date <= client.as_of_date
    ):
        return []
    start = offer.first_payment_date or default_first_payment_date(client)
    horizon = client.last_draft_date
    span = (horizon.year * 12 + horizon.month) - (start.year * 12 + start.month) + 1
    return [
        d
        for d in monthly_payment_dates(start, max(0, span))
        if client.as_of_date < d <= horizon
    ]


def replay_balances(client: Client, schedule) -> dict[date, int]:
    """Rebuild the running balance from scratch: ledger + the schedule's own debits.

    Each date is netted then checked once, which is what "credits before debits"
    amounts to — a mid-date dip is not a breach.
    """
    deltas: dict[date, int] = {}
    for entry in client.ledger:
        if entry.date <= client.as_of_date:
            continue
        sign = 1 if entry.type == "credit" else -1
        deltas[entry.date] = deltas.get(entry.date, 0) + sign * entry.amount_cents

    scheduled: dict[date, int] = {}
    for row in schedule:
        scheduled[row.date] = scheduled.get(row.date, 0) + (
            row.creditor_payment_cents + row.program_fee_cents + row.bank_fee_cents
        )

    balance = client.current_balance_cents
    out: dict[date, int] = {}
    for d in sorted(set(deltas) | set(scheduled)):
        balance += deltas.get(d, 0)
        balance -= scheduled.get(d, 0)
        out[d] = balance
    return out


def assert_schedule_valid(
    client: Client, offer: Offer, rules: CreditorRules, result
) -> list[int]:
    """Assert every hard constraint in §5. Returns the creditor payments."""
    schedule = result.schedule
    assert schedule, "a feasible result must carry a schedule"

    payments = [r.creditor_payment_cents for r in schedule if r.creditor_payment_cents > 0]

    # §5.2 exact sum, and the fee is fully collected (§5.6b).
    assert sum(payments) == offer_total_cents(offer)
    assert sum(r.program_fee_cents for r in schedule) == program_fee_cents(offer, rules)

    # §5.1 count, consecutive placement from the first cadence date, no gaps.
    cadence = expected_cadence(client, offer)
    assert len(payments) <= min(rules.max_payments, rules.max_terms)
    pay_dates = [r.date for r in schedule if r.creditor_payment_cents > 0]
    assert pay_dates == cadence[: len(pay_dates)]

    # §5.3 non-decreasing, §5.4 floors including the token-pay cap.
    assert payments == sorted(payments)
    assert all(p >= f for p, f in zip(payments, expected_floors(len(payments), rules)))
    at_base = sum(1 for p in payments if p == rules.min_payment_cents)
    assert at_base <= rules.max_token_pays

    # §5.5 bank fee on payment dates only, never on a fee-only date.
    for row in schedule:
        due = rules.bank_fee_cents if row.creditor_payment_cents > 0 else 0
        assert row.bank_fee_cents == due

    # §5.6a no program fee before the first creditor payment (same date is fine).
    fee_dates = [r.date for r in schedule if r.program_fee_cents > 0]
    assert all(d >= pay_dates[0] for d in fee_dates)

    # §5.7 even pays are equal bar the remainder cents, which sit on the latest.
    if rules.even_pays:
        assert max(payments) - min(payments) <= 1

    # §5.9 segment cap, ignored for even and balloon shapes (§4).
    if not (rules.even_pays or rules.is_ballooning_allowed):
        assert len(set(payments)) <= rules.max_segments

    # §3 horizon: nothing scheduled past last_draft_date. And nothing scheduled on
    # or before as_of_date either — that balance is already settled, so a row there
    # would be funded from the wrong point in time. The absence of this second
    # assertion is what let past-dated schedules pass the whole checklist.
    assert all(client.as_of_date < r.date <= client.last_draft_date for r in schedule)

    # §5.10 never negative, and the reported balances must be reproducible.
    balances = replay_balances(client, schedule)
    assert all(v >= 0 for v in balances.values())
    for row in schedule:
        assert row.balance_cents == balances[row.date]

    return payments
