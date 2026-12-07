"""Create a weekly outreach shortlist and grounded, ready-to-copy message drafts."""

import argparse
import json
import re
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from scheduling import eligible, load_photographers, load_rules, score_person, write_result
from staffing import ROOT, calculate_staffing, load_config, load_events


TOP_N = 10
ACTIVATION_FIELDS = [
    "priority_rank", "photographer_id", "home_city", "rating", "last_active_days",
    "priority_score", "rating_points", "activation_points", "data_as_of_date",
    "campaign_as_of_date", "week_start", "week_end", "primary_event_id", "event_city",
    "event_date", "available_event_ids", "available_events", "estimated_pay_min",
    "estimated_pay_max", "registered_quote", "priority_reason", "outreach_message",
]


def parse_date(value, label):
    try:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} 须为有效的 YYYY-MM-DD") from exc


def input_snapshot_date(config_path):
    with Path(config_path).open(encoding="utf-8-sig") as handle:
        raw = json.load(handle)
    return parse_date(raw.get("demo_as_of_date"), "demo_as_of_date")


def money(value):
    return format(value, "f").rstrip("0").rstrip(".") if value % 1 else str(int(value))


def event_pools(events, people, model, rules):
    """A quote must fit a full team when enough safe candidates exist; otherwise fit the event cap."""
    pools = {}
    for event in events:
        plan = calculate_staffing(event, model)
        candidates = [p for p in people if p.rating >= rules.risk_rating_threshold
                      and eligible(p, event, rules) and p.price_per_event <= plan["budget_cap"]]
        needed = plan["recommended_photographers"]
        feasible = []
        for person in candidates:
            others = sorted(p.price_per_event for p in candidates if p.photographer_id != person.photographer_id)
            if len(candidates) < needed or person.price_per_event + sum(others[:needed - 1], Decimal(0)) <= plan["budget_cap"]:
                feasible.append(person)
        pools[event.event_id] = feasible
    return pools


def compose_message(person, event, low, high, week_start, week_end):
    city_note = (f"您需从{person.home_city}前往{event.city}，报名时请一并确认到岗和差旅安排。"
                 if person.home_city != event.city else "")
    return (
        f"【模拟赛事邀约】{person.photographer_id}老师，您好！"
        f"本周（{week_start.isoformat()}至{week_end.isoformat()}）可报名的路跑拍摄任务是"
        f"{event.event_id}，{event.city}，{event.event_date}，主要拍摄窗口{money(event.time_window_hours)}小时。"
        f"本场岗位预估报酬区间为{money(low)}–{money(high)}元/场，"
        f"按您登记的{money(person.price_per_event)}元/场报价测算（含约定差旅费用），"
        "具体以双方确认的任务单为准。"
        f"{city_note}如有意向，请直接回复“报名 {event.event_id} {person.photographer_id} {event.event_date}”，"
        "并告知可接单时间，运营核对档期和岗位后确认排班。"
        "如本周不便，也欢迎告诉我们方便接拍的时间。谢谢！"
    )


def build_activation(events, people, model, rules, snapshot_date, as_of=None):
    as_of = as_of or snapshot_date
    week_start = as_of - timedelta(days=as_of.weekday())
    week_end = week_start + timedelta(days=6)
    # Past races earlier in this week cannot be advertised as available.
    week_events = [event for event in events if as_of <= date.fromisoformat(event.event_date) <= week_end]
    week_events.sort(key=lambda event: (event.event_date, event.event_id))
    summary = {
        "data_as_of_date": snapshot_date.isoformat(), "campaign_as_of_date": as_of.isoformat(),
        "week_start": week_start.isoformat(), "week_end": week_end.isoformat(),
        "available_event_count": len(week_events), "shortlisted_count": 0,
        "status": "", "snapshot_note": "未接单天数按输入快照，不根据建议排班推断实际接单",
    }
    if as_of != snapshot_date:
        summary["snapshot_note"] += "；本次演示周与供给快照日期不同，实际使用需更新供给数据"
    if not week_events:
        summary["status"] = "本周剩余日期没有可报名的输入赛事，不生成邀约话术"
        return [], summary
    priority_weight = rules.weights["rating"] + rules.weights["activation"]
    if not priority_weight:
        raise ValueError("激活排序的评分与激活权重不能同时为 0")
    pools = event_pools(week_events, people, model, rules)
    matches = {p.photographer_id: [e for e in week_events if p in pools[e.event_id]] for p in people}
    candidates = []
    for person in people:
        matching = matches[person.photographer_id]
        if person.last_active_days < rules.activation_inactive_days or not matching:
            continue
        matching.sort(key=lambda event: (person.home_city != event.city, event.event_date, event.event_id))
        primary = matching[0]
        points = score_person(person, primary, rules, set())
        priority = ((points["rating_points"] + points["activation_points"]) / priority_weight * 100).quantize(Decimal("0.01"))
        pool_prices = [p.price_per_event for p in pools[primary.event_id]]
        low, high = min(pool_prices), max(pool_prices)
        reason = (f"{person.last_active_days}天未接单，评分{person.rating}，本周有符合技能和预算要求的赛事；"
                  + ("优先推荐本地任务" if person.home_city == primary.city else "可考虑跨城任务，需确认到岗"))
        candidates.append({
            "photographer_id": person.photographer_id, "home_city": person.home_city,
            "rating": person.rating, "last_active_days": person.last_active_days,
            "priority_score": priority, "rating_points": points["rating_points"],
            "activation_points": points["activation_points"],
            "data_as_of_date": snapshot_date.isoformat(), "campaign_as_of_date": as_of.isoformat(),
            "week_start": week_start.isoformat(), "week_end": week_end.isoformat(),
            "primary_event_id": primary.event_id, "event_city": primary.city, "event_date": primary.event_date,
            "available_event_ids": ";".join(event.event_id for event in matching),
            "available_events": "；".join(f"{e.event_id} {e.city} {e.event_date}" for e in matching),
            "estimated_pay_min": low, "estimated_pay_max": high, "registered_quote": person.price_per_event,
            "priority_reason": reason,
            "outreach_message": compose_message(person, primary, low, high, week_start, week_end),
        })
    candidates.sort(key=lambda row: (-row["priority_score"], -row["last_active_days"], -row["rating"], row["photographer_id"]))
    rows = [{"priority_rank": rank, **row} for rank, row in enumerate(candidates[:TOP_N], start=1)]
    summary["shortlisted_count"] = len(rows)
    summary["status"] = ("已生成优先联系名单；报名意向不等于确认排班或完成激活" if rows
                         else "本周有赛事，但没有同时符合未接单天数、评分、档期、技能与预算条件的候选，不生成邀约话术")
    return rows, summary


