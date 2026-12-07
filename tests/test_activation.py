"""Checks for weekly filtering, quote provenance and practical outreach messages."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from activation import ROOT, build_activation, money, run, verify_activation
from demo import run_all
from scheduling import Photographer, load_photographers, load_rules
from staffing import load_config, load_events


def person(person_id, inactive=90, rating="4.5", price=600, city="广州", night=False, available=True):
    return Photographer(person_id, city, Decimal(str(price)), Decimal(str(rating)), inactive,
                        frozenset({"跑步", "夜拍"} if night else {"跑步"}), available)


class ActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(ROOT / "config.json")
        cls.rules = load_rules(ROOT / "config.json")
        cls.events = load_events(ROOT / "data" / "events.csv")
        cls.people = load_photographers(ROOT / "data" / "photographers.csv")
        cls.snapshot = date(2026, 8, 31)

    def event(self, event_id="T1", day="2026-09-06", night=False, city="广州"):
        return replace(self.events[0], event_id=event_id, event_date=day, participants=100,
                       course_km=Decimal(21), night_race=night, city=city)

    def build(self, events=None, people=None, as_of=None):
        events = self.events if events is None else events
        people = self.people if people is None else people
        rows, summary = build_activation(events, people, self.config, self.rules, self.snapshot, as_of)
        verify_activation(rows, events, people, self.config, self.rules, summary)
        return rows, summary

    def test_default_top_ten_order_and_week(self):
        rows, summary = self.build()
        self.assertEqual([row["photographer_id"] for row in rows],
                         ["P016", "P015", "P008", "P009", "P003", "P014", "P002", "P017", "P012", "P006"])
        self.assertEqual(summary["week_start"], "2026-08-31")
        self.assertEqual(summary["week_end"], "2026-09-06")
        self.assertEqual(summary["available_event_count"], 1)
        self.assertTrue(all(row["primary_event_id"] == "E001" for row in rows))

    def test_message_facts_and_ranges_come_from_data(self):
        rows, _ = self.build()
        for row in rows:
            self.assertEqual(row["estimated_pay_min"], 480)
            self.assertEqual(row["estimated_pay_max"], 850)
            text = row["outreach_message"]
            for fact in ["模拟赛事邀约", "广州", "2026-09-06", "E001", "480–850元/场",
                         f"{money(row['registered_quote'])}元/场报价", "直接回复", row["photographer_id"]]:
                self.assertIn(fact, text)
            self.assertNotIn("http", text)
            self.assertNotIn("2026-09-13", text)
            self.assertNotIn("保证", text)

    def test_past_events_and_next_week_excluded(self):
        events = [self.event("PAST", "2026-08-31"), self.event("SUN", "2026-09-06"), self.event("NEXT", "2026-09-07")]
        rows, summary = self.build(events, [person("P")], date(2026, 9, 2))
        self.assertEqual(summary["available_event_count"], 1)
        self.assertEqual(rows[0]["available_event_ids"], "SUN")
        self.assertNotIn("PAST", rows[0]["outreach_message"])
        self.assertNotIn("NEXT", rows[0]["outreach_message"])
        self.assertIn("供给快照日期不同", summary["snapshot_note"])

    def test_local_event_preferred_when_multiple_events_match(self):
        events = [self.event("GZ", "2026-09-05"), self.event("SZ", "2026-09-06", city="深圳")]
        rows, _ = self.build(events, [person("P", city="深圳")])
        self.assertEqual(rows[0]["primary_event_id"], "SZ")
        self.assertEqual(set(rows[0]["available_event_ids"].split(";")), {"GZ", "SZ"})

    def test_night_skill_quality_and_availability_filters(self):
        people = [person("DAY"), person("LOW", rating="3.49", night=True),
                  person("BUSY", night=True, available=False), person("OK", rating="3.5", night=True)]
        rows, _ = self.build([self.event(night=True)], people)
        self.assertEqual([row["photographer_id"] for row in rows], ["OK"])

    def test_thirty_day_boundary_and_top_ten_cap(self):
        rows, _ = self.build([self.event()], [person("RECENT", inactive=29), person("DORMANT", inactive=30)])
        self.assertEqual([row["photographer_id"] for row in rows], ["DORMANT"])
        rows, _ = self.build([self.event()], [person(f"P{i:02}", inactive=30 + i) for i in range(12)])
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["photographer_id"], "P11")

    def test_quote_that_prevents_full_team_not_advertised(self):
        people = [person("EXPENSIVE", price=2000), person("B", price=500),
                  person("C", price=500), person("D", price=500)]
        rows, _ = self.build([self.events[0]], people)
        self.assertEqual({row["photographer_id"] for row in rows}, {"B", "C", "D"})
        self.assertTrue(all(row["estimated_pay_max"] == 500 for row in rows))

    def test_single_quote_does_not_invent_an_uplift(self):
        rows, _ = self.build([self.event()], [person("ONLY", price="600.50")])
        self.assertEqual(rows[0]["estimated_pay_min"], Decimal("600.50"))
        self.assertEqual(rows[0]["estimated_pay_max"], Decimal("600.50"))
        self.assertIn("600.5–600.5元/场", rows[0]["outreach_message"])

    def test_no_events_creates_empty_list_without_fake_messages(self):
        rows, summary = self.build(as_of=date(2026, 12, 2))
        self.assertEqual(rows, [])
        self.assertEqual(summary["available_event_count"], 0)
        self.assertIn("没有可报名", summary["status"])
        with tempfile.TemporaryDirectory() as temp:
            run(ROOT / "data" / "events.csv", ROOT / "data" / "photographers.csv", ROOT / "config.json", temp, "2026-12-02")
            with (Path(temp) / "activation_list.csv").open(encoding="utf-8-sig", newline="") as handle:
                self.assertEqual(list(csv.DictReader(handle)), [])
            text = (Path(temp) / "activation_messages.txt").read_text(encoding="utf-8-sig")
            self.assertNotIn("老师，您好", text)

    def test_no_eligible_candidates_does_not_pad_top_ten(self):
        rows, summary = self.build([self.event()], [person("BUSY", available=False)])
        self.assertEqual(rows, [])
        self.assertEqual(summary["available_event_count"], 1)
        self.assertIn("没有同时符合", summary["status"])

    def test_activation_ranking_reacts_to_inactivity_and_rating(self):
        rows, _ = self.build([self.event()], [person("A", inactive=60), person("B", inactive=100)])
        self.assertEqual(rows[0]["photographer_id"], "B")
        rows, _ = self.build([self.event()], [person("A", inactive=100, rating="4.8"), person("B", inactive=100, rating="3.5")])
        self.assertEqual(rows[0]["photographer_id"], "A")

    def test_bad_date_leaves_existing_output_intact(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "activation_list.csv"
            path.write_text("previous result", encoding="utf-8")
            with self.assertRaises(ValueError):
                run(ROOT / "data" / "events.csv", ROOT / "data" / "photographers.csv", ROOT / "config.json", temp, "2026-02-30")
            self.assertEqual(path.read_text(encoding="utf-8"), "previous result")

    def test_snapshot_date_validated(self):
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        raw["demo_as_of_date"] = "2026-8-31"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "demo_as_of_date"):
                run(ROOT / "data" / "events.csv", ROOT / "data" / "photographers.csv", path, Path(temp) / "out")

    def test_cli_files_and_source_values_unchanged(self):
        before = [(p.photographer_id, p.last_active_days) for p in self.people]
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run([sys.executable, str(ROOT / "activation.py"), "--output-dir", temp],
                                    cwd=temp, capture_output=True, encoding="utf-8", check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            path = Path(temp) / "activation_list.csv"
            self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 10)
            text = (Path(temp) / "activation_messages.txt").read_text(encoding="utf-8-sig")
            self.assertEqual(text.count("【模拟赛事邀约】"), 10)
        self.assertEqual(before, [(p.photographer_id, p.last_active_days) for p in self.people])

    def test_one_command_demo_generates_all_seven_outputs(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run_all(ROOT / "data" / "events.csv", ROOT / "data" / "photographers.csv", ROOT / "config.json", temp)
            self.assertEqual(len(list(Path(temp).glob("*.csv"))), 6)
            self.assertTrue((Path(temp) / "activation_messages.txt").exists())
            self.assertEqual(result["assignment_summary"][-1]["assigned_cost"], 10290)
            self.assertEqual(len(result["activation"]), 10)

    def test_invalid_priority_weights_preserve_all_previous_outputs(self):
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        raw["assignment_weights"] = {"rating": 0, "activation": 0, "city": 50, "skill": 50}
        names = ["staffing_plan.csv", "sensitivity_analysis.csv", "assignments.csv",
                 "assignment_summary.csv", "risks.csv", "activation_list.csv", "activation_messages.txt"]
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            config = directory / "invalid_config.json"
            config.write_text(json.dumps(raw), encoding="utf-8")
            output = directory / "outputs"
            output.mkdir()
            for name in names:
                (output / name).write_text("previous result", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "不能同时为 0"):
                run_all(ROOT / "data/events.csv", ROOT / "data/photographers.csv", config, output)
            for name in names:
                self.assertEqual((output / name).read_text(encoding="utf-8"), "previous result")


if __name__ == "__main__":
    unittest.main()
