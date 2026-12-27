#!/usr/bin/env python3
"""Offline tests for Origin figure QA: frame/merge helpers and final-PDF audit."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "guest"))
import origin_api  # noqa: E402


class FakeApp:
    def __init__(self, box=1, layers=None, opposites=(1, 1)):
        self.commands = []
        self.box = box
        self.opposites = opposites      # (x.opposite, y.opposite)
        self.layers = layers or {}
        self.active_layer = None

    def Execute(self, command):
        self.commands.append(command)
        return True

    def LTVar(self, name):
        if name == "layer.box":
            return self.box
        if name == "layer.x.opposite":
            return self.opposites[0]
        if name == "layer.y.opposite":
            return self.opposites[1]
        if name.startswith("layer."):
            prop = name.split(".", 1)[1]
            return self.layers[self.active_layer][prop]
        raise RuntimeError("unknown variable " + name)

    def LTStr(self, name):
        return "Graph1"

    def FindGraphLayer(self, name):
        if name in self.layers:
            self.active_layer = name
            return object()
        return None


class FakeEngine:
    def __init__(self, app):
        self.app = app


class FrameAndMergeTests(unittest.TestCase):
    def test_four_sided_frame_is_set_and_read_back(self):
        # frame truth comes from the opposite-axis flags (layer.box readback is
        # unreliable on Origin 2026), but layer.box is still sent best-effort.
        app = FakeApp(box=1, opposites=(1, 1))
        self.assertEqual(origin_api._set_four_sided_frame(FakeEngine(app)), 1)
        self.assertIn("layer.box = 1;", app.commands)
        self.assertTrue(any("layer.x.opposite" in c for c in app.commands))

    def test_frame_failure_is_not_silent(self):
        with self.assertRaises(RuntimeError):
            origin_api._set_four_sided_frame(FakeEngine(app=FakeApp(opposites=(1, 0))))

    def test_layer_separation_rejects_overlap(self):
        layers = {"Graph1": {"left": 0, "top": 0, "width": 60, "height": 40},
                  "Graph2": {"left": 50, "top": 10, "width": 60, "height": 40}}
        with self.assertRaisesRegex(RuntimeError, "overlap"):
            origin_api._verify_layer_separation(layers)

    def test_layer_separation_rejects_touching(self):
        layers = {"Graph1": {"left": 0, "top": 0, "width": 50, "height": 40},
                  "Graph2": {"left": 50, "top": 0, "width": 50, "height": 40}}
        with self.assertRaisesRegex(RuntimeError, "touch"):
            origin_api._verify_layer_separation(layers)

    def test_layer_separation_reports_gaps(self):
        layers = {"Graph1": {"left": 0, "top": 0, "width": 50, "height": 40},
                  "Graph2": {"left": 54, "top": 0, "width": 50, "height": 40}}
        self.assertEqual(origin_api._verify_layer_separation(layers),
                         {"min_x_gap": 4, "min_y_gap": None})

    def test_merge_uses_origin_row_col_and_gap_options(self):
        app = FakeApp(layers={"Graph1": {"left": 0, "top": 0, "width": 50, "height": 40},
                              "Graph2": {"left": 54, "top": 0, "width": 50, "height": 40}})
        old_run = origin_api._run
        origin_api._run = lambda work: work(FakeEngine(app))
        try:
            result = origin_api.op_graph_merge({"rows": 1, "cols": 2, "gap_mm": 4})
        finally:
            origin_api._run = old_run
        command = app.commands[0]
        self.assertIn("row:=1 col:=2", command)
        self.assertIn('spaceunit:="mm"', command)
        self.assertIn("xgap:=4 ygap:=4", command)
        self.assertTrue(result["gap_verified"])


class PdfAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import fitz
        cls.fitz = fitz
        spec = importlib.util.spec_from_file_location(
            "origin_host", REPO / "host" / "origin_mcp_server.py")
        cls.host = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.host)

    def make_pdf(self, path, mode):
        doc = self.fitz.open()
        page = doc.new_page(width=200, height=120)
        if mode == "clean":
            page.insert_text((20, 20), "Clear label")
            page.draw_line((20, 80), (180, 80))
        elif mode == "stroke":
            page.insert_text((50, 50), "Crossed")
            page.draw_line((20, 47), (180, 47))
        elif mode == "text":
            page.insert_text((50, 50), "First")
            page.insert_text((50, 50), "Second")
        elif mode == "clipped":
            page.insert_text((-10, 50), "Outside")
        doc.save(path)
        doc.close()

    def test_clean_pdf_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clean.pdf"
            self.make_pdf(path, "clean")
            report = self.host._audit_pdf(path)
            self.assertEqual(report["verdict"], "PASS")

    def test_text_crossed_by_stroke_fails_and_writes_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stroke.pdf"
            overlay = Path(tmp) / "overlay.pdf"
            self.make_pdf(path, "stroke")
            report = self.host._audit_pdf(path, overlay=overlay, strict=True)
            self.assertEqual(report["verdict"], "FIX BEFORE DELIVERY")
            self.assertTrue(any(f["kind"] == "text-stroke" for f in report["findings"]))
            self.assertTrue(overlay.exists())

    def test_text_overlap_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "text.pdf"
            self.make_pdf(path, "text")
            report = self.host._audit_pdf(path)
            self.assertTrue(any(f["kind"] == "text-text" for f in report["findings"]))

    def test_page_clipping_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clipped.pdf"
            self.make_pdf(path, "clipped")
            report = self.host._audit_pdf(path)
            self.assertTrue(any(f["kind"] == "text-page-clipping" for f in report["findings"]))

    def test_origin_char_split_text_is_not_false_positive(self):
        # Origin exports text glyph-by-glyph: PyMuPDF's dict "lines" are char
        # fragments with full-line-height bboxes that overlap each other,
        # while each get_texttrace() run carries the true label bbox.  The
        # audit must build text boxes from the traces (regression: a single
        # title was reported as overlapping itself and cell labels produced
        # spurious text-fill WARNs).
        fixture = REPO / "tests" / "fixtures" / "origin_heatmap_labels.pdf"
        report = self.host._audit_pdf(fixture)
        self.assertEqual(report["verdict"], "PASS", report["findings"])
        self.assertEqual(report["summary"]["fail"], 0)
        self.assertEqual(report["summary"]["warn"], 0)
        self.assertEqual(report["visible_text_box_count"],
                         report["text_trace_count"])

    def test_origin_legend_swatch_is_not_false_positive(self):
        # Real Origin 2026 export of a graph with a bordered legend: each
        # legend row starts with a blank-glyph trace; dropping whitespace-only
        # traces used to orphan the following "G"/"p" dict spans into bloated
        # phantom texts that the legend frame and swatch tips then "crossed"
        # (4 false text-stroke FAILs on every bordered legend).  The swatch
        # tip also only TOUCHES the glyph bbox -- a touch is not a crossing.
        fixture = REPO / "tests" / "fixtures" / "origin_legend_swatch.pdf"
        report = self.host._audit_pdf(fixture)
        self.assertEqual(report["verdict"], "PASS", report["findings"])
        self.assertEqual(report["summary"]["fail"], 0)
        self.assertEqual(report["visible_text_box_count"],
                         report["text_trace_count"])

    def test_swatch_tip_touching_text_is_not_a_crossing(self):
        # A stroke that ENDS exactly at the glyph bbox edge (how Origin draws
        # legend swatch lines) must not count as "text is crossed by"; the
        # same line pushed through the glyph interior must still fail.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "touch.pdf"
            doc = self.fitz.open()
            page = doc.new_page(width=200, height=120)
            page.insert_text((100, 50), "G")
            rect = page.search_for("G")[0]
            mid_y = (rect.y0 + rect.y1) / 2
            page.draw_line((40, mid_y), (rect.x0, mid_y))   # ends AT the bbox
            doc.save(path)
            doc.close()
            report = self.host._audit_pdf(path)
            self.assertNotIn("text-stroke",
                             [f["kind"] for f in report["findings"]],
                             report["findings"])


if __name__ == "__main__":
    unittest.main()


class WidthConversionTests(unittest.TestCase):
    """`set -w` takes Origin-internal units, not points (re-calibrated on
    Origin 2026: line width in pt = w / 500, w = 700 -> 1.44 pt PDF stroke)."""

    def test_points_are_converted_to_native_units(self):
        self.assertEqual(origin_api._width_native(1.4), 700)
        self.assertEqual(origin_api._width_native(1.8), 900)
        self.assertEqual(origin_api._width_native(2.0), 1000)
        self.assertGreater(origin_api._width_native(2.0),
                           origin_api._width_native(1.0))

    def test_non_positive_widths_are_ignored(self):
        self.assertIsNone(origin_api._width_native(0))
        self.assertIsNone(origin_api._width_native(-1))
        self.assertIsNone(origin_api._width_native(None))

    def test_style_dataset_sends_converted_width(self):
        app = FakeApp()
        sent = origin_api._style_dataset(FakeEngine(app), "Book1_B",
                                         (230, 75, 53), 2.0)
        self.assertTrue(any("-w %d" % origin_api._width_native(2.0) in c
                            for c in sent))
        self.assertTrue(any("color(230,75,53)" in c for c in sent))


class PlotNameTests(unittest.TestCase):
    def test_plot_names_use_layer_readback(self):
        app = FakeApp()
        app._names = ["Book1_B", "Book1_C", "0"]

        def LTStr(name):
            idx = int(name.split("plot")[1].split(".")[0])
            return app._names[idx - 1] if idx <= len(app._names) else "0"
        app.LTStr = LTStr
        self.assertEqual(origin_api._plot_names(FakeEngine(app)),
                         ["Book1_B", "Book1_C"])
