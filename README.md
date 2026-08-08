# Settlement Feasibility & Fee Engine

Implementation of the take-home in [`ASSIGNMENT.md`](./ASSIGNMENT.md).

`evaluate_offer(client, offer, rules)` decides whether a settlement offer fits the
client's escrow account. If it does, it returns a schedule that collects our
program fee as early as the rules allow. If it doesn't, it returns the minimum
extra funding — as a one-off lump sum and as a uniform monthly increment — with
each checked against its guardrail.

## Setup and run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python run.py cases/case1_feasible_even   # prints the Result as JSON
pytest -q                                 # 60 tests, run from the repo root
```

## Layout

```
feasibility/
├── money.py     round-half-up in exact decimal arithmetic
├── models.py    data models, loaders, date helpers (provided; two functions fixed)
├── shapes.py    floors and candidate payment vectors — the rulebook, no dates or cash
├── sim.py       the date-by-date ledger walk and the program-fee split
└── engine.py    evaluate_offer, the candidate search, and the Part 2 minima
tests/
├── invariants.py            independent §5 checker, re-derives rather than imports
├── factories.py             builders for synthetic cases
├── test_smoke.py            provided scaffolding tests
├── test_cases.py            provided expectations, plus full-invariant runs
├── test_rules.py            floors, shapes, calendar, rounding
└── test_additional_funds.py Part 2 minima and guardrails
```

---

## Approach

The problem splits cleanly along one line: **what the creditor's rulebook permits**
is independent of **what the client's cash can survive**. So `shapes.py` knows
nothing about dates or money, `sim.py` knows nothing about creditor rules, and
`engine.py` is the only place the two meet.

```
shapes.py  →  which payment vectors are legal?
sim.py     →  does this vector survive the calendar, and when can we take our fee?
engine.py  →  of the survivors, which one banks the fee earliest?
```

`evaluate_offer` generates every legal vector, simulates each, and keeps the best.
The payment *shape* is therefore never hard-coded — it emerges from the objective.

### Why enumerate rather than construct

The obvious approach is to construct the answer directly: hug the floors early,
push the bulk late, done. That doesn't work, because a vector must sum to
`offer_total` **exactly**. Sitting on the floors leaves a remainder that usually
won't divide evenly across the tail without breaking either the segment cap or
non-decreasing order. Any direct construction needs backtracking, at which point
it *is* a search — just a less obvious one.

The legal space is also small. `k` is capped by
`min(max_payments, max_terms, cadence dates)`, and each `k` contributes one vector
per step placement, with several level assignments each. Simulating them all costs
a few milliseconds per case, so enumeration is both correct over that space and
cheap enough not to matter. This is not brute force standing in for a smarter
method; at this size it *is* the smarter method.

### The fee needs no search

The fee and the creditor payments compete for the same early dollars, so the walk
in `sim.py` runs in two passes:

1. **Mandatory pass** — creditor payments and bank fees only. If the balance goes
   negative on any date, the candidate is dead; nothing can rescue it.
2. **Fee pass** — the fee is elastic, so it is fitted into what the first pass
   left behind.

The second pass looks like it needs a search over fee placements. It doesn't.
Banking `f` cents by date `t` lowers the balance on *every* date from `t` onward
by `f`, so the cumulative fee at `t` is capped not by today's cash but by the
**suffix minimum** of the mandatory-only balance:

```
mandatory balance:   $70   $140    $30   $200
suffix minimum:      $30    $30    $30   $200
                                    ↑ this trough handcuffs the two dates before it
