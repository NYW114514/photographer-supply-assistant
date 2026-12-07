"""Check the demo's input files using the Python standard library."""

import csv
import json
from collections import Counter
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parent
CITIES = {"广州", "深圳", "珠海"}
EVENT_FIELDS = [
    "event_id", "city", "event_date", "participants", "course_km",
    "time_window_hours", "night_race", "difficulty",
]
PHOTOGRAPHER_FIELDS = [
    "photographer_id", "home_city", "price_per_event", "rating",
    "last_active_days", "skill_tags", "available",
]


def read_rows(filename, expected_fields):
    with (ROOT / "data" / filename).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != expected_fields:
            raise ValueError(f"{filename}: 字段与约定不一致")
        rows = list(reader)
    if not rows:
        raise ValueError(f"{filename}: 没有数据")
    for number, row in enumerate(rows, start=2):
        if None in row or any(value is None or not value.strip() for value in row.values()):
            raise ValueError(f"{filename} 第 {number} 行: 字段缺失或数量不正确")
    id_field = expected_fields[0]
    if len({row[id_field] for row in rows}) != len(rows):
        raise ValueError(f"{filename}: ID 重复")
    return rows


def require(condition, message):
    if not condition:
        raise ValueError(message)


def main():
    events = read_rows("events.csv", EVENT_FIELDS)
    photographers = read_rows("photographers.csv", PHOTOGRAPHER_FIELDS)
    with (ROOT / "config.json").open(encoding="utf-8") as handle:
        config = json.load(handle)

    require(len(events) >= 6, "赛事数据至少需要 6 行")
    require(len(photographers) >= 12, "摄影师数据至少需要 12 行")
    for event in events:
        label = event["event_id"]
        date.fromisoformat(event["event_date"])
        require(event["city"] in CITIES, f"{label}: 城市不正确")
        require(int(event["participants"]) > 0, f"{label}: 人数须为正整数")
        require(float(event["course_km"]) > 0, f"{label}: 距离须大于 0")
        require(float(event["time_window_hours"]) > 0, f"{label}: 时长须大于 0")
        require(event["night_race"] in {"yes", "no"}, f"{label}: 夜跑须填 yes/no")
        require(1 <= int(event["difficulty"]) <= 5, f"{label}: 难度须为 1–5")

    for person in photographers:
        label = person["photographer_id"]
        require(person["home_city"] in CITIES, f"{label}: 城市不正确")
        require(float(person["price_per_event"]) > 0, f"{label}: 报价须大于 0")
        require(1 <= float(person["rating"]) <= 5, f"{label}: 评分须为 1–5")
        require(int(person["last_active_days"]) >= 0, f"{label}: 活跃天数不得为负")
        require(person["available"] in {"yes", "no"}, f"{label}: 接单状态须填 yes/no")
        require(all(tag.strip() for tag in person["skill_tags"].split(";")), f"{label}: 技能标签为空")

    require(0 < config["coverage_target"] <= 1, "覆盖率目标须在 0–1 之间")
    require(config["photos_per_covered_user"] > 0, "人均照片目标须大于 0")
    require(0 < config["usable_rate_target"] <= 1, "可用率目标须在 0–1 之间")
    require(config["raw_photos_per_hour"] > 0, "每小时拍摄量须大于 0")
    require(0 < config["daylight_usable_rate"] <= 1, "白天可用率须在 0–1 之间")
    require(0 <= config["night_usable_rate_penalty"] < config["daylight_usable_rate"], "夜跑扣减不正确")
    require(config["full_marathon_course_km_min"] > 0, "全马分类阈值须大于 0")
    require(config["full_marathon_factor"] >= 1, "全马系数不得小于 1")
    require(config["budget_per_photographer"] > 0, "每人预算基准须大于 0")
    require(1 <= config["risk_rating_threshold"] <= 5, "评分阈值须为 1–5")
    require(1 <= config["high_difficulty_threshold"] <= 5, "难度阈值须为 1–5")
    date.fromisoformat(config["demo_as_of_date"])

    city_counts = Counter(person["home_city"] for person in photographers)
    available = [person for person in photographers if person["available"] == "yes"]
    low_rated = [person for person in photographers if float(person["rating"]) < config["risk_rating_threshold"]]
    night_ready = [person for person in available
                   if "夜拍" in person["skill_tags"].split(";")
                   and float(person["rating"]) >= config["risk_rating_threshold"]]
    print("输入检查通过")
    print(f"赛事：{len(events)} 场；摄影师：{len(photographers)} 人")
    print("城市分布：" + "、".join(f"{city} {city_counts[city]} 人" for city in ["广州", "深圳", "珠海"]))
    print(f"可接单：{len(available)} 人；评分低于 {config['risk_rating_threshold']}：{len(low_rated)} 人")
    print(f"可接单且评分达标的夜拍摄影师：{len(night_ready)} 人")
    print(f"演示基准日：{config['demo_as_of_date']}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(f"输入检查失败：{exc}") from exc
