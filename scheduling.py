"""Suggest budget-feasible photographer assignments and explain remaining gaps."""

import argparse
import csv
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from staffing import ROOT, calculate_staffing, load_config, load_events, number, whole_number


PERSON_FIELDS = [
    "photographer_id", "home_city", "price_per_event", "rating",
    "last_active_days", "skill_tags", "available",
]
ASSIGNMENT_FIELDS = [
    "event_id", "city", "event_date", "photographer_id", "home_city",
    "estimated_cost", "rating", "last_active_days", "skill_tags", "city_match",
    "activation_opportunity", "rating_points", "activation_points", "city_points",
    "skill_points", "selection_score", "selection_reason",
]
SUMMARY_FIELDS = [
    "event_id", "city", "event_date", "recommended_photographers",
    "assigned_photographers", "shortage", "budget_cap", "assigned_cost",
    "budget_remaining", "eligible_candidate_count", "minimum_full_team_cost",
    "cross_city_count", "new_activation_opportunities", "status", "suggested_action",
]
RISK_FIELDS = ["risk_type", "event_id", "photographer_id", "severity", "detail", "suggested_action"]


@dataclass(frozen=True)
class Photographer:
    photographer_id: str
    home_city: str
    price_per_event: Decimal
    rating: Decimal
    last_active_days: int
    skill_tags: frozenset
    available: bool


@dataclass(frozen=True)
class AssignmentRules:
    risk_rating_threshold: Decimal
    high_difficulty_threshold: int
    activation_inactive_days: int
    activation_days_cap: int
    weights: dict


def read_table(path, required_fields):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)):
            raise ValueError(f"{Path(path).name}：字段名重复")
        missing = [field for field in required_fields if field not in headers]
        if missing:
            raise ValueError(f"{Path(path).name} 缺少字段：{', '.join(missing)}")
        rows = list(reader)
    if not rows:
        raise ValueError(f"{Path(path).name}：没有数据")
    for row in rows:
        if None in row or any(row[field] is None or not row[field].strip() for field in required_fields):
            raise ValueError(f"{Path(path).name}：必填值缺失或数据列数不正确")
    return rows


def load_photographers(path):
    rows, people, seen = read_table(path, PERSON_FIELDS), [], set()
    for row in rows:
        row = {key: value.strip() if value is not None else value for key, value in row.items()}
        person_id = row["photographer_id"]
        if person_id in seen:
            raise ValueError(f"摄影师 ID 重复：{person_id}")
        seen.add(person_id)
        state = row["available"].lower()
        if state not in {"yes", "no"}:
            raise ValueError(f"{person_id}：available 须填 yes/no")
        tags = [tag.strip() for tag in row["skill_tags"].split(";")]
        if not all(tags):
            raise ValueError(f"{person_id}：技能标签为空，标签间请用英文分号")
        people.append(Photographer(
            photographer_id=person_id, home_city=row["home_city"],
            price_per_event=number(row["price_per_event"], f"{person_id} 报价", 0),
            rating=number(row["rating"], f"{person_id} 评分", 1, 5, allow_minimum=True),
            last_active_days=whole_number(row["last_active_days"], f"{person_id} 未接单天数", 0),
            skill_tags=frozenset(tags), available=state == "yes",
        ))
    return sorted(people, key=lambda person: person.photographer_id)


