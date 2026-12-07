"""Local Streamlit interface for table import, editing, analysis and downloads."""

import hashlib
import io
import json
import math
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st

from demo import run_all
from scheduling import eligible, load_photographers, load_rules
from staffing import ROOT, calculate_staffing, load_config, load_events
from table_import import (HELP, LABELS, TableImportError, csv_bytes, excel_sheets,
                          fields_for, normalize_rows, parse_text, parse_upload)


st.set_page_config(page_title="赛事摄影师供给助手", layout="wide", initial_sidebar_state="collapsed")
st.markdown("<style>[data-testid=stAppDeployButton],[data-testid=stMainMenu]{display:none}.stApp{font-size:16px}h1{font-size:clamp(1.65rem,3vw,2.5rem)!important;letter-spacing:-.03em}div[data-testid=stMetric]{border:1px solid #dbe3ed;border-radius:12px;padding:16px}div[data-testid=stMetricLabel]{font-size:16px}</style>", unsafe_allow_html=True)
st.title("赛事摄影师供给助手")
st.caption("赛前测算需要多少人，在预算和档期限制下生成排班，及时发现人员缺口。")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def input_panel(kind, title):
    mode = st.radio(f"{title}输入方式", ["上传文件", "粘贴表格", "示例数据"], horizontal=True, key=f"mode_{kind}")
    payload, filename, sheet = None, "", 0
    if mode == "示例数据":
        filename = f"{kind}.csv"
        payload = (ROOT / "data" / filename).read_bytes()
    elif mode == "上传文件":
        uploaded = st.file_uploader(f"上传{title}", type=["xlsx", "xls", "xlsm", "csv", "tsv", "txt"], key=f"upload_{kind}")
        st.caption("支持 Excel、CSV 和 TSV，最大 5 MB。Excel 可选择工作表。")
        if uploaded is None:
            return None, False
        payload, filename = uploaded.getvalue(), uploaded.name
        if Path(filename).suffix.lower() in {".xlsx", ".xls", ".xlsm"}:
            try:
                sheets = excel_sheets(payload, filename)
                preferred = next((i for i, name in enumerate(sheets) if ("赛事" if kind == "events" else "摄影") in name), 0)
                sheet = st.selectbox("选择工作表", sheets, index=preferred, key=f"sheet_{kind}_{hashlib.sha256(payload).hexdigest()[:12]}")
            except TableImportError as exc:
                st.error(str(exc))
                return None, False
    else:
        content = st.text_area(f"粘贴{title}（包含表头）", height=180, key=f"paste_{kind}", placeholder="从 Excel / WPS 连同表头复制，或粘贴 CSV、Markdown 表格。")
        if st.button(f"识别{title}", key=f"recognize_{kind}"):
            st.session_state[f"accepted_{kind}"] = content
            st.session_state[f"revision_{kind}"] = st.session_state.get(f"revision_{kind}", 0) + 1
        if not content or st.session_state.get(f"accepted_{kind}") != content:
            st.info("粘贴后点击识别按钮，检查下方预览。")
            return None, False
        payload, filename = content.encode("utf-8"), "pasted.txt"
    try:
        imported = parse_text(payload.decode("utf-8"), kind) if mode == "粘贴表格" else parse_upload(payload, filename, kind, sheet)
    except (TableImportError, UnicodeError) as exc:
        st.error(str(exc))
        return None, False
    st.caption(f"识别为：{imported.source_format}。已读取 {len(imported.rows)} 行。可直接修改单元格，空白行会忽略。")
    for notice in imported.notices:
        st.info(notice)
    with st.expander("查看表头对应关系"):
        st.dataframe(pd.DataFrame([{"原表头": name, "识别字段": LABELS[field]} for name, field in imported.mapping.items()]), hide_index=True)
    key = fingerprint([payload.hex(), str(sheet), st.session_state.get(f"revision_{kind}", 0)])[:16]
    frame = pd.DataFrame(imported.rows, columns=fields_for(kind))
    edited = st.data_editor(frame, num_rows="dynamic", hide_index=True, height=270,
                            column_config={field: st.column_config.TextColumn(LABELS[field]) for field in fields_for(kind)},
                            key=f"editor_{kind}_{key}", width="stretch")
    rows, issues, _ = normalize_rows(edited.to_dict("records"), kind)
    if issues:
        st.error("请修正以下问题，再生成结果。数据行从 1 开始计数，不含表头。")
        st.dataframe(pd.DataFrame(issues), hide_index=True, width="stretch")
    else:
        st.success(f"{title}校验通过：{len(rows)} 行")
        st.download_button(f"下载规范化{title} CSV", csv_bytes(rows, kind), file_name=f"{kind}.csv", mime="text/csv", key=f"input_download_{kind}", on_click="ignore")
    return rows, not issues


