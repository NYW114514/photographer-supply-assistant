"""Run staffing, scheduling, risks and weekly outreach with one command."""

import argparse
import sys
from pathlib import Path

import activation
import scheduling
import staffing


def run_all(events_path, people_path, config_path, output_dir, as_of=None):
    # Validate all independent inputs before producing any result files.
    staffing.load_events(events_path)
    staffing.load_config(config_path)
    scheduling.load_photographers(people_path)
    scheduling.load_rules(config_path)
    activation.input_snapshot_date(config_path)
    if as_of is not None:
        activation.parse_date(as_of, "--as-of")
    plans, sensitivity = staffing.run(events_path, config_path, output_dir)
    assignments, summaries, risks = scheduling.run(
        events_path, people_path, Path(output_dir) / "staffing_plan.csv", config_path, output_dir,
    )
    shortlist, campaign = activation.run(events_path, people_path, config_path, output_dir, as_of)
    return {"staffing": plans, "sensitivity": sensitivity, "assignments": assignments,
            "assignment_summary": summaries, "risks": risks, "activation": shortlist, "campaign": campaign}


def main():
    parser = argparse.ArgumentParser(description="一键生成赛事需求、排班、风险清单和本周激活话术")
    parser.add_argument("--events", type=Path, default=staffing.ROOT / "data" / "events.csv")
    parser.add_argument("--photographers", type=Path, default=staffing.ROOT / "data" / "photographers.csv")
    parser.add_argument("--config", type=Path, default=staffing.ROOT / "config.json")
    parser.add_argument("--output-dir", type=Path, default=staffing.ROOT / "outputs")
    parser.add_argument("--as-of", help="模拟演示日期，默认读取配置")
    args = parser.parse_args()
    try:
        result = run_all(args.events, args.photographers, args.config, args.output_dir, args.as_of)
    except (ValueError, TypeError, OSError) as exc:
        parser.exit(1, f"Demo 运行失败：{exc}\n")
    total, campaign = result["assignment_summary"][-1], result["campaign"]
    print("摄影师供给策略 Demo 运行完成（模拟数据）")
    print(f"需求：{total['recommended_photographers']} 人次；建议安排：{total['assigned_photographers']} 人次；缺口：{total['shortage']} 人次")
    print(f"按报价成本：{total['assigned_cost']:,.0f} 元；预算上限合计：{total['budget_cap']:,.0f} 元")
    print(f"排班风险与待确认事项：{len(result['risks'])} 条")
    print(f"演示周：{campaign['week_start']} 至 {campaign['week_end']}；优先联系：{len(result['activation'])} 人")
    print(campaign["status"])
    print(f"已生成 6 张 CSV 和 1 份话术文本：{args.output_dir.resolve()}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