def load_rules(path):
    with Path(path).open(encoding="utf-8-sig") as handle:
        raw = json.load(handle, parse_float=Decimal)
    keys = ["risk_rating_threshold", "high_difficulty_threshold", "activation_inactive_days",
            "activation_days_cap", "assignment_weights"]
    if any(key not in raw for key in keys):
        raise ValueError("配置缺少排班参数，请检查 config.json")
    raw_weights = raw["assignment_weights"]
    if not isinstance(raw_weights, dict) or set(raw_weights) != {"rating", "activation", "city", "skill"}:
        raise ValueError("assignment_weights 须包含 rating、activation、city、skill 四项")
    weights = {key: number(value, f"{key} 权重", 0, allow_minimum=True) for key, value in raw_weights.items()}
    if sum(weights.values()) != 100:
        raise ValueError("排班权重之和须为 100")
    if weights["rating"] + weights["activation"] == 0:
        raise ValueError("评分与激活权重不能同时为 0，请至少保留一项用于激活名单排序")
    inactive_days = whole_number(raw["activation_inactive_days"], "激活天数门槛", 1)
    cap = whole_number(raw["activation_days_cap"], "活跃天数计分上限", inactive_days)
    rules = AssignmentRules(
        risk_rating_threshold=number(raw["risk_rating_threshold"], "风险评分阈值", 1, 5, allow_minimum=True),
        high_difficulty_threshold=whole_number(raw["high_difficulty_threshold"], "高难度阈值", 1, 5),
        activation_inactive_days=inactive_days, activation_days_cap=cap, weights=weights,
    )
    if rules.risk_rating_threshold != Decimal("3.5") or rules.high_difficulty_threshold != 4:
        raise ValueError("当前排班规则禁止评分低于 3.5 的摄影师参与难度不低于 4 的赛事，请勿放宽业务规则")
    return rules


def load_plan(path, events, config):
    required = ["event_id", "recommended_photographers", "budget_cap",
                "estimated_usable_rate", "usable_photos_per_photographer"]
    rows = read_table(path, required)
    indexed = {row["event_id"]: row for row in rows}
    if len(indexed) != len(rows) or set(indexed) != {event.event_id for event in events}:
        raise ValueError("测算表的赛事 ID 重复、缺失或与赛事表不一致，请先重新运行 staffing.py")
    plans = {}
    for event in events:
        stored = indexed[event.event_id]
        current = calculate_staffing(event, config)
        for key in required[1:]:
            if number(stored[key], f"{event.event_id} {key}", 0) != current[key]:
                raise ValueError(f"{event.event_id} 测算表与当前赛事/参数不一致，请先重新运行 staffing.py")
        plans[event.event_id] = current
    return plans


def eligible(person, event, rules):
    return (person.available and "跑步" in person.skill_tags
            and not (event.difficulty >= rules.high_difficulty_threshold
                     and person.rating < rules.risk_rating_threshold)
            and (not event.night_race or "夜拍" in person.skill_tags))


def score_person(person, event, rules, previously_selected):
    activation = (person.last_active_days >= rules.activation_inactive_days
                  and person.photographer_id not in previously_selected)
    weights = rules.weights
    points = {
        "rating_points": person.rating / 5 * weights["rating"],
        "activation_points": (Decimal(min(person.last_active_days, rules.activation_days_cap))
                              / rules.activation_days_cap * weights["activation"] if activation else Decimal(0)),
        "city_points": weights["city"] if person.home_city == event.city else Decimal(0),
        "skill_points": weights["skill"] if ("夜拍" if event.night_race else "冲线") in person.skill_tags else Decimal(0),
    }
    points = {key: value.quantize(Decimal("0.01")) for key, value in points.items()}
    return {**points, "selection_score": sum(points.values()), "activation_opportunity": activation}


