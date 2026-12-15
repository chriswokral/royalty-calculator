#!/usr/bin/env python3
"""Compute per-artist royalty statements from sales CSV and contract terms JSON."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, InvalidOperation
from pathlib import Path
from typing import Any


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def parse_amount(value: Any, what: str) -> Decimal:
    """Parse a contract amount as a Decimal, before cent rounding."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, ArithmeticError):
        raise ValueError(f"Invalid amount for {what}: {value!r}") from None


def _clean_artist_name(name: Any, what: str) -> str:
    if not isinstance(name, str):
        raise ValueError(f"{what} must be a string")
    artist = name.strip()
    if not artist:
        raise ValueError(f"{what} is empty")
    return artist


def _parse_advance_terms(
    data: dict[str, Any],
) -> tuple[bool, dict[str, Decimal], list[list[str]]]:
    """Return (uses per-artist accounts, opening balances, cross-collateral groups).

    Per-artist accounts are used when ``advances`` or ``cross_collateral_groups``
    is present. Otherwise the legacy ``recoupable_advance`` field applies.
    """
    has_advances = "advances" in data
    has_groups = "cross_collateral_groups" in data
    if not has_advances and not has_groups:
        return False, {}, []

    raw_advances = data.get("advances", {})
    if not isinstance(raw_advances, dict):
        raise ValueError(
            "'advances' must be an object mapping artist names to accounts"
        )
    opening: dict[str, Decimal] = {}
    for name, spec in raw_advances.items():
        artist = _clean_artist_name(name, "Advance artist name")
        if artist in opening:
            raise ValueError(f"Duplicate advance account for {artist!r}")
        if not isinstance(spec, dict) or "opening_balance" not in spec:
            raise ValueError(
                f"Advance for {artist!r} must include opening_balance"
            )
        raw_balance = parse_amount(
            spec["opening_balance"], f"opening balance for {artist!r}"
        )
        # Reject the raw value so a negative fraction that would round to
        # 0.00 cents is still an error.
        if raw_balance < 0:
            shown = money(raw_balance)
            rendered = f"{shown:.2f}" if shown < 0 else str(raw_balance)
            raise ValueError(
                f"Negative opening balance for {artist!r}: {rendered}"
            )
        opening[artist] = money(raw_balance)

    raw_groups = data.get("cross_collateral_groups", [])
    if not isinstance(raw_groups, list):
        raise ValueError("'cross_collateral_groups' must be a list of artist groups")
    groups: list[list[str]] = []
    seen_in_group: set[str] = set()
    for index, group in enumerate(raw_groups, start=1):
        if not isinstance(group, list) or len(group) < 2:
            raise ValueError(
                f"Cross-collateral group {index} must list at least two artists"
            )
        members: list[str] = []
        for name in group:
            artist = _clean_artist_name(name, f"Artist in cross-collateral group {index}")
            if artist in members:
                raise ValueError(
                    f"Artist {artist!r} is listed more than once in "
                    f"cross-collateral group {index}"
                )
            if artist in seen_in_group:
                raise ValueError(
                    f"Artist {artist!r} is in more than one cross-collateral group"
                )
            seen_in_group.add(artist)
            members.append(artist)
        groups.append(members)
    return True, opening, groups


