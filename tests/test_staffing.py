"""Checks of business calculations, scenario handling and input boundaries."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from staffing import (
    ROOT, build_sensitivity, calculate_staffing, load_config, load_events, run,
)


class StaffingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(ROOT / "config.json")
        cls.events = load_events(ROOT / "data" / "events.csv")

    def test_e001_manual_calculation(self):
        plan = calculate_staffing(self.events[0], self.config)
        # 5,000 × 85% × 3 = 12,750; full-course allowance = 16,575.
        # Four hours at 2,200 × 70% gives 6,160 deliverable photos per person.
        self.assertEqual(plan["required_usable_photos"], 12750)
        self.assertEqual(plan["adjusted_required_usable_photos"], 16575)
        self.assertEqual(plan["usable_photos_per_photographer"], 6160)
        self.assertEqual(plan["recommended_photographers"], 3)
        self.assertEqual(plan["estimated_cost"], 2100)

    def test_night_race_and_final_rate_override(self):
        self.assertFalse(self.events[0].night_race)
        event = self.events[5]
        self.assertTrue(event.night_race)
        baseline = calculate_staffing(event, self.config)
        self.assertEqual(baseline["estimated_usable_rate"], Decimal("0.65"))
        self.assertEqual(baseline["usable_photos_per_photographer"], 5720)
        self.assertEqual(baseline["recommended_photographers"], 4)
        override = calculate_staffing(event, self.config, Decimal("0.60"))
        self.assertEqual(override["estimated_usable_rate"], Decimal("0.60"))
        self.assertEqual(override["usable_photos_per_photographer"], 5280)

    def test_exact_capacity_boundary_and_rounding_up(self):
        config = replace(self.config, coverage_target=Decimal(1),
                         raw_photos_per_hour=Decimal(10), daylight_usable_rate=Decimal("0.3"))
        event = replace(self.events[2], participants=1, time_window_hours=Decimal(1))
        self.assertEqual(calculate_staffing(event, config)["recommended_photographers"], 1)
        config = replace(config, raw_photos_per_hour=Decimal("9.999"))
        self.assertEqual(calculate_staffing(event, config)["recommended_photographers"], 2)

    def test_full_course_threshold(self):
        event = replace(self.events[0], course_km=Decimal("39.99"))
        self.assertEqual(calculate_staffing(event, self.config)["course_factor"], 1)
        event = replace(event, course_km=Decimal(40))
        self.assertEqual(calculate_staffing(event, self.config)["course_factor"], Decimal("1.3"))

    def test_all_event_counts_and_sensitivity(self):
        plans = [calculate_staffing(event, self.config) for event in self.events]
        self.assertEqual([row["recommended_photographers"] for row in plans], [3, 3, 2, 3, 3, 4])
        self.assertEqual(sum(row["estimated_cost"] for row in plans), 12600)
        sensitivity = build_sensitivity(self.events, self.config, plans)
        self.assertEqual([row["recommended_at_60"] for row in sensitivity], [4, 3, 2, 4, 3, 4])
        self.assertEqual([row["recommended_at_50"] for row in sensitivity], [4, 4, 3, 4, 4, 5])
        self.assertEqual(sum(row["additional_photographers"] for row in sensitivity), 4)
        self.assertEqual(sum(row["additional_estimated_cost"] for row in sensitivity), 2800)
        self.assertTrue(all(row["quality_status_at_60"] == "预计可用率达标" for row in sensitivity))
        self.assertTrue(all(row["quality_status_at_50"] == "低于可用率目标" for row in sensitivity))

    def test_additional_people_do_not_remove_quality_risk(self):
        plan = calculate_staffing(self.events[5], self.config, Decimal("0.50"))
        self.assertEqual(plan["recommended_photographers"], 5)
        self.assertEqual(plan["quality_status"], "低于可用率目标")
        self.assertTrue(plan["risk_action"])

    def test_more_capacity_never_requires_more_people(self):
        faster = replace(self.config, raw_photos_per_hour=Decimal(3000))
        for event in self.events:
            base = calculate_staffing(event, self.config)["recommended_photographers"]
            self.assertLessEqual(calculate_staffing(event, faster)["recommended_photographers"], base)

    def test_invalid_rates_rejected(self):
        for rate in ["0", "-0.1", "1.01", "NaN", "Infinity"]:
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                calculate_staffing(self.events[0], self.config, rate)

    def test_invalid_config_rejected(self):
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        for key, value in [("raw_photos_per_hour", 0), ("daylight_usable_rate", 70),
                           ("night_usable_rate_penalty", 0.70), ("full_marathon_factor", 0.9),
                           ("budget_per_photographer", 701)]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "config.json"
                path.write_text(json.dumps({**raw, key: value}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(path)

    def test_bad_event_data_rejected_and_outputs_preserved(self):
        with (ROOT / "data" / "events.csv").open(encoding="utf-8-sig", newline="") as handle:
            original = list(csv.DictReader(handle))
        for field, value in [("time_window_hours", "0"), ("participants", "1.5"),
                             ("event_date", "2026-02-30"), ("night_race", "maybe"),
                             ("course_km", "NaN"), ("difficulty", "6")]:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source = root / "events.csv"
                with source.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(original[0]))
                    writer.writeheader()
                    writer.writerow({**original[0], field: value})
                output = root / "outputs"
                output.mkdir()
                sentinel = output / "staffing_plan.csv"
                sentinel.write_text("previous result", encoding="utf-8")
                with self.assertRaises(ValueError):
                    run(source, ROOT / "config.json", output)
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "previous result")

    def test_duplicate_event_id_rejected(self):
        text = (ROOT / "data" / "events.csv").read_text(encoding="utf-8-sig")
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "events.csv"
            source.write_text(text.replace("E002", "E001"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ID 重复"):
                load_events(source)

    def test_cli_and_saved_files_from_another_working_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run(
                [sys.executable, str(ROOT / "staffing.py"), "--output-dir", str(Path(temp) / "result")],
                cwd=temp, capture_output=True, encoding="utf-8", check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            output = Path(temp) / "result"
            for filename in ["staffing_plan.csv", "sensitivity_analysis.csv"]:
                path = output / filename
                self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
                with path.open(encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                self.assertEqual(len(rows), 6)
            self.assertIn("18 人次", result.stdout)


if __name__ == "__main__":
    unittest.main()
