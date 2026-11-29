#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v0.4.0 合成/对抗回归测试；不是官方案例，也不是真实论文认证。

运行：python -m unittest discover -s tests -v
可用 NANOPUB_TEST_TMP 指定临时目录；测试数据全部由本文件构造。
"""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
from decimal import Decimal

SKILL_DIR = Path(__file__).resolve().parents[1]
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))
import test_validate_assertions as fixtures  # noqa: E402
import validate_assertions as va  # noqa: E402
sys.path.insert(0, str(SKILL_DIR / "scripts"))
import schema_fallback  # noqa: E402

ASSEMBLER = SKILL_DIR / "scripts" / "assemble_result.py"
VALIDATOR = SKILL_DIR / "scripts" / "validate_result.py"


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class SyntheticCliTests(unittest.TestCase):
    """所有路径均指向临时合成夹具，不含官方输入或预制答案。"""

    def setUp(self):
        base = os.environ.get("NANOPUB_TEST_TMP")
        if base:
            # CI/受限沙箱可预先创建这些命名目录，避免 tempfile  ACL 差异。
            self.temp = None
            self.root = Path(base) / self._testMethodName
            self.root.mkdir(parents=True, exist_ok=True)
        else:
            self.temp = tempfile.TemporaryDirectory(prefix="nanopub-v040-tests-")
            self.root = Path(self.temp.name)
        self.pages = self.root / "pages.json"
        self.tables = self.root / "table-cells.json"
        self.case = self.root / "case.json"
        self.draft = self.root / "result-draft.json"
        self.ndjson = self.root / "assertions.ndjson"
        self.authority = self.root / "assertions.json"
        self.result = self.root / "result.json"
        self.report = self.root / "evidence_check.json"
        write_json(self.pages, {"source_file": "paper.pdf", "pages": fixtures.PAGES})
        write_json(self.tables, {"source_file": "paper.pdf", "cells": fixtures.TABLE_CELLS})
        write_json(self.case, {"case_id": "synthetic-cli", "output_contract": {"claims": "array", "summary": "string"}})
        write_json(self.draft, {
            "case_id": "synthetic-cli", "summary": "SYNTHETIC FIXTURE ONLY",
            "sources": [{"source_file": "paper.pdf", "source_type": "pdf", "page_count": len(fixtures.PAGES)}],
            "coverage": {"included": ["synthetic pages"], "excluded": [], "complete": True},
            "uncertainty": [], "change_records": [], "note": "Constructed test; not an official case.",
        })
        self.write_ndjson([fixtures.base()])

    def tearDown(self):
        if self.temp is not None:
            self.temp.cleanup()

    def write_ndjson(self, assertions):
        self.ndjson.write_text("".join(json.dumps(a, ensure_ascii=False) + "\n" for a in assertions), encoding="utf-8")

    def run_script(self, script, *args):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=str(SKILL_DIR),
                              env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def assemble(self, *extra):
        return self.run_script(ASSEMBLER, "--case", self.case, "--draft", self.draft,
                               "--ndjson", self.ndjson, "--authority", self.authority,
                               "--output", self.result, *extra)

    def validate(self, *extra):
        return self.run_script(VALIDATOR, self.result, "--case", self.case,
                               "--source", f"paper.pdf={self.pages}", "--strict",
                               "--report", self.report, *extra)

    def test_incremental_refs_assembly_and_real_cli_validation(self):
        completed = self.assemble()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        self.assertEqual(result["assertions"], ["X-01"])
        self.assertEqual(result["claims"], ["X-01"])
        self.assertNotIsInstance(result["claims"][0], dict)
        self.assertEqual(result["assertions_sha256"], hashlib.sha256(self.authority.read_bytes()).hexdigest())
        checked = self.validate()
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertTrue(report["passed"])
        self.assertEqual(report["assertion_count"], 1)
        self.assertFalse(report["text_semantics"]["claim_support_proven"])
        self.assertFalse(report["pdf_authentication"]["enabled"])

    def test_explicit_object_contract_generates_view_and_detects_drift(self):
        case = json.loads(self.case.read_text(encoding="utf-8"))
        case["output_contract"]["claims"] = {"type": "array", "items": {"type": "object"}}
        write_json(self.case, case)
        completed = self.assemble()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        self.assertEqual(result["claims"], json.loads(self.authority.read_text(encoding="utf-8")))
        self.assertEqual(result["view_generator"], "scripts/assemble_result.py")
        self.assertEqual(self.validate().returncode, 0)
        result["claims"][0]["object"] = "500,000 steps"
        write_json(self.result, result)
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_RESULT_VIEW_MISMATCH", checked.stdout)

    def test_missing_contract_field_and_empty_success_fail(self):
        self.write_ndjson([])
        completed = self.assemble()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "undetermined")
        result["status"] = "success"
        result.pop("summary")
        write_json(self.result, result)
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_EMPTY_SUCCESS", checked.stdout)
        self.assertIn("E_CONTRACT_FIELD", checked.stdout)

    def test_malformed_ndjson_has_file_and_line_diagnostic(self):
        self.ndjson.write_text('{"id": "broken"}\n{not json}\n', encoding="utf-8")
        completed = self.assemble()
        self.assertEqual(completed.returncode, 2)
        self.assertIn("assertions.ndjson:2", completed.stderr)
        self.assertFalse(self.result.exists())

    def test_table_index_catches_wrong_binding_and_report_discloses_pending_review(self):
        self.write_ndjson([fixtures.table_claim(False)])
        self.assertEqual(self.assemble().returncode, 0)
        checked = self.validate("--table-index", f"paper.pdf={self.tables}")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertFalse(report["table_semantics"]["automatic_semantic_proof"])
        self.assertEqual(report["table_semantics"]["pending"][0]["id"], "T-01")
        self.write_ndjson([fixtures.table_claim(True)])
        self.assertEqual(self.assemble().returncode, 0)
        wrong = self.validate("--table-index", f"paper.pdf={self.tables}")
        self.assertEqual(wrong.returncode, 1)
        self.assertIn("E_TABLE_BINDING_MISMATCH", wrong.stdout)

    def test_no_source_means_unverified_only(self):
        errors, warnings = [], []
        claim = fixtures.base()
        claim["status"] = "conflict"
        va.validate_document([claim], None, errors, warnings, False, None, None, SKILL_DIR, False)
        self.assertTrue(any("E_SOURCE_REQUIRED" in line for line in errors))
        errors, warnings = [], []
        va.validate_document([fixtures.degraded()], None, errors, warnings, False, None, None, SKILL_DIR, False)
        self.assertEqual(errors, [])

    def test_malformed_containers_return_diagnostics_not_tracebacks(self):
        claim = fixtures.base()
        claim.update(source_metadata=[], evidence=[], evidence_locator=[], confidence_basis=[],
                     status=[], quality_flags=[{}], conditions=None)
        errors, warnings = [], []
        va.validate_document([claim], None, errors, warnings, False, None, None, SKILL_DIR, False)
        self.assertTrue(errors)
        self.assertTrue(any("E_EVIDENCE_TYPE" in line for line in errors))
        self.assertTrue(any("E_SOURCE_METADATA" in line for line in errors))
        self.assertTrue(any("E_STATUS" in line for line in errors))

    def test_integrated_schema_rejects_invalid_result_status(self):
        self.assertEqual(self.assemble().returncode, 0)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        result["status"] = "not-a-status"
        write_json(self.result, result)
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_RESULT_SCHEMA", checked.stdout)

    def test_shared_table_anchor_avoids_repeated_header_evidence(self):
        claim = fixtures.table_claim(False)
        claim["evidence"]["minimal_sufficient"] = True
        claim["evidence"].pop("additional_fragments")
        claim.pop("additional_locators")
        claim["evidence_locator"]["table_binding"]["table_anchor_id"] = "table-2-header"
        self.write_ndjson([claim])
        table_index = json.loads(self.tables.read_text(encoding="utf-8"))
        table_index["anchors"] = [{
            "anchor_id": "table-2-header", "table_id": "Table 2", "page": 2,
            "fragment": "Species Earth Ocean Catalogued Predicted SE Catalogued Predicted SE",
        }]
        write_json(self.tables, table_index)
        self.assertEqual(self.assemble().returncode, 0)
        checked = self.validate("--table-index", f"paper.pdf={self.tables}")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_explicit_coverage_pages_cross_check_locators(self):
        draft = json.loads(self.draft.read_text(encoding="utf-8"))
        draft["coverage"] = {"included": ["p1"], "excluded": [], "complete": True}
        write_json(self.draft, draft)
        self.assertEqual(self.assemble().returncode, 0)
        self.assertEqual(self.validate().returncode, 0)
        draft["coverage"]["excluded"] = ["p1"]
        write_json(self.draft, draft)
        self.assertEqual(self.assemble().returncode, 0)
        self.assertEqual(json.loads(self.result.read_text(encoding="utf-8"))["status"], "partial")
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_COVERAGE_CONFLICT", checked.stdout)
        self.assertIn("E_COVERAGE_EXCLUDED", checked.stdout)

    def test_table_candidate_builder_preserves_hierarchy_and_offsets(self):
        module_path = SKILL_DIR / "scripts" / "build_table_cells.py"
        spec = importlib.util.spec_from_file_location("build_table_cells", module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        matrix = [
            ["Group", "Earth", "Ocean"],
            ["Eukaryotes", None, None],
            ["Total", "1,0", "2,0"],
        ]
        cells = module.matrix_to_cells(matrix, "Table 2", 5)
        self.assertEqual(len(cells), 2)
        self.assertEqual(cells[0]["row_path"], ["Eukaryotes", "Total"])
        self.assertEqual(cells[0]["header_path"], ["Earth"])
        self.assertEqual(cells[0]["cell_text"], "1,0")
        self.assertEqual(cells[0]["offset"], {"row": 3, "column": 2})
        self.assertTrue(cells[0]["needs_review"])

    def test_explicit_object_contract_rejects_id_array_after_mutation(self):
        case = json.loads(self.case.read_text(encoding="utf-8"))
        case["output_contract"]["claims"] = {"type": "array", "items": {"type": "object"}}
        write_json(self.case, case)
        self.assertEqual(self.assemble().returncode, 0)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        result["claims"] = ["X-01"]
        write_json(self.result, result)
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_CONTRACT_ITEM_TYPE", checked.stdout)

    def test_nested_string_array_contract_rejects_numeric_items(self):
        case = json.loads(self.case.read_text(encoding="utf-8"))
        case["output_contract"]["claims"] = {"schema": {"type": "array", "items": {"type": "string"}}}
        write_json(self.case, case)
        self.assertEqual(self.assemble().returncode, 0)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        result["claims"] = [1]
        write_json(self.result, result)
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_CONTRACT_ITEM_TYPE", checked.stdout)

    def test_success_requires_complete_coverage_and_auto_assembly_downgrades(self):
        draft = json.loads(self.draft.read_text(encoding="utf-8"))
        draft.pop("coverage")
        write_json(self.draft, draft)
        self.assertEqual(self.assemble().returncode, 0)
        result = json.loads(self.result.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        result["status"] = "success"
        write_json(self.result, result)
        checked = self.validate()
        self.assertEqual(checked.returncode, 1)
        self.assertIn("E_COVERAGE_REQUIRED", checked.stdout)

    def test_null_optional_fields_match_schema_and_fallback(self):
        claim = fixtures.base()
        claim["evidence"]["render_evidence"] = None
        claim["additional_locators"] = None
        claim["evidence_locator"]["table_binding"] = None
        schema = json.loads((SKILL_DIR / "assertion.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(list(schema_fallback.iter_errors(claim, schema)), [])
        errors, warnings = [], []
        va.validate_document([claim], None, errors, warnings, False, None, None, SKILL_DIR, False)
        self.assertFalse(any("E_TABLE" in line for line in errors))

    def test_table_anchor_id_alias_and_conflict(self):
        data = {"anchors": [{"table_anchor_id": "header-1", "table_id": "T", "page": 1, "fragment": "Value"}]}
        self.assertEqual(va.flatten_table_anchors(data)[0]["anchor_id"], "header-1")
        data["anchors"][0]["anchor_id"] = "different"
        with self.assertRaises(ValueError):
            va.flatten_table_anchors(data)

    def test_synchronized_duplicate_table_value_requires_review(self):
        registry = va.TableRegistry([])
        registry.cells = {"paper.pdf": [
            {"table_id": "T", "page": 1, "cell_text": "2,210,000", "offset": {"row": 3, "column": 2}},
            {"table_id": "T", "page": 1, "cell_text": "2,210,000", "offset": {"row": 3, "column": 3}},
        ]}
        errors, warnings = [], []
        registry.emit_duplicate_value_warnings("paper.pdf", errors, warnings)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("W_TABLE_DUPLICATE_VALUE", warnings[0])
        registry.cells["paper.pdf"].append(
            {"table_id": "T", "page": 1, "cell_text": "2,210,000", "offset": {"row": 4, "column": None}})
        registry.emit_duplicate_value_warnings("paper.pdf", errors, warnings)
        self.assertTrue(any("W_TABLE_INDEX_SHAPE" in line for line in warnings))

    def test_cross_reference_ids_are_not_measurement_numbers(self):
        self.assertNotIn("01", va.number_tokens("Across 21 fields (D-01), the estimate was 0.7."))
        self.assertIn("21", va.number_tokens("Across 21 fields (D-01), the estimate was 0.7."))
        self.assertTrue(va.suspect_text_layer_corruption("The increase was ,14%."))

    def test_structured_sentence_locator_is_checked(self):
        claim = fixtures.base()
        sentence = claim["evidence"]["fragment"]
        claim["evidence_locator"].update(paragraph=1, sentence=1)
        source_path = self.root / "sentences.json"
        write_json(source_path, {"source_file": "paper.pdf", "pages": [{
            "page": 1, "text": sentence,
            "paragraphs": [{"paragraph": 1, "text": sentence,
                            "sentences": [{"sentence": 1, "text": sentence}]}],
        }]})
        source = va.SourceDocument.from_path(f"paper.pdf={source_path}", "paper.pdf")
        errors, warnings = [], []
        va.validate_document([claim], None, errors, warnings, False,
                             types.SimpleNamespace(get=lambda _alias: source), None, self.root, False)
        self.assertEqual(errors, [])
        claim["evidence_locator"].pop("paragraph")
        errors, warnings = [], []
        va.validate_document([claim], None, errors, warnings, False,
                             types.SimpleNamespace(get=lambda _alias: source), None, self.root, False)
        self.assertEqual(errors, [])
        claim["evidence_locator"]["sentence"] = 2
        errors, warnings = [], []
        va.validate_document([claim], None, errors, warnings, False,
                             types.SimpleNamespace(get=lambda _alias: source), None, self.root, False)
        self.assertTrue(any("E_SENTENCE_NOT_FOUND" in line for line in errors))

    def test_pdf_page_mapping_and_table_bbox_are_checked_with_fake_fitz(self):
        class Page:
            def __init__(self, text, readback=""):
                self.text, self.readback = text, readback

            def get_text(self):
                return self.text

            def get_textbox(self, _bbox):
                return self.readback

        class Document:
            def __init__(self, pages):
                self.pages = pages

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def __getitem__(self, index):
                return self.pages[index]

        document = Document([Page("cover"), Page("actual page one"), Page("actual page two")])
        fake = types.SimpleNamespace(open=lambda _path: document)
        pdf = va.PdfDocument("paper.pdf", "synthetic.pdf", "a" * 64, 3)
        pdfs = types.SimpleNamespace(docs={"paper.pdf": pdf})
        source = va.SourceDocument("paper.pdf", {1: "actual page one", 2: "actual page two"}, provenance={
            "pdf_sha256": "a" * 64, "pdf_page_count": 3, "page_map": {},
        })
        sources = types.SimpleNamespace(docs={"paper.pdf": source}, get=lambda alias: sources.docs.get(alias))
        with mock.patch.dict(sys.modules, {"fitz": fake}):
            errors, warnings = [], []
            va.validate_pdf_provenance(None, sources, pdfs, None, errors, warnings)
            self.assertTrue(any("E_PDF_PAGE_TEXT_MISMATCH" in line for line in errors))
            source.provenance["page_map"] = {1: 2, 2: 3}
            errors, warnings = [], []
            va.validate_pdf_provenance(None, sources, pdfs, None, errors, warnings)
            self.assertEqual(errors, [])

        offset_path = self.root / "offset-pages.json"
        write_json(offset_path, {"source_file": "paper.pdf", "pdf_sha256": "a" * 64,
                                 "pdf_page_count": 3, "page_offset": 1, "pages": ["actual page one"]})
        offset_source = va.SourceDocument.from_path(f"paper.pdf={offset_path}", "paper.pdf")
        self.assertEqual(offset_source.provenance["page_map"], {1: 2})
        offset_sources = types.SimpleNamespace(get=lambda _alias: offset_source)
        with mock.patch.dict(sys.modules, {"fitz": fake}):
            errors, warnings = [], []
            va.validate_pdf_provenance(None, offset_sources, pdfs, None, errors, warnings)
            self.assertEqual(errors, [])
        blank_pdf = va.PdfDocument("paper.pdf", "blank.pdf", "d" * 64, 1)
        blank_pdfs = types.SimpleNamespace(docs={"paper.pdf": blank_pdf})
        blank_source = va.SourceDocument("paper.pdf", {1: "indexed content"}, provenance={
            "pdf_sha256": "d" * 64, "pdf_page_count": 1, "page_map": {1: 1}})
        blank_sources = types.SimpleNamespace(get=lambda _alias: blank_source)
        with mock.patch.dict(sys.modules, {"fitz": types.SimpleNamespace(open=lambda _path: Document([Page("")]))}):
            errors, warnings = [], []
            va.validate_pdf_provenance(None, blank_sources, blank_pdfs, None, errors, warnings)
            self.assertTrue(any("E_PDF_PAGE_TEXT_MISMATCH" in line for line in errors))

        one_pdf = va.PdfDocument("paper.pdf", "synthetic.pdf", "b" * 64, 1)
        one_pdfs = types.SimpleNamespace(docs={"paper.pdf": one_pdf})
        one_source = va.SourceDocument("paper.pdf", {1: "cell page"}, provenance={
            "pdf_sha256": "b" * 64, "pdf_page_count": 1, "page_map": {1: 1},
        })
        one_sources = types.SimpleNamespace(get=lambda _alias: one_source)
        tables = va.TableRegistry([])
        tables.cells = {"paper.pdf": [{"table_id": "T", "page": 1, "offset": {"row": 1, "column": 1},
                                       "cell_text": "wrong", "bbox": [0, 0, 10, 10]}]}
        tables.provenance = {"paper.pdf": {"pdf_sha256": "b" * 64}}
        tables.any = True
        with mock.patch.dict(sys.modules, {"fitz": types.SimpleNamespace(open=lambda _path: Document([Page("cell page", "right")]))}):
            errors, warnings = [], []
            va.validate_pdf_provenance(None, one_sources, one_pdfs, tables, errors, warnings)
            self.assertTrue(any("E_TABLE_PDF_CELL_MISMATCH" in line for line in errors))

        physical_pdf = va.PdfDocument("paper.pdf", "physical.pdf", "c" * 64, 2)
        physical_pdfs = types.SimpleNamespace(docs={"paper.pdf": physical_pdf})
        physical_source = va.SourceDocument("paper.pdf", {1: "cell page"}, provenance={
            "pdf_sha256": "c" * 64, "pdf_page_count": 2, "page_map": {1: 2}})
        physical_sources = types.SimpleNamespace(get=lambda _alias: physical_source)
        physical_tables = va.TableRegistry([])
        physical_tables.cells = {"paper.pdf": [{
            "table_id": "T", "page": 2, "physical_page": 2, "pdf_page_index": 1,
            "offset": {"row": 1, "column": 1}, "cell_text": "right", "bbox": [0, 0, 10, 10]}]}
        physical_tables.provenance = {"paper.pdf": {"pdf_sha256": "c" * 64, "pdf_page_count": 2}}
        physical_tables.any = True
        self.assertTrue(va.table_cell_matches_pages(physical_tables.cells["paper.pdf"][0], [1], {1: 2}))
        physical_fitz = types.SimpleNamespace(open=lambda _path: Document([Page("cover"), Page("cell page", "right")]))
        with mock.patch.dict(sys.modules, {"fitz": physical_fitz}):
            errors, warnings = [], []
            va.validate_pdf_provenance(None, physical_sources, physical_pdfs, physical_tables, errors, warnings)
            self.assertEqual(errors, [])
            physical_tables.provenance["paper.pdf"]["pdf_page_count"] = 3
            errors, warnings = [], []
            va.validate_pdf_provenance(None, physical_sources, physical_pdfs, physical_tables, errors, warnings)
            self.assertTrue(any("E_TABLE_PDF_PAGE_COUNT_MISMATCH" in line for line in errors))
            physical_tables.provenance["paper.pdf"]["pdf_page_count"] = 2
            physical_tables.cells["paper.pdf"][0]["bbox"] = [0, 0, float("nan"), 10]
            errors, warnings = [], []
            va.validate_pdf_provenance(None, physical_sources, physical_pdfs, physical_tables, errors, warnings)
            self.assertTrue(any("E_TABLE_PDF_BBOX" in line for line in errors))

    def test_condition_reference_preserves_target_number_locale(self):
        target = fixtures.base()
        target.update(id="T-LOCALE", statement="The referenced total was 12.5.", object="12.5")
        target["evidence"]["fragment"] = "The referenced total was 12,500."
        target["evidence_locator"]["number_locale"] = "decimal_point"
        dependent = fixtures.base()
        dependent.update(id="D-LOCALE", statement="Under the referenced condition, the value was 12.5.",
                         object="12.5", conditions=["12.5"], condition_refs=["T-LOCALE"])
        dependent["evidence"]["fragment"] = "The dependent result was observed."
        dependent["evidence_locator"]["number_locale"] = "decimal_comma"
        errors, warnings = [], []
        va.validate_document([target, dependent], None, errors, warnings, False, None, None, self.root, True)
        self.assertTrue(any("E_NUMBER_NOT_ANCHORED" in line and "assertion[1]" in line for line in errors))
        target["evidence_locator"]["number_locale"] = "decimal_comma"
        target["statement"] = "The referenced total was 12.5."
        target["object"] = "12.5"
        errors, warnings = [], []
        va.validate_document([target, dependent], None, errors, warnings, False, None, None, self.root, True)
        self.assertFalse(any("E_NUMBER_NOT_ANCHORED" in line for line in errors))

    def test_additional_fragment_uses_its_own_number_locale(self):
        claim = fixtures.base()
        claim.update(statement="The additional value was 12.5.", object="12.5")
        claim["evidence"]["fragment"] = "Main result."
        claim["evidence"]["additional_fragments"] = ["The additional value was 12,500."]
        claim["additional_locators"] = [{"source_file": "paper.pdf", "pages": [1], "number_locale": "decimal_point"}]
        claim["evidence_locator"]["number_locale"] = "decimal_comma"
        self.assertEqual(va.missing_numbers(claim, anchor_groups=va.assertion_numeric_anchor_groups(claim)), ["12.5"])

    def test_direction_check_ignores_unrelated_lower_dose_modifier(self):
        claim = fixtures.base()
        claim.update(statement="X was greater than Y in the lower-dose group.",
                     subject="X", predicate="greater_than", object="Y")
        claim["evidence"]["fragment"] = "X was 2 and Y was 1 in the lower-dose group."
        errors, warnings = [], []
        va.validate_document([claim], None, errors, warnings, False, None, None, self.root, True)
        self.assertFalse(any("E_RELATION_DIRECTION" in line for line in errors))

    def test_nonfinite_bbox_and_json_constants_are_rejected(self):
        self.assertFalse(va.valid_bbox([0, 0, float("nan"), 1]))
        self.assertFalse(va.valid_bbox([0, 0, float("inf"), 1]))
        self.assertTrue(va.valid_bbox([0, 0, 10, 1]))
        path = self.root / "nonfinite.json"
        path.write_text('{"bbox": [0, 0, NaN, 1]}', encoding="utf-8")
        with self.assertRaises(ValueError):
            va.read_json(path)

    def test_decimal_comma_and_grouping_variants_are_locale_aware(self):
        cases = [
            ("0,7", "auto", Decimal("0.7")),
            ("1,233,500", "auto", Decimal("1233500")),
            ("1.234.567,89", "auto", Decimal("1234567.89")),
            ("12,500", "decimal_comma", Decimal("12.500")),
            ("12,500", "auto", Decimal("12500")),
        ]
        for token, locale, expected in cases:
            with self.subTest(token=token, locale=locale):
                self.assertIn(expected, va.decimal_variants(token, locale))
        self.assertNotIn(Decimal("12.500"), va.decimal_variants("12,500", "auto"))

    def test_all_bundled_examples_match_schema_with_standard_library_fallback(self):
        schema = json.loads((SKILL_DIR / "assertion.schema.json").read_text(encoding="utf-8"))
        examples = json.loads((SKILL_DIR / "example-assertions.json").read_text(encoding="utf-8"))["assertions"]
        self.assertGreaterEqual(len(examples), 20)
        failures = {item["id"]: list(schema_fallback.iter_errors(item, schema)) for item in examples}
        failures = {key: value for key, value in failures.items() if value}
        self.assertEqual(failures, {})
        errors, warnings = [], []
        va.validate_document(examples, None, errors, warnings, False, None, None, SKILL_DIR, True)
        self.assertEqual(errors, [])

    def test_schema_is_self_contained_and_assertion_refs_work_without_urn_id(self):
        schema = json.loads((SKILL_DIR / "result.schema.json").read_text(encoding="utf-8"))
        self.assertTrue(schema["$id"].startswith("urn:"))
        self.assertNotIn("example.invalid", json.dumps(schema))
        self.assertNotIn('"assertion.schema.json"', json.dumps(schema))
        assertion_schema = json.loads((SKILL_DIR / "assertion.schema.json").read_text(encoding="utf-8"))
        self.assertNotIn("$id", assertion_schema)
        if importlib.util.find_spec("jsonschema") is None:
            self.skipTest("optional jsonschema is not installed; URN/self-containment checks already passed")
        import jsonschema
        self.assertEqual(self.assemble().returncode, 0)
        jsonschema.validate(json.loads(self.result.read_text(encoding="utf-8")), schema)
        jsonschema.validate(fixtures.base(), assertion_schema)
        # additional_locators.items 的内部 $ref 是 v0.2.0 在 jsonschema 4.17.3 下崩溃的路径。
        jsonschema.validate(fixtures.table_claim(False), assertion_schema)
        examples = json.loads((SKILL_DIR / "example-assertions.json").read_text(encoding="utf-8"))["assertions"]
        for example in examples:
            jsonschema.validate(example, assertion_schema)
        checked = self.validate()
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["schema_validation"]["status"], "checked")
        self.assertEqual(report["schema_validation"]["assertion_count"], 1)


if __name__ == "__main__":
    unittest.main()
