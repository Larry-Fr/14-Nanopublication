#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic-only regressions for build_table_cells; no real PDF is used."""
import contextlib
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "build_table_cells.py"
SPEC = importlib.util.spec_from_file_location("build_table_cells_under_test", MODULE_PATH)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class FakeTable:
    def __init__(self, matrix, bbox=(0, 0, 200, 100), cells=None, row_bboxes=None):
        self._matrix = matrix
        self.bbox = bbox
        if cells is not None:
            self.cells = cells
        if row_bboxes is not None:
            self.rows = [types.SimpleNamespace(cells=row) for row in row_bboxes]

    def extract(self):
        return self._matrix


class FakePage:
    def __init__(self, results, readbacks=None):
        self.results = results
        self.readbacks = readbacks or {}
        self.calls = []

    def find_tables(self, strategy):
        self.calls.append(strategy)
        result = self.results[strategy]
        if isinstance(result, Exception):
            raise result
        return types.SimpleNamespace(tables=result)

    def get_textbox(self, bbox):
        return self.readbacks.get(tuple(bbox), "")


class FakeDocument:
    def __init__(self, pages):
        self.pages = pages

    def __len__(self):
        return len(self.pages)

    def __getitem__(self, index):
        return self.pages[index]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class FakeFitz:
    __version__ = "synthetic-fitz"

    def __init__(self, pages):
        self.document = FakeDocument(pages)

    def open(self, _path):
        return self.document


