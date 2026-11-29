#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""validate_assertions.py 的合成对抗自测。

渲染证据使用临时目录中的伪图像字节，仅测试路径与哈希校验；不模拟视觉语义认证。

这些页面和表格是明确标注的合成校验夹具，只证明错误能否被拦截，
不冒充任何真实论文验证。打印的 core_exit 与 CLI 规则一致：有错误=1，
否则=0。真实论文回归须另传真实 --source/--table-index 运行 CLI。
"""
import copy
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import validate_assertions as va

PAGES = [
    "The big models were trained for 300,000 steps (3.5 days).",
    "Table 2. Species Earth Ocean Catalogued Predicted SE Catalogued Predicted SE\n"
    "Total 1,233,500 8,740,000 1,300,000 193,756 2,210,000 182,000",
    "The estimate was ,8.7 million (61.3 million SE) in the text layer.",
    "The mean was 0,7 ± 0,1 in the treatment group.",
    "Table 3. Value\nEukaryotes Total 7\nProkaryotes Total 7",
    "The ratio was 12,500.",
    "Both groups were compared (p ,0.03 2p ,0.001).",
    "There were 21 fields.",
    "Model A had lower error than Model B at 300,000 steps.",
    "The increase was ,14% in the text layer.",
]
TABLE_CELLS = [
    {"table_id": "Table 2", "page": 2, "row_key": "Total", "header_path": ["Earth", "Predicted"],
     "column_key": "Predicted", "cell_text": "8,740,000", "offset": {"row": 1, "column": 3}},
    {"table_id": "Table 2", "page": 2, "row_key": "Total", "header_path": ["Ocean", "Predicted"],
     "column_key": "Predicted", "cell_text": "2,210,000", "offset": {"row": 1, "column": 5}},
    {"table_id": "Table 3", "page": 5, "row_key": "Total", "row_path": ["Eukaryotes", "Total"],
     "header_path": ["Value"], "column_key": "Value", "cell_text": "7", "offset": {"row": 1, "column": 2}},
    {"table_id": "Table 3", "page": 5, "row_key": "Total", "row_path": ["Prokaryotes", "Total"],
     "header_path": ["Value"], "column_key": "Value", "cell_text": "7", "offset": {"row": 2, "column": 2}},
]
SM = {"paper_id": "synthetic-fixture", "title": "Synthetic validator fixture — not a paper",
      "authors": ["fixture"], "year": 2024}


def base():
    return {
        "id": "X-01", "claim_type": "empirical",
        "statement": "The big model trained for 300,000 steps.",
        "subject": "big model training", "predicate": "has_value", "object": "300,000 steps",
        "evidence": {"fragment": "The big models were trained for 300,000 steps (3.5 days).",
                     "quote": True, "evidence_type": "direct", "minimal_sufficient": True},
        "evidence_locator": {"source_file": "paper.pdf", "pages": [1]},
        "source_metadata": dict(SM),
        "confidence_basis": {"level": "high", "basis": "direct_quote", "explanation": None},
        "status": "verified",
    }


def table_claim(wrong=False):
    value = "8,740,000" if wrong else "2,210,000"
    return {
        "id": "T-01", "claim_type": "empirical",
        "statement": f"Table 2 Ocean predicted total is {value}.",
        "subject": "Ocean predicted total", "predicate": "has_value", "object": value,
        "evidence": {
            "fragment": "Total 1,233,500 8,740,000 1,300,000 193,756 2,210,000 182,000",
            "quote": True, "evidence_type": "direct", "minimal_sufficient": False,
            "additional_fragments": ["Species Earth Ocean Catalogued Predicted SE Catalogued Predicted SE"],
        },
        "evidence_locator": {
            "source_file": "paper.pdf", "pages": [2], "table": "Table 2",
            "table_binding": {"table_id": "Table 2", "row_key": "Total", "column_key": "Predicted",
                              "header_path": ["Ocean", "Predicted"], "cell_text": value,
                              "offset": {"row": 1, "column": 5},
                              "binding_note": "Total row × Ocean > Predicted header path → selected cell.",
                               "human_review_status": "pending", "human_reviewer": None,
                               "human_review_note": "合成夹具：自动索引一致不等于人工语义确认。"},
        },
        "additional_locators": [{"source_file": "paper.pdf", "pages": [2], "table": "Table 2"}],
        "source_metadata": dict(SM),
        "confidence_basis": {"level": "high", "basis": "table_extraction", "explanation": None},
        "status": "verified",
    }


def hierarchical_table_claim(row_path=None, row=1):
    a = {
        "id": "H-01", "claim_type": "empirical",
        "statement": "Eukaryotes total is 7.", "subject": "Eukaryotes total",
        "predicate": "has_value", "object": "7",
        "evidence": {
            "fragment": "Eukaryotes Total 7\nProkaryotes Total 7", "quote": True,
            "evidence_type": "direct", "minimal_sufficient": False,
            "additional_fragments": ["Table 3. Value"],
        },
        "evidence_locator": {
            "source_file": "paper.pdf", "pages": [5], "table": "Table 3",
            "table_binding": {
                "table_id": "Table 3", "row_key": "Total", "header_path": ["Value"],
                "column_key": "Value", "cell_text": "7", "offset": {"row": row, "column": 2},
                "binding_note": "Hierarchical Total row × Value column.",
                "human_review_status": "pending", "human_reviewer": None,
            },
        },
        "additional_locators": [{"source_file": "paper.pdf", "pages": [5], "table": "Table 3"}],
        "source_metadata": dict(SM),
        "confidence_basis": {"level": "high", "basis": "table_extraction", "explanation": None},
        "status": "verified",
    }
    if row_path is not None:
        a["evidence_locator"]["table_binding"]["row_path"] = row_path
    return a


def numeric_claim(statement, object_value, page=4, locale="auto"):
    raw = PAGES[page - 1]
    a = base()
    a.update(statement=statement, object=object_value)
    a["evidence"]["fragment"] = raw
    a["evidence_locator"].update(pages=[page], number_locale=locale)
    return a


def corrupted_symbol_claim():
    raw = PAGES[6]
    a = base()
    a.update(statement="Both groups were compared (p ,0.03 2p ,0.001).",
             object="p ,0.03 2p ,0.001")
    a["evidence"]["fragment"] = raw
    a["evidence_locator"]["pages"] = [7]
    return a


def degraded():
    a = base()
    a.update(status="unverified", quality_flags=["source_unavailable"])
    a["evidence"] = {"fragment": None, "quote": False, "evidence_type": None, "minimal_sufficient": False}
    a["confidence_basis"] = {"level": "low", "basis": None, "explanation": "No source available."}
    return a


def result_doc(refs, status="success"):
    return {
        "case_id": "synthetic-test", "assertions_file": "assertions.json",
        "assertions": refs, "claims": list(refs), "status": status,
        "sources": [{"source_file": "paper.pdf", "source_type": "pdf", "page_count": len(PAGES)}],
        "coverage": {"included": ["synthetic pages"], "excluded": [], "complete": True},
        "uncertainty": [], "change_records": [], "note": "Synthetic validator fixture only.",
    }


class Harness:
    def __init__(self):
        configured_root = os.environ.get("NANOPUB_TEST_TMP")
        if configured_root:
            self.temp = None
            self.root = Path(configured_root) / "core"
            self.root.mkdir(parents=True, exist_ok=True)
        else:
            self.temp = tempfile.TemporaryDirectory(prefix="nanopub-core-fixtures-")
            self.root = Path(self.temp.name)
        self.render_image = self.root / "render-p3.png"
        self.render_image.write_bytes(b"SYNTHETIC-IMAGE-BYTES-NOT-A-VISUAL-PROOF")
        self.vocab = va.load_vocab(str(Path(__file__).with_name("controlled-vocabularies.json")))
        self.sources = va.SourceRegistry([])
        self.sources.single = va.SourceDocument("paper.pdf", {i: x for i, x in enumerate(PAGES, 1)})
        self.sources.docs = {"paper.pdf": self.sources.single}
        self.tables = va.TableRegistry([])
        self.tables.cells = {"paper.pdf": TABLE_CELLS}
        self.tables.anchors = {"paper.pdf": []}
        self.tables._duplicate_warned = set()
        self.tables.any = True
        self.failures = []
        self.count = 0

    def render_record(self):
        return {
            "page": 3, "bbox": [0, 0, 100, 100],
            "image_path": str(self.render_image),
            "image_sha256": hashlib.sha256(self.render_image.read_bytes()).hexdigest(),
            "rendered_at": "2026-11-27T10:00:00+00:00",
            "reviewer_type": "agent", "reviewer": "synthetic-test-agent",
        }

    def invoke(self, name, doc, expected_exit, expected_code=None, source=True, table=False, authority=None):
        self.count += 1
        errors, warnings = [], []
        # result 信封的权威文件读取被内存替身替代；其余逻辑与 CLI 完全相同。
        with patch.object(va, "read_json", return_value=authority):
            va.validate_document(doc, self.vocab, errors, warnings, False,
                                 self.sources if source else None,
                                 self.tables if table else None,
                                 self.root, False)
        core_exit = 1 if errors else 0
        output = "\n".join(errors + warnings)
        ok = core_exit == expected_exit and (expected_code is None or expected_code in output)
        print(f"{'PASS' if ok else 'FAIL'} {name:30s} core_exit={core_exit} expected={expected_exit} code={expected_code or '-'}")
        if not ok:
            self.failures.append(name)
            print(output)

    def run(self):
        print("SYNTHETIC VALIDATOR CORE TESTS ONLY — NOT REAL-PAPER VERIFICATION")
        self.invoke("valid_quote", [base()], 0)
        a = base(); a["evidence"]["fragment"] = "This sentence was never in the source."
        self.invoke("fabricated_fragment", [a], 1, "E_QUOTE_NOT_FOUND")
        a = base(); a["evidence"]["fragment"] = "A fabricated paraphrase."
        a["evidence"]["quote"] = False; a["confidence_basis"]["basis"] = "direct_paraphrase"
        self.invoke("fake_paraphrase_fragment", [a], 1, "E_FRAGMENT_NOT_FOUND")
        a = base(); a["object"] = "500,000 steps"
        self.invoke("fabricated_number", [a], 1, "E_NUMBER_NOT_ANCHORED")
        a = base(); a["object"] = "500,000 steps"
        a["evidence"]["additional_fragments"] = ["500,000 steps"]
        a["additional_locators"] = [{"source_file": "paper.pdf", "pages": [1]}]
        self.invoke("fake_additional_anchor", [a], 1, "E_QUOTE_NOT_FOUND")
        a = base(); a["confidence_basis"]["basis"] = None
        self.invoke("verified_null_basis", [a], 1, "E_VERIFIED_BASIS")
        a = base(); a["evidence_locator"]["pages"] = [99]
        self.invoke("page_out_of_range", [a], 1, "E_PAGE_OUT_OF_RANGE")
        a1, a2 = base(), base(); a2["id"] = "X-02"
        self.invoke("duplicate_content", [a1, a2], 1, "E_DUPLICATE_ASSERTION")
        a = base(); a["source_metadata"] = {}
        self.invoke("empty_source_metadata", [a], 1, "E_SOURCE_METADATA_REQUIRED")
        a = base(); a["source_metadata"]["year"] = "2024"
        self.invoke("year_string_rejected", [a], 1, "E_YEAR")
        a = base(); a.pop("claim_type")
        self.invoke("claim_type_required", [a], 1, "E_REQUIRED")
        self.invoke("no_source_verified", [base()], 1, "E_SOURCE_REQUIRED", source=False)
        a = base(); a["evidence_locator"]["source_file"] = "wrong.pdf"
        self.invoke("source_alias_mismatch", [a], 1, "E_SOURCE_REQUIRED")
        a = base(); a["status"] = "uncertain"
        self.invoke("no_source_uncertain", [a], 1, "E_SOURCE_REQUIRED", source=False)
        self.invoke("no_source_downgraded", [degraded()], 0, source=False)
        a = degraded(); a["evidence_locator"]["pages"] = [99]
        self.invoke("downgraded_wrong_page", [a], 1, "E_PAGE_OUT_OF_RANGE")
        self.invoke("empty_success", result_doc([]), 1, "E_EMPTY_SUCCESS", source=False, authority=[])
        self.invoke("success_with_unverified", result_doc(["X-01"]), 1, "E_SUCCESS_UNVERIFIED",
                    source=False, authority=[degraded()])
        self.invoke("valid_result_refs", result_doc(["X-01"]), 0, authority=[base()])
        wrong_refs = result_doc(["X-01"]); wrong_refs["claims"] = ["OTHER"]
        self.invoke("claims_ref_mismatch", wrong_refs, 1, "E_RESULT_REF_MISMATCH", authority=[base()])
        self.invoke("valid_table_binding", [table_claim(False)], 0, table=True)
        self.invoke("wrong_table_binding", [table_claim(True)], 1, "E_TABLE_BINDING_MISMATCH", table=True)
        self.invoke("table_without_index", [table_claim(False)], 1, "E_TABLE_INDEX_REQUIRED")
        a = table_claim(False); a["evidence_locator"]["table_binding"]["human_review_status"] = "rejected"
        self.invoke("table_human_rejected", [a], 1, "E_TABLE_REVIEW_REJECTED", table=True)
        a = table_claim(False); a["quality_flags"] = ["table_binding_uncertain"]
        self.invoke("table_uncertain_not_verified", [a], 1, "E_TABLE_UNCERTAIN_VERIFIED", table=True)
        self.invoke("decimal_comma_normalized", [numeric_claim("The mean is 0.7 ± 0.1.", "0.7 ± 0.1")], 0)
        self.invoke("decimal_comma_tenfold_error", [numeric_claim("The mean is 7 ± 1.", "7 ± 1")], 1, "E_NUMBER_NOT_ANCHORED")
        self.invoke("explicit_three_decimal_comma", [numeric_claim("The ratio is 12.500.", "12.500", 6, "decimal_comma")], 0)
        self.invoke("ambiguous_comma_not_overaccepted", [numeric_claim("The ratio is 12.500.", "12.500", 6, "auto")], 1, "E_NUMBER_NOT_ANCHORED")
        self.invoke("hierarchical_row_path", [hierarchical_table_claim(["Eukaryotes", "Total"], 1)], 0, table=True)
        self.invoke("duplicate_row_requires_path", [hierarchical_table_claim(None, 1)], 1, "E_TABLE_ROW_PATH_REQUIRED", table=True)
        self.invoke("same_value_wrong_row_path", [hierarchical_table_claim(["Prokaryotes", "Total"], 1)], 1, "E_TABLE_BINDING_MISMATCH", table=True)
        self.invoke("corrupt_relation_symbol", [corrupted_symbol_claim()], 1, "E_TEXT_CORRUPTION_UNRESOLVED")

        raw = ",8.7 million (61.3 million SE)"
        a = base()
        a.update(statement="The estimate is ~8.7 million (±1.3 million SE).",
                 object="~8.7 million (±1.3 million SE)", quality_flags=["text_layer_corruption"])
        a["evidence"] = {
            "fragment": raw, "raw_fragment": raw,
            "rendered_fragment": "~8.7 million (±1.3 million SE)", "rendering_verified": True,
            "normalization_note": "text layer ,→rendered ~ and 6→±; raw remains unchanged",
            "text_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "render_evidence": self.render_record(),
            "quote": True, "evidence_type": "direct", "minimal_sufficient": True,
        }
        a["evidence_locator"]["pages"] = [3]
        self.invoke("valid_raw_rendered", [a], 0)
        bad = copy.deepcopy(a); bad["evidence"]["rendering_verified"] = False
        self.invoke("unverified_rendering", [bad], 1, "E_RENDERING_UNVERIFIED")
        no_artifact = copy.deepcopy(a); no_artifact["evidence"].pop("render_evidence")
        self.invoke("rendering_without_artifact", [no_artifact], 1, "E_RENDER_EVIDENCE_REQUIRED")
        wrong_hash = copy.deepcopy(a); wrong_hash["evidence"]["render_evidence"]["image_sha256"] = "0" * 64
        self.invoke("rendering_hash_mismatch", [wrong_hash], 1, "E_RENDER_EVIDENCE_HASH_MISMATCH")
        silent = copy.deepcopy(a)
        for key in ("rendered_fragment", "rendering_verified", "normalization_note", "render_evidence"):
            silent["evidence"].pop(key)
        self.invoke("silent_symbol_corruption", [silent], 1, "E_NUMBER_NOT_ANCHORED")

        a = table_claim(False); a["confidence_basis"]["basis"] = "direct_quote"; a["evidence_locator"].pop("table_binding")
        self.invoke("table_direct_quote_bypass", [a], 1, "E_TABLE_BINDING_REQUIRED", table=True)
        a = table_claim(False); a["confidence_basis"]["basis"] = "direct_quote"
        self.invoke("table_basis_mismatch", [a], 1, "E_TABLE_BASIS_MISMATCH", table=True)
        a = base(); a.update(statement="All models trained for 300,000 steps.")
        self.invoke("scope_broadening", [a], 1, "E_SCOPE_MISMATCH")
        a = numeric_claim("Model A had greater error than Model B at 300,000 steps.", "300,000 steps", 9)
        a["predicate"] = "greater_than"
        self.invoke("relation_reversal", [a], 1, "E_RELATION_DIRECTION")
        a = base(); a.update(statement="Higher taxon approach estimates known species.", subject="higher taxon approach",
                             object="known species", predicate="predicts")
        self.invoke("unrelated_evidence_warning", [a], 0, "W_SUBJECT_NOT_IN_EVIDENCE")
        target = numeric_claim("There were 21 fields.", "21", 8); target["id"] = "D-01"
        dependent = base(); dependent["id"] = "D-02"
        dependent["statement"] = "Across 21 fields (D-01), big models trained for 300,000 steps."
        dependent["conditions"] = ["21 fields (D-01)"]; dependent["condition_refs"] = ["D-01"]
        self.invoke("condition_ref_numeric_anchor", [target, dependent], 0)
        bad = copy.deepcopy(dependent); bad["condition_refs"] = ["D-99"]
        self.invoke("unknown_condition_ref", [target, bad], 1, "E_CONDITION_REF_UNKNOWN")
        a = numeric_claim("The increase was ~14%.", "~14%", 10)
        self.invoke("leading_comma_percent_corruption", [a], 1, "E_TEXT_CORRUPTION_UNRESOLVED")
        incomplete = result_doc(["X-01"]); incomplete.pop("coverage")
        self.invoke("success_without_coverage", incomplete, 1, "E_COVERAGE_REQUIRED", authority=[base()])
        print(f"\n{self.count - len(self.failures)}/{self.count} harness checks passed")
        return 1 if self.failures else 0


def main():
    harness = Harness()
    try:
        return harness.run()
    finally:
        if harness.temp is not None:
            harness.temp.cleanup()


if __name__ == "__main__":
    sys.exit(main())
