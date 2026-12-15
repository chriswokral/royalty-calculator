#!/usr/bin/env python3
"""Unit tests with hand-checked arithmetic."""

import csv
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from royalty_calculator import (  # noqa: E402
    ArtistTotals,
    ContractTerms,
    aggregate_by_artist,
    apply_recoupment,
    line_royalty,
    run,
    write_statement_csv,
)


class HandCheckedExample(unittest.TestCase):
    """Single-row example documented in README."""

    def test_streaming_us_lena_orchid(self):
        terms = ContractTerms.from_dict(
            {
                "royalty_rates": {"streaming": "0.18"},
                "territory_multipliers": {"US": "1.00"},
                "packaging_deduction_pct": "0.10",
                "distribution_deduction_pct": "0.05",
                "recoupable_advance": "0",
                "reserve_pct": "0.20",
            }
        )
        row = {
            "artist": "Lena Orchid",
            "channel": "streaming",
            "territory": "US",
            "units": "12500",
            "net_revenue": "312.50",
        }
        rev, pkg, dist, net, gross = line_royalty(row, terms)
        self.assertEqual(rev, Decimal("312.50"))
        self.assertEqual(pkg, Decimal("31.25"))  # 10%
        self.assertEqual(dist, Decimal("15.63"))  # 5% of 312.50 -> 15.625
        self.assertEqual(net, Decimal("265.62"))  # 312.50 - 31.25 - 15.63
        self.assertEqual(gross, Decimal("47.81"))  # 265.63 * 0.18


class SampleFileIntegration(unittest.TestCase):
    def setUp(self):
        self.samples = ROOT / "samples"

    def test_aggregate_totals_match_expected(self):
        with (self.samples / "contract_terms.json").open() as f:
            terms = ContractTerms.from_dict(json.load(f))
        import csv

        with (self.samples / "sales_streams.csv").open(newline="") as f:
            sales = list(csv.DictReader(f))
        by_artist = aggregate_by_artist(sales, terms)

        # Each artist = USD lines (unchanged totals) + one converted FX line.
        lena = by_artist["Lena Orchid"]
        # USD 504.50 + (100.00 EUR * 1.08 = 108.00) = 612.50
        self.assertEqual(lena.gross_revenue, Decimal("612.50"))
        # USD lines 80.12 + EUR line 14.05 = 94.17
        self.assertEqual(lena.gross_royalty, Decimal("94.17"))
        self.assertEqual(lena.reserve_withheld, Decimal("18.83"))  # 18.834
        self.assertEqual(lena.payable_royalty, Decimal("75.34"))  # 94.17 - 18.83
        self.assertEqual(
            lena.original_revenue, {"USD": Decimal("504.50"), "EUR": Decimal("100.00")}
        )
        self.assertEqual(lena.fx_converted_revenue, Decimal("108.00"))

        miles = by_artist["Miles Hollow"]
        # USD 884.00 + (75.40 GBP * 1.27 = 95.758 -> 95.76) = 979.76
        self.assertEqual(miles.gross_revenue, Decimal("979.76"))
        self.assertEqual(miles.gross_royalty, Decimal("129.25"))  # 113.13 + 16.12
        self.assertEqual(miles.payable_royalty, Decimal("103.40"))  # 129.25 - 25.85

        pines = by_artist["The Silver Pines"]
        # USD 196.00 + (250.00 CAD * 0.73 = 182.50) = 378.50
        self.assertEqual(pines.gross_revenue, Decimal("378.50"))
        self.assertEqual(pines.gross_royalty, Decimal("54.26"))  # 32.16 + 22.10
        self.assertEqual(pines.payable_royalty, Decimal("43.41"))  # 54.26 - 10.85

    def test_recoupment_fifo_by_artist_name(self):
        by_artist = {
            "Alpha": ArtistTotals(payable_royalty=Decimal("100.00")),
            "Beta": ArtistTotals(payable_royalty=Decimal("200.00")),
        }
        paid, recouped, remaining = apply_recoupment(by_artist, Decimal("150.00"))
        self.assertEqual(recouped, Decimal("150.00"))
        self.assertEqual(by_artist["Alpha"].payable_royalty, Decimal("0.00"))
        self.assertEqual(by_artist["Beta"].payable_royalty, Decimal("150.00"))
        self.assertEqual(paid, Decimal("150.00"))
        self.assertEqual(remaining, Decimal("0.00"))

    def test_cli_run_writes_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stmt = tmp_path / "out.csv"
            summary = tmp_path / "out.txt"
            text = run(
                self.samples / "sales_streams.csv",
                self.samples / "contract_terms.json",
                stmt,
                summary,
            )
            self.assertTrue(stmt.exists())
            self.assertTrue(summary.exists())
            # Lena Orchid + The Silver Pines share one account.
            # Earnings after reserve: 75.34 + 43.41 = 118.75.
            # Opening balances: 50.00 + 30.00 = 80.00.
            # Recouped = 80.00, closing = 0.00, surplus = 38.75.
            # Lena: 38.75 * 75.34 / 118.75 = 24.5846... -> 24.58 (half-up).
            # Pines: 38.75 * 43.41 / 118.75 = 14.1653... -> 14.17 (half-up).
            # Miles Hollow is separate: earnings after reserve 103.40, opening 40.00,
            # recouped 40.00, closing 0.00, payable 103.40 - 40.00 = 63.40.
            # Total paid = 24.58 + 63.40 + 14.17 = 102.15.
            # Total recouped = 80.00 + 40.00 = 120.00.
            self.assertIn("Opening balance:", text)
            self.assertIn("Recouped this period:", text)
            self.assertIn("Closing balance:", text)
            self.assertIn("Group: Lena Orchid + The Silver Pines", text)
            self.assertIn("102.15", text)
            self.assertIn("120.00", text)
            self.assertEqual(
                stmt.read_text(encoding="utf-8"),
                (self.samples / "royalty_statement.csv").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                text,
                (self.samples / "royalty_summary.txt").read_text(encoding="utf-8"),
            )


