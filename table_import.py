"""Recognize common table containers; normalize explicit aliases without guessing missing facts."""

import csv
import io
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from scheduling import PERSON_FIELDS
from staffing import EVENT_FIELDS, number, whole_number

HELP = "请从 Excel 或 WPS 连同表头复制完整单元格区域后粘贴，或直接上传 Excel（.xlsx/.xls）或 CSV 文件。截图和普通说明段落暂不支持。"
LABELS = {
    "event_id": "赛事ID", "city": "城市", "event_date": "赛事日期", "participants": "参赛人数",
    "course_km": "赛道公里数", "time_window_hours": "拍摄时长（小时）", "night_race": "是否夜跑",
    "difficulty": "难度", "photographer_id": "摄影师ID", "home_city": "常驻城市",
    "price_per_event": "单场报价（元）", "rating": "评分", "last_active_days": "未接单天数",
    "skill_tags": "技能标签", "available": "是否可接单",
}
ALIASES = {
    "event_id": ["赛事ID", "赛事编号", "比赛ID", "赛事id"],
    "city": ["城市", "赛事城市", "比赛城市", "举办城市"],
    "event_date": ["赛事日期", "比赛日期", "日期"],
    "participants": ["参赛人数", "选手人数", "人数"],
    "course_km": ["赛道公里数", "赛道长度", "赛道长度公里", "赛道长度km", "赛道长度（公里）", "赛道里程", "距离km", "公里数"],
    "time_window_hours": ["主要拍摄窗口", "主要拍摄窗口小时", "主要拍摄窗口（小时）", "拍摄时长", "拍摄时长（小时）", "拍摄窗口", "时长小时"],
    "night_race": ["是否夜跑", "夜跑"], "difficulty": ["难度", "赛事难度"],
    "photographer_id": ["摄影师ID", "摄影师编号", "人员编号"],
    "home_city": ["常驻城市", "所在城市", "城市"],
    "price_per_event": ["单场报价", "单场报价元", "单场报价（元）", "单场报价（元/场）", "报价", "单场费用"],
    "rating": ["历史评分", "评分"],
    "last_active_days": ["距离上次接单天数", "距上次接单天数", "未接单天数", "闲置天数"],
    "skill_tags": ["技能标签", "技能", "标签"],
    "available": ["是否可接单", "可接单", "是否可用", "可接单状态"],
}


@dataclass
class ImportedTable:
    rows: list
    source_format: str
    mapping: dict
    notices: list


class TableImportError(ValueError):
    pass


def fields_for(kind):
    if kind not in {"events", "photographers"}:
        raise ValueError("未知表类型")
    return EVENT_FIELDS if kind == "events" else PERSON_FIELDS


