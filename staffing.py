"""Estimate event staffing and compare usable-photo-rate scenarios."""

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path


ROOT = Path(__file__).resolve().parent
EVENT_FIELDS = [
    "event_id", "city", "event_date", "participants", "course_km",
    "time_window_hours", "night_race", "difficulty",
]


@dataclass(frozen=True)
class Event:
    event_id: str
    city: str
    event_date: str
    participants: int
    course_km: Decimal
    time_window_hours: Decimal
    night_race: bool
    difficulty: int


@dataclass(frozen=True)
class ModelConfig:
    coverage_target: Decimal
    photos_per_covered_user: Decimal
    usable_rate_target: Decimal
    raw_photos_per_hour: Decimal
    daylight_usable_rate: Decimal
    night_usable_rate_penalty: Decimal
    full_marathon_course_km_min: Decimal
    full_marathon_factor: Decimal
    budget_per_photographer: Decimal


def number(value, label, minimum=None, maximum=None, allow_minimum=False):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label}：须为有效数字") from exc
    if not result.is_finite():
        raise ValueError(f"{label}：不能是 NaN 或无穷大")
    if minimum is not None:
        invalid = result < minimum if allow_minimum else result <= minimum
        if invalid:
            operator = "大于等于" if allow_minimum else "大于"
            raise ValueError(f"{label}：须{operator} {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{label}：不得大于 {maximum}")
    return result


def whole_number(value, label, minimum, maximum=None):
    result = number(value, label, minimum, maximum, allow_minimum=True)
    if result != result.to_integral_value():
        raise ValueError(f"{label}：须为整数")
    return int(result)


def load_config(path):
    with Path(path).open(encoding="utf-8-sig") as handle:
        raw = json.load(handle, parse_float=Decimal)
    if not isinstance(raw, dict):
        raise ValueError("配置文件须为 JSON 对象")
    keys = list(ModelConfig.__dataclass_fields__)
    missing = [key for key in keys if key not in raw]
    if missing:
        raise ValueError("配置缺少参数：" + ", ".join(missing))
    values = {key: number(raw[key], key, 0) for key in keys if key != "night_usable_rate_penalty"}
    values["night_usable_rate_penalty"] = number(
        raw["night_usable_rate_penalty"], "night_usable_rate_penalty", 0, allow_minimum=True,
    )
    for key in ["coverage_target", "usable_rate_target", "daylight_usable_rate"]:
        if values[key] > 1:
            raise ValueError(f"{key}：比例应在 0–1 之间，例如 70% 填 0.70")
    if values["full_marathon_factor"] < 1:
        raise ValueError("full_marathon_factor：不得小于 1")
    if values["night_usable_rate_penalty"] >= values["daylight_usable_rate"]:
        raise ValueError("夜跑扣减后可用率须大于 0")
    if values["budget_per_photographer"] != 700:
        raise ValueError("当前预算基准固定为每名推荐摄影师 700 元，请勿修改业务规则")
    return ModelConfig(**values)


def load_events(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)):
            raise ValueError("赛事表存在重复字段名")
        missing = [field for field in EVENT_FIELDS if field not in headers]
        if missing:
            raise ValueError("赛事表缺少字段：" + ", ".join(missing))
        rows = list(reader)
    if not rows:
        raise ValueError("赛事表没有数据")
    events, seen = [], set()
    for line_number, row in enumerate(rows, start=2):
        prefix = f"赛事表第 {line_number} 行"
        if None in row:
            raise ValueError(f"{prefix}：数据列数超过表头")
        if any(row[field] is None or not row[field].strip() for field in EVENT_FIELDS):
            raise ValueError(f"{prefix}：必填字段为空")
        row = {key: value.strip() if value is not None else value for key, value in row.items()}
        event_id = row["event_id"]
        if event_id in seen:
            raise ValueError(f"{prefix}：赛事 ID 重复（{event_id}）")
        seen.add(event_id)
        event_date = row["event_date"]
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", event_date):
                raise ValueError
            date.fromisoformat(event_date)
        except ValueError as exc:
            raise ValueError(f"{prefix}：日期须为有效的 YYYY-MM-DD") from exc
        night = row["night_race"].lower()
        if night not in {"yes", "no"}:
            raise ValueError(f"{prefix}：night_race 须为 yes/no")
        events.append(Event(
            event_id=event_id, city=row["city"], event_date=event_date,
            participants=whole_number(row["participants"], f"{prefix} participants", 1),
            course_km=number(row["course_km"], f"{prefix} course_km", 0),
            time_window_hours=number(row["time_window_hours"], f"{prefix} time_window_hours", 0),
            night_race=night == "yes",
            difficulty=whole_number(row["difficulty"], f"{prefix} difficulty", 1, 5),
        ))
    return events