@dataclass
class ContractTerms:
    royalty_rates: dict[str, Decimal]
    territory_multipliers: dict[str, Decimal]
    packaging_deduction_pct: Decimal
    distribution_deduction_pct: Decimal
    recoupable_advance: Decimal
    reserve_pct: Decimal
    statement_currency: str = "USD"
    fx_rates: dict[str, Decimal] = field(default_factory=dict)
    uses_advance_accounts: bool = False
    opening_balances: dict[str, Decimal] = field(default_factory=dict)
    cross_collateral_groups: list[list[str]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ContractTerms:
        uses_accounts, opening_balances, groups = _parse_advance_terms(data)
        if uses_accounts:
            if "recoupable_advance" in data:
                recoupable_advance = Decimal(str(data["recoupable_advance"]))
            else:
                recoupable_advance = Decimal("0")
        else:
            recoupable_advance = Decimal(str(data["recoupable_advance"]))
        return cls(
            royalty_rates={k: Decimal(str(v)) for k, v in data["royalty_rates"].items()},
            territory_multipliers={
                k: Decimal(str(v)) for k, v in data["territory_multipliers"].items()
            },
            packaging_deduction_pct=Decimal(str(data["packaging_deduction_pct"])),
            distribution_deduction_pct=Decimal(str(data["distribution_deduction_pct"])),
            recoupable_advance=recoupable_advance,
            reserve_pct=Decimal(str(data["reserve_pct"])),
            statement_currency=str(data.get("statement_currency", "USD")).strip().upper(),
            fx_rates={
                k.strip().upper(): Decimal(str(v))
                for k, v in data.get("fx_rates", {}).items()
            },
            uses_advance_accounts=uses_accounts,
            opening_balances=opening_balances,
            cross_collateral_groups=groups,
        )

    def rate_to_statement(self, currency: str) -> Decimal | None:
        """Rate that converts one unit of `currency` into the statement currency."""
        if currency == self.statement_currency:
            return Decimal("1")
        return self.fx_rates.get(currency)


@dataclass
class ArtistTotals:
    gross_revenue: Decimal = Decimal("0")
    packaging_deduction: Decimal = Decimal("0")
    distribution_deduction: Decimal = Decimal("0")
    net_for_royalty: Decimal = Decimal("0")
    gross_royalty: Decimal = Decimal("0")
    reserve_withheld: Decimal = Decimal("0")
    payable_royalty: Decimal = Decimal("0")
    original_revenue: dict[str, Decimal] = field(default_factory=dict)
    fx_converted_revenue: Decimal = Decimal("0")
    advance_account: str = ""
    opening_balance: Decimal = Decimal("0")
    recouped_this_period: Decimal = Decimal("0")
    closing_balance: Decimal = Decimal("0")


@dataclass(frozen=True)
class AdvanceAccount:
    """One recoupment balance, either a single artist or a cross-collateral group."""

    label: str
    members: tuple[str, ...]
    opening_balance: Decimal
    recouped_this_period: Decimal
    closing_balance: Decimal


def load_sales(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def line_currency(row: dict[str, str], terms: ContractTerms) -> str:
    """Currency of a sales line; a missing or blank `currency` means statement currency."""
    return (row.get("currency") or "").strip().upper() or terms.statement_currency


def convert_revenue(
    row: dict[str, str], terms: ContractTerms, line_no: int | None = None
) -> Decimal:
    """Convert a line's net_revenue to statement currency, rounded half-up to cents."""
    currency = line_currency(row, terms)
    rate = terms.rate_to_statement(currency)
    if rate is None:
        where = f"line {line_no}" if line_no is not None else f"row {row}"
        raise ValueError(
            f"Unknown currency {currency!r} on {where}: add an fx_rates entry "
            f"converting {currency} to {terms.statement_currency}"
        )
    return money(Decimal(row["net_revenue"]) * rate)


def line_royalty(
    row: dict[str, str], terms: ContractTerms, line_no: int | None = None
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Return gross_revenue, packaging, distribution, net_for_royalty, gross_royalty.

    All returned amounts are in statement currency: net_revenue is converted
    (and rounded to cents) first, then deductions and rates are applied.
    """
    revenue = convert_revenue(row, terms, line_no)
    channel = row["channel"].strip().lower()
    territory = row["territory"].strip().upper()

    rate = terms.royalty_rates.get(channel)
    if rate is None:
        raise ValueError(f"Unknown channel {channel!r} for row {row}")

    territory_mult = terms.territory_multipliers.get(territory)
    if territory_mult is None:
        raise ValueError(f"Unknown territory {territory!r} for row {row}")

    packaging = money(revenue * terms.packaging_deduction_pct)
    distribution = money(revenue * terms.distribution_deduction_pct)
    net_for_royalty = money(revenue - packaging - distribution)
    gross_royalty = money(net_for_royalty * rate * territory_mult)
    return revenue, packaging, distribution, net_for_royalty, gross_royalty


def aggregate_by_artist(
    sales: list[dict[str, str]], terms: ContractTerms
) -> dict[str, ArtistTotals]:
    by_artist: dict[str, ArtistTotals] = defaultdict(ArtistTotals)
    # Line numbers match the CSV file: the header is line 1, first data row is line 2.
    for line_no, row in enumerate(sales, start=2):
        artist = row["artist"].strip()
        revenue, packaging, distribution, net_for_royalty, gross_royalty = line_royalty(
            row, terms, line_no
        )
        t = by_artist[artist]
        currency = line_currency(row, terms)
        t.original_revenue[currency] = t.original_revenue.get(
            currency, Decimal("0")
        ) + Decimal(row["net_revenue"])
        if currency != terms.statement_currency:
            t.fx_converted_revenue += revenue
        t.gross_revenue += revenue
        t.packaging_deduction += packaging
        t.distribution_deduction += distribution
        t.net_for_royalty += net_for_royalty
        t.gross_royalty += gross_royalty
    for t in by_artist.values():
        t.gross_revenue = money(t.gross_revenue)
        t.packaging_deduction = money(t.packaging_deduction)
        t.distribution_deduction = money(t.distribution_deduction)
        t.net_for_royalty = money(t.net_for_royalty)
        t.gross_royalty = money(t.gross_royalty)
        t.fx_converted_revenue = money(t.fx_converted_revenue)
        t.original_revenue = {c: money(a) for c, a in t.original_revenue.items()}
        t.reserve_withheld = money(t.gross_royalty * terms.reserve_pct)
        t.payable_royalty = money(t.gross_royalty - t.reserve_withheld)
    return dict(by_artist)


def _largest_earner(earnings: dict[str, Decimal]) -> str:
    """Artist with the greatest earnings. Alphabetical name breaks a tie."""
    top = max(earnings.values())
    return min(artist for artist, earned in earnings.items() if earned == top)


def allocate_surplus(
    earnings: dict[str, Decimal], surplus: Decimal
) -> dict[str, Decimal]:
    """Split a group's payable surplus across its members.

    Each member's raw share is ``surplus * member_earnings / total_earnings``,
    rounded half-up to cents. The difference between the surplus and the sum
    of those rounded shares is added to the largest earner (alphabetically
    first if several members tie) so the shares add up to the surplus.

    If that adjustment would make the largest earner's share negative, each
    raw share is instead rounded down to cents and the whole leftover is
    added to that same largest earner.
    """
    surplus = money(surplus)
    shares = {artist: Decimal("0.00") for artist in earnings}
    if surplus == 0:
        return shares
    if surplus < 0:
        raise ValueError("Surplus to allocate must be zero or positive")
    total = money(sum((money(earned) for earned in earnings.values()), Decimal("0")))
    if total == 0:
        raise ValueError(
            "Cannot allocate a payable surplus when the account's earnings are zero"
        )
    for artist, earned in earnings.items():
        shares[artist] = money(surplus * money(earned) / total)
    diff = money(surplus - sum(shares.values(), Decimal("0")))
    recipient = _largest_earner(earnings)
    adjusted = money(shares[recipient] + diff)
    if adjusted < 0:
        for artist, earned in earnings.items():
            raw = surplus * money(earned) / total
            shares[artist] = raw.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        diff = money(surplus - sum(shares.values(), Decimal("0")))
        adjusted = money(shares[recipient] + diff)
    shares[recipient] = adjusted
    allocated = money(sum(shares.values(), Decimal("0")))
    if allocated != surplus or any(share < 0 for share in shares.values()):
        raise ValueError(
            f"Surplus allocation failed: shares sum to {allocated:.2f}, "
            f"expected {surplus:.2f}"
        )
    return shares


def _account_label(members: tuple[str, ...]) -> str:
    if len(members) == 1:
        return members[0]
    return "Group: " + " + ".join(members)


def apply_advance_accounts(
    by_artist: dict[str, ArtistTotals], terms: ContractTerms
) -> list[AdvanceAccount]:
    """Recoup per-artist balances after the reserve has been withheld.

    On entry, ``payable_royalty`` is the earnings after reserve. On exit it is
    the cash payable to that artist. A cross-collateral group has one combined
    opening balance (the sum of its members' balances) recouped by the members'
    combined earnings. Any surplus is split by :func:`allocate_surplus`.

    Artists named on an account but missing from ``by_artist`` are added with
    zero earnings, so the account still appears and nothing is recouped from
    them. Artists with sales and no group keep a separate account, with a zero
    opening balance when the contract does not name them.
    """
    named = set(terms.opening_balances)
    for group in terms.cross_collateral_groups:
        named.update(group)
    for artist in named:
        if artist not in by_artist:
            by_artist[artist] = ArtistTotals()

    grouped: set[str] = set()
    specs: list[tuple[str, tuple[str, ...]]] = []
    for group in terms.cross_collateral_groups:
        members = tuple(group)
        specs.append((_account_label(members), members))
        grouped.update(members)
    for artist in sorted(set(by_artist) - grouped):
        specs.append((artist, (artist,)))

    accounts: list[AdvanceAccount] = []
    for label, members in specs:
        earnings = {member: by_artist[member].payable_royalty for member in members}
        combined_earnings = money(sum(earnings.values(), Decimal("0")))
        opening = money(
            sum(
                (terms.opening_balances.get(member, Decimal("0.00")) for member in members),
                Decimal("0"),
            )
        )
        recouped = money(min(combined_earnings, opening))
        closing = money(opening - recouped)
        surplus = money(combined_earnings - recouped)
        shares = allocate_surplus(earnings, surplus)
        for member, share in shares.items():
            totals = by_artist[member]
            totals.payable_royalty = share
            totals.advance_account = label
            totals.opening_balance = opening
            totals.recouped_this_period = recouped
            totals.closing_balance = closing
        accounts.append(
            AdvanceAccount(
                label=label,
                members=members,
                opening_balance=opening,
                recouped_this_period=recouped,
                closing_balance=closing,
            )
        )
    accounts.sort(key=lambda account: account.label)
    return accounts


def apply_recoupment(
    by_artist: dict[str, ArtistTotals], advance: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """Apply one recoupable advance against payables, artists in alphabetical order.

    Legacy path: used only when the contract has ``recoupable_advance`` and
    neither ``advances`` nor ``cross_collateral_groups``.
    """
    remaining = advance
    total_paid = Decimal("0")
    total_recouped = Decimal("0")
    for artist in sorted(by_artist.keys()):
        payable = by_artist[artist].payable_royalty
        if remaining <= 0:
            total_paid += payable
            continue
        recoup = min(payable, remaining)
        paid = payable - recoup
        remaining -= recoup
        total_recouped += recoup
        total_paid += paid
        by_artist[artist].payable_royalty = money(paid)
    return money(total_paid), money(total_recouped), money(remaining)


def format_original_revenue(original: dict[str, Decimal]) -> str:
    """Per-currency revenue as entered, e.g. 'EUR 100.00; USD 504.50'."""
    return "; ".join(f"{c} {original[c]:.2f}" for c in sorted(original))


def write_statement_csv(
    path: Path,
    by_artist: dict[str, ArtistTotals],
    terms: ContractTerms,
    include_advances: bool = False,
) -> None:
    fields = [
        "artist",
        "gross_revenue",
        "packaging_deduction",
        "distribution_deduction",
        "net_for_royalty",
        "gross_royalty",
        "reserve_withheld",
        "payable_royalty",
        "statement_currency",
        "original_revenue",
        "fx_converted_revenue",
    ]
    if include_advances:
        fields.extend(
            [
                "advance_account",
                "opening_balance",
                "recouped_this_period",
                "closing_balance",
            ]
        )
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for artist in sorted(by_artist.keys()):
            t = by_artist[artist]
            row = {
                "artist": artist,
                "gross_revenue": f"{t.gross_revenue:.2f}",
                "packaging_deduction": f"{t.packaging_deduction:.2f}",
                "distribution_deduction": f"{t.distribution_deduction:.2f}",
                "net_for_royalty": f"{t.net_for_royalty:.2f}",
                "gross_royalty": f"{t.gross_royalty:.2f}",
                "reserve_withheld": f"{t.reserve_withheld:.2f}",
                "payable_royalty": f"{t.payable_royalty:.2f}",
                "statement_currency": terms.statement_currency,
                "original_revenue": format_original_revenue(t.original_revenue),
                "fx_converted_revenue": f"{t.fx_converted_revenue:.2f}",
            }
            if include_advances:
                # Group members repeat the shared account figures. payable_royalty
                # on the row is that member's own cash share of any surplus.
                row["advance_account"] = t.advance_account
                row["opening_balance"] = f"{t.opening_balance:.2f}"
                row["recouped_this_period"] = f"{t.recouped_this_period:.2f}"
                row["closing_balance"] = f"{t.closing_balance:.2f}"
            w.writerow(row)


def format_summary(
    by_artist: dict[str, ArtistTotals],
    terms: ContractTerms,
    total_paid: Decimal,
    total_recouped: Decimal,
    advance_remaining: Decimal,
    accounts: list[AdvanceAccount] | None = None,
) -> str:
    cur = "$" if terms.statement_currency == "USD" else f"{terms.statement_currency} "
    lines = [
        "Royalty statement summary (synthetic example)",
        "=" * 48,
        f"Reserve rate: {terms.reserve_pct * 100:.1f}%",
    ]
    if accounts is None:
        lines.append(f"Recoupable advance: {cur}{terms.recoupable_advance:.2f}")
    else:
        lines.append(
            "Per-artist advance accounts; cross-collateral groups share one balance"
        )
    lines.append(f"Statement currency: {terms.statement_currency}")
    if terms.fx_rates:
        rates = ", ".join(f"{c} {terms.fx_rates[c]}" for c in sorted(terms.fx_rates))
        lines.append(f"FX rates to {terms.statement_currency}: {rates}")
    lines.append("")
    for artist in sorted(by_artist.keys()):
        t = by_artist[artist]
        lines.append(f"Artist: {artist}")
        lines.append(f"  Original revenue:        {format_original_revenue(t.original_revenue)}")
        lines.append(f"  Gross revenue:           {cur}{t.gross_revenue:>10.2f}")
        lines.append(f"  Packaging deduction:     {cur}{t.packaging_deduction:>10.2f}")
        lines.append(f"  Distribution deduction:  {cur}{t.distribution_deduction:>10.2f}")
        lines.append(f"  Net for royalty:         {cur}{t.net_for_royalty:>10.2f}")
        lines.append(f"  Gross royalty:           {cur}{t.gross_royalty:>10.2f}")
        lines.append(f"  Reserve withheld:        {cur}{t.reserve_withheld:>10.2f}")
        lines.append(f"  Payable (after recoup):  {cur}{t.payable_royalty:>10.2f}")
        lines.append("")
    if accounts is not None:
        lines.append("Advance accounts")
        lines.append("-" * 48)
        for account in sorted(accounts, key=lambda item: item.label):
            lines.append(f"Account: {account.label}")
            lines.append(
                f"  Opening balance:         {cur}{account.opening_balance:>10.2f}"
            )
            lines.append(
                f"  Recouped this period:    {cur}{account.recouped_this_period:>10.2f}"
            )
            lines.append(
                f"  Closing balance:         {cur}{account.closing_balance:>10.2f}"
            )
            lines.append("")
    lines.append(f"Total paid to artists:     {cur}{total_paid:>10.2f}")
    lines.append(f"Total applied to recoupment: {cur}{total_recouped:>10.2f}")
    if accounts is None:
        lines.append(f"Advance balance remaining:   {cur}{advance_remaining:>10.2f}")
    return "\n".join(lines) + "\n"


def run(sales_path: Path, contract_path: Path, statement_path: Path, summary_path: Path) -> str:
    with contract_path.open(encoding="utf-8") as f:
        terms = ContractTerms.from_dict(json.load(f))
    sales = load_sales(sales_path)
    by_artist = aggregate_by_artist(sales, terms)
    if terms.uses_advance_accounts:
        accounts = apply_advance_accounts(by_artist, terms)
        total_paid = money(
            sum((totals.payable_royalty for totals in by_artist.values()), Decimal("0"))
        )
        total_recouped = money(
            sum((account.recouped_this_period for account in accounts), Decimal("0"))
        )
        write_statement_csv(
            statement_path, by_artist, terms, include_advances=True
        )
        summary = format_summary(
            by_artist,
            terms,
            total_paid,
            total_recouped,
            Decimal("0"),
            accounts=accounts,
        )
    else:
        total_paid, total_recouped, advance_remaining = apply_recoupment(
            by_artist, terms.recoupable_advance
        )
        write_statement_csv(statement_path, by_artist, terms)
        summary = format_summary(
            by_artist, terms, total_paid, total_recouped, advance_remaining
        )
    summary_path.write_text(summary, encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build per-artist royalty statements from sales and contract terms."
    )
    parser.add_argument("sales_csv", type=Path, help="Sales/streams CSV path")
    parser.add_argument("contract_json", type=Path, help="Contract terms JSON path")
    parser.add_argument(
        "-o",
        "--statement",
        type=Path,
        default=Path("royalty_statement.csv"),
        help="Output statement CSV (default: royalty_statement.csv)",
    )
    parser.add_argument(
        "-s",
        "--summary",
        type=Path,
        default=Path("royalty_summary.txt"),
        help="Output summary text (default: royalty_summary.txt)",
    )
    args = parser.parse_args(argv)
    try:
        summary = run(args.sales_csv, args.contract_json, args.statement, args.summary)
        print(summary, end="")
    except (ValueError, KeyError, json.JSONDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
