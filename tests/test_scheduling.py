"""Business-rule checks for assignment choices, costs and scarce supply."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from scheduling import (ROOT, Photographer, build_schedule, eligible,
                        load_photographers, load_rules, run, score_person, verify_schedule)
from staffing import calculate_staffing, load_config, load_events, run as run_staffing


def photographer(person_id, price=600, rating="4.5", inactive=90, city="广州", night=False, available=True):
    return Photographer(person_id, city, Decimal(str(price)), Decimal(str(rating)), inactive,
                        frozenset({"跑步", "冲线", "夜拍"} if night else {"跑步", "冲线"}), available)


class SchedulingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(ROOT / "config.json")
        cls.rules = load_rules(ROOT / "config.json")
        cls.events = load_events(ROOT / "data" / "events.csv")

    def small_event(self, event_id="T1", day="2026-09-06", night=False, difficulty=3):
        return replace(self.events[0], event_id=event_id, event_date=day, course_km=Decimal(21),
                       participants=100, night_race=night, difficulty=difficulty)

    def plans(self, events, needed=1):
        plans = {e.event_id: calculate_staffing(e, self.config) for e in events}
        for plan in plans.values():
            plan["recommended_photographers"] = needed
            plan["budget_cap"] = Decimal(700 * needed)
        return plans

    def schedule(self, events, people, needed=1):
        plans = self.plans(events, needed)
        result = build_schedule(events, people, plans, self.rules)
        verify_schedule(result[0], result[1], events, people, plans, self.rules)
        return result

    def test_default_data_respects_constraints_and_reconciles(self):
        people = load_photographers(ROOT / "data" / "photographers.csv")
        plans = {event.event_id: calculate_staffing(event, self.config) for event in self.events}
        rows, summaries, risks = build_schedule(self.events, people, plans, self.rules)
        verify_schedule(rows, summaries, self.events, people, plans, self.rules)
        self.assertEqual([row["assigned_photographers"] for row in summaries[:-1]], [3, 3, 2, 3, 3, 2])
        self.assertEqual(summaries[-1]["shortage"], 2)
        self.assertEqual(summaries[-1]["assigned_photographers"], 16)
        self.assertTrue(all(row["assigned_cost"] <= row["budget_cap"] for row in summaries))
        self.assertEqual(sum(row["estimated_cost"] for row in rows), summaries[-1]["assigned_cost"])
        self.assertFalse({"P004", "P005", "P010", "P011", "P018"} & {row["photographer_id"] for row in rows})
        night_ids = {row["photographer_id"] for row in rows if row["event_id"] == "E006"}
        self.assertEqual(night_ids, {"P002", "P008"})
        self.assertTrue(any(row["risk_type"] == "SUPPLY_SHORTAGE" and row["event_id"] == "E006" for row in risks))
        self.assertEqual({row["photographer_id"] for row in risks if row["risk_type"] == "LOW_RATING_POOL"}, {"P004", "P010"})
        self.assertTrue(all(row["selection_reason"] for row in rows))

    def test_rating_boundary_and_night_skill(self):
        high = self.small_event(difficulty=4)
        self.assertTrue(eligible(photographer("OK", rating="3.5"), high, self.rules))
        self.assertFalse(eligible(photographer("LOW", rating="3.49"), high, self.rules))
        self.assertFalse(eligible(photographer("BUSY", available=False), high, self.rules))
        night = replace(high, night_race=True)
        self.assertFalse(eligible(photographer("DAY"), night, self.rules))
        self.assertTrue(eligible(photographer("NIGHT", night=True), night, self.rules))

    def test_low_rated_people_can_only_help_easy_events(self):
        person = photographer("LOW", rating="3.4")
        rows, _, risks = self.schedule([self.small_event()], [person])
        self.assertEqual(len(rows), 1)
        self.assertTrue(any(row["risk_type"] == "LOW_RATING_ASSIGNED" for row in risks))
        rows, summaries, _ = self.schedule([self.small_event(difficulty=4)], [person])
        self.assertEqual(rows, [])
        self.assertEqual(summaries[-1]["shortage"], 1)

    def test_safe_ratings_preferred_before_activation_score(self):
        people = [photographer("SAFE", rating="3.5", inactive=0), photographer("LOW", rating="3.4", inactive=180)]
        rows, _, _ = self.schedule([self.small_event()], people)
        self.assertEqual(rows[0]["photographer_id"], "SAFE")

    def test_budget_choice_avoids_greedy_understaffing(self):
        people = [photographer("EXPENSIVE", 1000, "5.0", 180),
                  photographer("B", 700, "4.0", 60), photographer("C", 700, "4.0", 60)]
        rows, summaries, _ = self.schedule([self.small_event()], people, needed=2)
        self.assertEqual({row["photographer_id"] for row in rows}, {"B", "C"})
        self.assertEqual(summaries[0]["assigned_cost"], 1400)
        self.assertEqual(summaries[0]["budget_remaining"], 0)

    def test_budget_pressure_exposed_without_overspending(self):
        rows, summaries, risks = self.schedule([self.small_event()], [photographer("A", "700.01")])
        self.assertEqual(rows, [])
        self.assertEqual(summaries[0]["assigned_cost"], 0)
        self.assertEqual(summaries[0]["minimum_full_team_cost"], Decimal("700.01"))
        self.assertTrue(any(row["risk_type"] == "BUDGET_PRESSURE" for row in risks))

    def test_same_day_search_preserves_scarce_night_skill(self):
        events = [self.small_event("DAY"), self.small_event("NIGHT", night=True)]
        people = [photographer("N", rating="5.0", inactive=180, night=True),
                  photographer("D", rating="4.0", inactive=30)]
        rows, summaries, _ = self.schedule(events, people)
        self.assertEqual(summaries[-1]["shortage"], 0)
        self.assertEqual({row["event_id"]: row["photographer_id"] for row in rows}, {"DAY": "D", "NIGHT": "N"})

    def test_same_day_shortage_has_no_double_booking(self):
        events = [self.small_event("A"), self.small_event("B")]
        rows, summaries, risks = self.schedule(events, [photographer("ONE")])
        self.assertEqual(len(rows), 1)
        self.assertEqual(summaries[-1]["shortage"], 1)
        self.assertTrue(any(row["risk_type"] == "DATE_CONFLICT" for row in risks))

    def test_activation_bonus_only_applies_to_first_suggestion(self):
        events = [self.small_event("A"), self.small_event("B", day="2026-09-13")]
        people = [photographer("P1", inactive=100), photographer("P2", inactive=90)]
        rows, summaries, _ = self.schedule(events, people)
        self.assertEqual([row["photographer_id"] for row in rows], ["P1", "P2"])
        self.assertEqual(summaries[-1]["new_activation_opportunities"], 2)
        self.assertEqual([person.last_active_days for person in people], [100, 90])
        self.assertEqual(score_person(people[0], events[1], self.rules, {"P1"})["activation_points"], 0)

    def test_no_eligible_people_still_writes_headers_and_gaps(self):
        rows, summaries, _ = self.schedule([self.small_event()], [photographer("BUSY", available=False)])
        self.assertEqual(rows, [])
        self.assertEqual(summaries[-1]["assigned_cost"], 0)
        self.assertEqual(summaries[-1]["shortage"], 1)

    def test_stale_plan_rejected_and_previous_output_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "plan.csv"
            run_staffing(ROOT / "data" / "events.csv", ROOT / "config.json", root)
            with (root / "staffing_plan.csv").open(encoding="utf-8-sig", newline="") as handle:
                plans = list(csv.DictReader(handle))
            plans[0]["budget_cap"] = "9999"
            with source.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(plans[0]))
                writer.writeheader()
                writer.writerows(plans)
            sentinel = root / "assignments.csv"
            sentinel.write_text("previous result", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "重新运行 staffing.py"):
                run(ROOT / "data" / "events.csv", ROOT / "data" / "photographers.csv", source,
                    ROOT / "config.json", root)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "previous result")

    def test_invalid_photographer_data_rejected(self):
        with (ROOT / "data" / "photographers.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for field, value in [("rating", "NaN"), ("price_per_event", "-1"),
                             ("last_active_days", "1.5"), ("available", "maybe"), ("skill_tags", "跑步;;夜拍")]:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "people.csv"
                with path.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerow({**rows[0], field: value})
                with self.assertRaises(ValueError):
                    load_photographers(path)

    def test_duplicate_ids_and_invalid_weights_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            text = (ROOT / "data" / "photographers.csv").read_text(encoding="utf-8-sig")
            path = root / "people.csv"
            path.write_text(text.replace("P002", "P001"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ID 重复"):
                load_photographers(path)
            raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
            raw["assignment_weights"]["rating"] = 1
            config_path = root / "config.json"
            config_path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "之和"):
                load_rules(config_path)

    def test_task_rating_rule_cannot_be_loosened_in_config(self):
        original = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        for key, value in [("risk_rating_threshold", 3), ("high_difficulty_threshold", 5)]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "config.json"
                path.write_text(json.dumps({**original, key: value}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "当前排班规则"):
                    load_rules(path)

    def test_cli_saved_results_and_cost_totals(self):
        with tempfile.TemporaryDirectory() as temp:
            run_staffing(ROOT / "data" / "events.csv", ROOT / "config.json", temp)
            result = subprocess.run(
                [sys.executable, "-X", "utf8", str(ROOT / "scheduling.py"),
                 "--staffing-plan", str(Path(temp) / "staffing_plan.csv"), "--output-dir", temp],
                cwd=temp, capture_output=True, encoding="utf-8", check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            tables = {}
            for filename, count in [("assignments.csv", 16), ("assignment_summary.csv", 7)]:
                path = Path(temp) / filename
                self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
                with path.open(encoding="utf-8-sig", newline="") as handle:
                    tables[filename] = list(csv.DictReader(handle))
                self.assertEqual(len(tables[filename]), count)
            total = tables["assignment_summary.csv"][-1]
            self.assertEqual(total["event_id"], "TOTAL")
            cost = sum(Decimal(row["estimated_cost"]) for row in tables["assignments.csv"])
            self.assertEqual(cost, Decimal(total["assigned_cost"]))
            self.assertEqual(total["shortage"], "2")


if __name__ == "__main__":
    unittest.main()
