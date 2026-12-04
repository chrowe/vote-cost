#!/usr/bin/env python3
"""Tests for the filing checks and exclusion log in scripts/build_data.py.

Run with: python3 tests/test_build.py

These use small made-up filings, so they need no downloads.
"""
import csv
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_data  # noqa: E402

COLUMNS = ["cand_id", "cand_name", "spe_id", "spe_nam", "ele_type", "can_office_state", "can_office_dis", "can_office",
           "cand_pty_aff", "exp_amo", "exp_date", "agg_amo", "sup_opp", "pur", "pay", "file_num", "amndt_ind", "tran_id",
           "image_num", "receipt_dat", "fec_election_yr", "prev_file_num", "dissem_dt"]
OHIO = {"id": "S4OH00001", "fec": "BROWN, SHERROD", "state": "OH", "aliases": []}
UP_STATES = {"OH"}


def filing(file_num, amount, cand_name="BROWN, SHERROD", cand_id="S4OH00001", state="OH", side="S", **extra):
    row = dict.fromkeys(COLUMNS, "")
    row.update(can_office="S", cand_name=cand_name, cand_id=cand_id, can_office_state=state, sup_opp=side,
               exp_amo=str(amount), agg_amo=str(amount), file_num=file_num, tran_id=f"T{file_num}",
               spe_id="C001", spe_nam="Test PAC", exp_date="01-OCT-24")
    row.update(extra)
    return row


class BuildTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.raw = pathlib.Path(folder.name)
        patcher = mock.patch.object(build_data, "RAW", self.raw)
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, *rows):
        with open(self.raw / "independent_expenditure_2024.csv", "w", newline="", encoding="latin-1") as handle:
            out = csv.DictWriter(handle, COLUMNS)
            out.writeheader()
            out.writerows(rows)
        return build_data.bulk_outside([OHIO])

    def test_large_filing_in_a_race_stops_the_build_and_names_it(self):
        _, _, filings = self.load(filing("999", 6_000_000_000))
        problems, _ = build_data.filing_checks(filings, UP_STATES)
        self.assertEqual(len(problems), 1)
        for detail in ("$6,000,000,000", "Test PAC", "BROWN, SHERROD", "filing 999"):
            self.assertIn(detail, problems[0])

    def test_large_filing_in_a_race_state_stops_the_build_even_if_unmatched(self):
        _, _, filings = self.load(filing("999", 6_000_000_000, cand_name="NOBODY, A", cand_id=""))
        self.assertEqual(len(build_data.filing_checks(filings, UP_STATES)[0]), 1)

    def test_large_filing_with_a_mistyped_state_stops_the_build(self):
        # The candidate ID still ties this row to a race, so it would count.
        _, _, filings = self.load(filing("999", 6_000_000_000, cand_name="OTHER, A", state="OK"))
        self.assertEqual(len(build_data.filing_checks(filings, UP_STATES)[0]), 1)

    def test_large_filing_without_a_race_is_only_a_note(self):
        _, unassigned, filings = self.load(filing("999", 6_000_000_000, cand_name="SOMEONE, A", cand_id="", state="OK"))
        problems, notes = build_data.filing_checks(filings, UP_STATES)
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("filing 999", notes[0])
        logged = build_data.excluded_filings(filings, unassigned, UP_STATES)
        self.assertEqual([r["reason"] for r in logged], [build_data.NO_RACE])

    def test_filing_at_the_limit_is_allowed(self):
        _, _, filings = self.load(filing("1", build_data.MAX_FILING))
        self.assertEqual(build_data.filing_checks(filings, UP_STATES)[0], [])

    def test_odd_aggregates_and_negative_amounts_are_only_notes(self):
        _, _, filings = self.load(filing("1", 200_000, agg_amo="2024"), filing("2", -500))
        problems, notes = build_data.filing_checks(filings, UP_STATES)
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 2)

    def test_known_bad_filing_is_excluded_logged_and_passes_the_check(self):
        with mock.patch.dict(build_data.KNOWN_BAD_FILINGS, {"999": "typo, reviewed"}):
            totals, unassigned, filings = self.load(filing("999", 6_000_000_000), filing("1", 100))
            self.assertEqual(build_data.filing_checks(filings, UP_STATES)[0], [])
            logged = build_data.excluded_filings(filings, unassigned, UP_STATES)
        self.assertEqual(totals[("S4OH00001", "S")], 100)
        self.assertEqual([r["reason"] for r in logged], ["Known bad filing: typo, reviewed"])

    def test_known_bad_filing_also_stops_fec_totals_being_used_for_that_side(self):
        (self.raw / "fec_ie_top100.json").write_text(json.dumps({"results": [
            {"candidate_id": "S4OH00001", "support_oppose_indicator": "S", "total": 6_000_000_100},
            {"candidate_id": "S4OH00001", "support_oppose_indicator": "O", "total": 700},
        ]}))
        self.load(filing("999", 6_000_000_000), filing("1", 100), filing("2", 50, side="O"))
        with mock.patch.dict(build_data.KNOWN_BAD_FILINGS, {"999": "typo, reviewed"}):
            outside = build_data.load_outside([OHIO])[0]
        self.assertEqual(outside["S4OH00001"], {"S": 100, "O": 700})

    def test_every_left_out_filing_is_logged_with_its_reason(self):
        unknown = filing("3", 50, cand_name="NOBODY, A", cand_id="")
        _, unassigned, filings = self.load(
            filing("1", 100, prev_file_num=""),
            filing("2", 200, prev_file_num="1"),  # replaces filing 1
            unknown,
            filing("4", 25, side=""),
        )
        logged = build_data.excluded_filings(filings, unassigned, UP_STATES)
        self.assertEqual({r["filing"]: r["reason"] for r in logged}, {
            "1": "Replaced by a later amendment",
            "3": "Matches no 2024 candidate",
            "4": "Doesn't say whether it supports or opposes",
        })

    def test_leftovers_claimed_by_a_ballot_candidate_are_not_logged(self):
        _, unassigned, filings = self.load(filing("1", 50, cand_name="MINOR, A", cand_id=""))
        unassigned.pop(("OH", "MINOR", "S"))  # what the race join does for a ballot-only candidate
        self.assertEqual(build_data.excluded_filings(filings, unassigned, UP_STATES), [])

    def test_the_log_is_written_in_a_stable_order(self):
        records = [{"source": "B", "reason": "x", "amount": 2}, {"source": "A", "reason": "y", "votes": 3}]
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / "data").mkdir()
            with mock.patch.object(build_data, "ROOT", pathlib.Path(folder)):
                build_data.write_excluded(records)
            with open(pathlib.Path(folder) / "data" / "excluded_records.csv", encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual([r["source"] for r in rows], ["A", "B"])
        self.assertEqual(list(rows[0]), list(build_data.EXCLUDED_COLUMNS))


if __name__ == "__main__":
    unittest.main(verbosity=2)
