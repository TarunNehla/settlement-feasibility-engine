"""Date-by-date simulation of the SDA.

The unit of work here is a *candidate*: a list of cadence dates plus the creditor
payment for each of the first ``k`` of them. The program fee is **not** an input —
it is derived, because "collect the fee as early as possible" has a closed-form
answer once the mandatory debits are fixed. See ``simulate``.

Two conventions are baked in:

* Entries dated on or before ``as_of_date`` are already inside
  ``current_balance_cents``, so only strictly-later entries are simulated.
* "Credits before debits on the same date" is equivalent to checking the balance
  once at the *end* of each date, so each date is collapsed to a net delta. The
  rule exists precisely so that a mid-date dip does not count as a breach.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from feasibility.models import (
    Client,
    Offer,
    default_first_payment_date,
    monthly_payment_dates,
)


@dataclass(frozen=True)
class DatedAmount:
    date: date
    amount_cents: int


@dataclass(frozen=True)
class Simulation:
    """A feasible walk: the fee split, and the end-of-date balance on each date."""

    cadence: list[date]
    creditor_payments: list[int]
    program_fees: list[int]
    bank_fees: list[int]
    balances: list[int]

    @property
    def cumulative_fee(self) -> tuple[int, ...]:
        """Fee banked by each cadence date — the objective, as a sortable key."""
        out, running = [], 0
        for f in self.program_fees:
            running += f
            out.append(running)
        return tuple(out)


def cadence_dates(client: Client, offer: Offer) -> list[date]:
    """Schedulable cadence dates: after ``as_of_date``, through the horizon.

    Bounded at *both* ends. The upper bound is the §3 horizon. The lower bound is
    the same §3 rule that makes this module skip ledger entries dated on or before
    ``as_of_date``: that balance is already settled, so a payment placed there
    would be funded from the wrong point in time and could never actually happen.

    The two ends are not treated symmetrically, because only the lower one can
    contradict the offer itself:

    * an **explicit** ``first_payment_date`` on or before ``as_of_date`` is
      contradictory input — a contractual date that has already passed. Silently
      re-dating a creditor's payment schedule is not ours to do, so nothing is
      schedulable and the offer comes back infeasible.
    * an **omitted** ``first_payment_date`` is derived (end of the first draft's
      month), and for a client whose drafts began months ago that default
      legitimately lands in the past. No contractual date is being overridden, so
      the cadence simply starts at its first schedulable date.

    Not capped by ``max_payments`` — that caps creditor payments only. Later
    cadence dates remain usable as fee-only dates.
    """
    if (
        offer.first_payment_date is not None
        and offer.first_payment_date <= client.as_of_date
    ):
        return []

    start = offer.first_payment_date or default_first_payment_date(client)
    horizon = client.last_draft_date
    months = (horizon.year * 12 + horizon.month) - (start.year * 12 + start.month) + 1
    return [
        d
        for d in monthly_payment_dates(start, max(0, months))
        if client.as_of_date < d <= horizon
    ]


def future_drafts(client: Client) -> list[DatedAmount]:
    """The drafts a monthly increment would apply to: credits after ``as_of_date``."""
    return [
        DatedAmount(e.date, e.amount_cents)
        for e in client.ledger
        if e.date > client.as_of_date and e.type == "credit"
    ]


def committed_debits_total(client: Client) -> int:
    """Debits already promised to other settled debts, still ahead of us.

    They draw on the same account, so any bound on how much extra funding could
    possibly help has to cover them as well as this offer.
    """
    return sum(
        e.amount_cents
        for e in client.ledger
        if e.date > client.as_of_date and e.type == "debit"
    )


def net_deltas(
    client: Client,
    *,
    extra_credits: tuple[DatedAmount, ...] = (),
    draft_increment_cents: int = 0,
) -> dict[date, int]:
    """Committed future ledger, collapsed to one net delta per date.

    ``extra_credits`` and ``draft_increment_cents`` are the two Part 2 levers.
    Committed debits are never touched.
    """
    deltas: dict[date, int] = {}
    for e in client.ledger:
        if e.date <= client.as_of_date:
            continue
        if e.type == "credit":
            deltas[e.date] = deltas.get(e.date, 0) + e.amount_cents + draft_increment_cents
        else:
            deltas[e.date] = deltas.get(e.date, 0) - e.amount_cents
    for c in extra_credits:
        if c.date <= client.as_of_date:
            continue  # same rule as the ledger: that balance is already settled
        deltas[c.date] = deltas.get(c.date, 0) + c.amount_cents
    return deltas


def simulate(
    client: Client,
    cadence: list[date],
    creditor_payments: list[int],
    bank_fee_cents: int,
    program_fee_total: int,
    *,
    extra_credits: tuple[DatedAmount, ...] = (),
    draft_increment_cents: int = 0,
) -> Simulation | None:
    """Walk the ledger. Return the fee-optimal ``Simulation``, or ``None``.

    Two things can make a candidate infeasible, and they are checked separately
    because the program fee is elastic while the creditor payments are not:

    1. The **mandatory** debits (creditor payments + bank fees) drive the balance
       negative on some date. Nothing can rescue that.
    2. The mandatory walk survives, but there is never enough spare cash to bank
       the whole program fee on or before the horizon.

    Fee placement needs no search. Banking ``f`` cents of fee by date ``t`` lowers
    the balance on *every* date from ``t`` onward by ``f``, so the cumulative fee
    at ``t`` is capped by the **suffix minimum** of the mandatory-only balance.
    That cap is non-decreasing in ``t``, so taking the most allowed at each date
    in order is exactly the earliest-possible split.
    """
    k = len(creditor_payments)
    if k > len(cadence):
        return None

    mandatory: dict[date, int] = {}
    for d, pay in zip(cadence, creditor_payments):
        fee = bank_fee_cents if pay > 0 else 0
        mandatory[d] = mandatory.get(d, 0) + pay + fee

    deltas = net_deltas(
        client,
        extra_credits=extra_credits,
        draft_increment_cents=draft_increment_cents,
    )
    all_dates = sorted(set(deltas) | set(cadence))

    balance = client.current_balance_cents
    mandatory_balance: dict[date, int] = {}
    for d in all_dates:
        balance += deltas.get(d, 0) - mandatory.get(d, 0)
        if balance < 0:
            return None
        mandatory_balance[d] = balance

    # Suffix minima: the most fee that may be banked by each date.
    cap: dict[date, int] = {}
    running = balance
    for d in reversed(all_dates):
        running = min(running, mandatory_balance[d])
        cap[d] = running

    program_fees: list[int] = []
    banked = 0
    for d in cadence:
        take = min(program_fee_total - banked, cap[d] - banked)
        take = max(0, take)
        banked += take
        program_fees.append(take)

    if banked != program_fee_total:
        return None  # fee cannot be fully collected on or before the horizon

    bank_fees = [bank_fee_cents if p > 0 else 0 for p in creditor_payments]
    bank_fees += [0] * (len(cadence) - k)
    padded_payments = list(creditor_payments) + [0] * (len(cadence) - k)

    balances: list[int] = []
    banked = 0
    for d, f in zip(cadence, program_fees):
        banked += f
        balances.append(mandatory_balance[d] - banked)

    return Simulation(
        cadence=list(cadence),
        creditor_payments=padded_payments,
        program_fees=program_fees,
        bank_fees=bank_fees,
        balances=balances,
    )