def choose_day(events, people, plans, rules, previously_selected):
    """For this date maximize filled slots, then safe ratings, then scores, then save cost."""
    # Scarce event first reduces the search; the same-day combination search still decides all events together.
    ordered = sorted(events, key=lambda event: (sum(eligible(p, event, rules) for p in people), event.event_id))
    index = {person.photographer_id: position for position, person in enumerate(people)}
    options = []
    for event in ordered:
        candidates = [person for person in people if eligible(person, event, rules)]
        plan = plans[event.event_id]
        scores = {p.photographer_id: score_person(p, event, rules, previously_selected) for p in candidates}
        event_options = []
        for size in range(min(plan["recommended_photographers"], len(candidates)), -1, -1):
            for team in combinations(candidates, size):
                cost = sum((person.price_per_event for person in team), Decimal(0))
                if cost > plan["budget_cap"]:
                    continue
                mask = sum(1 << index[p.photographer_id] for p in team)
                objective = (size, sum(p.rating >= rules.risk_rating_threshold for p in team),
                             sum((scores[p.photographer_id]["selection_score"] for p in team), Decimal(0)), -cost)
                event_options.append((mask, objective, team))
            # With one event, a smaller feasible team cannot improve the main objective.
            if len(ordered) == 1 and event_options:
                break
        options.append(event_options)

    @lru_cache(maxsize=None)
    def solve(position, used):
        if position == len(ordered):
            return (0, 0, Decimal(0), Decimal(0)), ()
        best_objective, best_teams = None, None
        for mask, own_objective, team in options[position]:
            if mask & used:
                continue
            rest_objective, rest_teams = solve(position + 1, used | mask)
            objective = tuple(a + b for a, b in zip(own_objective, rest_objective))
            if best_objective is None or objective > best_objective:
                best_objective, best_teams = objective, (team,) + rest_teams
        return best_objective, best_teams

    _, teams = solve(0, 0)
    return {event.event_id: list(team) for event, team in zip(ordered, teams)}


def make_assignment(event, person, rules, previously_selected):
    points = score_person(person, event, rules, previously_selected)
    local = person.home_city == event.city
    reasons = ["可接单", "本地匹配" if local else f"跨城调度：{person.home_city}至{event.city}", f"评分{person.rating}"]
    if points["activation_opportunity"]:
        reasons.append(f"{person.last_active_days}天未接单，本计划首次入选，优先激活")
    else:
        reasons.append(f"距上次接单{person.last_active_days}天，本次按能力和匹配度选择")
    reasons.append("具备夜拍技能" if event.night_race else ("具备跑步与冲线技能" if "冲线" in person.skill_tags else "具备跑步拍摄技能"))
    if person.rating < rules.risk_rating_threshold:
        reasons.append("评分偏低，仅安排低难度赛事并加强交片抽检")
    reasons.append(f"报价{person.price_per_event}元，团队合计在预算内")
    return {
        "event_id": event.event_id, "city": event.city, "event_date": event.event_date,
        "photographer_id": person.photographer_id, "home_city": person.home_city,
        "estimated_cost": person.price_per_event, "rating": person.rating,
        "last_active_days": person.last_active_days, "skill_tags": ";".join(sorted(person.skill_tags)),
        "city_match": "yes" if local else "no",
        **{key: value for key, value in points.items() if key != "activation_opportunity"},
        "activation_opportunity": "yes" if points["activation_opportunity"] else "no",
        "selection_reason": "；".join(reasons),
    }