def guard_search_size(events_path, people_path, config_path):
    """Keep the demo's exhaustive small-pool scheduler responsive on imported data."""
    events, people = load_events(events_path), load_photographers(people_path)
    model, rules = load_config(config_path), load_rules(config_path)
    by_day = {}
    for event in events:
        count = sum(eligible(person, event, rules) for person in people)
        needed = min(calculate_staffing(event, model)["recommended_photographers"], count)
        choices = sum(math.comb(count, n) for n in range(needed + 1))
        by_day[event.event_date] = by_day.get(event.event_date, 1) * choices
        if choices > 100_000 or by_day[event.event_date] > 1_000_000:
            raise ValueError("这组同日排班组合超出当前处理范围，请减少候选人或分日期测算。数据不会被截断。")


def calculate_for_page(events, people, config, campaign_date):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        epath, ppath, cpath = root / "events.csv", root / "photographers.csv", root / "config.json"
        epath.write_bytes(csv_bytes(events, "events"))
        ppath.write_bytes(csv_bytes(people, "photographers"))
        cpath.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        guard_search_size(epath, ppath, cpath)
        result = run_all(epath, ppath, cpath, root / "results", campaign_date.isoformat())
        files = {path.name: path.read_bytes() for path in sorted((root / "results").iterdir())}
        return result, files


def display_table(rows, columns):
    frame = pd.DataFrame([{label: (float(row.get(field)) if isinstance(row.get(field), Decimal) else row.get(field, ""))
                           for field, label in columns.items()} for row in rows])
    st.dataframe(frame, hide_index=True, width="stretch")


with st.sidebar:
    st.header("测算参数")
    st.caption("首次体验可保持默认值。参数均为模拟设定，可调整后重新生成。")
    base = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    raw_rate = st.number_input("每人每小时拍摄量（张）", 100, 20000, int(base["raw_photos_per_hour"]), 100)
    day_rate = st.number_input("白天可用率（%）", 1, 100, round(base["daylight_usable_rate"] * 100), 1)
    night_penalty = st.number_input("夜跑下调（百分点）", 0, 50, round(base["night_usable_rate_penalty"] * 100), 1)
    course_factor = st.number_input("全马赛道系数", 1.0, 3.0, float(base["full_marathon_factor"]), 0.1)
    campaign_date = st.date_input("激活名单演示日期", date.fromisoformat(base["demo_as_of_date"]))
    st.caption(f"供给快照日期：{base['demo_as_of_date']}。更换演示日期不会推算摄影师实际接单情况。")
    st.info("当前排班规则：覆盖率目标 85%，人均 3 张，可用率目标 60%。预算为推荐人数 × 700 元；评分低于 3.5 不参与难度不低于 4 的赛事。")

def load_example():
    # Clear only example editor state; uploaded files stay in their own widgets.
    for key in list(st.session_state):
        if key.startswith(("editor_events_", "editor_photographers_")):
            del st.session_state[key]
    st.session_state["mode_events"] = "示例数据"
    st.session_state["mode_photographers"] = "示例数据"
    st.session_state.pop("generated", None)


if not st.session_state.get("generated"):
    with st.container(border=True):
        st.subheader("第一次使用？先试一组示例")
        st.write("无需准备文件。载入 6 场模拟赛事和 18 名虚构摄影师，再点击下方按钮生成排班。")
        st.button("一键载入示例", type="primary", key="load_example", on_click=load_example,
                  help="将两张输入表切换为示例数据，测算参数保持不变。")
        st.caption("使用自己的数据：在下方上传或粘贴赛事表和摄影师表。")

