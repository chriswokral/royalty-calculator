# Royalty Calculator

**Author:** Chris Wokral · **License:** MIT

Command-line tool that reads a synthetic sales and streams register (CSV) plus contract terms (JSON) and writes a per-artist royalty statement (CSV) and a plain-text summary, including reserve withholding and recoupment of advances.

## What it does

1. For each sales line, converts `net_revenue` to the statement currency using the contract's FX rates (lines without a currency are already in statement currency).
2. Applies packaging and distribution deductions to `net_revenue`.
3. Multiplies the result by the channel royalty rate and territory multiplier.
4. Withholds a contractual reserve from gross royalty.
5. Recoups advances after that reserve. A contract that only sets `recoupable_advance` applies that one balance to artists in alphabetical order. A contract that sets `advances` keeps an opening balance per artist. Optional `cross_collateral_groups` combine the named artists onto one shared balance. Cash payable is whatever remains after the balance, and a group's surplus is split pro rata to each member's earnings after reserve.

All bundled data is fictional (synthetic artists and amounts).

## Quick start

```bash
python3 royalty_calculator.py samples/sales_streams.csv samples/contract_terms.json \
  -o samples/royalty_statement.csv -s samples/royalty_summary.txt
```

```bash
python3 -m unittest discover -s tests -v
```

## Example output (statement excerpt)

| artist | gross_revenue | gross_royalty | reserve_withheld | payable_royalty | original_revenue | fx_converted_revenue | advance_account | opening_balance | recouped_this_period | closing_balance |
|--------|---------------|---------------|------------------|-----------------|------------------|----------------------|-----------------|-----------------|----------------------|-----------------|
| Lena Orchid | 612.50 | 94.17 | 18.83 | 24.58 | EUR 100.00; USD 504.50 | 108.00 | Group: Lena Orchid + The Silver Pines | 80.00 | 80.00 | 0.00 |
| Miles Hollow | 979.76 | 129.25 | 25.85 | 63.40 | GBP 75.40; USD 884.00 | 95.76 | Miles Hollow | 40.00 | 40.00 | 0.00 |
| The Silver Pines | 378.50 | 54.26 | 10.85 | 14.17 | CAD 250.00; USD 196.00 | 182.50 | Group: Lena Orchid + The Silver Pines | 80.00 | 80.00 | 0.00 |

Before recoupment the artists are owed $75.34, $103.40 and $43.41 (gross royalty minus reserve). Lena Orchid and The Silver Pines share one account. Its opening balance is $50.00 + $30.00 = $80.00, and their combined earnings after reserve are $75.34 + $43.41 = $118.75. That recoups the $80.00 in full, so the closing balance is $0.00. The $38.75 surplus is split pro rata: Lena $38.75 × 75.34 / 118.75 = $24.5846… which rounds half-up to **$24.58**, and The Silver Pines $38.75 × 43.41 / 118.75 = $14.1653… which rounds half-up to **$14.17**. Miles Hollow's own account opens at $40.00, recoups $40.00 against earnings of $103.40, and pays **$63.40**. Total cash payable is **$102.15** and the total recouped is **$120.00**.

## Advances and cross-collateralisation

Recoupment runs after the reserve. For each advance account:

- recouped this period = the smaller of the earnings after reserve and the opening balance
- closing balance = opening balance − recouped this period
- payable = the earnings after reserve minus the amount recouped (never below zero)

The closing balance is the amount carried forward. It is the opening balance the next period would use.

A group has one combined opening balance, the sum of its members' opening balances. The members' combined earnings after reserve recoup that one balance. Every artist who is outside those groups has a separate account. An artist with sales and no opening balance has a separate account that opens at zero. Opening balances are stored to the cent, half-up. Names match the sales `artist` column, with surrounding whitespace ignored.

```json
"advances": {
  "Lena Orchid": {"opening_balance": "50.00"},
  "Miles Hollow": {"opening_balance": "40.00"},
  "The Silver Pines": {"opening_balance": "30.00"}
},
"cross_collateral_groups": [
  ["Lena Orchid", "The Silver Pines"]
]
```

`advances` and `cross_collateral_groups` are optional. When both are omitted, `recoupable_advance` is applied in alphabetical order, and the statement keeps its previous columns and summary lines. When either new field is present, recoupment uses these accounts, and `recoupable_advance` is left unused.

### Splitting a group's surplus

When the group's earnings after reserve exceed the combined opening balance, the surplus is paid back to the members:

1. Each member's raw share is `surplus × that member's earnings after reserve / the group's combined earnings`.
2. Each raw share is rounded half-up to cents.
3. The difference `surplus − sum of rounded shares` is added to the member with the greatest earnings after reserve. If several members tie, the alphabetically first name receives the difference.
4. If that adjustment would make the largest earner's share negative, each raw share is instead rounded down to cents and the whole leftover is added to that same largest earner.

A solo account has one member, so the surplus is that artist's payable and no split is required.

On a group member's statement row, `advance_account`, `opening_balance`, `recouped_this_period` and `closing_balance` are the shared account's figures, repeated on each member. `advance_account` is the artist name, or `Group: A + B` using the order of names in the group. `payable_royalty` is that member's own cash share. The summary lists every account's opening balance, the amount recouped this period, and the closing balance.

Worked example. Ash and Bay are one group. The reserve is already applied. Openings are 20.00 and 10.00.