def build_schedule(events, people, plans, rules):
    assignments, summaries, risks, previously_selected = [], [], [], set()

    def add_risk(kind, event_id, person_id, severity, detail, action):
        risks.append(dict(zip(RISK_FIELDS, [kind, event_id, person_id, severity, detail, action])))

    by_day = defaultdict(list)
    for event in events:
        by_day[event.event_date].append(event)
    for day in sorted(by_day):
        daily_events = sorted(by_day[day], key=lambda event: event.event_id)
        teams = choose_day(daily_events, people, plans, rules, previously_selected)
        used_today = {person.photographer_id for team in teams.values() for person in team}
        for event in daily_events:
            plan, team = plans[event.event_id], teams[event.event_id]
            candidates = [p for p in people if eligible(p, event, rules)]
            rows = [make_assignment(event, person, rules, previously_selected) for person in team]
            assignments.extend(rows)
            cost = sum((person.price_per_event for person in team), Decimal(0))
            shortage = plan["recommended_photographers"] - len(team)
            cheapest = sorted(person.price_per_event for person in candidates)
            minimum_cost = sum(cheapest[:plan["recommended_photographers"]], Decimal(0)) if len(cheapest) >= plan["recommended_photographers"] else ""
            actions = []
            if shortage:
                action = (f"补招至少{shortage}名符合要求且预算内的摄影师"
                          + (f"（含夜拍技能，评分不低于{rules.risk_rating_threshold}）" if event.night_race and event.difficulty >= rules.high_difficulty_threshold else "")
                          + "，优先本地，必要时跨城调度")
                actions.append(action)
                add_risk("SUPPLY_SHORTAGE", event.event_id, "", "需处理",
                         f"推荐{plan['recommended_photographers']}人，安排{len(team)}人，缺{shortage}人；硬约束合格候选{len(candidates)}人", action)
                if minimum_cost != "" and minimum_cost > plan["budget_cap"]:
                    action = "补招报价更低的合格人选或协商报价；确需增加预算时另行调整预算方案"
                    actions.append(action)
                    add_risk("BUDGET_PRESSURE", event.event_id, "", "需处理",
                             f"合格候选中最低满编报价{minimum_cost}元，超过预算{plan['budget_cap']}元", action)
                other_used = used_today - {p.photographer_id for p in team}
                if any(p.photographer_id in other_used for p in candidates):
                    action = "同日赛事共享供给，补招额外可接单人员或调整赛事服务安排"
                    actions.append(action)
                    add_risk("DATE_CONFLICT", event.event_id, "", "需处理", "部分合格候选已安排至同日其他赛事", action)
            cross_city = [p.photographer_id for p in team if p.home_city != event.city]
            if cross_city:
                action = "确认跨城摄影师到岗时间，并核对报价已含约定的差旅费用"
                add_risk("CROSS_CITY", event.event_id, ";".join(cross_city), "待确认", f"跨城安排{len(cross_city)}人", action)
            for person in team:
                if person.rating < rules.risk_rating_threshold:
                    add_risk("LOW_RATING_ASSIGNED", event.event_id, person.photographer_id, "需跟进",
                             f"评分{person.rating}，安排至难度{event.difficulty}赛事", "仅用于低难度点位，交片抽检并安排复训")
            if plan["quality_status"] == "低于可用率目标":
                add_risk("QUALITY_TARGET", event.event_id, "", "需处理",
                         f"预计可用率{plan['estimated_usable_rate']:.0%}低于目标{plan['usable_rate_target']:.0%}", plan["risk_action"])
            summaries.append({
                "event_id": event.event_id, "city": event.city, "event_date": event.event_date,
                "recommended_photographers": plan["recommended_photographers"],
                "assigned_photographers": len(team), "shortage": shortage,
                "budget_cap": plan["budget_cap"], "assigned_cost": cost,
                "budget_remaining": plan["budget_cap"] - cost,
                "eligible_candidate_count": len(candidates), "minimum_full_team_cost": minimum_cost,
                "cross_city_count": len(cross_city),
                "new_activation_opportunities": sum(row["activation_opportunity"] == "yes" for row in rows),
                "status": "供给不足" if shortage else "已满足人数",
                "suggested_action": "；".join(actions) if actions else "确认档期并按点位分工",
            })
        previously_selected.update(used_today)

    for person in people:
        if person.rating < rules.risk_rating_threshold:
            add_risk("LOW_RATING_POOL", "", person.photographer_id, "需跟进",
                     f"供给池评分{person.rating}；不代表已违规分配", f"禁止分配至难度≥{rules.high_difficulty_threshold}的赛事，先培训和作品复核")
    total = {field: "" for field in SUMMARY_FIELDS}
    total["event_id"] = "TOTAL"
    for key in ["recommended_photographers", "assigned_photographers", "shortage", "budget_cap",
                "assigned_cost", "budget_remaining", "cross_city_count", "new_activation_opportunities"]:
        total[key] = sum(row[key] for row in summaries)
    total["status"] = "存在缺口" if total["shortage"] else "全部满足人数"
    total["suggested_action"] = "先处理各场缺口，再确认排班" if total["shortage"] else "逐场确认排班"
    summaries.append(total)
    return assignments, summaries, risks


