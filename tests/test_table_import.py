import csv
import io
import unittest
from datetime import datetime

from table_import import (TableImportError, csv_bytes, from_matrix, normalize_rows,
                          parse_text, parse_upload, excel_sheets)
from staffing import ROOT


class ImportTests(unittest.TestCase):
    def event_matrix(self):
        return [["赛事ID", "城市", "赛事日期", "参赛人数", "赛道公里数", "拍摄时长", "是否夜跑", "难度"],
                ["E1", "广州", "2026/9/6", "5,000人", "42公里", "4小时", "否", "4级"]]

    def test_excel_clipboard_tsv_and_chinese_headers(self):
        source = "\n".join("\t".join(row) for row in self.event_matrix())
        imported = parse_text(source, "events")
        self.assertEqual(imported.rows[0]["event_date"], "2026-09-06")
        self.assertEqual(imported.rows[0]["participants"], "5000")
        self.assertEqual(imported.rows[0]["night_race"], "no")
        self.assertEqual(normalize_rows(imported.rows, "events")[1], [])

    def test_csv_quotes_keep_thousands_separator(self):
        buffer = io.StringIO()
        csv.writer(buffer).writerows(self.event_matrix())
        self.assertEqual(parse_text(buffer.getvalue(), "events").rows[0]["participants"], "5000")

    def test_markdown_fences_title_and_alignment(self):
        matrix = self.event_matrix()
        source = "赛事安排\n```markdown\n|" + "|".join(matrix[0]) + "|\n|" + "|".join([":---:"] * 8) + "|\n|" + "|".join(matrix[1]) + "|\n```"
        imported = parse_text(source, "events")
        self.assertEqual(len(imported.rows), 1)
        self.assertTrue(imported.notices)

    def test_whitespace_table(self):
        matrix = self.event_matrix()
        self.assertEqual(parse_text("\n".join("  ".join(row) for row in matrix), "events").rows[0]["event_id"], "E1")

    def test_english_csv_template_is_unchanged(self):
        source = (ROOT / "data/events.csv").read_bytes()
        imported = parse_upload(source, "events.csv", "events")
        self.assertEqual(len(imported.rows), 6)
        self.assertEqual(imported.rows[0]["participants"], "5000")

    def test_extra_columns_and_blank_leading_column(self):
        matrix = self.event_matrix()
        matrix = [["", *row, "备注" if i == 0 else "说明"] for i, row in enumerate(matrix)]
        source = "\n".join("\t".join(row) for row in matrix)
        result = parse_text(source, "events")
        self.assertEqual(result.rows[0]["event_id"], "E1")
        self.assertTrue(any("额外列" in notice for notice in result.notices))

    def test_photographer_aliases_currency_tags_and_flags(self):
        matrix = [["摄影师编号", "常驻城市", "单场报价（元/场）", "历史评分", "距离上次接单天数", "技能标签", "是否可接单"],
                  ["P1", "深圳", "￥650.00元", "4.5分", "30天", "马拉松、夜间摄影/冲线摄影", "有空"]]
        result = from_matrix(matrix, "photographers", "test")
        self.assertEqual(result.rows[0]["price_per_event"], "650")
        self.assertEqual(result.rows[0]["skill_tags"], "跑步;夜拍;冲线")
        self.assertEqual(result.rows[0]["available"], "yes")

    def test_typed_excel_values_and_empty_rows(self):
        matrix = self.event_matrix()
        matrix[1][2] = datetime(2026, 9, 6)
        matrix[1][3] = 5000.0
        matrix[1][6] = False
        matrix.append([None] * 8)
        result = from_matrix(matrix, "events", "Excel")
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.rows[0]["night_race"], "no")

    def test_invalid_values_remain_editable_and_are_flagged(self):
        matrix = self.event_matrix()
        matrix[1][2] = "2026-02-30"
        matrix[1][3] = "大约五千人"
        matrix[1][7] = "6"
        result = from_matrix(matrix, "events", "test")
        rows, issues, _ = normalize_rows(result.rows, "events")
        self.assertEqual(len(issues), 3)
        self.assertEqual(rows[0]["participants"], "大约五千人")
        self.assertEqual({issue["字段"] for issue in issues}, {"赛事日期", "参赛人数", "难度"})

    def test_missing_and_duplicate_headers_are_not_guessed(self):
        matrix = self.event_matrix()
        with self.assertRaisesRegex(TableImportError, "缺少"):
            from_matrix([row[:-1] for row in matrix], "events", "test")
        with self.assertRaisesRegex(TableImportError, "同一个"):
            from_matrix([[*matrix[0], "city"], [*matrix[1], "深圳"]], "events", "test")

    def test_unsupported_prose_has_actionable_hint(self):
        with self.assertRaisesRegex(TableImportError, "Excel"):
            parse_text("请帮我安排广州五千人的比赛", "events")

    def test_bad_width_missing_cells_and_duplicate_ids(self):
        matrix = self.event_matrix()
        with self.assertRaisesRegex(TableImportError, "列数"):
            from_matrix([matrix[0], [*matrix[1], "extra"]], "events", "test")
        result = from_matrix([matrix[0], matrix[1][:-1]], "events", "test")
        self.assertTrue(normalize_rows(result.rows, "events")[1])
        result = from_matrix([matrix[0], matrix[1], matrix[1]], "events", "test")
        self.assertTrue(any("重复" in issue["问题"] for issue in normalize_rows(result.rows, "events")[1]))

    def test_chinese_windows_and_utf16_encodings(self):
        source = "\n".join("\t".join(row) for row in self.event_matrix())
        for encoding in ["gb18030", "utf-16"]:
            with self.subTest(encoding=encoding):
                self.assertEqual(parse_upload(source.encode(encoding), "events.tsv", "events").rows[0]["city"], "广州")

    def test_normalized_csv_can_feed_existing_engine(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from staffing import load_events
        rows = from_matrix(self.event_matrix(), "events", "test").rows
        with TemporaryDirectory() as temp:
            path = Path(temp) / "events.csv"
            path.write_bytes(csv_bytes(rows, "events"))
            self.assertEqual(load_events(path)[0].participants, 5000)

    def test_empty_or_invalid_files_have_friendly_errors(self):
        for data, name in [(b"bad xlsx", "bad.xlsx"), (b"bad", "file.png")]:
            with self.subTest(name=name), self.assertRaises(TableImportError):
                parse_upload(data, name, "events")
        with self.assertRaises(TableImportError):
            parse_text("", "events")

    def test_actual_excel_file_two_sheets_and_typed_dates(self):
        data = (ROOT / "data" / "示例数据.xlsx").read_bytes()
        self.assertEqual(excel_sheets(data, "示例数据.xlsx"), ["赛事需求", "摄影师供给"])
        events = parse_upload(data, "示例数据.xlsx", "events", "赛事需求")
        people = parse_upload(data, "示例数据.xlsx", "photographers", "摄影师供给")
        self.assertEqual(len(events.rows), 6)
        self.assertEqual(len(people.rows), 18)
        self.assertEqual(events.rows[0]["event_date"], "2026-09-06")
        self.assertFalse(normalize_rows(events.rows, "events")[1])
        self.assertFalse(normalize_rows(people.rows, "photographers")[1])


if __name__ == "__main__":
    unittest.main()
