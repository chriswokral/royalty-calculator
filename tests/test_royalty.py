#!/usr/bin/env python3
"""Unit tests with hand-checked arithmetic."""

import json
import tempfile
import unittest
from decimal import Decimal
from io import StringIO
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from royalty_calculator import (  # noqa: E402
    AdvanceDeal,
    ArtistTotals,
    ContractTerms,
    SalesValidationError,
    aggregate_by_artist,
    apply_deal_advances,
    apply_recoupment,
    attribute_recoupment_pro_rata,
    line_royalty,
    main,
    run,
    validate_advances,
    validate_sales,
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
            self.assertIn("Total cash payable", text)
            self.assertTrue(stmt.exists())
            self.assertTrue(summary.exists())
            # deal-alpha pools 75.34 + 103.40 = 178.74; solo recoups 30.00; cash 13.41
            self.assertIn("178.74", text)
            self.assertIn("13.41", text)
            self.assertIn("121.26", text)  # 300.00 - 178.74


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


class PerArtistAdvances(unittest.TestCase):
    """Hand-checked cross-collateralised recoupment and validation."""

    def test_pooled_recoupment_fully_covers_pool(self):
        # Pool 60 + 40 = 100; advance 500 -> recoup 100, both artists paid 0.
        by_artist = {
            "Artist A": ArtistTotals(payable_royalty=Decimal("60.00")),
            "Artist B": ArtistTotals(payable_royalty=Decimal("40.00")),
        }
        deals = [
            AdvanceDeal(deal_id="pool-1", artists=["Artist A", "Artist B"], advance=Decimal("500"))
        ]
        paid, results = apply_deal_advances(by_artist, deals)
        self.assertEqual(paid, Decimal("0.00"))
        self.assertEqual(results[0].recouped, Decimal("100.00"))
        self.assertEqual(results[0].closing, Decimal("400.00"))
        self.assertEqual(by_artist["Artist A"].advance_recouped, Decimal("60.00"))
        self.assertEqual(by_artist["Artist B"].advance_recouped, Decimal("40.00"))

    def test_partial_recoupment_leaves_advance_balance(self):
        # Pool 50 + 50 = 100; advance 35 -> recoup 35, cash 65 split 32.50 each.
        by_artist = {
            "Artist A": ArtistTotals(payable_royalty=Decimal("50.00")),
            "Artist B": ArtistTotals(payable_royalty=Decimal("50.00")),
        }
        deals = [AdvanceDeal(deal_id="pool-2", artists=["Artist A", "Artist B"], advance=Decimal("35"))]
        paid, results = apply_deal_advances(by_artist, deals)
        self.assertEqual(results[0].recouped, Decimal("35.00"))
        self.assertEqual(results[0].closing, Decimal("0.00"))
        self.assertEqual(by_artist["Artist A"].advance_recouped, Decimal("17.50"))
        self.assertEqual(by_artist["Artist B"].advance_recouped, Decimal("17.50"))
        self.assertEqual(by_artist["Artist A"].payable_royalty, Decimal("32.50"))
        self.assertEqual(paid, Decimal("65.00"))

    def test_solo_deal_recoups_partial_and_pays_cash(self):
        by_artist = {"Solo Act": ArtistTotals(payable_royalty=Decimal("43.41"))}
        deals = [AdvanceDeal(deal_id="solo", artists=["Solo Act"], advance=Decimal("30.00"))]
        paid, results = apply_deal_advances(by_artist, deals)
        self.assertEqual(results[0].recouped, Decimal("30.00"))
        self.assertEqual(by_artist["Solo Act"].payable_royalty, Decimal("13.41"))
        self.assertEqual(paid, Decimal("13.41"))

    def test_attribution_remainder_splits_extra_cent(self):
        # Pool 10.01 + 10.01 = 20.02; recoup 10.01 pro rata -> 5.005 each -> 5.01 + 5.00 = 10.01
        payables = {"X": Decimal("10.01"), "Y": Decimal("10.01")}
        attributed = attribute_recoupment_pro_rata(payables, Decimal("10.01"))
        self.assertEqual(sum(attributed.values()), Decimal("10.01"))
        self.assertEqual(attributed["X"] + attributed["Y"], Decimal("10.01"))
        # Half-up gives 5.01 and 5.01 = 10.02; remainder rule removes one cent from Y
        self.assertIn(attributed["X"], (Decimal("5.00"), Decimal("5.01")))

    def test_artist_not_in_deal_keeps_full_payable(self):
        by_artist = {
            "In Deal": ArtistTotals(payable_royalty=Decimal("20.00")),
            "Free": ArtistTotals(payable_royalty=Decimal("15.00")),
        }
        deals = [AdvanceDeal(deal_id="d1", artists=["In Deal"], advance=Decimal("5.00"))]
        paid, _ = apply_deal_advances(by_artist, deals)
        self.assertEqual(by_artist["In Deal"].payable_royalty, Decimal("15.00"))
        self.assertEqual(by_artist["Free"].payable_royalty, Decimal("15.00"))
        self.assertEqual(paid, Decimal("30.00"))

    def test_artist_in_two_deals_raises(self):
        by_artist = {"Dup": ArtistTotals(payable_royalty=Decimal("10.00"))}
        deals = [
            AdvanceDeal(deal_id="a", artists=["Dup"], advance=Decimal("1")),
            AdvanceDeal(deal_id="b", artists=["Dup"], advance=Decimal("1")),
        ]
        with self.assertRaises(ValueError) as ctx:
            validate_advances(by_artist, deals)
        self.assertIn("more than one advance deal", str(ctx.exception))

    def test_unknown_artist_in_deal_raises(self):
        by_artist = {"Known": ArtistTotals(payable_royalty=Decimal("10.00"))}
        deals = [AdvanceDeal(deal_id="d1", artists=["Known", "Ghost"], advance=Decimal("5"))]
        with self.assertRaises(ValueError) as ctx:
            validate_advances(by_artist, deals)
        self.assertIn("Ghost", str(ctx.exception))
        self.assertIn("Unknown artist", str(ctx.exception))


class LegacyAdvanceCompatibility(unittest.TestCase):
    """recoupable_advance FIFO when advances list is absent (unchanged behaviour)."""

    def test_legacy_contract_matches_prior_sample_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            contract = tmp_path / "terms.json"
            contract.write_text(
                json.dumps(
                    {
                        "royalty_rates": {"streaming": "0.18", "download": "0.22", "physical": "0.15"},
                        "territory_multipliers": {"US": "1.00", "CA": "0.95", "EU": "0.85", "UK": "0.90"},
                        "packaging_deduction_pct": "0.10",
                        "distribution_deduction_pct": "0.05",
                        "recoupable_advance": "450.00",
                        "reserve_pct": "0.20",
                        "statement_currency": "USD",
                        "fx_rates": {"EUR": "1.08", "GBP": "1.27", "CAD": "0.73"},
                    }
                ),
                encoding="utf-8",
            )
            text = run(
                ROOT / "samples" / "sales_streams.csv",
                contract,
                tmp_path / "out.csv",
                tmp_path / "out.txt",
            )
        self.assertIn("Recoupable advance: $450.00", text)
        self.assertIn("Total applied to recoupment: $    222.15", text)
        self.assertIn("Advance balance remaining:   $    227.85", text)
        self.assertIn("Total paid to artists:     $      0.00", text)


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


def content_lines(path: Path) -> list[str]:
    """File lines without a trailing run of blank lines."""
    lines = path.read_bytes().decode("utf-8").splitlines()
    while lines and lines[-1] == "":
        lines.pop()
    return lines


class SalesFileValidation(unittest.TestCase):
    """Hand-checked sales CSV validation. Line 1 is the header."""

    def _terms(self, **overrides):
        data = {
            "royalty_rates": {"streaming": "0.18"},
            "territory_multipliers": {"US": "1.00", "EU": "0.85"},
            "packaging_deduction_pct": "0",
            "distribution_deduction_pct": "0",
            "recoupable_advance": "0",
            "reserve_pct": "0",
            "statement_currency": "USD",
            "fx_rates": {"EUR": "1.08"},
        }
        data.update(overrides)
        return data

    def _check(self, csv_text, terms=None, filename="sales.csv"):
        terms = self._terms() if terms is None else terms
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sales = tmp_path / filename
            sales.write_text(csv_text, encoding="utf-8")
            contract = tmp_path / "terms.json"
            contract.write_text(json.dumps(terms), encoding="utf-8")
            report, issues = validate_sales(sales, ContractTerms.from_dict(terms))
        return report, issues

    def test_hand_checked_report_lists_each_error(self):
        # Line 2: empty artist, channel vinyl, territory ZZ, units -2, revenue 10.00, JPY.
        #   10.00 is a valid net_revenue, so it is not an error.
        #   JPY is neither blank, nor USD, nor in fx_rates.
        # Line 3 is valid.
        # Line 4 copies line 3 cell for cell, so it is a duplicate of line 3.
        csv_text = (
            "artist,channel,territory,units,net_revenue,currency\n"
            ",vinyl,ZZ,-2,10.00,JPY\n"
            "Lena Orchid,streaming,US,5,12.50,\n"
            "Lena Orchid,streaming,US,5,12.50,\n"
        )
        report, issues = self._check(csv_text)
        self.assertEqual(
            issues,
            [
                (2, "blank artist"),
                (2, "unknown channel 'vinyl'"),
                (2, "unknown territory 'ZZ'"),
                (2, "units is negative: '-2'"),
                (2, "unknown currency 'JPY'"),
                (4, "duplicate of line 3"),
            ],
        )
        self.assertIn("Rows checked: 3\n", report)
        self.assertIn("Errors: 6\n", report)
        self.assertIn("line 4: duplicate of line 3\n", report)

    def test_missing_required_columns(self):
        # Header has no units column and no artist column.
        # Those are reported once, on line 1. Rows are not also flagged
        # as blank artists, because the artist column is absent.
        csv_text = "channel,territory,net_revenue\nstreaming,US,10.00\n"
        _report, issues = self._check(csv_text)
        self.assertEqual(
            issues,
            [
                (1, "missing required column 'artist'"),
                (1, "missing required column 'units'"),
            ],
        )

    def test_whitespace_only_artist_is_blank(self):
        csv_text = "artist,channel,territory,units,net_revenue\n   ,streaming,US,1,10.00\n"
        _report, issues = self._check(csv_text)
        self.assertEqual(issues, [(2, "blank artist")])

    def test_non_numeric_units_and_net_revenue(self):
        # Line 2 units 'ten' does not parse. Line 3 net_revenue '12.00usd' does not parse.
        csv_text = (
            "artist,channel,territory,units,net_revenue\n"
            "Lena Orchid,streaming,US,ten,12.50\n"
            "Miles Hollow,streaming,US,3,12.00usd\n"
        )
        _report, issues = self._check(csv_text)
        self.assertEqual(
            issues,
            [
                (2, "units is not numeric: 'ten'"),
                (3, "net_revenue is not numeric: '12.00usd'"),
            ],
        )

    def test_negative_net_revenue(self):
        # -0.01 is numeric and negative.
        csv_text = "artist,channel,territory,units,net_revenue\nLena Orchid,streaming,US,1,-0.01\n"
        _report, issues = self._check(csv_text)
        self.assertEqual(issues, [(2, "net_revenue is negative: '-0.01'")])

    def test_exact_duplicate_ignores_near_matches(self):
        # Line 3 repeats line 2 exactly. Line 4 is 10.0, not 10.00, so it is a different row.
        csv_text = (
            "artist,channel,territory,units,net_revenue\n"
            "Lena Orchid,streaming,US,1,10.00\n"
            "Lena Orchid,streaming,US,1,10.00\n"
            "Lena Orchid,streaming,US,1,10.0\n"
        )
        _report, issues = self._check(csv_text)
        self.assertEqual(issues, [(3, "duplicate of line 2")])

    def test_blank_statement_and_fx_currencies_are_accepted(self):
        # Blank currency means the statement currency. 'usd' matches USD.
        # 'eur' matches fx_rates EUR. None of these is an unknown currency.
        csv_text = (
            "artist,channel,territory,units,net_revenue,currency\n"
            "Lena Orchid,streaming,US,1,10.00,\n"
            "Lena Orchid,streaming,US,1,11.00,usd\n"
            "Lena Orchid,streaming,EU,1,12.00,eur\n"
        )
        _report, issues = self._check(csv_text)
        self.assertEqual(issues, [])

    def test_file_without_currency_column_is_accepted(self):
        csv_text = "artist,channel,territory,units,net_revenue\nLena Orchid,streaming,US,1,10.00\n"
        _report, issues = self._check(csv_text)
        self.assertEqual(issues, [])

    def test_zero_units_and_revenue_are_accepted(self):
        csv_text = "artist,channel,territory,units,net_revenue\nLena Orchid,streaming,US,0,0\n"
        _report, issues = self._check(csv_text)
        self.assertEqual(issues, [])

    def test_errors_stop_before_statement_and_exit_nonzero(self):
        csv_text = "artist,channel,territory,units,net_revenue\n,streaming,US,1,10.00\n"
        terms = self._terms()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sales = tmp_path / "sales.csv"
            sales.write_text(csv_text, encoding="utf-8")
            contract = tmp_path / "terms.json"
            contract.write_text(json.dumps(terms), encoding="utf-8")
            statement = tmp_path / "statement.csv"
            summary = tmp_path / "summary.txt"
            statement.write_text("keep\n", encoding="utf-8")
            summary.write_text("keep\n", encoding="utf-8")
            report_path = tmp_path / "report.txt"
            with self.assertRaises(SalesValidationError) as ctx:
                run(sales, contract, statement, summary, report_path=report_path)
            self.assertIn("line 2: blank artist", ctx.exception.report)
            self.assertEqual(statement.read_text(encoding="utf-8"), "keep\n")
            self.assertEqual(summary.read_text(encoding="utf-8"), "keep\n")
            self.assertIn("line 2: blank artist", report_path.read_text(encoding="utf-8"))

            import contextlib

            stdout = StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(
                    [
                        str(sales),
                        str(contract),
                        "-o",
                        str(tmp_path / "other_statement.csv"),
                        "-s",
                        str(tmp_path / "other_summary.txt"),
                        "-r",
                        str(tmp_path / "cli_report.txt"),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("line 2: blank artist", stdout.getvalue())
            self.assertNotIn("Royalty statement summary", stdout.getvalue())
            self.assertFalse((tmp_path / "other_statement.csv").exists())
            self.assertFalse((tmp_path / "other_summary.txt").exists())

    def test_sample_statement_and_summary_are_unchanged(self):
        samples = ROOT / "samples"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            statement = tmp_path / "statement.csv"
            summary = tmp_path / "summary.txt"
            text = run(
                samples / "sales_streams.csv",
                samples / "contract_terms.json",
                statement,
                summary,
            )
            self.assertEqual(
                content_lines(statement), content_lines(samples / "royalty_statement.csv")
            )
            self.assertEqual(content_lines(summary), content_lines(samples / "royalty_summary.txt"))
            self.assertEqual(text, summary.read_text(encoding="utf-8"))
        # Published sample figures: deal-alpha recoups 178.74, cash payable 13.41.
        self.assertIn("178.74", text)
        self.assertIn("13.41", text)

    def test_normalized_channel_and_currency_keep_calculated_amounts(self):
        # 'Streaming' and 'us' match streaming / US. 'eur' matches EUR.
        # Validation accepts the row, and the statement gross royalty matches
        # aggregate_by_artist on the same cells.
        csv_text = "artist,channel,territory,units,net_revenue,currency\nLena Orchid,Streaming,us,9,100.00,eur\n"
        terms = self._terms()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sales = tmp_path / "sales.csv"
            sales.write_text(csv_text, encoding="utf-8")
            contract = tmp_path / "terms.json"
            contract.write_text(json.dumps(terms), encoding="utf-8")
            parsed_terms = ContractTerms.from_dict(terms)
            import csv

            with sales.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            expected = aggregate_by_artist(rows, parsed_terms)["Lena Orchid"].gross_royalty
            statement = tmp_path / "statement.csv"
            run(sales, contract, statement, tmp_path / "summary.txt")
            with statement.open(newline="", encoding="utf-8") as handle:
                (row,) = list(csv.DictReader(handle))
        self.assertEqual(row["gross_royalty"], f"{expected:.2f}")
        # 100.00 EUR * 1.08 = 108.00. No deductions. Territory 'us' uses the US
        # multiplier 1.00. Gross royalty = 108.00 * 0.18 * 1.00 = 19.44.
        self.assertEqual(expected, Decimal("19.44"))

    def test_sample_validation_report(self):
        samples = ROOT / "samples"
        report, issues = validate_sales(
            samples / "sales_streams.csv",
            ContractTerms.from_dict(json.loads((samples / "contract_terms.json").read_text())),
        )
        self.assertEqual(issues, [])
        self.assertIn("Rows checked: 9\n", report)
        self.assertIn("Errors: 0\n", report)
        self.assertTrue(report.endswith("No errors found.\n"))
        committed = (samples / "validation_report.txt").read_text(encoding="utf-8")
        self.assertIn("Rows checked: 9\n", committed)
        self.assertIn("Errors: 0\n", committed)
        self.assertTrue(committed.endswith("No errors found.\n"))


if __name__ == "__main__":
    unittest.main()