def verify_schedule(assignments, summaries, events, people, plans, rules):
    """Check actual suggested rows independently of the combination search."""
    event_by_id = {e.event_id: e for e in events}
    people_by_id = {p.photographer_id: p for p in people}
    occupied, actual = set(), defaultdict(list)
    for row in assignments:
        event, person = event_by_id[row["event_id"]], people_by_id[row["photographer_id"]]
        if not eligible(person, event, rules):
            raise ValueError("内部排班检查失败：存在不符合硬约束的人员")
        key = (event.event_date, person.photographer_id)
        if key in occupied:
            raise ValueError("内部排班检查失败：同一摄影师同日重复安排")
        occupied.add(key)
        if row["estimated_cost"] != person.price_per_event:
            raise ValueError("内部排班检查失败：报价不一致")
        actual[event.event_id].append(row)
    for summary in summaries[:-1]:
        rows = actual[summary["event_id"]]
        cost = sum((row["estimated_cost"] for row in rows), Decimal(0))
        plan = plans[summary["event_id"]]
        if (cost > plan["budget_cap"] or len(rows) > plan["recommended_photographers"]
                or summary["assigned_cost"] != cost or summary["assigned_photographers"] != len(rows)
                or summary["shortage"] != plan["recommended_photographers"] - len(rows)):
            raise ValueError("内部排班检查失败：人数、成本或缺口不一致")
    if summaries[-1]["assigned_cost"] != sum((row["estimated_cost"] for row in assignments), Decimal(0)):
        raise ValueError("内部排班检查失败：总成本不一致")


def write_result(path, fields, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def run(events_path, people_path, plan_path, config_path, output_dir):
    events, people = load_events(events_path), load_photographers(people_path)
    config, rules = load_config(config_path), load_rules(config_path)
    plans = load_plan(plan_path, events, config)
    assignments, summaries, risks = build_schedule(events, people, plans, rules)
    verify_schedule(assignments, summaries, events, people, plans, rules)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    write_result(output_dir / "assignments.csv", ASSIGNMENT_FIELDS, assignments)
    write_result(output_dir / "assignment_summary.csv", SUMMARY_FIELDS, summaries)
    write_result(output_dir / "risks.csv", RISK_FIELDS, risks)
    return assignments, summaries, risks


def main():
    parser = argparse.ArgumentParser(description="生成摄影师排班建议、逐场成本与风险提示")
    parser.add_argument("--events", type=Path, default=ROOT / "data" / "events.csv")
    parser.add_argument("--photographers", type=Path, default=ROOT / "data" / "photographers.csv")
    parser.add_argument("--staffing-plan", type=Path, default=ROOT / "outputs" / "staffing_plan.csv")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs")
    args = parser.parse_args()
    try:
        assignments, summaries, risks = run(args.events, args.photographers, args.staffing_plan, args.config, args.output_dir)
    except (ValueError, TypeError, OSError) as exc:
        parser.exit(1, f"排班失败：{exc}\n")
    print("自动排班建议已生成（待摄影师确认）")
    print("赛事    推荐人数    已安排    缺口    排班成本（元）    预算上限（元）")
    for row in summaries:
        print(f"{row['event_id']:<6}  {row['recommended_photographers']:>4}        "
              f"{row['assigned_photographers']:>4}    {row['shortage']:>4}    "
              f"{row['assigned_cost']:>10,.0f}        {row['budget_cap']:>10,.0f}")
    print(f"共涉及 {len({row['photographer_id'] for row in assignments})} 名摄影师，"
          f"{summaries[-1]['new_activation_opportunities']} 名较久未接单者首次获得建议安排。")
    print(f"风险与待确认事项 {len(risks)} 条，见 risks.csv。")
    print(f"结果目录：{args.output_dir.resolve()}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
