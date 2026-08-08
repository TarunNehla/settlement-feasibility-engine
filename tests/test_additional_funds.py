"""Part 2: the two minimum-funding answers and their guardrails."""

from __future__ import annotations

from datetime import date

from factories import make_client, make_offer, make_rules
from feasibility.engine import evaluate_offer, solve
from feasibility.models import load_case, offer_total_cents
from feasibility.sim import DatedAmount


def _case2():
    return load_case("cases/case2_infeasible_minima")


def test_lump_sum_is_reported_with_its_date_and_is_genuinely_minimal():
    client, offer, rules = _case2()
    lump = evaluate_offer(client, offer, rules).additional_funds.lump_sum

    assert lump.amount_cents == 10000
    assert lump.date == date(2026, 1, 1)  # as_of_date + 1: as early as permitted
    assert lump.date <= client.last_draft_date

    at = lambda cents: solve(
        client, offer, rules, extra_credits=(DatedAmount(lump.date, cents),)
    )
    assert at(lump.amount_cents) is not None
    assert at(lump.amount_cents - 1) is None  # one cent less does not fit


def test_monthly_increment_is_genuinely_minimal_and_counts_future_drafts():
    client, offer, rules = _case2()
    increment = evaluate_offer(client, offer, rules).additional_funds.monthly_increment

    assert increment.amount_cents == 2500
    assert increment.num_drafts == 5
    assert increment.num_drafts == sum(
        1 for e in client.ledger if e.type == "credit" and e.date > client.as_of_date
    )

    assert solve(client, offer, rules, draft_increment_cents=2500) is not None
    assert solve(client, offer, rules, draft_increment_cents=2499) is None


def test_the_two_answers_imply_different_totals():
    """Expected, per §8: an increment near the horizon arrives too late to help.

    Only four of case 2's five drafts land on or before the last cadence date, so
    $25 x 5 = $125 of increment delivers the same $100 of usable cash as the lump.
    """
    client, offer, rules = _case2()
    funds = evaluate_offer(client, offer, rules).additional_funds

    lump_total = funds.lump_sum.amount_cents
    increment_total = funds.monthly_increment.amount_cents * funds.monthly_increment.num_drafts

    assert lump_total == 10000
    assert increment_total == 12500
    assert increment_total > lump_total


def test_both_guardrails_pass_on_case_two_with_an_empty_reason():
    client, offer, rules = _case2()
    funds = evaluate_offer(client, offer, rules).additional_funds

    assert funds.lump_sum.amount_cents <= round(0.65 * offer_total_cents(offer))
    assert funds.lump_sum.within_guardrail is True
    assert funds.lump_sum.reason == ""

    assert funds.monthly_increment.amount_cents <= max(
        10000, round(0.40 * client.draft_amount_cents)
    )
    assert funds.monthly_increment.within_guardrail is True
    assert funds.monthly_increment.reason == ""


def test_a_lump_over_65_percent_is_rejected_while_the_increment_still_passes():
    """The two verdicts are independent; one may fail on its own."""
    client = make_client(1000, 5)  # $10 drafts against a $400 settlement
    offer = make_offer(80000, settlement_pct=0.5)
    rules = make_rules()
    funds = evaluate_offer(client, offer, rules).additional_funds

    assert offer_total_cents(offer) == 40000
    assert funds.lump_sum.amount_cents == 36000  # cap is 0.65 * 40000 = 26000
    assert funds.lump_sum.within_guardrail is False
    assert "26000" in funds.lump_sum.reason

    # cap is max(10000, 0.40 * 1000) = 10000, and 9000 clears it
    assert funds.monthly_increment.amount_cents == 9000
    assert funds.monthly_increment.within_guardrail is True


def test_increment_guardrail_floor_beats_the_percentage_on_small_drafts():
    """max(10000, 40% of draft): with $10 drafts the $100 floor is what binds."""
    client = make_client(1000, 5)
    offer = make_offer(80000, settlement_pct=0.5)
    increment = evaluate_offer(client, offer, make_rules()).additional_funds.monthly_increment

    assert round(0.40 * client.draft_amount_cents) == 400
    assert increment.amount_cents == 9000  # over 400, under the 10000 floor
    assert increment.within_guardrail is True


def test_funding_search_covers_debits_committed_to_other_debts():
    """Regression: a large committed debit used to be reported as structural.

    The search ceiling only counted this offer, our fee and the bank fees, so the
    probe gave up long before reaching the amount that actually closes a $1,000
    committed shortfall — and wrongly concluded that no money could help.
    """
    client = make_client(10000, 5, debits=((date(2026, 3, 1), 100000),))
    offer = make_offer(100, settlement_pct=1.0)
    rules = make_rules(min_payment_cents=100)

    funds = evaluate_offer(client, offer, rules).additional_funds

    assert funds.lump_sum.amount_cents == 70100
    assert funds.monthly_increment.amount_cents == 23367

    lump = funds.lump_sum
    at = lambda cents: solve(
        client, offer, rules, extra_credits=(DatedAmount(lump.date, cents),)
    )
    assert at(lump.amount_cents) is not None
    assert at(lump.amount_cents - 1) is None

    # Both are far past their guardrails, but they are reported as numbers rather
    # than as "no amount of money helps".
    assert lump.within_guardrail is False
    assert "guardrail" in lump.reason


def test_no_amount_helps_when_the_offer_is_below_the_minimum_payment():
    """A rulebook that admits no legal vector is not a cash shortfall."""
    client = make_client(10000, 5)
    offer = make_offer(3000, settlement_pct=1.0)
    rules = make_rules(min_payment_cents=5000)

    funds = evaluate_offer(client, offer, rules).additional_funds

    for option in (funds.lump_sum, funds.monthly_increment):
        assert option.amount_cents is None
        assert option.within_guardrail is False
        assert "structural" in option.reason


def test_no_amount_helps_when_no_cadence_date_fits_before_the_horizon():
    client = make_client(10000, 2)  # horizon 2026-02-01
    offer = make_offer(10000, settlement_pct=0.5, first_payment_date=date(2027, 6, 30))

    result = evaluate_offer(client, offer, make_rules())

    assert result.feasible is False
    assert result.additional_funds.lump_sum.amount_cents is None


def test_infeasible_result_serialises_with_both_options_present():
    client, offer, rules = _case2()
    funds = evaluate_offer(client, offer, rules).to_dict()["additional_funds"]

    assert funds["lump_sum"] == {
        "amount_cents": 10000,
        "within_guardrail": True,
        "reason": "",
        "date": "2026-01-01",
    }
    assert funds["monthly_increment"] == {
        "amount_cents": 2500,
        "within_guardrail": True,
        "reason": "",
        "num_drafts": 5,
    }
