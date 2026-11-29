#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""result.json 专用结构 + 契约 + 源文 + 数值 + 表格绑定校验器。

退出码：0=通过；1=校验失败（--strict 时 warning 也失败）；2=文件/用法错误。
没有 --source 时，除 unverified 外的断言状态都会失败；--structure-only 仅用于
明确标注的合成测试，不能认证真实结果。
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
for import_dir in (SKILL_DIR, SCRIPTS_DIR):
    if str(import_dir) not in sys.path:
        sys.path.insert(0, str(import_dir))
import validate_assertions as va  # noqa: E402
import assemble_result as assembler  # noqa: E402


def atomic_write_json(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def contract_array_item_type(spec):
    if assembler.explicit_object_array(spec):
        return "object"
    if isinstance(spec, dict):
        items = spec.get("items")
        if spec.get("type") == "array" and isinstance(items, dict) and items.get("type") == "string":
            return "string"
        for key in ("schema", "items", "value", "definition"):
            if key in spec:
                nested = contract_array_item_type(spec[key])
                if nested is not None:
                    return nested
    if isinstance(spec, str):
        normalized = spec.strip().lower().replace(" ", "")
        if normalized.startswith(("array<string", "array[string", "array(ofstring", "list<string")):
            return "string"
    return None


def validate_case_contract(result, case, errors):
    if not isinstance(case, dict):
        va.emit(errors, [], "error", "E_CASE_SHAPE", "--case 必须是 JSON 对象")
        return
    case_id = case.get("case_id")
    if case_id is not None and result.get("case_id") != case_id:
        va.emit(errors, [], "error", "E_CASE_ID_MISMATCH", "result.case_id 与 --case 的 case_id 不一致")
    contract = case.get("output_contract", {})
    if not isinstance(contract, dict):
        va.emit(errors, [], "error", "E_OUTPUT_CONTRACT", "case.output_contract 必须是对象")
        return
    for field, spec in contract.items():
        if field not in result:
            va.emit(errors, [], "error", "E_CONTRACT_FIELD", f"result 缺少 output_contract 字段: {field}")
            continue
        expected_item = contract_array_item_type(spec)
        if expected_item is not None:
            value = result[field]
            if expected_item == "object":
                valid = isinstance(value, list) and all(isinstance(item, dict) for item in value)
            else:
                valid = isinstance(value, list) and all(isinstance(item, str) for item in value)
            if not valid:
                va.emit(errors, [], "error", "E_CONTRACT_ITEM_TYPE",
                        f"result.{field}: output_contract 要求 array<{expected_item}>；当前值不符合")


def table_review_summary(assertions):
    pending, confirmed, rejected = [], [], []
    for assertion in assertions:
        if not isinstance(assertion, dict):
            continue
        locator = assertion.get("evidence_locator") or {}
        if not isinstance(locator, dict):
            continue
        binding = locator.get("table_binding")
        if not isinstance(binding, dict):
            continue
        item = {"id": assertion.get("id"), "human_review_status": binding.get("human_review_status")}
        status = binding.get("human_review_status")
        if status == "confirmed":
            confirmed.append(item)
        elif status == "rejected":
            rejected.append(item)
        else:
            pending.append(item)
    return {
        "automatic_semantic_proof": False,
        "limitation": "文本片段和页码相同不能证明行列绑定正确；单元格索引一致也不能完全证明表格语义。人工状态必须单独披露。",
        "pending": pending,
        "confirmed": confirmed,
        "rejected": rejected,
    }


def render_review_summary(assertions):
    claimed, with_evidence, with_crop = [], [], []
    for assertion in assertions:
        if not isinstance(assertion, dict):
            continue
        evidence = assertion.get("evidence") or {}
        if not isinstance(evidence, dict):
            continue
        if evidence.get("rendering_verified") is True:
            claimed.append(assertion.get("id"))
        render = evidence.get("render_evidence")
        if isinstance(render, dict):
            with_evidence.append(assertion.get("id"))
            if render.get("crop_path") and render.get("crop_sha256"):
                with_crop.append(assertion.get("id"))
    return {
        "automatic_semantic_proof": False,
        "limitation": "图像路径、bbox 与 SHA-256 只证明复核产物存在且未被替换；不能自动证明 rendered_fragment 的视觉读法正确。",
        "claimed": claimed,
        "with_image_evidence": with_evidence,
        "with_crop_evidence": with_crop,
    }


def text_semantics_summary(assertions):
    return {
        "automatic_semantic_proof": False,
        "claim_support_proven": False,
        "source_anchor_checked": [a.get("id") for a in assertions if isinstance(a, dict)],
        "limitation": "原文子串、数值锚、页码与方向/范围词检查只提供机械一致性；不能证明引文支撑主命题、主宾角色或范围正确。",
    }


def validate_schemas(result, assertions, result_schema_path, assertion_schema_path, errors, warnings):
    summary = {"enabled": True, "result_count": 0, "assertion_count": 0}
    try:
        import jsonschema
        engine = "jsonschema.Draft7Validator"
    except ImportError:
        import schema_fallback
        jsonschema = None
        engine = "standard-library Draft 7 subset"
    summary["engine"] = engine
    for label, instance, schema_path, code in (
            ("result", result, result_schema_path, "E_RESULT_SCHEMA"),
            ("assertions", assertions, assertion_schema_path, "E_ASSERTION_SCHEMA")):
        if schema_path is None:
            continue
        schema = va.read_json(schema_path)
        if jsonschema is not None:
            jsonschema.Draft7Validator.check_schema(schema)
            validator = jsonschema.Draft7Validator(schema)
        instances = instance if label == "assertions" else [instance]
        for index, item in enumerate(instances):
            if jsonschema is not None:
                problems = [("/".join(str(x) for x in problem.absolute_path), problem.message)
                            for problem in validator.iter_errors(item)]
            else:
                problems = [(message.split(":", 1)[0], message) for message in schema_fallback.iter_errors(item, schema)]
            for location, message in problems:
                va.emit(errors, warnings, "error", code, f"{label}[{index}] {location or '<root>'}: {message}")
        summary["result_count" if label == "result" else "assertion_count"] = len(instances)
    summary["status"] = "checked"
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="校验 result.json 及其唯一权威 assertions_file")
    parser.add_argument("file", help="/app/output/result.json")
    parser.add_argument("--case", help="原始 case.json；核对 case_id 与 output_contract 全部字段")
    parser.add_argument("--vocab", default=None, help="受控词表 JSON（默认同技能目录）")
    parser.add_argument("--source", action="append", default=[], help="source_file=pages.json，可重复")
    parser.add_argument("--table-index", action="append", default=[], help="source_file=table-cells.json，可重复")
    parser.add_argument("--pdf", action="append", default=[], help="source_file=实际.pdf，可重复；认证 PDF 哈希/物理页/bbox，需 PyMuPDF")
    parser.add_argument("--strict", action="store_true", help="warning 也计为失败")
    parser.add_argument("--structure-only", action="store_true", help="仅限合成结构测试；不是源文认证")
    parser.add_argument("--schema", default=str(SKILL_DIR / "result.schema.json"), help="result JSON Schema；默认随 Skill 加载")
    parser.add_argument("--assertion-schema", default=str(SKILL_DIR / "assertion.schema.json"), help="逐条断言 JSON Schema；默认随 Skill 加载")
    parser.add_argument("--no-schema", action="store_true", help="显式跳过 Schema（不推荐；最终自检不应使用）")
    parser.add_argument("--report", help="写机器可读 evidence_check.json")
    args = parser.parse_args(argv)
    path = Path(args.file)
    if not path.exists():
        print(f"[error] result 文件不存在: {path}", file=sys.stderr)
        return 2
    errors, warnings = [], []
    assertions = []
    schema_summary = {"enabled": False, "status": "skipped"}
    try:
        data = va.read_json(path)
        if not isinstance(data, dict) or "case_id" not in data:
            raise ValueError("输入必须是含 case_id 的 result.json；断言数组请用 validate_assertions.py")
        case = va.read_json(args.case) if args.case else None
        sources = va.SourceRegistry(args.source) if args.source else None
        tables = va.TableRegistry(args.table_index) if args.table_index else None
        pdfs = va.PdfRegistry(args.pdf) if args.pdf else None
        vocab_path = args.vocab or str(SKILL_DIR / "controlled-vocabularies.json")
        vocab = va.load_vocab(vocab_path)
        if vocab is None:
            raise ValueError(f"受控词表缺失或损坏: {vocab_path}")
        if case is not None:
            validate_case_contract(data, case, errors)
        count = va.validate_document(data, vocab, errors, warnings, args.strict, sources, tables,
                                     path.resolve().parent, args.structure_only, pdfs)
        assertions = va.load_result_assertions(data, path.resolve().parent, [], [])
        if not args.no_schema:
            schema_summary = validate_schemas(data, assertions, args.schema, args.assertion_schema, errors, warnings)
        if args.structure_only:
            warnings.append("[W_STRUCTURE_ONLY] 未做源文真实性认证；真实 result 不得使用本模式")
    except Exception as exc:
        print(f"[error] 输入/索引读取或校验初始化失败: {exc}", file=sys.stderr)
        return 2
    errors = list(dict.fromkeys(errors))
    warnings = list(dict.fromkeys(warnings))
    passed = not errors and not (args.strict and warnings)
    report = {
        "result_file": str(path),
        "case_file": args.case,
        "mode": "structure-only" if args.structure_only else "source-grounded",
        "source_bindings": args.source,
        "table_index_bindings": args.table_index,
        "pdf_bindings": args.pdf,
        "pdf_authentication": {
            "enabled": bool(args.pdf),
            "checks": ["pdf_sha256", "physical_page_mapping", "page_text_similarity", "table_bbox_readback"] if args.pdf else [],
            "limitation": "未提供 --pdf 时，source/page 索引没有独立 PDF 身份认证；即使提供，也不证明科学语义。",
        },
        "assertion_count": count,
        "passed": passed,
        "errors": errors,
        "warnings": warnings,
        "schema_validation": schema_summary,
        "table_semantics": table_review_summary(assertions),
        "render_semantics": render_review_summary(assertions),
        "text_semantics": text_semantics_summary(assertions),
    }
    if args.report:
        try:
            atomic_write_json(args.report, report)
        except OSError as exc:
            print(f"[error] 报告写入失败 {args.report}: {exc}", file=sys.stderr)
            return 2
    print(f"[info] 断言数量: {count}; 错误: {len(errors)}; 警告: {len(warnings)}; 模式: {report['mode']}")
    for line in errors:
        print(f"  [error] {line}")
    for line in warnings:
        print(f"  [warning] {line}")
    pending = report["table_semantics"]["pending"]
    if pending:
        print(f"[info] 表格人工语义复核 pending: {[x['id'] for x in pending]}（自动通过不等于语义已被人工证明）")
    if args.report:
        print(f"[info] 机器可读报告: {args.report}")
    if not passed:
        return 1
    print("[ok] 校验通过" if not args.structure_only else "[ok] 仅结构检查通过（非源文认证）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
