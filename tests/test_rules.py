"""The creditor rules the four provided cases never put under real pressure."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from factories import make_client, make_offer, make_rules
from feasibility.engine import evaluate_offer
from feasibility.models import (
    Client,
    LedgerEntry,
    default_first_payment_date,
    load_offer,
    offer_total_cents,
)
from feasibility.money import round_half_up
from feasibility.shapes import (
    _compositions,
    _floor_runs,
    candidates,
    is_valid,
    payment_floors,
)
from feasibility.sim import DatedAmount, cadence_dates, net_deltas
from invariants import assert_schedule_valid


def _payments(client, offer, rules) -> list[int]:
    result = evaluate_offer(client, offer, rules)
    assert result.feasible is True, "fixture was meant to be feasible"
    return assert_schedule_valid(client, offer, rules, result)


# --- floors ------------------------------------------------------------------


def test_floors_stack_base_tier_and_token_cap():
    """§5.4 as a pure function, where no tie-break can obscure it."""
    rules = make_rules(
        max_terms=8, max_payments=8, max_token_pays=2, min_payment_tiers=[[5, 9000]]
    )
    assert payment_floors(8, rules) == [
        2500,  # 1: base
        2500,  # 2: base, second and last token pay
        2501,  # 3: token allowance spent, must now exceed the base
        2501,  # 4
        9000,  # 5: tier takes over
        9000,  # 6
        9000,  # 7
        9000,  # 8
    ]


def test_floors_never_decrease_even_when_a_tier_sits_below_the_base():
    """A tier under the base must not let a later payment undercut an earlier one."""
    rules = make_rules(min_payment_tiers=[[2, 1000]], max_token_pays=4)
    floors = payment_floors(4, rules)
    assert floors == sorted(floors)
    assert all(f >= 2500 for f in floors)


def test_a_tier_already_above_the_base_absorbs_the_token_bump():
    """No +1 nudge where a tier has already lifted the floor clear of the base."""
    rules = make_rules(max_token_pays=1, min_payment_tiers=[[2, 6000]])
    assert payment_floors(3, rules) == [2500, 6000, 6000]


def test_token_pay_cap_changes_the_schedule_it_would_otherwise_pick():
    """Same fixture twice: the cap is what stops a payment sitting at the base."""
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)

    permitted = _payments(client, offer, make_rules(max_token_pays=4, program_fee_pct=0.4))
    banned = _payments(client, offer, make_rules(max_token_pays=0, program_fee_pct=0.4))

    assert permitted[0] == 2500  # allowed to sit exactly at the base
    assert banned[0] == 2501  # forced one cent over, and no further


def test_token_pay_cap_of_zero_bans_the_base_minimum_outright():
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)
    rules = make_rules(max_token_pays=0, program_fee_pct=0.4)

    payments = _payments(client, offer, rules)

    assert all(p > 2500 for p in payments)
    assert min(payments) == 2501  # one cent over is enough


def test_tier_lifts_the_floor_from_its_payment_number_onward():
    """Same fixture with and without a tier on payment 2."""
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)

    untiered = _payments(client, offer, make_rules(program_fee_pct=0.4))
    tiered = _payments(
        client, offer, make_rules(min_payment_tiers=[[2, 9000]], program_fee_pct=0.4)
    )

    assert untiered[1] == 8750  # freely chosen, below the tier we are about to add
    assert tiered[1] >= 9000  # now floored
    assert tiered != untiered


def test_ties_on_fee_earliness_are_broken_toward_fewer_payments():
    """A documented design choice, not an accident.

    Four payments and three both bank the whole fee on the same dates here, so the
    solver takes three — fewer payment dates means fewer bank fees, which leaves
    more in the account for the client.
    """
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)
    rules = make_rules(program_fee_pct=0.4)

    payments = _payments(client, offer, rules)

    assert payments == [2500, 8750, 8750]


# --- shape ------------------------------------------------------------------


def test_max_segments_of_one_collapses_the_staircase_to_a_flat_line():
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)
    rules = make_rules(max_segments=1, program_fee_pct=0.4)

    payments = _payments(client, offer, rules)

    assert len(set(payments)) == 1
    assert payments == [5000, 5000, 5000, 5000]


def test_max_segments_of_two_permits_one_step_and_no_more():
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)
    rules = make_rules(max_segments=2, program_fee_pct=0.4)

    payments = _payments(client, offer, rules)

    assert len(set(payments)) == 2


def test_every_step_placement_is_enumerated_including_all_singleton_runs():
    """Regression: the generator used to miss whole families of legal staircases.

    With floors [1, 2, 2] and three segments, `[1, 2, 7]` is legal, but the old
    generator only produced a low run plus an equalized tail and never emitted it.
    """
    rules = make_rules(
        max_terms=3, max_payments=3, min_payment_cents=1,
        min_payment_tiers=[[2, 2]], max_token_pays=9, max_segments=3,
    )
    assert [1, 2, 7] in candidates(10, rules, 3)


def test_a_schedule_reachable_only_by_singleton_runs_is_found():
    """The same gap, end to end: this offer used to be reported infeasible.

    Cash reaching the account is throttled by committed debits to $10, $30, $100
    cumulative. Only [$10, $20, $70] fits inside that, and it needs each of the
    three runs to be a single payment — the shape the old generator could not build.
    """
    client = make_client(7000, 4, debits=((date(2026, 1, 1), 6000), (date(2026, 2, 1), 5000)))
    offer = make_offer(10000, settlement_pct=1.0)
    rules = make_rules(
        max_terms=3, max_payments=3, min_payment_cents=1000,
        min_payment_tiers=[[2, 2000]], max_token_pays=9, max_segments=3,
    )

    result = evaluate_offer(client, offer, rules)

    assert result.feasible is True
    assert [r.creditor_payment_cents for r in result.schedule] == [1000, 2000, 7000]
    assert all(r.balance_cents == 0 for r in result.schedule)
    assert_schedule_valid(client, offer, rules, result)


def test_an_early_level_is_raised_when_divisibility_demands_it():
    """Regression: only the last free level used to be nudged.

    Runs (1, 2, 2) with floors [100, 300, 300, 400, 400] and a total of 1801. The
    minimal first level of 100 leaves 1701 for two 2-payment runs, and every level
    choice after it keeps the remainder odd — a 2-payment run can never absorb that.
    The only way through is to lift the *first* level to 101. Cash is exactly
    [101, 401, 701, 1251, 1801] cumulative, so no other vector fits either.
    """
    rules = make_rules(
        max_terms=5, max_payments=5, min_payment_cents=100, max_token_pays=9,
        min_payment_tiers=[[2, 300], [4, 400]], max_segments=3,
    )
    target = [101, 300, 300, 550, 550]
    assert is_valid(target, 1801, rules)
    assert target in candidates(1801, rules, 5)

    cumulative = [101, 401, 701, 1251, 1801]
    amounts = [cumulative[0]] + [
        cumulative[i] - cumulative[i - 1] for i in range(1, len(cumulative))
    ]
    dates = [date(2026, m, 1) for m in range(1, 7)]
    client = Client(
        draft_amount_cents=amounts[0], draft_day=1,
        first_draft_date=dates[0], last_draft_date=dates[-1],
        as_of_date=date(2025, 12, 31), current_balance_cents=0,
        ledger=[LedgerEntry(dates[i], amounts[i], "credit") for i in range(5)]
        + [LedgerEntry(dates[5], 0, "credit")],
    )
    offer = make_offer(1801, settlement_pct=1.0)

    result = evaluate_offer(client, offer, rules)
    assert result.feasible is True
    assert [r.creditor_payment_cents for r in result.schedule] == target
    assert_schedule_valid(client, offer, rules, result)


def test_the_floors_own_run_placement_is_never_dropped_by_the_budget():
    """Regression: the composition budget cut the one placement that mattered.

    Floors group as (3, 3, 3, 3, 2, 2) and sum to exactly the offer total, so the
    floor vector is the unique legal schedule. That placement sits past the budget
    in the exhaustive enumeration, so it is now seeded from the floors themselves.
    """
    rules = make_rules(
        max_terms=16, max_payments=16, min_payment_cents=100, max_token_pays=99,
        min_payment_tiers=[[4, 200], [7, 300], [10, 400], [13, 500], [15, 600]],
        max_segments=6,
    )
    floors = payment_floors(16, rules)
    assert _floor_runs(floors) == (3, 3, 3, 3, 2, 2)
    assert sum(floors) == 5200  # pinned: only the floor vector can fit
    assert _floor_runs(floors) in _compositions(16, 6, floors)
    assert floors in candidates(5200, rules, 16)

    dates = [date(2026 + (m // 12), (m % 12) + 1, 1) for m in range(18)]
    client = Client(
        draft_amount_cents=floors[0], draft_day=1,
        first_draft_date=dates[0], last_draft_date=dates[-1],
        as_of_date=date(2025, 12, 31), current_balance_cents=0,
        ledger=[
            LedgerEntry(d, floors[i] if i < 16 else 0, "credit")
            for i, d in enumerate(dates)
        ],
    )
    offer = make_offer(5200, settlement_pct=1.0)

    result = evaluate_offer(client, offer, rules)
    assert result.feasible is True
    assert [r.creditor_payment_cents for r in result.schedule] == floors
    assert_schedule_valid(client, offer, rules, result)


def test_the_floor_vector_survives_a_large_segment_count():
    """Regression: the composition budget used to drop the only legal schedule.

    16 payments with tier floors 1..16 sum to exactly the $1.36 offer total, so every
    payment is pinned to its floor and `[1, 2, ..., 16]` is the *only* legal vector.
    It needs all 16 runs to be singletons, and there are 2**15 placements — far past
    the budget. Generating fewest-parts-first never reached it, so an affordable
    offer came back infeasible asking for one extra cent.
    """
    rules = make_rules(
        max_terms=16, max_payments=16, min_payment_cents=1, max_token_pays=99,
        min_payment_tiers=[[n, n] for n in range(2, 17)], max_segments=16,
    )
    floors = payment_floors(16, rules)
    assert sum(floors) == 136  # pinned: nothing but the floor vector can fit

    assert tuple([1] * 16) in _compositions(16, 16)
    assert list(range(1, 17)) in candidates(136, rules, 16)

    client = make_client(9, 18)  # 9c per month, so 9*i cents by cadence date i
    offer = make_offer(136, settlement_pct=1.0)
    result = evaluate_offer(client, offer, rules)

    assert result.feasible is True
    assert [r.creditor_payment_cents for r in result.schedule] == list(range(1, 17))
    assert_schedule_valid(client, offer, rules, result)


def test_segment_cap_is_ignored_when_ballooning_is_allowed():
    """§4: a balloon may use as many levels as the floors produce."""
    client = make_client(10000, 6)
    offer = make_offer(30000, settlement_pct=1.0)
    rules = make_rules(
        max_terms=6,
        max_payments=6,
        max_segments=1,  # would forbid a staircase entirely
        max_token_pays=2,
        is_ballooning_allowed=True,
        program_fee_pct=0.1,
    )

    result = evaluate_offer(client, offer, rules)
    assert result.pay_shape_used == "balloon"
    payments = assert_schedule_valid(client, offer, rules, result)
    assert len(set(payments)) > 1


def test_even_pays_wins_over_a_permitted_balloon():
    """§5.7: when even_pays is set, ballooning is irrelevant."""
    client = make_client(10000, 5)
    offer = make_offer(20000, settlement_pct=1.0)
    rules = make_rules(even_pays=True, is_ballooning_allowed=True)

    result = evaluate_offer(client, offer, rules)
    assert result.pay_shape_used == "even"
    payments = assert_schedule_valid(client, offer, rules, result)
    assert max(payments) - min(payments) <= 1


# --- the calendar -----------------------------------------------------------


def test_credits_are_applied_before_debits_on_a_shared_date():
    """The draft and the payment both land on the 31st, starting from $0.

    Debits-first would read -$100 on Jan 31 and call this infeasible. Credits-first
    reads $0, which is allowed — so `feasible` is the whole assertion here.
    """
    client = make_client(10000, 4, draft_day=31)
    offer = make_offer(10000, settlement_pct=1.0)
    rules = make_rules()

    result = evaluate_offer(client, offer, rules)

    assert result.feasible is True
    assert result.schedule[0].date == date(2026, 1, 31)
    assert result.schedule[0].balance_cents == 0  # lands on exactly zero
    assert_schedule_valid(client, offer, rules, result)


def test_a_balance_of_exactly_zero_is_allowed_throughout():
    """Every draft is consumed in full on the cadence date that follows it."""
    client = make_client(10000, 4, draft_day=31)
    offer = make_offer(40000, settlement_pct=1.0)
    rules = make_rules(min_payment_cents=10000, max_segments=1)

    payments = _payments(client, offer, rules)

    assert payments == [10000] * 4
    result = evaluate_offer(client, offer, rules)
    assert all(row.balance_cents == 0 for row in result.schedule)


def test_cadence_stops_at_the_horizon_not_at_max_payments():
    """Twelve payments are permitted; only two cadence dates fit."""
    client = make_client(10000, 3)  # drafts Jan 1, Feb 1, Mar 1 -> horizon Mar 1
    offer = make_offer(5000, settlement_pct=1.0)
    rules = make_rules(max_terms=12, max_payments=12)

    assert cadence_dates(client, offer) == [date(2026, 1, 31), date(2026, 2, 28)]

    result = evaluate_offer(client, offer, rules)
    payments = assert_schedule_valid(client, offer, rules, result)
    assert len(payments) <= 2
    assert all(row.date <= client.last_draft_date for row in result.schedule)


def test_a_derived_first_payment_date_in_the_past_is_not_advanced():
    """A mid-program client whose derived start has passed has no schedulable window.

    Drafts began in January and it is now mid-June, so §3's derived default — end of
    the first draft's month — is 2026-01-31, five months settled. §5.1 requires
    payments to *start* there, so advancing to the next future cadence date would
    return a schedule that breaks the placement rule. Infeasible is the honest
    answer, and the reason says it is a date conflict rather than a cash shortfall.
    """
    client = make_client(10000, 12, current_balance_cents=60000, as_of_date=date(2026, 6, 15))
    offer = make_offer(30000, settlement_pct=1.0, first_payment_date=None)

    assert default_first_payment_date(client) == date(2026, 1, 31)
    assert cadence_dates(client, offer) == []

    result = evaluate_offer(client, offer, make_rules(program_fee_pct=0.2))
    assert result.feasible is False
    assert result.schedule is None
    reason = result.additional_funds.lump_sum.reason
    assert "derived from first_draft_date" in reason
    assert "structural" not in reason


def test_an_explicit_first_payment_date_in_the_past_is_not_silently_re_dated():
    """A contractual date that has already passed is contradictory input.

    Advancing it would quietly rewrite the creditor's payment schedule, so the
    offer is unschedulable instead — and the reason says so rather than blaming a
    cash shortfall.
    """
    client = make_client(10000, 4, current_balance_cents=20000)
    offer = make_offer(10000, settlement_pct=1.0, first_payment_date=date(2025, 12, 31))

    assert cadence_dates(client, offer) == []

    result = evaluate_offer(client, offer, make_rules())
    assert result.feasible is False
    assert result.schedule is None
    reason = result.additional_funds.lump_sum.reason
    assert "on or before as_of_date" in reason
    assert "structural" not in reason
    assert result.additional_funds.lump_sum.amount_cents is None


def test_extra_credits_dated_on_or_before_as_of_are_ignored():
    """The Part 2 lump must obey the same as_of rule the ledger does."""
    client = make_client(10000, 3)
    on_as_of = DatedAmount(client.as_of_date, 10000)
    after = DatedAmount(client.as_of_date + timedelta(days=1), 10000)

    baseline = net_deltas(client)
    assert net_deltas(client, extra_credits=(on_as_of,)) == baseline  # dropped
    assert client.as_of_date not in baseline
    # the day after lands on the first draft, so it adds to what is already there
    assert net_deltas(client, extra_credits=(after,))[after.date] == (
        baseline[after.date] + 10000
    )


def test_first_payment_date_defaults_to_end_of_the_first_draft_month():
    client = make_client(10000, 4)
    offer = make_offer(10000, settlement_pct=1.0, first_payment_date=None)

    assert cadence_dates(client, offer)[0] == date(2026, 1, 31)


def test_mid_month_cadence_clamps_instead_of_rolling_to_month_end():
    client = make_client(10000, 4, draft_day=30)
    offer = make_offer(10000, settlement_pct=1.0, first_payment_date=date(2026, 1, 30))

    # Jan 30 is not the last day of January, so the day number is preserved and
    # merely clamped in February -- it must not become Mar 31.
    assert cadence_dates(client, offer)[:3] == [
        date(2026, 1, 30),
        date(2026, 2, 28),
        date(2026, 3, 30),
    ]


def test_committed_debits_are_respected_and_can_force_infeasibility():
    client = make_client(10000, 4, debits=((date(2026, 2, 1), 25000),))
    offer = make_offer(40000, settlement_pct=1.0)
    rules = make_rules(min_payment_cents=10000)

    assert evaluate_offer(client, offer, rules).feasible is False


def test_entries_on_or_before_as_of_date_are_not_counted_twice():
    """A pre-as_of credit is already inside current_balance_cents."""
    from feasibility.models import LedgerEntry

    client = make_client(10000, 5, current_balance_cents=5000)
    client.ledger.insert(0, LedgerEntry(date(2025, 12, 1), 5000, "credit"))
    rules = make_rules(min_payment_cents=10000)

    # Spendable by the last cadence date is $50 already banked plus four $100
    # drafts = $450, so $450 fits and $460 cannot. Replaying the December credit
    # would show $500 and wrongly accept both.
    assert evaluate_offer(client, make_offer(45000), rules).feasible is True
    assert evaluate_offer(client, make_offer(46000), rules).feasible is False


# --- bank fee and rounding --------------------------------------------------


def test_bank_fee_is_charged_per_payment_date_and_never_on_a_fee_only_date():
    client = make_client(10000, 6)
    offer = make_offer(10000, settlement_pct=1.0)
    rules = make_rules(
        max_terms=6, max_payments=6, bank_fee_cents=500, program_fee_pct=0.5
    )

    result = evaluate_offer(client, offer, rules)
    assert_schedule_valid(client, offer, rules, result)

    paying = [r for r in result.schedule if r.creditor_payment_cents > 0]
    fee_only = [r for r in result.schedule if r.creditor_payment_cents == 0]
    assert paying and all(r.bank_fee_cents == 500 for r in paying)
    assert all(r.bank_fee_cents == 0 for r in fee_only)


def test_round_half_up_never_rounds_to_even():
    assert round_half_up(0.5) == 1  # builtin round gives 0
    assert round_half_up(1.5) == 2
    assert round_half_up(2.5) == 3  # builtin round gives 2
    assert round_half_up(-2.5) == -3  # away from zero
    assert round_half_up(2.4) == 2


def test_load_offer_accepts_the_field_name_the_spec_documents(tmp_path):
    path = tmp_path / "offer.json"
    path.write_text(
        json.dumps(
            {
                "creditor": "SpecCo",
                "creditor_balance_cents": 100000,
                "original_balance_cents": 120000,
                "settlement_pct": 0.5,
                "first_payment_date": "2026-01-31",
            }
        )
    )
    offer = load_offer(path)
    assert offer.creditor_balance_cents == 100000
    assert offer_total_cents(offer) == 50000


def test_load_offer_still_accepts_the_name_the_fixtures_ship_with(tmp_path):
    path = tmp_path / "offer.json"
    path.write_text(
        json.dumps(
            {
                "creditor": "LegacyCo",
                "current_balance_cents": 100000,
                "original_balance_cents": 120000,
                "settlement_pct": 0.5,
            }
        )
    )
    assert load_offer(path).creditor_balance_cents == 100000


def test_load_offer_rejects_an_offer_with_neither_balance_field(tmp_path):
    path = tmp_path / "offer.json"
    path.write_text(
        json.dumps(
            {"creditor": "BrokenCo", "original_balance_cents": 1, "settlement_pct": 0.5}
        )
    )
    with pytest.raises(KeyError):
        load_offer(path)


def test_offer_total_and_program_fee_use_half_up_rounding():
    from feasibility.models import offer_total_cents, program_fee_cents

    # 0.5 * 12345 = 6172.5 -> half-up is 6173, half-to-even would give 6172.
    offer = make_offer(12345, settlement_pct=0.5, original_cents=12345)
    assert offer_total_cents(offer) == 6173
    assert program_fee_cents(offer, make_rules(program_fee_pct=0.5)) == 6173
