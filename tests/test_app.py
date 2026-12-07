import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]


class AppTests(unittest.TestCase):
    def test_first_visit_can_load_both_tables_without_files(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        app.button(key="load_example").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.radio(key="mode_events").value, "示例数据")
        self.assertEqual(app.radio(key="mode_photographers").value, "示例数据")
        self.assertFalse(app.button(key="generate").disabled)
        self.assertEqual(len(app.metric), 0)
        app.button(key="generate").click().run()
        self.assertFalse(app.exception)
        self.assertEqual([m.value for m in app.metric], ["18", "16", "2", "10,290"])
        self.assertTrue(any("E006" in item.value and "缺 2 人" in item.value for item in app.warning))

    def test_example_recovers_from_invalid_input_and_keeps_parameters(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        app.radio(key="mode_events").set_value("粘贴表格").run()
        app.text_area(key="paste_events").set_value("不是表格").run()
        app.button(key="recognize_events").click().run()
        self.assertTrue(app.button(key="generate").disabled)
        app.number_input[0].set_value(1500).run()
        app.button(key="load_example").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.number_input[0].value, 1500)
        self.assertFalse(app.button(key="generate").disabled)

    def load_samples(self, app):
        app.radio(key="mode_events").set_value("示例数据").run()
        app.radio(key="mode_photographers").set_value("示例数据").run()

    def test_initial_page_waits_for_import(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.radio(key="mode_events").value, "上传文件")
        self.assertEqual(app.radio(key="mode_photographers").value, "上传文件")
        self.assertEqual(len(app.dataframe), 0)
        self.assertEqual(len(app.metric), 0)
        self.assertTrue(app.button(key="generate").disabled)

    def test_both_inputs_are_required(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        app.radio(key="mode_events").set_value("示例数据").run()
        self.assertTrue(app.button(key="generate").disabled)
        app.radio(key="mode_photographers").set_value("示例数据").run()
        self.assertFalse(app.button(key="generate").disabled)

    def test_sample_run_results_and_downloads(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.load_samples(app)
        app.button(key="generate").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["generated"]["result"]["assignment_summary"][-1]["assigned_cost"], 10290)
        self.assertEqual(len(app.session_state["generated"]["files"]), 7)
        self.assertEqual(len(app.metric), 4)

    def test_invalid_paste_blocks_generation_and_has_hint(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        app.radio(key="mode_events").set_value("粘贴表格").run()
        app.text_area(key="paste_events").set_value("这不是表格").run()
        app.button(key="recognize_events").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Excel" in error.value for error in app.error))
        self.assertTrue(app.button(key="generate").disabled)

    def test_changing_parameters_hides_stale_results(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        self.load_samples(app)
        app.button(key="generate").click().run()
        app.number_input[0].set_value(1500).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("数据或参数已改变" in info.value for info in app.info))
        self.assertEqual(len(app.metric), 0)


if __name__ == "__main__":
    unittest.main()