class TableBuilderSyntheticTests(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("NANOPUB_TEST_TMP")
        if base:
            # Match the existing suite's restricted-CI convention: the harness
            # precreates this root to avoid temporary-directory ACL differences.
            self.temporary = None
            self.root = Path(base) / self._testMethodName
            self.root.mkdir(parents=True, exist_ok=True)
        else:
            self.temporary = tempfile.TemporaryDirectory(prefix="table-builder-synthetic-")
            self.root = Path(self.temporary.name)
        self.pdf = self.root / "synthetic.pdf"
        self.pdf.write_bytes(b"not a real PDF; fake fitz never parses these bytes")
        self.output = self.root / "table-cells.json"

    def tearDown(self):
        if self.temporary is not None:
            self.temporary.cleanup()

    def test_parse_table_ids_rejects_malformed_and_duplicates(self):
        self.assertEqual(builder.parse_table_ids(["5:2=Table 2"]), {(5, 2): "Table 2"})
        malformed = [None, "", "5=Table 2", "5:1", "0:1=A", "1:0=A", "x:1=A", "1:x=A", "1:1="]
        for value in malformed:
            with self.subTest(value=value), self.assertRaises(ValueError):
                builder.parse_table_ids([value])
        with self.assertRaises(ValueError):
            builder.parse_table_ids(["1:1=A", "1:1=B"])
        with self.assertRaises(ValueError):
            builder.parse_table_ids(["1:1=A", "1:2=A"])

    def test_caption_is_conservative_and_original_offsets_survive(self):
        matrix = [
            ["Table 2. Synthetic caption", None, None],
            ["Group", "Earth", "Ocean"],
            ["Total", "1", "2"],
        ]
        cells = builder.matrix_to_cells(matrix, "T", 5)
        self.assertEqual([cell["offset"] for cell in cells], [
            {"row": 3, "column": 2}, {"row": 3, "column": 3},
        ])
        self.assertEqual(cells[0]["header_path"], ["Earth"])
        not_caption = ["Table two. Not a numeric caption", None]
        self.assertIsNone(builder.detect_caption([not_caption]))
        self.assertIsNone(builder.detect_caption([["Table 2. duplicated", "Table 2. duplicated"]]))

    def test_mora_parent_headers_grand_total_and_blank_rows(self):
        matrix = [
            ["Species", "Earth", None, "Ocean", None],
            [None, "Catalogued", "Predicted", "Catalogued", "Predicted"],
            ["Eukaryotes", None, None, None, None],
            [None, None, None, None, None],
            ["Total", "1", "2", "3", "4"],
            ["Grand Total", "5", "6", "7", "8"],
            ["After total", "9", "10", "11", "12"],
        ]
        cells = builder.matrix_to_cells(matrix, "Mora", 3, header_rows=2)
        earth_predicted = next(cell for cell in cells if cell["offset"] == {"row": 5, "column": 3})
        self.assertEqual(earth_predicted["header_path"], ["Earth", "Predicted"])
        total = next(cell for cell in cells if cell["row_key"] == "Total")
        self.assertEqual(total["row_path"], ["Eukaryotes", "Total"])
        grand = next(cell for cell in cells if cell["row_key"] == "Grand Total")
        self.assertEqual(grand["row_path"], ["Grand Total"])
        after = next(cell for cell in cells if cell["row_key"] == "After total")
        self.assertEqual(after["row_path"], ["After total"])
        self.assertEqual(len(cells), 12, "the all-blank row must not create cells")

    def test_short_flat_cells_never_shift_and_shaped_rows_win(self):
        matrix = [["Group", "Value"], ["A", "1"], ["B", "2"]]
        short = [(9, 9, 10, 10)]
        cells = builder.matrix_to_cells(matrix, "T", 1, cell_bboxes=short)
        self.assertTrue(all("bbox" not in cell for cell in cells))

        expected_a = [1, 2, 11, 12]
        expected_b = [21, 22, 31, 32]
        rows = [
            types.SimpleNamespace(cells=[None, [0, 0, 5, 5]]),
            types.SimpleNamespace(cells=[[0, 5, 5, 10], expected_a]),
            types.SimpleNamespace(cells=[[0, 10, 5, 20], expected_b]),
        ]
        # This exact-length flat array is deliberately wrong: shaped rows take priority.
        misleading = [[100, 100, 101, 101]] * 6
        cells = builder.matrix_to_cells(matrix, "T", 1, cell_bboxes=misleading, table_rows=rows)
        self.assertEqual([cell["bbox"] for cell in cells], [expected_a, expected_b])
        self.assertTrue(all(isinstance(value, float) for cell in cells for value in cell["bbox"]))

    def test_bbox_normalization_rejects_nonfinite_and_bad_shapes(self):
        for value in ([0, 0, math.nan, 1], [0, 0, math.inf, 1], [0, 0, 0, 1],
                      [2, 0, 1, 1], [0, 0, 1], [0, 0, 1, True], None):
            with self.subTest(value=value):
                self.assertIsNone(builder.normalize_bbox(value))
        self.assertEqual(builder.normalize_bbox((0, 1, 2, 3)), [0.0, 1.0, 2.0, 3.0])

    def test_readback_uses_whitespace_only_comparison(self):
        matrix = [["Group", "Value"], ["A", "1 0"], ["B", "2"], ["C", "3"]]
        boxes = [[10, row * 10, 20, row * 10 + 8] for row in range(1, 4)]
        page = FakePage({}, {
            tuple(boxes[0]): "  1\n0 ",
            tuple(boxes[1]): "different",
            # C has no readback text and is therefore missing.
        })
        cells = builder.matrix_to_cells(matrix, "T", 1, cell_bboxes=[None] * 6, readback_page=page)
        # A short flat list cannot provide bboxes; all three are missing.
        self.assertEqual([cell["bbox_status"] for cell in cells], ["missing"] * 3)

        flat = [None] * 8
        flat[3] = boxes[0]
        flat[5] = boxes[1]
        cells = builder.matrix_to_cells(matrix, "T", 1, cell_bboxes=flat, readback_page=page)
        self.assertEqual([cell["bbox_status"] for cell in cells], ["match", "mismatch", "missing"])
        self.assertEqual(cells[0]["bbox_readback"], "1 0")

        # Shaped rows exercise match, mismatch, and missing independently.
        rows = [
            types.SimpleNamespace(cells=[None, None]),
            types.SimpleNamespace(cells=[None, boxes[0]]),
            types.SimpleNamespace(cells=[None, boxes[1]]),
            types.SimpleNamespace(cells=[None, boxes[2]]),
        ]
        cells = builder.matrix_to_cells(matrix, "T", 1, table_rows=rows, readback_page=page)
        self.assertEqual([cell["bbox_status"] for cell in cells], ["match", "mismatch", "missing"])
        self.assertTrue(all(cell["needs_review"] for cell in cells))

    def test_auto_runs_both_strategies_rejects_empty_and_selects_text(self):
        empty = FakeTable([["Group", "Value"], ["A", None]])
        good_matrix = [["Group", "Value"], ["A", "42"]]
        good_boxes = [[0, 0, 10, 10], [10, 0, 20, 10]]
        good = FakeTable(good_matrix, row_bboxes=[good_boxes, good_boxes])
        page = FakePage({"lines": [empty], "text": [good]},
                        {(10.0, 0.0, 20.0, 10.0): " 42\n"})
        document = builder.extract_pdf_details(
            self.pdf, [1], {}, 1, 1, strategy="auto", fitz_module=FakeFitz([page]),
        )
        self.assertEqual(page.calls, ["lines", "text"])
        self.assertEqual(document["table_count"], 1)
        self.assertEqual(document["tables"][0]["strategy"], "text")
        self.assertEqual(document["tables"][0]["table_id"], "p1-t1")
        self.assertEqual(document["cells"][0]["cell_text"], "42")
        self.assertEqual(document["cells"][0]["bbox_status"], "match")
        self.assertEqual(document["pdf_page_count"], 1)
        self.assertEqual(document["pdf_sha256"], hashlib.sha256(self.pdf.read_bytes()).hexdigest())
        self.assertEqual(document["page_mappings"][0]["pdf_page_index"], 0)
        self.assertEqual(document["pymupdf_version"], "synthetic-fitz")
        self.assertTrue(document["needs_review"])

    def test_auto_prefers_nonempty_candidate_for_same_bbox(self):
        weak = FakeTable([["Group", "Value"], ["A", "1"], ["B", None]])
        strong = FakeTable([["Group", "Value"], ["A", "1"], ["B", "2"]])
        candidates = [
            builder._make_candidate(weak, None, 1, "lines", 1, 1, 1),
            builder._make_candidate(strong, None, 1, "text", 1, 1, 1),
        ]
        for candidate in candidates:
            candidate["page"] = 1
        selected = builder.select_candidates(candidates, "auto")
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["strategy"], "text")

    def test_quality_gates_cover_empty_ratio_usable_cells_and_headers(self):
        def cell(text, header=True):
            return {"cell_text": text, "header_path": ["H"] if header else []}

        self.assertFalse(builder.table_quality([cell(""), cell("1")])["passed"])
        self.assertIn("no usable cells", builder.table_quality([cell(""), cell(" ")])["errors"])
        self.assertIn("no nonempty headers", builder.table_quality([cell("1", False)])["errors"])
        exactly_thirty = [cell("")] * 3 + [cell("1")] * 7
        self.assertTrue(builder.table_quality(exactly_thirty)["passed"])

    def test_quality_failure_returns_2_and_preserves_existing_output(self):
        empty = FakeTable([["Group", "Value"], ["A", None]])
        fake = FakeFitz([FakePage({"text": [empty]})])
        real_extract = builder.extract_pdf_details

        def with_fake(*args, **kwargs):
            kwargs["fitz_module"] = fake
            return real_extract(*args, **kwargs)

        self.output.write_text("sentinel\n", encoding="utf-8")
        stderr = io.StringIO()
        with mock.patch.object(builder, "extract_pdf_details", side_effect=with_fake), \
                contextlib.redirect_stderr(stderr):
            result = builder.main([
                "--pdf", str(self.pdf), "--pages", "1", "--strategy", "text",
                "--output", str(self.output),
            ])
        self.assertEqual(result, 2)
        self.assertIn("候选质量检查失败", stderr.getvalue())
        self.assertEqual(self.output.read_text(encoding="utf-8"), "sentinel\n")
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_success_is_atomic_and_reports_readback_counts(self):
        matrix = [["Group", "Value"], ["A", "1"]]
        bbox = [10, 0, 20, 10]
        table = FakeTable(matrix, row_bboxes=[[None, None], [None, bbox]])
        page = FakePage({"text": [table]}, {tuple(bbox): "wrong"})
        fake = FakeFitz([page])
        real_extract = builder.extract_pdf_details

        def with_fake(*args, **kwargs):
            kwargs["fitz_module"] = fake
            return real_extract(*args, **kwargs)

        stderr = io.StringIO()
        with mock.patch.object(builder, "extract_pdf_details", side_effect=with_fake), \
                contextlib.redirect_stderr(stderr):
            result = builder.main([
                "--pdf", str(self.pdf), "--pages", "1", "--strategy", "text",
                "--table-id", "1:1=Table 1", "--output", str(self.output),
            ])
        self.assertEqual(result, 0)
        self.assertIn("mismatch=1", stderr.getvalue())
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(payload["tables"][0]["table_id"], "Table 1")
        self.assertEqual(payload["cells"][0]["bbox_status"], "mismatch")
        self.assertTrue(payload["cells"][0]["needs_review"])
        self.assertTrue(any(anchor["kind"] == "header" for anchor in payload["anchors"]))


if __name__ == "__main__":
    unittest.main()