st.caption("① 准备数据 → ② 生成建议 → ③ 检查缺口与选人理由 → ④ 调整或导出")
st.caption("示例均为模拟数据；测算参数不是行业统计，排班建议不代表已确认接单。")
action_area = st.container()
input_area = st.expander("1. 准备数据 · 可预览、编辑或替换", expanded=not bool(st.session_state.get("generated")))
with input_area:
    st.subheader("导入并调整数据")
    st.caption("兼容中英文表头。先识别表格结构，再校验数据；不自动补造缺失的必填值。")
    st.download_button("下载示例 Excel（含两张工作表）", (ROOT / "data" / "示例数据.xlsx").read_bytes(), file_name="示例数据.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", on_click="ignore")
    events_tab, people_tab = st.tabs(["赛事需求表", "摄影师供给表"])
    with events_tab:
        events, events_ok = input_panel("events", "赛事表")
    with people_tab:
        people, people_ok = input_panel("photographers", "摄影师表")
config = {**base, "raw_photos_per_hour": raw_rate, "daylight_usable_rate": day_rate / 100,
          "night_usable_rate_penalty": night_penalty / 100, "full_marathon_factor": round(course_factor, 2)}
valid = events_ok and people_ok and day_rate > night_penalty
if day_rate <= night_penalty:
    st.error("夜跑扣减后可用率必须大于 0，请调整侧栏参数。")
current = fingerprint([events, people, config, campaign_date.isoformat()]) if valid else None
with action_area:
    if valid:
        st.caption(f"数据已就绪：{len(events)} 场赛事 · {len(people)} 名摄影师。可直接生成，或展开下方数据进行调整。")
    else:
        st.caption("请先载入示例，或导入并校验两张表。")
    if st.button("生成排班建议", type="primary", disabled=not valid, key="generate"):
        try:
            with st.spinner("正在测算并匹配摄影师…"):
                result, files = calculate_for_page(events, people, config, campaign_date)
            st.session_state["generated"] = {"fingerprint": current, "result": result, "files": files}
            st.rerun()
        except (ValueError, TypeError, OSError) as exc:
            st.session_state.pop("generated", None)
            st.error(f"未能生成结果：{exc}")

generated = st.session_state.get("generated")
if generated and generated["fingerprint"] != current:
    st.info("数据或参数已改变，请重新生成结果。旧结果和下载入口已隐藏。")