def text(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return unicodedata.normalize("NFKC", str(value)).strip().lstrip("\ufeff")


def header_key(value):
    return re.sub(r"[\s_\-()/]", "", text(value).casefold())


def header_mapping(header, kind):
    aliases = {header_key(alias): field for field in fields_for(kind)
               for alias in [field, *ALIASES[field]]}
    return {index: aliases[header_key(value)] for index, value in enumerate(header) if header_key(value) in aliases}


def from_matrix(matrix, kind, source_format):
    matrix = [list(row) for row in matrix if any(text(value) for value in row)]
    if not matrix:
        raise TableImportError("没有读取到表格。" + HELP)
    best = max(range(min(20, len(matrix))), key=lambda i: len(set(header_mapping(matrix[i], kind).values())))
    mapping = header_mapping(matrix[best], kind)
    required = fields_for(kind)
    if len(set(mapping.values())) < 2:
        raise TableImportError("未识别到表头。" + HELP)
    missing = [LABELS[field] for field in required if field not in mapping.values()]
    if missing:
        raise TableImportError("缺少或无法识别以下必填列：" + "、".join(missing) + "。请保留模板表头后重试。")
    if len(mapping.values()) != len(set(mapping.values())):
        raise TableImportError("有两列对应同一个必填字段，例如“城市”和“city”，请保留正确的一列。")
    header = matrix[best]
    # Completely empty columns, often caused by Excel formatting, are harmless.
    active_end = max(i for i, value in enumerate(header) if text(value)) + 1
    notices = []
    if best:
        notices.append(f"表头前的 {best} 行标题/说明已跳过。")
    extras = [text(value) for i, value in enumerate(header) if text(value) and i not in mapping]
    if extras:
        notices.append("以下额外列不参与测算：" + "、".join(extras))
    rows = []
    for raw in matrix[best + 1:]:
        if all(not text(value) or re.fullmatch(r":?-{3,}:?", text(value)) for value in raw):
            continue
        if len(raw) > active_end and any(text(value) for value in raw[active_end:]):
            raise TableImportError(f"数据第 {len(rows) + 1} 行列数超过表头，可能有分隔符未加引号。" + HELP)
        rows.append({field: raw[index] if index < len(raw) else "" for index, field in mapping.items()})
    if not rows:
        raise TableImportError("已识别表头，但没有数据行。请连同至少一行数据一起导入。")
    normalized, _, changes = normalize_rows(rows, kind)
    if changes:
        notices.append(f"已统一 {changes} 个单元格的日期、数值或标签写法，请检查预览。")
    return ImportedTable(normalized, source_format, {text(header[i]): field for i, field in mapping.items()}, notices)


def parse_text(content, kind):
    if len(content) > 5_000_000:
        raise TableImportError("粘贴内容过大，请缩小表格区域后重试。")
    lines = [line for line in content.strip("\ufeff\r\n").splitlines() if not line.strip().startswith("```")]
    cleaned = "\n".join(lines)
    candidates = []
    for delimiter, name in [("\t", "Excel/WPS 制表符表格"), (",", "CSV"), ("|", "Markdown 表格"), (";", "分号分隔表格")]:
        try:
            matrix = list(csv.reader(io.StringIO(cleaned), delimiter=delimiter, strict=True))
            if delimiter == "|":
                matrix = [row[1:] if row and not row[0].strip() else row for row in matrix]
                matrix = [row[:-1] if row and not row[-1].strip() else row for row in matrix]
            score = max((len(set(header_mapping(row, kind).values())) for row in matrix[:20]), default=0)
            candidates.append((score, name, matrix))
        except csv.Error:
            continue
    for pattern, name in [(r"\s{2,}", "多空格分隔表格"), (r"\s+", "空白分隔表格")]:
        matrix = [re.split(pattern, line.strip()) for line in lines if line.strip()]
        score = max((len(set(header_mapping(row, kind).values())) for row in matrix[:20]), default=0)
        candidates.append((score, name, matrix))
    if not candidates:
        raise TableImportError("无法识别粘贴格式。" + HELP)
    _, name, matrix = max(candidates, key=lambda candidate: candidate[0])
    return from_matrix(matrix, kind, name)


def decode_bytes(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ["utf-8-sig", "gb18030"]:
        try:
            result = data.decode(encoding)
            if "\x00" not in result:
                return result
        except UnicodeError:
            continue
    raise TableImportError("文本编码无法识别，请另存为 UTF-8 CSV，或直接上传 Excel。")


def excel_sheets(data, filename):
    import pandas as pd
    try:
        with pd.ExcelFile(io.BytesIO(data), engine="xlrd" if Path(filename).suffix.lower() == ".xls" else "openpyxl") as book:
            return book.sheet_names
    except Exception as exc:
        raise TableImportError("Excel 文件无法读取，请确认文件未加密且扩展名正确；也可从 Excel 复制表格后粘贴。") from exc


def parse_upload(data, filename, kind, sheet_name=0):
    if len(data) > 5_000_000:
        raise TableImportError("文件超过 5 MB，请仅保留相关表格后上传。")
    suffix = Path(filename).suffix.lower()
    if suffix in {".csv", ".tsv", ".txt"}:
        return parse_text(decode_bytes(data), kind)
    if suffix not in {".xlsx", ".xls", ".xlsm"}:
        raise TableImportError("支持 .xlsx、.xls、.xlsm、.csv、.tsv 文件。" + HELP)
    import pandas as pd
    try:
        frame = pd.read_excel(io.BytesIO(data), sheet_name=sheet_name, header=None, dtype=object, nrows=5001,
                              engine="xlrd" if suffix == ".xls" else "openpyxl")
    except Exception as exc:
        raise TableImportError("Excel 工作表无法读取，请选择正确工作表；含公式的单元格请先在 Excel 中计算保存，或复制为值。") from exc
    if frame.shape[0] > 5000 or frame.shape[1] > 100:
        raise TableImportError("工作表范围过大，请只保留相关数据（最多 5,000 行、100 列）。")
    return from_matrix(frame.values.tolist(), kind, f"Excel 工作表 {sheet_name}")


def normalize_value(value, field):
    value = text(value)
    if not value:
        raise ValueError("必填值为空；Excel 公式请先计算保存或复制为值")
    if field == "event_date":
        match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?", value)
        if not match:
            raise ValueError("请填写带年份的日期，例如 2026-09-06 或 2026/9/6")
        try:
            return date(*(int(part) for part in match.groups())).isoformat()
        except ValueError as exc:
            raise ValueError("日期不存在，请检查年月日") from exc
    if field in {"night_race", "available"}:
        affirmative = {"yes", "y", "true", "1", "1.0", "是"}
        negative = {"no", "n", "false", "0", "0.0", "否"}
        if field == "available":
            affirmative |= {"可接单", "可接", "有空", "空闲", "有档期"}
            negative |= {"不可接单", "不可接", "没空", "无档期", "忙碌"}
        else:
            affirmative |= {"夜跑"}
            negative |= {"日跑", "白天", "日间"}
        key = value.casefold()
        if key in affirmative:
            return "yes"
        if key in negative:
            return "no"
        raise ValueError("请填写 是/否、yes/no 或 1/0")
    if field == "skill_tags":
        tags = re.split(r"[\s;；,，、/|]+", value)
        aliases = {"马拉松": "跑步", "路跑": "跑步", "夜间摄影": "夜拍", "冲线摄影": "冲线"}
        result = ";".join(dict.fromkeys(aliases.get(tag, tag) for tag in tags if tag))
        if not result:
            raise ValueError("请至少填写一个技能标签，例如 跑步;夜拍")
        return result
    units = {"participants": r"人$", "course_km": r"(?:公里|千米|km)$", "time_window_hours": r"(?:小时|h)$",
             "price_per_event": r"(?:元/场|元每场|元)$", "rating": r"分$", "difficulty": r"级$", "last_active_days": r"天$"}
    if field in units:
        cleaned = re.sub(units[field], "", value, flags=re.IGNORECASE).strip()
        if field == "price_per_event":
            cleaned = cleaned.lstrip("¥￥").strip()
        if re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", cleaned):
            cleaned = cleaned.replace(",", "")
        if field in {"participants", "difficulty", "last_active_days"}:
            minimum = 0 if field == "last_active_days" else 1
            maximum = 5 if field == "difficulty" else None
            return str(whole_number(cleaned, LABELS[field], minimum, maximum))
        parsed = number(cleaned, LABELS[field], 1 if field == "rating" else 0,
                        5 if field == "rating" else None, allow_minimum=field == "rating")
        return format(parsed.normalize(), "f")
    return value


def normalize_rows(rows, kind):
    normalized, issues, changes, seen = [], [], 0, set()
    fields = fields_for(kind)
    for index, row in enumerate(rows, start=1):
        if not any(text(value) for value in row.values()):
            continue
        record = {}
        for field in fields:
            value = row.get(field, "")
            try:
                record[field] = normalize_value(value, field)
                changes += record[field] != text(value)
            except ValueError as exc:
                record[field] = text(value)
                issues.append({"数据行": index, "字段": LABELS[field], "问题": str(exc)})
        identifier = record[fields[0]]
        if identifier and identifier in seen:
            issues.append({"数据行": index, "字段": LABELS[fields[0]], "问题": "ID 重复，请修改或删除重复行"})
        seen.add(identifier)
        normalized.append(record)
    if not normalized:
        issues.append({"数据行": "", "字段": "整张表", "问题": "请至少保留一行数据"})
    return normalized, issues, changes


def csv_bytes(rows, kind):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields_for(kind))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")