def verify_activation(rows, events, people, model, rules, summary):
    """Check each message's source facts and campaign-date boundaries."""
    by_event, by_person = {e.event_id: e for e in events}, {p.photographer_id: p for p in people}
    campaign = date.fromisoformat(summary["campaign_as_of_date"])
    week_end = date.fromisoformat(summary["week_end"])
    if len(rows) > TOP_N or len({row["photographer_id"] for row in rows}) != len(rows):
        raise ValueError("激活清单检查失败：重复人员或超过 Top 10")
    week_events = [e for e in events if campaign <= date.fromisoformat(e.event_date) <= week_end]
    pools = event_pools(week_events, people, model, rules)
    for rank, row in enumerate(rows, start=1):
        person, event = by_person[row["photographer_id"]], by_event[row["primary_event_id"]]
        if (row["priority_rank"] != rank or person not in pools.get(event.event_id, [])
                or person.last_active_days < rules.activation_inactive_days):
            raise ValueError("激活清单检查失败：候选或赛事不符合条件")
        prices = [p.price_per_event for p in pools[event.event_id]]
        if (row["registered_quote"] != person.price_per_event or row["estimated_pay_min"] != min(prices)
                or row["estimated_pay_max"] != max(prices)):
            raise ValueError("激活清单检查失败：报酬不是来自输入报价")
        message = row["outreach_message"]
        for fact in [event.event_id, event.city, event.event_date,
                     f"{money(row['estimated_pay_min'])}–{money(row['estimated_pay_max'])}元/场",
                     f"{money(person.price_per_event)}元/场报价", "直接回复", "核对档期和岗位后确认排班"]:
            if fact not in message:
                raise ValueError("激活话术检查失败：缺少赛事、报酬或报名信息")


def write_messages(path, rows, summary):
    lines = [
        "本周优先激活名单与邀约话术（模拟数据）",
        f"供给快照日期：{summary['data_as_of_date']}；演示日期：{summary['campaign_as_of_date']}",
        f"演示周：{summary['week_start']} 至 {summary['week_end']}",
        summary["snapshot_note"], summary["status"],
        "名单为待联系候选，不代表新增岗位或已确认排班；回复报名为 Demo 设定的收集方式。", "",
    ]
    for row in rows:
        lines.extend([
            f"{row['priority_rank']}. {row['photographer_id']}（{row['home_city']}，优先级 {row['priority_score']}）",
            f"联系理由：{row['priority_reason']}", row["outreach_message"], "",
        ])
    Path(path).write_text("\n".join(lines), encoding="utf-8-sig")


def run(events_path, people_path, config_path, output_dir, as_of=None):
    model, rules = load_config(config_path), load_rules(config_path)
    snapshot_date = input_snapshot_date(config_path)
    campaign = parse_date(as_of, "--as-of") if as_of is not None else snapshot_date
    events, people = load_events(events_path), load_photographers(people_path)
    rows, summary = build_activation(events, people, model, rules, snapshot_date, campaign)
    verify_activation(rows, events, people, model, rules, summary)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    write_result(output_dir / "activation_list.csv", ACTIVATION_FIELDS, rows)
    write_messages(output_dir / "activation_messages.txt", rows, summary)
    return rows, summary


def main():
    parser = argparse.ArgumentParser(description="生成本周优先激活 Top 10 与有来源的邀约话术")
    parser.add_argument("--events", type=Path, default=ROOT / "data" / "events.csv")
    parser.add_argument("--photographers", type=Path, default=ROOT / "data" / "photographers.csv")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs")
    parser.add_argument("--as-of", help="模拟演示日期，默认读取 config.json 的 demo_as_of_date")
    args = parser.parse_args()
    try:
        rows, summary = run(args.events, args.photographers, args.config, args.output_dir, args.as_of)
    except (ValueError, TypeError, OSError) as exc:
        parser.exit(1, f"激活清单生成失败：{exc}\n")
    print(f"模拟演示周：{summary['week_start']} 至 {summary['week_end']}")
    print(f"本周剩余可报名赛事：{summary['available_event_count']} 场；优先联系名单：{len(rows)} 人")
    print(summary["status"])
    for row in rows:
        print(f"{row['priority_rank']:>2}. {row['photographer_id']} {row['home_city']}，"
              f"未接单{row['last_active_days']}天，评分{row['rating']}，"
              f"优先级{row['priority_score']}，推荐{row['primary_event_id']}")
    print(f"结果目录：{args.output_dir.resolve()}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