| | Ash | Bay | Combined account |
|---|---:|---:|---:|
| Earnings after reserve | 60.00 | 40.00 | 100.00 |
| Opening balance | 20.00 | 10.00 | 30.00 |
| Recouped this period | | | 30.00 |
| Closing balance | | | 0.00 |
| Surplus | | | 70.00 |
| Payable | 42.00 | 28.00 | 70.00 |

Ash's payable is `70.00 × 60 / 100 = 42.00`. Bay's is `70.00 × 40 / 100 = 28.00`. The rounded shares already sum to the surplus, so no remainder cent moves.

A one-cent remainder: Ash, Bay and Cole each earned 1.00 after reserve, and the combined opening balance is 2.90, so the surplus is 0.10. Each raw share is `0.10 × 1 / 3 = 0.0333…`, which rounds half-up to 0.03. The rounded shares sum to 0.09, and the extra 0.01 goes to Ash, the alphabetically first of the tied largest earners. Payables: Ash 0.04, Bay 0.03, Cole 0.03.

The same rule the other way: three equal earners and a surplus of 0.05. Each raw share `0.05 / 3 = 0.01666…` rounds half-up to 0.02, and those shares sum to 0.06. The −0.01 difference comes off Ash's share. Payables: Ash 0.01, Bay 0.02, Cole 0.02.

Solo partial recoupment, with the reserve taken off first. One line, net revenue 100.00, royalty rate 1, no packaging or distribution deduction, reserve 20%, opening balance 100.00:

| Step | Calculation | Result |
|------|-------------|--------|
| Gross royalty | 100.00 | 100.00 |
| Reserve | 100.00 × 0.20 | 20.00 |
| Earnings after reserve | 100.00 − 20.00 | 80.00 |
| Recouped this period | min(80.00, 100.00) | 80.00 |
| Closing balance | 100.00 − 80.00 | 20.00 |
| Payable | max(0, 80.00 − 100.00) | 0.00 |

The same artist with an opening balance of 30.00 recoups 30.00, closes at 0.00, and is paid 50.00.

### Validation

An artist named in `advances` or in a group, and missing from the sales file, still appears on the statement. The account shows zero recouped when that account has no earnings. An artist listed in two groups is an error (`Artist 'Bay' is in more than one cross-collateral group`). A negative opening balance is an error (`Negative opening balance for 'Ash': -5.00`). A group lists at least two artists, and a name can appear only once in that list.

## Multi-currency

Sales lines can carry an optional `currency` column. A missing column or blank value means the line is already in the statement currency, so older CSVs work unchanged. Contract terms take an optional `statement_currency` (default `USD`) and `fx_rates`, mapping each currency code to the rate that converts one unit into the statement currency:

```json
"statement_currency": "USD",
"fx_rates": { "EUR": "1.08", "GBP": "1.27", "CAD": "0.73" }
```

Rounding: each line's `net_revenue` is converted and rounded half-up to cents **before** deductions; deductions, net and gross royalty are then rounded per line as usual, and totals are rounded again per artist.

Example: `Lena Orchid,streaming,EU,4000,100.00,EUR`

| Step | Calculation | Result |
|------|-------------|--------|
| Convert to USD | 100.00 × 1.08 | 108.00 |
| Packaging (10%) | 108.00 × 0.10 | 10.80 |
| Distribution (5%) | 108.00 × 0.05 | 5.40 |
| Net for royalty | 108.00 − 10.80 − 5.40 | 91.80 |
| Gross royalty | 91.80 × 0.18 × 0.85 | 14.05 |

The statement CSV keeps all existing columns and adds `statement_currency`, `original_revenue` (per-currency totals as entered, e.g. `EUR 100.00; USD 504.50`) and `fx_converted_revenue` (the converted amount, in statement currency, of the lines that needed FX). When the contract uses per-artist advances it also adds `advance_account`, `opening_balance`, `recouped_this_period` and `closing_balance`. A currency with no rate stops the run with an error naming the currency and CSV line, e.g. `Unknown currency 'JPY' on line 3: add an fx_rates entry converting JPY to USD`.

## Hand-checked line (correctness anchor)

For **Lena Orchid**, one streaming row in **US** with `net_revenue` **312.50**:

| Step | Calculation | Result |
|------|-------------|--------|
| Packaging (10%) | 312.50 × 0.10 | 31.25 |
| Distribution (5%) | 312.50 × 0.05 | 15.63 |
| Net for royalty | 312.50 − 31.25 − 15.63 | 265.62 |
| Gross royalty | 265.62 × 0.18 × 1.00 | 47.81 |

The same rounding rules (`Decimal`, half-up to cents) are used for all lines and totals.

## How correctness is checked

- `tests/test_royalty.py` asserts the hand-checked row above.
- Multi-currency tests hand-check EUR, GBP and CAD lines, a non-USD statement currency, the unknown-currency error, and a CSV with no `currency` column.
- Integration tests load `samples/sales_streams.csv` and compare per-artist gross revenue and royalty totals to independently summed expectations.
- Advance tests hand-check solo partial recoupment, a solo balance cleared with a payable surplus, a cross-collateral surplus split (including a remainder cent), the legacy single-advance path, an artist with a balance and no sales, an artist in two groups, and a negative opening balance.
- A CLI integration test runs the full pipeline and checks the regenerated sample statement and summary.