```

That cap is non-decreasing by construction, so taking the most allowed at each
date in order is provably the earliest possible split. One backward pass, no
backtracking.

This is worth stressing because the naive greedy — *take all the cash sitting
there* — is **wrong**. It never drives the balance negative on the day, but it can
starve a later creditor payment, which is mandatory and cannot be deferred.

### Scoring

Each surviving candidate is scored by its cumulative-fee-by-date vector, compared
lexicographically: most banked by the first cadence date, then the second, and so
on. That is the objective stated directly, rather than a proxy for it.

---

## Payment shapes — my interpretation

This is the part the assignment leaves open, so here is exactly what I chose.

### Shape selection

```
even_pays            → "even"       (§5.7 makes ballooning irrelevant, so it wins outright)
is_ballooning_allowed → "balloon"
neither              → "staircase"
```

**A permitted balloon is always taken.** The assignment says a balloon *may* be
used, not that it must. But deferring the bulk to a single final payment dominates
any staircase on this objective — every dollar not paid early is a dollar
available for the fee — so a shape the creditor permits and the objective prefers
is never worth declining. Case 3 confirms it: the balloon is what makes that offer
feasible at all.

### Even

Divide `offer_total` by `k`, and place the remainder cents on the **latest**
payments so the sequence stays non-decreasing (§5.7). `k` is chosen by the
objective — in practice the largest `k`, since more payments means smaller early
payments means more room for the fee. `max_segments` is ignored (§4), which matters
for case 1: the vector `[8333, 8333, 8333, 8333, 8334, 8334]` uses two distinct
levels against a `max_segments` of 1.

### Balloon — and how token pays and tiers interact with it

Every payment but the last sits **exactly on its floor**; the last absorbs the
entire remainder. That is both objective-optimal and feasibility-optimal for a
given `k`, so there is no trade-off to resolve.

The interaction the assignment asks about falls out for free, because the early
payments *are* the floor sequence:

1. the token-pay allowance is spent first, at the base minimum;
2. once `max_token_pays` payments have sat at the base, the floor becomes
   `base + 1` — one cent is enough to "strictly exceed";
3. any tier step-ups lift the floor further from their payment number onward;
4. whatever is left lands on the balloon.

So token pays and tiers shape the *run-up*, never the balloon itself. The balloon
is a residual. `max_segments` does not apply (§4), which is what lets the run-up
use as many distinct floor values as the tiers produce.

A `k` of 1 is a legal balloon — a single payment absorbing everything — and is
still reported as `"balloon"`.

### Staircase — and where the steps go

A staircase is fully described by its **run lengths** plus one level per run, so
step placement is enumerated by generating every composition of `k` into at most
`max_segments` parts. `(12,)` is the flat line; `(5, 5)` is one step at the
halfway mark; `(1, 1, 1)` is three singleton runs. Nothing is prescribed — the
objective picks between them.

Within a placement the levels are **searched**, ascending, rather than derived.
Deriving them was my first attempt — put each level on the highest floor inside
its run and let the last absorb the remainder — and it is wrong, because exact-sum
divisibility does not always permit the minimal assignment. With runs `(1, 2, 2)`,
floors `[100, 300, 300, 400, 400]` and a total of 1801, a first level of 100 leaves
an odd remainder that a 2-payment run can never absorb, *whatever* the levels after
it. The only way through is to lift the **first** level to 101. A heuristic that
adjusts the last free level cannot find that, and reports the offer infeasible.

Because levels ascend, the search yields the lexicographically smallest assignments
first — the ones the objective wants, since the lowest early payments leave the most
cash for the fee. Several are kept per placement rather than only the first: the
lex-smallest assignment is not always the one the *cash* admits, because a lower
first level forces a larger tail that a thin late balance may not cover.

`max_segments == 1` leaves only the single-run composition, i.e. a flat line, which
exists only when `offer_total` divides evenly by `k`.

An earlier version generated only "a low run plus a step" and "a low run plus an
equalized tail", which turned out to miss whole families of legal staircases — and
therefore to report `feasible: false` for offers that had a valid schedule. See
limitations for what the composition enumeration still doesn't cover.

### Tie-breaks

When two candidates bank the fee identically, the one with **fewer payments**
wins. Fewer payment dates means fewer bank fees, which leaves more in the account
for the client. This matters more than it sounds: when `program_fee_pct` is 0 the
objective is completely inert and *every* candidate ties, so the tie-break is the
whole decision. Case 3 is exactly that case.

---

## Part 2 — minimum additional funds

Both levers are searched the same way, because both are **monotone**: extra cash
never turns a feasible schedule infeasible. So each is a doubling probe to bracket
the answer, then a bisect — about 30 `solve()` calls apiece.

**Lump sum.** Placed on `as_of_date + 1 day` (clamped to the horizon). Since an
earlier lump is weakly more useful, that single earliest permitted date *dominates*
every other choice — which makes the amount found there the global minimum and
removes the need to search over dates as well as amounts.

**Monthly increment.** Added to every ledger credit dated after `as_of_date`.
`num_drafts` counts those drafts, including any that arrive too late to help.

I deliberately did **not** compute either figure analytically from the cash
shortfall, even though that looks tempting. Adding money can change *which shape
is optimal*, and therefore which schedule is being tested — so the shortfall of
the current best schedule is not the shortfall of the eventual one. Re-solving
from scratch at each probe is the only way to stay correct.

The two answers legitimately disagree, as §8 predicts. Case 2 needs $100 as a
lump but $25 × 5 = $125 as an increment, because only four of the five drafts land
on or before the last cadence date — the fifth increment is dead weight.

### Guardrails

```
lump      rejected when L > round(0.65 × offer_total)
increment rejected when X > max($100, round(0.40 × draft_amount))
```

Reported independently; one can fail while the other passes. A rejected option
still reports its amount, with a `reason`.

---

## Assumptions

1. **The offer's balance field is read under either name.** ASSIGNMENT.md §3
   renames it to `creditor_balance_cents`, but the skeleton was not updated:
   `models.Offer`, `load_offer`, and all four `cases/*/offer.json` shipped with
   `current_balance_cents`. `Offer` now uses the documented name, and `load_offer`
   accepts either JSON key — so a conforming offer loads *and* the provided
   fixtures still work. Missing both raises `KeyError`. The client's SDA balance
   keeps `current_balance_cents`, which §3 says is unchanged.

2. **`round()` in the provided `models.py` was a bug, and I fixed it.**
   `offer_total_cents` and `program_fee_cents` used Python's builtin `round` on a
   float product, which is half-to-*even* — precisely what §3 forbids. Latent on
   the four given cases, which all land on integers, but `0.5 × 12345` returned
   6172 instead of 6173. Both now route through `money.pct_of_cents`, which works
   in `Decimal` (via `str`, to avoid binary-float drift) with `ROUND_HALF_UP`.

3. **Program fee may only be taken on cadence dates**, per §5.6's "split across
   cadence dates". Cadence dates continue to the horizon even past the last
   creditor payment, since `max_payments` caps *payments*, not fee-only dates.

4. **"Credits before debits" is implemented as a single end-of-date check.** The
   two are equivalent: the rule exists so that a mid-date dip doesn't count as a
   breach, which is exactly what netting each date achieves.

5. **The ledger is sorted before simulating** — case 3's is deliberately out of
   date order — and entries dated on or before `as_of_date` are skipped, since
   they are already inside `current_balance_cents`.

6. **Committed debits are simulated even if dated past the horizon.** They are
   fixed facts; the horizon restricts only what we *schedule*.

7. **`FundsOption.amount_cents` widened to `int | None`.** The assignment assumes
   a minimum always exists, but it need not: if the rulebook admits no legal
   vector at any `k` (say `offer_total` below `min_payment_cents`), or if no
   cadence date fits before the horizon, then no amount of money helps. I report
   `null` with `within_guardrail: false` and a reason saying the constraint is
   structural. Detected by probing the entire outflow — this offer, our fee, the
   bank fees, **and** every debit already committed to other settled debts, which
   draw on the same account. Funding that much on day one covers every later debit
   whatever the credits do, so it is a genuine upper bound on any useful
   contribution. JSON keys are unchanged.

8. **A balloon is taken whenever permitted**, and **`even_pays` beats a permitted
   balloon** — both argued above.

---

## Alternatives considered

**Constructing one schedule directly instead of enumerating.** Rejected: exact-sum
divisibility means the floor-hugging vector is frequently illegal, so a direct
construction needs backtracking anyway. Enumeration is the same work, stated
honestly.

**Searching fee placements jointly with payment vectors.** Rejected once the
suffix-minimum argument made it unnecessary — it would have multiplied the search
space for an answer available in one backward pass.

**Treating the balloon as its own code path with bespoke feasibility logic.**
Rejected. A balloon is just a payment vector; giving it a private path would mean
two implementations of §5 to keep in agreement.

**Hand-writing a couple of staircase templates** rather than enumerating step
placements, and later **deriving** the levels within a placement instead of
searching them. Both were wrong in the same way: they produced incorrect
*verdicts*, not merely suboptimal schedules, because a legal staircase can require
a placement or an early level that no closed form reaches. Replaced by composition
enumeration plus an ascending level search.

**Solving Part 2 arithmetically from the cash shortfall.** Rejected as unsound;
see above.

**An LP or DP formulation.** Correct but disproportionate. The legal space is ~50
vectors and the fee sub-problem has a closed form, so a solver dependency would
buy nothing and cost readability.

---

## Known edge cases and limitations

- **Staircase generation is bounded in two places, and both bounds are ordered so
  that what gets dropped is the least useful.** This is the part of the code that
  needed the most correction, and the honest summary is that every heuristic
  shortcut I tried here produced wrong *verdicts*, not merely worse schedules.
  - **Step placements** are capped at 4000 compositions
    (`shapes._MAX_COMPOSITIONS`), since the count grows as `2**(k-1)`. Order:
    the flat line; the floors' own equal-value runs; "singleton runs then one tail
    run" per part count; then the exhaustive enumeration. The second of those is
    seeded directly from the floors because when `sum(floors) == offer_total` every
    payment is pinned and the floor vector is the *sole* legal schedule — with
    `k = 16` and `max_segments = 6` its placement `(3, 3, 3, 3, 2, 2)` sits past the
    budget in the exhaustive order, and an affordable offer was rejected.
  - **Level assignments** keep the 6 lowest per placement, under a 3000-node search
    budget (`_MAX_LEVEL_VECTORS`, `_MAX_LEVEL_NODES`). The level range is
    `offer_total / k` wide, so it cannot be exhausted; ascending order means the cap
    drops only assignments that pay the creditor more, earlier.
  - **What could still in principle be missed:** a placement past the composition
    budget that is not in the priority family, or a level assignment past the sixth
    for its placement. Both require a rulebook far outside the provided cases
    (`max_segments >= 6` with a long horizon) *and* a cash profile that admits only
    that one vector. A complete answer would need the cash-derived prefix-sum caps
    pushed into the generator to prune, which would break the clean separation
    between `shapes.py` and `sim.py`; I judged that the wrong trade for this
    exercise, but it is the honest remaining gap.
- **Widening the search changed case 4's schedule**, from `[2500]*5 + [9500]*5` to
  `[2500]*6 + [11250]*4`. Both are legal; the new one uses all 6 token pays instead
  of 5, pays the creditor less early, and therefore banks the fee sooner. The
  earlier output was simply the best vector the narrower generator could see.
- **A zero program fee makes the objective inert.** Every candidate ties and the
  tie-break decides alone. Case 3 is this case, and it is why case 3 returns
  `k = 5` rather than `k = 6`.
- **Floors are clamped to be non-decreasing.** A rulebook with a tier *below*
  `min_payment_cents` would otherwise produce a floor that drops, letting a later
  payment legally undercut an earlier one and contradicting §5.3.
- **`max_token_pays` is enforced positionally.** Because payments are
  non-decreasing, those equal to the base minimum are always a prefix, so "at most
  N may equal the base" is equivalent to "position N+1 onward must exceed it". The
  invariant checker also verifies the count directly, from the other direction.
- **The cadence is bounded at both ends.** `first_payment_date` past the horizon
  yields zero cadence dates and an infeasible offer, not a crash. A start date on
  or before `as_of_date` does the same: that balance is already settled, so a
  payment there would be funded from the wrong point in time. **The rule is the
  same whether the start was supplied or derived** — §5.1 requires payments to
  start *at* `first_payment_date`, and §3 makes the omitted case equally fixed at
  the end of the first draft's month. Advancing the start to the next future
  cadence date would return `feasible: true` for a schedule that breaks §5.1, so
  the offer is reported infeasible instead: a conservative verdict cannot violate
  a stated constraint, whereas a re-timed schedule does. Both cases report a
  reason naming the date conflict rather than blaming a cash shortfall.
  **Consequence worth stating plainly:** a mid-program client whose offer omits
  `first_payment_date` has no schedulable window at all, because the derived
  default has already passed. Such an offer must carry an explicit
  `first_payment_date` to be evaluable.
- **`as_of_date` on or after the horizon** leaves no schedulable date at all, so no
  lump can be placed and none is reported.
- **Cases 2, 3 and 4 have `original_balance == current_balance`.** Only case 1
  distinguishes them, so it is the only case that catches reading the wrong field
  for the fee or the offer.
- **Bank fees are charged per payment *date*.** With one payment per cadence date
  this is the same as per payment; the code keys on the date so it stays correct
  either way.

## Tests

60 tests. `tests/invariants.py` holds a checker that runs the entire §5 checklist
against a returned schedule — exact sum, consecutive placement, non-decreasing
order, floors, the token count, bank-fee placement, no fee before the first
payment, the segment cap, the date window at both ends, and non-negative balances. It deliberately
**re-derives** floors, the cadence, and the balances from `feasibility.models` and
the spec text rather than importing the solver's own helpers, so a shared bug in
`shapes.py` or `sim.py` cannot hide from it. Every feasible fixture is run through
it.

Beyond that: the four provided cases; floors as a pure function; each shape under
a rulebook that makes it binding; with/without comparisons proving that tiers and
the token cap actually change the chosen schedule; same-day credit/debit ordering;
balances landing on exactly zero; cadence truncation at the horizon; mid-month
versus end-of-month cadence; the `as_of_date` double-count trap; half-up rounding;
and for Part 2, minimality proofs (the answer works, one cent less does not),
both guardrails, independent verdicts, and both structural-infeasibility paths.