def fx_terms(**overrides):
    data = {
        "royalty_rates": {"streaming": "0.18", "download": "0.22", "physical": "0.15"},
        "territory_multipliers": {"US": "1.00", "CA": "0.95", "EU": "0.85", "UK": "0.90"},
        "packaging_deduction_pct": "0.10",
        "distribution_deduction_pct": "0.05",
        "recoupable_advance": "0",
        "reserve_pct": "0.20",
        "statement_currency": "USD",
        "fx_rates": {"EUR": "1.08", "GBP": "1.27", "CAD": "0.73"},
    }
    data.update(overrides)
    return ContractTerms.from_dict(data)


def sale(artist, channel, territory, net_revenue, currency=None):
    row = {
        "artist": artist,
        "channel": channel,
        "territory": territory,
        "units": "1",
        "net_revenue": net_revenue,
    }
    if currency is not None:
        row["currency"] = currency
    return row


class MultiCurrency(unittest.TestCase):
    """Hand-checked conversions: net_revenue is converted and rounded to cents first."""

    def test_eur_streaming_line(self):
        rev, pkg, dist, net, gross = line_royalty(
            sale("Lena Orchid", "streaming", "EU", "100.00", "EUR"), fx_terms()
        )
        self.assertEqual(rev, Decimal("108.00"))  # 100.00 EUR * 1.08
        self.assertEqual(pkg, Decimal("10.80"))  # 108.00 * 0.10
        self.assertEqual(dist, Decimal("5.40"))  # 108.00 * 0.05
        self.assertEqual(net, Decimal("91.80"))  # 108.00 - 10.80 - 5.40
        self.assertEqual(gross, Decimal("14.05"))  # 91.80 * 0.18 * 0.85 = 14.0454

    def test_gbp_download_line_rounds_at_each_step(self):
        rev, pkg, dist, net, gross = line_royalty(
            sale("Miles Hollow", "download", "UK", "75.40", "GBP"), fx_terms()
        )
        self.assertEqual(rev, Decimal("95.76"))  # 75.40 * 1.27 = 95.758 -> 95.76
        self.assertEqual(pkg, Decimal("9.58"))  # 95.76 * 0.10 = 9.576 -> 9.58
        self.assertEqual(dist, Decimal("4.79"))  # 95.76 * 0.05 = 4.788 -> 4.79
        self.assertEqual(net, Decimal("81.39"))  # 95.76 - 9.58 - 4.79
        self.assertEqual(gross, Decimal("16.12"))  # 81.39 * 0.22 * 0.90 = 16.11522

    def test_cad_physical_line(self):
        rev, pkg, dist, net, gross = line_royalty(
            sale("The Silver Pines", "physical", "CA", "250.00", "cad"), fx_terms()
        )
        self.assertEqual(rev, Decimal("182.50"))  # 250.00 * 0.73 (code is case-insensitive)
        self.assertEqual(pkg, Decimal("18.25"))  # 182.50 * 0.10
        self.assertEqual(dist, Decimal("9.13"))  # 182.50 * 0.05 = 9.125 -> 9.13
        self.assertEqual(net, Decimal("155.12"))  # 182.50 - 18.25 - 9.13
        self.assertEqual(gross, Decimal("22.10"))  # 155.12 * 0.15 * 0.95 = 22.1046

    def test_blank_or_statement_currency_is_not_converted(self):
        terms = fx_terms()
        for currency in (None, "", "  ", "USD"):
            rev = line_royalty(sale("Lena Orchid", "streaming", "US", "312.50", currency), terms)[0]
            self.assertEqual(rev, Decimal("312.50"))

    def test_non_usd_statement_currency(self):
        # Statement in EUR: 50.00 USD * 0.92 = 46.00 EUR; EUR lines need no rate.
        terms = fx_terms(statement_currency="EUR", fx_rates={"USD": "0.92"})
        self.assertEqual(
            line_royalty(sale("Lena Orchid", "streaming", "US", "50.00", "USD"), terms)[0],
            Decimal("46.00"),
        )
        self.assertEqual(
            line_royalty(sale("Lena Orchid", "streaming", "US", "50.00"), terms)[0],
            Decimal("50.00"),
        )

    def test_unknown_currency_names_currency_and_line(self):
        sales = [
            sale("Lena Orchid", "streaming", "US", "10.00"),  # CSV line 2
            sale("Lena Orchid", "streaming", "EU", "10.00", "EUR"),  # line 3
            sale("Miles Hollow", "streaming", "US", "10.00", "JPY"),  # line 4
        ]
        with self.assertRaises(ValueError) as ctx:
            aggregate_by_artist(sales, fx_terms())
        message = str(ctx.exception)
        self.assertIn("'JPY'", message)
        self.assertIn("line 4", message)

    def test_statement_csv_has_original_and_converted_amounts(self):
        sales = [
            sale("Lena Orchid", "streaming", "US", "312.50", ""),
            sale("Lena Orchid", "streaming", "EU", "100.00", "EUR"),
            sale("Lena Orchid", "streaming", "EU", "50.00", "EUR"),
        ]
        terms = fx_terms()
        by_artist = aggregate_by_artist(sales, terms)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "statement.csv"
            write_statement_csv(out, by_artist, terms)
            import csv

            with out.open(newline="") as f:
                (row,) = list(csv.DictReader(f))
        # 312.50 + 108.00 + (50.00 * 1.08 = 54.00) = 474.50 USD
        self.assertEqual(row["gross_revenue"], "474.50")
        self.assertEqual(row["statement_currency"], "USD")
        self.assertEqual(row["original_revenue"], "EUR 150.00; USD 312.50")
        self.assertEqual(row["fx_converted_revenue"], "162.00")  # 108.00 + 54.00


