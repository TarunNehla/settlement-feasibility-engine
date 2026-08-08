"""Candidate implementation goes here.

Implement ``evaluate_offer`` so that it satisfies the rules in ASSIGNMENT.md and
the example expectations in tests/test_cases.py. The dataclasses below define the
required OUTPUT shape (see ASSIGNMENT.md "Output"). You may add helpers, modules,
or rewrite internals freely, but keep ``evaluate_offer``'s signature and the
serialized shape of ``Result`` (so the runner and tests work).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from feasibility.models import (
    Client,
    CreditorRules,
    Offer,
    default_first_payment_date,
    offer_total_cents,
    program_fee_cents,
)
from feasibility.money import round_half_up
from feasibility.shapes import candidates, max_creditor_payments, shape_for
from feasibility.sim import (
    DatedAmount,
    Simulation,
    cadence_dates,
    committed_debits_total,
    future_drafts,
    simulate,
)

LUMP_GUARDRAIL_PCT = 0.65
INCREMENT_GUARDRAIL_PCT = 0.40
INCREMENT_GUARDRAIL_FLOOR_CENTS = 10000


@dataclass
class ScheduleRow:
    date: date
    creditor_payment_cents: int
    program_fee_cents: int
    bank_fee_cents: int
    balance_cents: int


@dataclass
class FundsOption:
    # None when no amount of money helps, i.e. the blocker is the rulebook or the
    # horizon rather than a cash shortfall. Serializes as JSON null.
    amount_cents: int | None
    within_guardrail: bool
    reason: str
    # lump-sum only:
    date: date | None = None
    # monthly-increment only:
    num_drafts: int | None = None


@dataclass
class AdditionalFunds:
    lump_sum: FundsOption
    monthly_increment: FundsOption


@dataclass
class Result:
    feasible: bool
    # One of "even", "staircase", or "balloon" — the shape your solution produced
    # (driven by the creditor flags). None when infeasible.
    pay_shape_used: str | None = None
    schedule: list[ScheduleRow] | None = None
    additional_funds: AdditionalFunds | None = None

    def to_dict(self) -> dict:
        out: dict = {"feasible": self.feasible, "pay_shape_used": self.pay_shape_used}
        out["schedule"] = (
            [
                {
                    "date": r.date.isoformat(),
                    "creditor_payment_cents": r.creditor_payment_cents,
                    "program_fee_cents": r.program_fee_cents,
                    "bank_fee_cents": r.bank_fee_cents,
                    "balance_cents": r.balance_cents,
                }
                for r in self.schedule
            ]
            if self.schedule is not None
            else None
        )
        if self.additional_funds is None:
            out["additional_funds"] = None
        else:
            def opt(o: FundsOption) -> dict:
                d = {
                    "amount_cents": o.amount_cents,
                    "within_guardrail": o.within_guardrail,
                    "reason": o.reason,
                }
                if o.date is not None:
                    d["date"] = o.date.isoformat()
                if o.num_drafts is not None:
                    d["num_drafts"] = o.num_drafts
                return d

            out["additional_funds"] = {
                "lump_sum": opt(self.additional_funds.lump_sum),
                "monthly_increment": opt(self.additional_funds.monthly_increment),
            }
        return out


def evaluate_offer(client: Client, offer: Offer, rules: CreditorRules) -> Result:
    """Evaluate a single offer. See ASSIGNMENT.md for the full specification.

    Return a Result with feasible=True and a schedule when the offer fits, or
    feasible=False with additional_funds (minimum lump sum AND minimum monthly
    increment) when it does not.
    """
    best = solve(client, offer, rules)
    if best is None:
        return Result(
            feasible=False,
            additional_funds=minimum_additional_funds(client, offer, rules),
        )
    return Result(
        feasible=True,
        pay_shape_used=shape_for(rules),
        schedule=schedule_rows(best),
    )


def solve(
    client: Client,
    offer: Offer,
    rules: CreditorRules,
    *,
    extra_credits: tuple[DatedAmount, ...] = (),
    draft_increment_cents: int = 0,
) -> Simulation | None:
    """Best schedule under the objective, or ``None`` if the offer does not fit.

    Generate every payment vector the rulebook permits for the selected shape,
    simulate each, and keep the one that banks the program fee earliest —
    comparing the cumulative-fee-by-date vectors lexicographically. Candidates
    arrive with ``k`` ascending, so a tie is broken toward fewer payments (and
    therefore fewer bank fees).

    The two keyword arguments are the Part 2 levers; leaving them empty evaluates
    the offer as it stands.
    """
    total = offer_total_cents(offer)
    fee = program_fee_cents(offer, rules)
    cadence = cadence_dates(client, offer)

    best: Simulation | None = None
    for payments in candidates(total, rules, len(cadence)):
        sim = simulate(
            client,
            cadence,
            payments,
            rules.bank_fee_cents,
            fee,
            extra_credits=extra_credits,
            draft_increment_cents=draft_increment_cents,
        )
        if sim is None:
            continue
        if best is None or sim.cumulative_fee > best.cumulative_fee:
            best = sim
    return best


def minimum_additional_funds(
    client: Client, offer: Offer, rules: CreditorRules
) -> AdditionalFunds:
    """The two independent Part 2 answers, each with its guardrail verdict.

    They are deliberately not comparable: the lump lands wherever it is most
    useful, while an increment spread over the remaining drafts delivers part of
    its cash after the dates that needed it. So the increment usually implies a
    larger total.
    """
    total = offer_total_cents(offer)
    # Hard upper bound on either lever: every cent that will ever leave the account,
    # this offer plus the debits already committed to other settled debts. Funding
    # that much on day one covers every later debit whatever the credits do, so if
    # it still fails the blocker is not cash — the rulebook admits no legal payment
    # vector, or too few cadence dates fit before the horizon. Leaving the committed
    # debits out of this bound made large pre-existing shortfalls look structural.
    ceiling = max(
        1,
        total
        + program_fee_cents(offer, rules)
        + max_creditor_payments(rules) * rules.bank_fee_cents
        + committed_debits_total(client),
    )

    # An earlier lump is weakly more useful, so the single earliest permitted date
    # dominates every other choice — which makes the L found there the global
    # minimum, and spares us searching over dates as well as amounts. It must land
    # strictly after as_of_date (earlier is already inside current_balance_cents)
    # and on or before the horizon; when no such date exists there is nowhere to
    # put a lump at all.
    lump_date = client.as_of_date + timedelta(days=1)
    if lump_date <= client.last_draft_date:
        lump = _smallest_sufficient(
            lambda cents: solve(
                client,
                offer,
                rules,
                extra_credits=(DatedAmount(lump_date, cents),),
            )
            is not None,
            ceiling,
        )
    else:
        lump = None

    increment = _smallest_sufficient(
        lambda cents: solve(client, offer, rules, draft_increment_cents=cents)
        is not None,
        ceiling,
    )

    lump_cap = round_half_up(LUMP_GUARDRAIL_PCT * total)
    increment_cap = max(
        INCREMENT_GUARDRAIL_FLOOR_CENTS,
        round_half_up(INCREMENT_GUARDRAIL_PCT * client.draft_amount_cents),
    )

    # A contradictory first_payment_date is not a cash shortfall, and must not be
    # reported as one.
    blocker = _unschedulable_reason(client, offer)
    lump_ok, lump_reason = _verdict(lump, lump_cap, "lump sum", blocker)
    increment_ok, increment_reason = _verdict(
        increment, increment_cap, "monthly increment", blocker
    )

    return AdditionalFunds(
        lump_sum=FundsOption(
            amount_cents=lump,
            within_guardrail=lump_ok,
            reason=lump_reason,
            date=lump_date if lump is not None else None,
        ),
        monthly_increment=FundsOption(
            amount_cents=increment,
            within_guardrail=increment_ok,
            reason=increment_reason,
            num_drafts=len(future_drafts(client)),
        ),
    )


def _smallest_sufficient(
    is_feasible: Callable[[int], bool], ceiling: int
) -> int | None:
    """Least non-negative amount satisfying ``is_feasible``, or ``None`` above ``ceiling``.

    Extra cash never turns a feasible schedule infeasible, so the predicate is
    monotone: probe upward in powers of two to bracket the answer, then bisect.
    """
    if is_feasible(0):
        return 0

    low, high = 0, 1
    while high < ceiling and not is_feasible(high):
        low, high = high, min(high * 2, ceiling)
    if not is_feasible(high):
        return None

    while low + 1 < high:  # invariant: low infeasible, high feasible
        mid = (low + high) // 2
        if is_feasible(mid):
            high = mid
        else:
            low = mid
    return high


def _unschedulable_reason(client: Client, offer: Offer) -> str | None:
    """A date conflict that no amount of money could resolve, if there is one."""
    supplied = offer.first_payment_date
    start = supplied or default_first_payment_date(client)
    if start <= client.as_of_date:
        origin = "" if supplied is not None else " (derived from first_draft_date)"
        return (
            f"first payment date {start.isoformat()}{origin} is on or before "
            f"as_of_date {client.as_of_date.isoformat()}, so the offer cannot be "
            "scheduled"
        )
    if client.as_of_date >= client.last_draft_date:
        return (
            f"as_of_date {client.as_of_date.isoformat()} is on or after the horizon "
            f"{client.last_draft_date.isoformat()}, leaving no schedulable dates"
        )
    return None


def _verdict(
    amount: int | None, cap: int, label: str, blocker: str | None = None
) -> tuple[bool, str]:
    if amount is None:
        if blocker:
            return False, blocker
        return False, (
            f"no {label} makes this offer feasible; the constraint is structural, "
            "not a cash shortfall"
        )
    if amount > cap:
        return False, f"{label} of {amount} exceeds the {cap} guardrail"
    return True, ""


def schedule_rows(sim: Simulation) -> list[ScheduleRow]:
    """One row per *used* cadence date — a date carrying a payment, a fee, or both."""
    rows: list[ScheduleRow] = []
    for i, d in enumerate(sim.cadence):
        if sim.creditor_payments[i] == 0 and sim.program_fees[i] == 0:
            continue
        rows.append(
            ScheduleRow(
                date=d,
                creditor_payment_cents=sim.creditor_payments[i],
                program_fee_cents=sim.program_fees[i],
                bank_fee_cents=sim.bank_fees[i],
                balance_cents=sim.balances[i],
            )
        )
    return rows