def calculate_staffing(event, config, usable_rate_override=None):
    """An override is the final event rate, with no additional night deduction."""
    usable_rate = (config.daylight_usable_rate -
                   (config.night_usable_rate_penalty if event.night_race else 0))
    if usable_rate_override is not None:
        usable_rate = number(usable_rate_override, "情景可用率", 0, 1)
    course_factor = (config.full_marathon_factor
                     if event.course_km >= config.full_marathon_course_km_min else Decimal(1))
    required = event.participants * config.coverage_target * config.photos_per_covered_user
    adjusted_required = required * course_factor
    usable_per_hour = config.raw_photos_per_hour * usable_rate
    capacity = event.time_window_hours * usable_per_hour
    unrounded = adjusted_required / capacity
    recommended = int(unrounded.to_integral_value(rounding=ROUND_CEILING))
    estimated_cost = recommended * config.budget_per_photographer
    quality_risk = usable_rate < config.usable_rate_target
    rate_source = "情景可用率直接替换" if usable_rate_override is not None else (
        "白天可用率扣除夜跑损耗" if event.night_race else "白天可用率")
    return {
        "event_id": event.event_id,
        "city": event.city,
        "event_date": event.event_date,
        "participants": event.participants,
        "recommended_photographers": recommended,
        "estimated_cost": estimated_cost,
        "budget_cap": estimated_cost,
        "time_window_hours": event.time_window_hours,
        "raw_photos_per_hour": config.raw_photos_per_hour,
        "estimated_usable_rate": usable_rate,
        "usable_photos_per_hour": usable_per_hour,
        "course_factor": course_factor,
        "required_usable_photos": required,
        "adjusted_required_usable_photos": adjusted_required,
        "usable_photos_per_photographer": capacity,
        "unrounded_photographers": unrounded.quantize(Decimal("0.0001")),
        "coverage_target": config.coverage_target,
        "photos_per_covered_user": config.photos_per_covered_user,
        "usable_rate_target": config.usable_rate_target,
        "quality_status": "低于可用率目标" if quality_risk else "预计可用率达标",
        "risk_action": "改善照明、匹配夜拍技能或培训复核；增员不能直接提高可用率" if quality_risk else "",
        "calculation_note": (
            f"{required}×{course_factor}÷{capacity}，向上取整为{recommended}人；"
            f"{rate_source}；成本按每人{config.budget_per_photographer}元暂估"
        ),
    }


def build_sensitivity(events, config, baseline_plans):
    reference, downside = Decimal("0.60"), Decimal("0.50")
    rows = []
    for event, baseline in zip(events, baseline_plans):
        plan_60 = calculate_staffing(event, config, reference)
        plan_50 = calculate_staffing(event, config, downside)
        difference = plan_50["recommended_photographers"] - plan_60["recommended_photographers"]
        rows.append({
            "event_id": event.event_id,
            "city": event.city,
            "event_date": event.event_date,
            "baseline_usable_rate": baseline["estimated_usable_rate"],
            "baseline_recommended_photographers": baseline["recommended_photographers"],
            "usable_rate_60": reference,
            "recommended_at_60": plan_60["recommended_photographers"],
            "estimated_cost_at_60": plan_60["estimated_cost"],
            "usable_rate_50": downside,
            "recommended_at_50": plan_50["recommended_photographers"],
            "estimated_cost_at_50": plan_50["estimated_cost"],
            "additional_photographers": difference,
            "additional_estimated_cost": plan_50["estimated_cost"] - plan_60["estimated_cost"],
            "quality_status_at_60": plan_60["quality_status"],
            "quality_status_at_50": plan_50["quality_status"],
            "interpretation": (
                (f"可用率下降后需增加{difference}人" if difference else "向上取整后人数相同，但产能余量减少")
                + "；仅替换当场可用率，其他参数不变。"
                + ("50%低于质量目标，增员补量后仍需改善质量。" if downside < config.usable_rate_target else "")
            ),
        })
    return rows


def write_csv(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run(events_path, config_path, output_dir):
    events = load_events(events_path)
    config = load_config(config_path)
    # Calculate everything before opening output files, so invalid inputs leave them intact.
    plans = [calculate_staffing(event, config) for event in events]
    sensitivity = build_sensitivity(events, config, plans)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / "staffing_plan.csv", plans)
    write_csv(output_dir / "sensitivity_analysis.csv", sensitivity)
    return plans, sensitivity


def main():
    parser = argparse.ArgumentParser(description="赛事需求测算器：推荐人数、预算与可用率敏感性分析")
    parser.add_argument("--events", type=Path, default=ROOT / "data" / "events.csv", help="赛事 CSV 路径")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json", help="参数 JSON 路径")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs", help="结果文件夹（同名输出会更新）")
    args = parser.parse_args()
    try:
        plans, sensitivity = run(args.events, args.config, args.output_dir)
    except (ValueError, TypeError, OSError) as exc:
        parser.exit(1, f"测算失败：{exc}\n")
    print("赛事需求测算完成")
    print("赛事    城市    推荐人数    预计成本（元）    预计可用率")
    for row in plans:
        print(f"{row['event_id']}    {row['city']}    {row['recommended_photographers']:>4}"
              f"        {row['estimated_cost']:>8,.0f}        {row['estimated_usable_rate']:.0%}")
    print(f"合计：{sum(row['recommended_photographers'] for row in plans)} 人次，"
          f"预算暂估 {sum(row['estimated_cost'] for row in plans):,.0f} 元（实际成本待排班）")
    total_60 = sum(row["recommended_at_60"] for row in sensitivity)
    total_50 = sum(row["recommended_at_50"] for row in sensitivity)
    extra_cost = sum(row["additional_estimated_cost"] for row in sensitivity)
    print(f"敏感性分析：可用率 60%→50%，合计 {total_60}→{total_50} 人次，预算增加 {extra_cost:,.0f} 元")
    if any(row["quality_status"] == "低于可用率目标" for row in plans):
        print("风险：部分赛事预计可用率低于目标，见 staffing_plan.csv 的 risk_action。")
    if any(row["quality_status_at_50"] == "低于可用率目标" for row in sensitivity):
        print("风险：50% 情景低于质量目标，增员只能补足数量，仍需改善质量。")
    print(f"结果目录：{args.output_dir.resolve()}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
