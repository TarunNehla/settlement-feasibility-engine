"""Builders for synthetic cases.

The four provided cases leave several rules untested — the token-pay cap never
bites, ``max_segments`` is never the binding constraint, and no draft ever shares
a date with a payment. These make it cheap to construct one that does.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta

from feasibility.models import Client, CreditorRules, LedgerEntry, Offer


def draft_dates(count: int, *, day: int = 1, year: int = 2026, month: int = 1) -> list[date]:
    out = []
    for i in range(count):
        total = (year * 12 + month - 1) + i
        y, m = divmod(total, 12)
        m += 1
        out.append(date(y, m, min(day, monthrange(y, m)[1])))
    return out


def make_client(
    draft_amount_cents: int,
    months: int,
    *,
    draft_day: int = 1,
    current_balance_cents: int = 0,
    debits: tuple[tuple[date, int], ...] = (),
    as_of_date: date | None = None,
) -> Client:
    """Drafts on the 1st from Jan 2026. ``as_of_date`` defaults to the day before
    the first one; pass it explicitly to build a client already mid-program."""
    dates = draft_dates(months, day=draft_day)
    ledger = [LedgerEntry(d, draft_amount_cents, "credit") for d in dates]
    ledger += [LedgerEntry(d, cents, "debit") for d, cents in debits]
    return Client(
        draft_amount_cents=draft_amount_cents,
        draft_day=draft_day,
        first_draft_date=dates[0],
        last_draft_date=dates[-1],
        as_of_date=as_of_date if as_of_date is not None else dates[0] - timedelta(days=1),
        current_balance_cents=current_balance_cents,
        ledger=ledger,
    )


def make_offer(
    owed_cents: int,
    *,
    settlement_pct: float = 1.0,
    original_cents: int | None = None,
    first_payment_date: date | None = date(2026, 1, 31),
) -> Offer:
    return Offer(
        creditor="TestCo",
        creditor_balance_cents=owed_cents,
        original_balance_cents=original_cents if original_cents is not None else owed_cents,
        settlement_pct=settlement_pct,
        first_payment_date=first_payment_date,
    )


def make_rules(**overrides) -> CreditorRules:
    defaults = dict(
        max_terms=4,
        max_payments=4,
        min_payment_cents=2500,
        max_token_pays=4,
        min_payment_tiers=[],
        even_pays=False,
        is_ballooning_allowed=False,
        max_segments=2,
        bank_fee_cents=0,
        program_fee_pct=0.0,
    )
    return CreditorRules(**{**defaults, **overrides})