elif generated:
    result, files = generated["result"], generated["files"]
    total = result["assignment_summary"][-1]
    st.subheader("2. 检查排班与缺口")
    for column, label, value in zip(st.columns(4), ["推荐需求（人次）", "建议安排（人次）", "人员缺口（人次）", "按报价成本（元）"],
                                   [total["recommended_photographers"], total["assigned_photographers"], total["shortage"], f"{total['assigned_cost']:,.0f}"]):
        column.metric(label, value)
    st.caption(f"需求预算合计 {total['budget_cap']:,.0f} 元。报价成本基于已安排人员，缺人也会使成本降低。所有安排均待确认。")
    gaps = [row for row in result["assignment_summary"][:-1] if row["shortage"] > 0]
    if gaps:
        st.warning("仍有人员缺口：" + "；".join(f"{row['event_id']}（{row['city']}）缺 {row['shortage']} 人" for row in gaps)
                   + "。请先查看风险提示，确认补充人选或调整安排。")
    else:
        st.success("当前人员需求已满足。执行前仍需确认摄影师档期、费用与到岗条件。")
    tabs = st.tabs(["排班建议", "需求测算", "风险提示", "摄影师激活", "敏感性分析"])
    with tabs[1]:
        display_table(result["staffing"], {"event_id": "赛事", "city": "城市", "recommended_photographers": "推荐人数", "estimated_cost": "预算暂估（元）", "estimated_usable_rate": "预计可用率", "usable_photos_per_photographer": "单人可用产能（张）"})
        with st.expander("逐场计算依据"):
            for row in result["staffing"]:
                st.write(f"{row['event_id']}：{row['calculation_note']}")
    with tabs[0]:
        display_table(result["assignment_summary"][:-1], {"event_id": "赛事", "city": "城市", "event_date": "日期", "recommended_photographers": "需求", "assigned_photographers": "安排", "shortage": "缺口", "assigned_cost": "报价成本（元）", "budget_cap": "预算上限（元）"})
        chart = pd.DataFrame([{ "赛事": row["event_id"], "需求": row["recommended_photographers"], "安排": row["assigned_photographers"]} for row in result["assignment_summary"][:-1]]).set_index("赛事")
        st.bar_chart(chart, stack=False)
        display_table(result["assignments"], {"event_id": "赛事", "photographer_id": "摄影师", "home_city": "常驻城市", "rating": "评分", "estimated_cost": "报价（元）"})
        if result["assignments"]:
            selected = st.selectbox("查看选人理由", range(len(result["assignments"])), format_func=lambda i: f"{result['assignments'][i]['event_id']} / {result['assignments'][i]['photographer_id']}")
            st.info(result["assignments"][selected]["selection_reason"])
    with tabs[3]:
        campaign = result["campaign"]
        st.caption(f"演示周：{campaign['week_start']} 至 {campaign['week_end']}。{campaign['status']}。名单人数不代表岗位数量。")
        if result["activation"]:
            display_table(result["activation"], {"priority_rank": "顺序", "photographer_id": "摄影师", "last_active_days": "未接单天数", "rating": "评分", "primary_event_id": "推荐赛事", "registered_quote": "本人报价（元）"})
            selected = st.selectbox("查看摄影师邀约文案", range(len(result["activation"])), format_func=lambda i: result["activation"][i]["photographer_id"])
            st.write(result["activation"][selected]["priority_reason"])
            st.code(result["activation"][selected]["outreach_message"], language=None, wrap_lines=True)
        else:
            st.info(campaign["status"])
    with tabs[2]:
        names = {"SUPPLY_SHORTAGE": "人员不足", "BUDGET_PRESSURE": "预算压力", "DATE_CONFLICT": "同日冲突", "CROSS_CITY": "跨城到岗待确认", "LOW_RATING_POOL": "低评分候选", "LOW_RATING_ASSIGNED": "低评分安排需跟进", "QUALITY_TARGET": "质量目标风险"}
        if not result["risks"]:
            st.success("本次未发现所检查的异常。")
        for risk in result["risks"]:
            with st.expander(f"{risk['event_id'] or risk['photographer_id']}：{names.get(risk['risk_type'], risk['risk_type'])}", expanded=True):
                st.write(risk["detail"])
                st.write("建议动作：" + risk["suggested_action"])
    with tabs[4]:
        display_table(result["sensitivity"], {"event_id": "赛事", "recommended_at_60": "可用率60%人数", "recommended_at_50": "可用率50%人数", "additional_photographers": "增加人数", "additional_estimated_cost": "增加预算（元）"})
        st.warning("可用率 50% 低于 60% 质量目标；增员只能补数量，仍需改善拍摄质量。人数取整后不变的赛事，产能余量也会减少。")
    export_labels = {
        "staffing_plan.csv": ("需求测算表", "staffing_plan.csv"),
        "assignments.csv": ("排班明细", "assignments.csv"),
        "assignment_summary.csv": ("赛事成本汇总", "assignment_summary.csv"),
        "activation_list.csv": ("优先联系名单", "activation_list.csv"),
        "activation_messages.txt": ("摄影师邀约文案", "摄影师邀约文案.txt"),
        "risks.csv": ("风险与处理建议", "risks.csv"),
        "sensitivity_analysis.csv": ("敏感性分析表", "sensitivity_analysis.csv"),
    }
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for filename, data in files.items():
            zip_file.writestr(export_labels[filename][1], data)
    st.download_button("下载全部结果 ZIP", archive.getvalue(), file_name="摄影师供给分析结果.zip", mime="application/zip", on_click="ignore")
    with st.expander("按需导出"):
        for filename, (label, download_name) in export_labels.items():
            st.download_button(f"下载{label}", files[filename], file_name=download_name, mime="text/csv" if filename.endswith(".csv") else "text/plain", key=f"result_{filename}", on_click="ignore")