class BackwardCompatibility(unittest.TestCase):
    def test_csv_without_currency_column_and_terms_without_fx(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sales_csv = tmp_path / "sales.csv"
            sales_csv.write_text(
                "artist,channel,territory,units,net_revenue\n"
                "Lena Orchid,streaming,US,12500,312.50\n",
                encoding="utf-8",
            )
            contract = tmp_path / "terms.json"
            contract.write_text(
                json.dumps(
                    {
                        "royalty_rates": {"streaming": "0.18"},
                        "territory_multipliers": {"US": "1.00"},
                        "packaging_deduction_pct": "0.10",
                        "distribution_deduction_pct": "0.05",
                        "recoupable_advance": "0",
                        "reserve_pct": "0.20",
                    }
                ),
                encoding="utf-8",
            )
            text = run(sales_csv, contract, tmp_path / "out.csv", tmp_path / "out.txt")
        # Same as the README hand-checked line: gross royalty 47.81,
        # reserve 47.81 * 0.20 = 9.562 -> 9.56, payable 47.81 - 9.56 = 38.25.
        self.assertIn("Statement currency: USD", text)
        self.assertIn("Original revenue:        USD 312.50", text)
        self.assertIn("47.81", text)
        self.assertIn("38.25", text)


class AdvanceAccounts(unittest.TestCase):
    """Per-artist advance accounts and cross-collateral groups.

    Unless a test says otherwise, the royalty rate is 1, packaging and
    distribution deductions are 0, and the reserve is 0, so earnings after
    reserve equal the line's net revenue.
    """

    def _terms(self, **overrides):
        data = {
            "royalty_rates": {"streaming": "1"},
            "territory_multipliers": {"US": "1"},
            "packaging_deduction_pct": "0",
            "distribution_deduction_pct": "0",
            "reserve_pct": "0",
        }
        data.update(overrides)
        return data

    def _run(self, sales, terms):
        """sales is a list of (artist, net_revenue) rows."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sales_path = tmp_path / "sales.csv"
            with sales_path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["artist", "channel", "territory", "units", "net_revenue"],
                )
                writer.writeheader()
                for artist, net_revenue in sales:
                    writer.writerow(
                        {
                            "artist": artist,
                            "channel": "streaming",
                            "territory": "US",
                            "units": "1",
                            "net_revenue": net_revenue,
                        }
                    )
            contract_path = tmp_path / "terms.json"
            contract_path.write_text(json.dumps(terms), encoding="utf-8")
            statement_path = tmp_path / "statement.csv"
            summary_path = tmp_path / "summary.txt"
            text = run(sales_path, contract_path, statement_path, summary_path)
            with statement_path.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
        return rows, text

    def _rows(self, rows):
        return {row["artist"]: row for row in rows}

    def test_solo_partial_recoupment(self):
        # Gross royalty = 100.00 * 1 * 1 = 100.00 (no deductions).
        # Reserve = 100.00 * 0.20 = 20.00.
        # Earnings after reserve = 100.00 - 20.00 = 80.00.
        # Opening balance 100.00 is only partly recouped:
        # recouped = min(80.00, 100.00) = 80.00
        # closing = 100.00 - 80.00 = 20.00
        # payable = max(0, 80.00 - 100.00) = 0.00
        terms = self._terms(
            reserve_pct="0.20",
            advances={"Nia Vale": {"opening_balance": "100.00"}},
        )
        rows, text = self._run([("Nia Vale", "100.00")], terms)
        row = self._rows(rows)["Nia Vale"]
        self.assertEqual(
            list(row),
            [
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
                "advance_account",
                "opening_balance",
                "recouped_this_period",
                "closing_balance",
            ],
        )
        self.assertEqual(row["gross_royalty"], "100.00")
        self.assertEqual(row["reserve_withheld"], "20.00")
        self.assertEqual(row["payable_royalty"], "0.00")
        self.assertEqual(row["advance_account"], "Nia Vale")
        self.assertEqual(row["opening_balance"], "100.00")
        self.assertEqual(row["recouped_this_period"], "80.00")
        self.assertEqual(row["closing_balance"], "20.00")
        self.assertIn("Account: Nia Vale", text)
        self.assertIn("  Opening balance:         $    100.00", text)
        self.assertIn("  Recouped this period:    $     80.00", text)
        self.assertIn("  Closing balance:         $     20.00", text)

    def test_solo_full_recoupment_with_surplus(self):
        # Gross royalty = 100.00. Reserve = 100.00 * 0.20 = 20.00.
        # Earnings after reserve = 80.00. Opening balance = 30.00.
        # recouped = 30.00, closing = 0.00
        # payable = 80.00 - 30.00 = 50.00
        terms = self._terms(
            reserve_pct="0.20",
            advances={"Nia Vale": {"opening_balance": "30.00"}},
        )
        rows, text = self._run([("Nia Vale", "100.00")], terms)
        row = self._rows(rows)["Nia Vale"]
        self.assertEqual(row["reserve_withheld"], "20.00")
        self.assertEqual(row["payable_royalty"], "50.00")
        self.assertEqual(row["advance_account"], "Nia Vale")
        self.assertEqual(row["opening_balance"], "30.00")
        self.assertEqual(row["recouped_this_period"], "30.00")
        self.assertEqual(row["closing_balance"], "0.00")
        self.assertIn("Account: Nia Vale", text)
        self.assertIn("Total paid to artists:", text)
        self.assertIn("50.00", text)

    def test_cross_collateral_group_surplus_split(self):
        # Ash earnings after reserve = 60.00, Bay = 40.00, combined = 100.00.
        # Openings 20.00 + 10.00 = 30.00 combined balance.
        # recouped = 30.00, closing = 0.00, surplus = 70.00.
        # Ash payable = 70.00 * 60 / 100 = 42.00.
        # Bay payable = 70.00 * 40 / 100 = 28.00.
        # The rounded shares already sum to 70.00, so no remainder cent moves.
        # Both rows repeat the shared account figures.
        terms = self._terms(
            advances={
                "Ash": {"opening_balance": "20.00"},
                "Bay": {"opening_balance": "10.00"},
            },
            cross_collateral_groups=[["Ash", "Bay"]],
        )
        rows, text = self._run([("Ash", "60.00"), ("Bay", "40.00")], terms)
        by_artist = self._rows(rows)
        self.assertEqual(by_artist["Ash"]["payable_royalty"], "42.00")
        self.assertEqual(by_artist["Bay"]["payable_royalty"], "28.00")
        for artist in ("Ash", "Bay"):
            self.assertEqual(by_artist[artist]["advance_account"], "Group: Ash + Bay")
            self.assertEqual(by_artist[artist]["opening_balance"], "30.00")
            self.assertEqual(by_artist[artist]["recouped_this_period"], "30.00")
            self.assertEqual(by_artist[artist]["closing_balance"], "0.00")
        self.assertIn("Account: Group: Ash + Bay", text)
        self.assertIn("  Opening balance:         $     30.00", text)
        self.assertIn("  Recouped this period:    $     30.00", text)
        self.assertIn("  Closing balance:         $      0.00", text)

    def test_remainder_cent_goes_to_the_largest_earner(self):
        # Ash, Bay and Cole each earned 1.00. Combined earnings = 3.00.
        # Openings 0.90 + 1.00 + 1.00 = 2.90.
        # recouped = 2.90, closing = 0.00, surplus = 0.10.
        # Raw share = 0.10 * 1 / 3 = 0.0333..., which rounds half-up to 0.03.
        # 0.03 * 3 = 0.09. The +0.01 difference goes to Ash, alphabetically
        # first among the tied largest earners.
        # Payables: Ash 0.04, Bay 0.03, Cole 0.03. Sum = 0.10.
        terms = self._terms(
            advances={
                "Ash": {"opening_balance": "0.90"},
                "Bay": {"opening_balance": "1.00"},
                "Cole": {"opening_balance": "1.00"},
            },
            cross_collateral_groups=[["Ash", "Bay", "Cole"]],
        )
        rows, _text = self._run(
            [("Ash", "1.00"), ("Bay", "1.00"), ("Cole", "1.00")], terms
        )
        by_artist = self._rows(rows)
        self.assertEqual(by_artist["Ash"]["payable_royalty"], "0.04")
        self.assertEqual(by_artist["Bay"]["payable_royalty"], "0.03")
        self.assertEqual(by_artist["Cole"]["payable_royalty"], "0.03")
        self.assertEqual(by_artist["Ash"]["opening_balance"], "2.90")
        self.assertEqual(by_artist["Ash"]["recouped_this_period"], "2.90")
        self.assertEqual(by_artist["Ash"]["closing_balance"], "0.00")
        self.assertEqual(
            by_artist["Ash"]["advance_account"], "Group: Ash + Bay + Cole"
        )

    def test_negative_rounding_difference_reduces_the_largest_share(self):
        # Earnings 1.00 + 1.00 + 1.00 = 3.00. Opening 2.95. Surplus = 0.05.
        # Raw share = 0.05 / 3 = 0.01666..., half-up to 0.02.
        # Sum of rounded shares = 0.06. Difference = -0.01.
        # Ash's share becomes 0.02 - 0.01 = 0.01. Bay and Cole stay at 0.02.
        # 0.01 + 0.02 + 0.02 = 0.05.
        terms = self._terms(
            advances={
                "Ash": {"opening_balance": "0.95"},
                "Bay": {"opening_balance": "1.00"},
                "Cole": {"opening_balance": "1.00"},
            },
            cross_collateral_groups=[["Cole", "Bay", "Ash"]],
        )
        rows, _text = self._run(
            [("Cole", "1.00"), ("Ash", "1.00"), ("Bay", "1.00")], terms
        )
        by_artist = self._rows(rows)
        self.assertEqual(by_artist["Ash"]["payable_royalty"], "0.01")
        self.assertEqual(by_artist["Bay"]["payable_royalty"], "0.02")
        self.assertEqual(by_artist["Cole"]["payable_royalty"], "0.02")
        # The label keeps the order written in the contract, not alphabetical order.
        self.assertEqual(
            by_artist["Bay"]["advance_account"], "Group: Cole + Bay + Ash"
        )

    def test_half_up_overshoot_falls_back_to_rounded_down_shares(self):
        # Ten artists, 1.00 earnings each, combined earnings = 10.00.
        # Combined opening balance = 9.95. Surplus = 0.05.
        # Half-up share = 0.005 -> 0.01. Ten shares sum to 0.10.
        # Difference = -0.05, and 0.01 - 0.05 = -0.04 would be negative.
        # Each raw share is therefore rounded down: 0.005 -> 0.00.
        # The leftover 0.05 goes to Ana, alphabetically first of the tie.
        names = ["Ana", "Bea", "Cia", "Dee", "Eve", "Fay", "Gia", "Hua", "Ivy", "Jen"]
        terms = self._terms(
            advances={"Ana": {"opening_balance": "9.95"}},
            cross_collateral_groups=[names],
        )
        rows, _text = self._run([(name, "1.00") for name in names], terms)
        by_artist = self._rows(rows)
        self.assertEqual(by_artist["Ana"]["payable_royalty"], "0.05")
        for name in names[1:]:
            self.assertEqual(by_artist[name]["payable_royalty"], "0.00")
        self.assertEqual(by_artist["Ana"]["recouped_this_period"], "9.95")
        self.assertEqual(by_artist["Jen"]["closing_balance"], "0.00")
        paid = sum(Decimal(by_artist[name]["payable_royalty"]) for name in names)
        self.assertEqual(paid, Decimal("0.05"))

    def test_artist_not_listed_keeps_a_separate_account(self):
        # Bay is on the sales file and is in neither advances nor a group.
        # Bay's own account opens at 0.00, recoups 0.00, and pays 25.00.
        # Ash's opening balance is 10.00 against earnings of 50.00:
        # recouped = 10.00, closing = 0.00, payable = 40.00.
        terms = self._terms(advances={"Ash": {"opening_balance": "10.00"}})
        rows, text = self._run([("Ash", "50.00"), ("Bay", "25.00")], terms)
        by_artist = self._rows(rows)
        self.assertEqual(by_artist["Bay"]["advance_account"], "Bay")
        self.assertEqual(by_artist["Bay"]["opening_balance"], "0.00")
        self.assertEqual(by_artist["Bay"]["recouped_this_period"], "0.00")
        self.assertEqual(by_artist["Bay"]["closing_balance"], "0.00")
        self.assertEqual(by_artist["Bay"]["payable_royalty"], "25.00")
        self.assertEqual(by_artist["Ash"]["payable_royalty"], "40.00")
        self.assertEqual(by_artist["Ash"]["recouped_this_period"], "10.00")
        self.assertIn("Account: Bay", text)
        self.assertIn("Account: Ash", text)

    def test_artist_absent_from_sales_shows_zero_recouped(self):
        # Nia Vale is named in advances and has no sales line.
        # Rim and Sol are a group and also have no sales.
        # Ash earned 10.00 on a separate account with a zero balance, so
        # Ash is paid 10.00 and does not recoup anyone else's balance.
        # Nia: opening 15.00, recouped 0.00, closing 15.00.
        # Group: openings 4.00 + 6.00 = 10.00, recouped 0.00, closing 10.00.
        terms = self._terms(
            advances={
                "Ash": {"opening_balance": "0.00"},
                "Nia Vale": {"opening_balance": "15.00"},
                "Rim": {"opening_balance": "4.00"},
                "Sol": {"opening_balance": "6.00"},
            },
            cross_collateral_groups=[["Rim", "Sol"]],
        )
        rows, text = self._run([("Ash", "10.00")], terms)
        by_artist = self._rows(rows)
        self.assertEqual(set(by_artist), {"Ash", "Nia Vale", "Rim", "Sol"})
        nia = by_artist["Nia Vale"]
        self.assertEqual(nia["gross_revenue"], "0.00")
        self.assertEqual(nia["payable_royalty"], "0.00")
        self.assertEqual(nia["advance_account"], "Nia Vale")
        self.assertEqual(nia["opening_balance"], "15.00")
        self.assertEqual(nia["recouped_this_period"], "0.00")
        self.assertEqual(nia["closing_balance"], "15.00")
        for artist in ("Rim", "Sol"):
            self.assertEqual(by_artist[artist]["gross_revenue"], "0.00")
            self.assertEqual(by_artist[artist]["advance_account"], "Group: Rim + Sol")
            self.assertEqual(by_artist[artist]["opening_balance"], "10.00")
            self.assertEqual(by_artist[artist]["recouped_this_period"], "0.00")
            self.assertEqual(by_artist[artist]["closing_balance"], "10.00")
        self.assertEqual(by_artist["Ash"]["payable_royalty"], "10.00")
        self.assertEqual(by_artist["Ash"]["recouped_this_period"], "0.00")
        self.assertIn("Account: Nia Vale", text)
        self.assertIn("Account: Group: Rim + Sol", text)

    def test_group_member_absent_from_sales_still_appears(self):
        # Ash earned 60.00. Ghost has no sales. Combined earnings = 60.00.
        # Openings 20.00 + 10.00 = 30.00.
        # recouped = 30.00, closing = 0.00, surplus = 30.00.
        # Ash payable = 30.00 * 60 / 60 = 30.00.
        # Ghost payable = 30.00 * 0 / 60 = 0.00.
        terms = self._terms(
            advances={
                "Ash": {"opening_balance": "20.00"},
                "Ghost": {"opening_balance": "10.00"},
            },
            cross_collateral_groups=[["Ash", "Ghost"]],
        )
        rows, _text = self._run([("Ash", "60.00")], terms)
        by_artist = self._rows(rows)
        self.assertEqual(set(by_artist), {"Ash", "Ghost"})
        self.assertEqual(by_artist["Ghost"]["gross_revenue"], "0.00")
        self.assertEqual(by_artist["Ghost"]["payable_royalty"], "0.00")
        self.assertEqual(by_artist["Ash"]["payable_royalty"], "30.00")
        for artist in ("Ash", "Ghost"):
            self.assertEqual(by_artist[artist]["advance_account"], "Group: Ash + Ghost")
            self.assertEqual(by_artist[artist]["opening_balance"], "30.00")
            self.assertEqual(by_artist[artist]["recouped_this_period"], "30.00")
            self.assertEqual(by_artist[artist]["closing_balance"], "0.00")

    def test_legacy_single_advance_path(self):
        # No advances object. Earnings after reserve: Alpha 100.00, Beta 200.00.
        # The single advance of 150.00 is applied in alphabetical order.
        # Alpha recoups 100.00 and is paid 0.00.
        # Beta recoups the remaining 50.00 and is paid 150.00.
        # Total recouped = 150.00. Advance balance remaining = 0.00.
        terms = self._terms(recoupable_advance="150.00")
        rows, text = self._run([("Beta", "200.00"), ("Alpha", "100.00")], terms)
        by_artist = self._rows(rows)
        self.assertEqual(by_artist["Alpha"]["payable_royalty"], "0.00")
        self.assertEqual(by_artist["Beta"]["payable_royalty"], "150.00")
        self.assertNotIn("advance_account", by_artist["Alpha"])
        self.assertNotIn("Advance accounts", text)
        self.assertIn("Recoupable advance: $150.00", text)
        self.assertIn("Advance balance remaining:", text)
        self.assertIn("Total applied to recoupment:", text)

    def test_legacy_sample_sales_keep_alphabetical_recoupment(self):
        # Sample sales and rates, with only recoupable_advance 450.00.
        # Earnings after reserve: Lena 75.34, Miles 103.40, The Silver Pines 43.41.
        # Alphabetical order consumes every dollar of that:
        # 75.34 + 103.40 + 43.41 = 222.15 recouped.
        # Remaining = 450.00 - 222.15 = 227.85.
        # Each payable_royalty after recoupment is 0.00.
        sample = json.loads((ROOT / "samples" / "contract_terms.json").read_text())
        sample.pop("advances")
        sample.pop("cross_collateral_groups")
        sample["recoupable_advance"] = "450.00"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            contract = tmp_path / "terms.json"
            contract.write_text(json.dumps(sample), encoding="utf-8")
            statement = tmp_path / "statement.csv"
            text = run(
                ROOT / "samples" / "sales_streams.csv",
                contract,
                statement,
                tmp_path / "summary.txt",
            )
            with statement.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
        self.assertTrue(all(row["payable_royalty"] == "0.00" for row in rows))
        self.assertNotIn("advance_account", rows[0])
        self.assertIn("Advance balance remaining:", text)
        self.assertIn("222.15", text)
        self.assertIn("227.85", text)

    def test_per_artist_accounts_ignore_the_single_advance(self):
        # recoupable_advance 1000.00 would reduce the payable to 0.00 if it
        # still applied. Earnings after reserve = 100.00 - 20.00 = 80.00.
        # The per-artist opening balance is 30.00, so payable = 50.00.
        terms = self._terms(
            reserve_pct="0.20",
            recoupable_advance="1000.00",
            advances={"Nia Vale": {"opening_balance": "30.00"}},
        )
        rows, text = self._run([("Nia Vale", "100.00")], terms)
        self.assertEqual(self._rows(rows)["Nia Vale"]["payable_royalty"], "50.00")
        self.assertNotIn("Advance balance remaining", text)
        self.assertNotIn("1000.00", text)

    def test_artist_in_two_groups_is_an_error(self):
        terms = self._terms(
            advances={
                "Ash": {"opening_balance": "1.00"},
                "Bay": {"opening_balance": "1.00"},
                "Cole": {"opening_balance": "1.00"},
            },
            cross_collateral_groups=[["Ash", "Bay"], ["Bay", "Cole"]],
        )
        with self.assertRaises(ValueError) as ctx:
            ContractTerms.from_dict(terms)
        self.assertEqual(
            str(ctx.exception),
            "Artist 'Bay' is in more than one cross-collateral group",
        )

    def test_negative_opening_balance_is_an_error(self):
        terms = self._terms(advances={"Ash": {"opening_balance": "-5.00"}})
        with self.assertRaises(ValueError) as ctx:
            ContractTerms.from_dict(terms)
        self.assertEqual(
            str(ctx.exception), "Negative opening balance for 'Ash': -5.00"
        )
        # -0.004 would round half-up to 0.00 cents. It is still negative.
        tiny = self._terms(advances={"Ash": {"opening_balance": "-0.004"}})
        with self.assertRaises(ValueError) as tiny_ctx:
            ContractTerms.from_dict(tiny)
        self.assertEqual(
            str(tiny_ctx.exception),
            "Negative opening balance for 'Ash': -0.004",
        )
        import contextlib
        from io import StringIO

        from royalty_calculator import main

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sales = tmp_path / "sales.csv"
            sales.write_text(
                "artist,channel,territory,units,net_revenue\nAsh,streaming,US,1,10.00\n",
                encoding="utf-8",
            )
            contract = tmp_path / "terms.json"
            contract.write_text(json.dumps(terms), encoding="utf-8")
            errors = StringIO()
            with contextlib.redirect_stderr(errors):
                code = main(
                    [
                        str(sales),
                        str(contract),
                        "-o",
                        str(tmp_path / "out.csv"),
                        "-s",
                        str(tmp_path / "out.txt"),
                    ]
                )
        self.assertEqual(code, 1)
        self.assertIn("Negative opening balance for 'Ash': -5.00", errors.getvalue())

    def test_duplicate_artist_in_one_group_is_an_error(self):
        terms = self._terms(
            cross_collateral_groups=[["Ash", "Ash"]],
        )
        with self.assertRaises(ValueError) as ctx:
            ContractTerms.from_dict(terms)
        self.assertEqual(
            str(ctx.exception),
            "Artist 'Ash' is listed more than once in cross-collateral group 1",
        )

    def test_group_must_list_two_artists(self):
        terms = self._terms(cross_collateral_groups=[["Ash"]])
        with self.assertRaises(ValueError) as ctx:
            ContractTerms.from_dict(terms)
        self.assertEqual(
            str(ctx.exception),
            "Cross-collateral group 1 must list at least two artists",
        )


if __name__ == "__main__":
    unittest.main()
