"""Example expectations for the four provided cases.

These FAIL until you implement feasibility/engine.py::evaluate_offer. Treat them
as the minimum bar — your own test suite should go well beyond these. They do not
pin an exact schedule (several valid schedules may exist); they assert the
verdict, the pay shape, and the Part 2 minima.
"""

from __future__ import annotations

from datetime import date

import pytest

from feasibility.engine import evaluate_offer
from feasibility.models import load_case
from invariants import assert_schedule_valid


def _run(case: str):
    client, offer, rules = load_case(f"cases/{case}")
    return evaluate_offer(client, offer, rules)


def test_case1_feasible_even():
    r = _run("case1_feasible_even")
    assert r.feasible is True
    assert r.pay_shape_used == "even"
    assert r.schedule is not None
    # balance must never go negative
    assert all(row.balance_cents >= 0 for row in r.schedule)


def test_case2_infeasible_minima():
    r = _run("case2_infeasible_minima")
    assert r.feasible is False
    af = r.additional_funds
    assert af is not None
    assert af.lump_sum.amount_cents == 10000
    assert af.lump_sum.within_guardrail is True
    assert af.monthly_increment.amount_cents == 2500
    assert af.monthly_increment.num_drafts == 5
    assert af.monthly_increment.within_guardrail is True


def test_case3_requires_balloon():
    r = _run("case3_balloon")
    assert r.feasible is True
    # this creditor allows ballooning; the solver defers payment into a final balloon
    assert r.pay_shape_used == "balloon"


def test_case4_tiered_minimums():
    r = _run("case4_tiers")
    assert r.feasible is True
    assert r.pay_shape_used == "staircase"
    # payments 7+ must respect the $50 tier floor
    payments = [row.creditor_payment_cents for row in r.schedule if row.creditor_payment_cents > 0]
    assert all(p >= 5000 for p in payments[6:])


# --- everything below is ours, beyond the provided minimum bar ---------------


@pytest.mark.parametrize(
    "case", ["case1_feasible_even", "case3_balloon", "case4_tiers"]
)
def test_every_feasible_case_satisfies_all_hard_constraints(case):
    """Run the full §5 checklist over each feasible case, independently derived."""
    client, offer, rules = load_case(f"cases/{case}")
    assert_schedule_valid(client, offer, rules, evaluate_offer(client, offer, rules))


def test_case1_remainder_cents_land_on_the_latest_payments():
    """§5.7: $500 over 6 is not exact, so the odd cents go last, not first."""
    r = _run("case1_feasible_even")
    payments = [row.creditor_payment_cents for row in r.schedule]
    assert payments == [8333, 8333, 8333, 8333, 8334, 8334]
    assert sum(payments) == 50000


def test_case3_balance_lands_on_exactly_zero():
    """The Feb 1 committed debit drains the account to precisely $0 on Feb 28."""
    r = _run("case3_balloon")
    assert any(row.balance_cents == 0 for row in r.schedule)
    payments = [row.creditor_payment_cents for row in r.schedule]
    # minimums early, one payment absorbing the rest
    assert payments[:-1] == [2500] * (len(payments) - 1)
    assert payments[-1] == 30000 - sum(payments[:-1])


def test_case4_fee_is_banked_as_early_as_the_cash_allows():
    """The objective: each early date should be maxed out, not merely feasible.

    $100 arrives monthly; each payment date costs $25 + $5. So the most fee that
    can have been banked by date n is 100n - 30n, and the schedule should hit it.
    """
    r = _run("case4_tiers")
    banked = 0
    for n, row in enumerate(r.schedule[:4], start=1):
        banked += row.program_fee_cents
        assert banked == n * 10000 - n * 3000


def test_case4_first_fee_is_not_earlier_than_the_first_payment():
    r = _run("case4_tiers")
    first_payment = min(x.date for x in r.schedule if x.creditor_payment_cents > 0)
    first_fee = min(x.date for x in r.schedule if x.program_fee_cents > 0)
    assert first_fee >= first_payment


def test_infeasible_case_reports_no_schedule_or_shape():
    r = _run("case2_infeasible_minima")
    assert r.feasible is False
    assert r.schedule is None
    assert r.pay_shape_used is None
    d = r.to_dict()
    assert d["schedule"] is None and d["additional_funds"] is not None
