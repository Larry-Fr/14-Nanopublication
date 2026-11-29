#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从唯一权威断言/NDJSON 分块原子组装 result.json（仅标准库）。

示例：
  python scripts/assemble_result.py --case /input/case.json \
    --draft /app/work/result-draft.json --ndjson /app/work/assertions.ndjson \
    --authority /app/output/assertions.json --output /app/output/result.json

默认 assertions/claims 都是 ID 引用。只有 output_contract 明确声明对象数组，
或命令行显式指定 --claims-view objects / --assertions-view objects，才生成完整
对象兼容视图。对象永远由本脚本从 authority 深复制，模型不得分别编写两份。
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

SKILL_DIR = Path(__file__).resolve().parents[1]
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))
import validate_assertions as va  # noqa: E402

GENERATOR = "scripts/assemble_result.py"


def reject_constant(value):
    raise ValueError(f"JSON 不允许 {value}")


def load_json(path):
    p = Path(path)
    try:
        return json.loads(p.read_text(encoding="utf-8"), parse_constant=reject_constant)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"无法读取 JSON {p}: {exc}") from exc


def load_ndjson(paths):
    assertions = []
    for filename in paths:
        p = Path(filename)
        try:
            handle = p.open("r", encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"无法读取 NDJSON {p}: {exc}") from exc
        with handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line, parse_constant=reject_constant)
                except (json.JSONDecodeError, ValueError) as exc:
                    raise ValueError(f"NDJSON 解析失败 {p}:{line_number}: {exc}") from exc
                if not isinstance(item, dict):
                    raise ValueError(f"NDJSON 第 {p}:{line_number} 行不是断言对象")
                assertions.append(item)
    return assertions


def serialize_json(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def atomic_write_bytes(path, payload):
    """同目录临时文件 + os.replace，失败不破坏上一版正式产物。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def explicit_object_array(spec):
    """只识别显式对象数组契约；模糊的 "array" 默认 ID，避免输出膨胀。"""
    if isinstance(spec, dict):
        if spec.get("type") == "array" and isinstance(spec.get("items"), dict):
            items = spec["items"]
            if items.get("type") == "object" or "$ref" in items:
                return True
        for key in ("schema", "items", "value", "definition"):
            if key in spec and explicit_object_array(spec[key]):
                return True
        return False
    if isinstance(spec, str):
        normalized = spec.strip().lower().replace(" ", "")
        return bool(re.search(r"(?:array|list)(?:<|\[|\(|of)(?:object|dict|assertion|claim)", normalized)
                    or "完整断言对象" in spec or "断言对象数组" in spec)
    return False


def choose_view(field, requested, contract, draft):
    if requested != "auto":
        return requested
    if field in contract and explicit_object_array(contract[field]):
        return "objects"
    return "refs"


def automatic_status(assertions):
    if not assertions:
        return "undetermined"
    statuses = {a.get("status") for a in assertions}
    if statuses & {"unverified", "uncertain", "out_of_scope"}:
        return "partial"
    return "success"


def validate_authority(assertions):
    if not isinstance(assertions, list):
        raise ValueError("权威断言必须是 JSON 数组")
    vocab_path = SKILL_DIR / "controlled-vocabularies.json"
    vocab = va.load_vocab(str(vocab_path))
    if vocab is None:
        raise ValueError(f"受控词表缺失或损坏: {vocab_path}")
    errors, warnings = [], []
    va.validate_document(assertions, vocab, errors, warnings, False, None, None,
                         SKILL_DIR, structure_only=True)
    if errors:
        raise ValueError("权威断言结构/内部一致性校验失败：\n  " + "\n  ".join(errors))
    return warnings


def assemble(args):
    case = load_json(args.case) if args.case else {}
    if not isinstance(case, dict):
        raise ValueError("case.json 必须是对象")
    draft = load_json(args.draft) if args.draft else {}
    if not isinstance(draft, dict):
        raise ValueError("result draft 必须是对象")
    if args.ndjson:
        assertions = load_ndjson(args.ndjson)
        warnings = validate_authority(assertions)
        atomic_write_bytes(args.authority, serialize_json(assertions))
    else:
        assertions = load_json(args.authority)
        warnings = validate_authority(assertions)
    for warning in warnings:
        print(f"[warning] {warning}", file=sys.stderr)
    if any(not isinstance(a, dict) or not isinstance(a.get("id"), str) or not a["id"].strip() for a in assertions):
        raise ValueError("每条权威断言都必须有非空字符串 id")

    case_id = case.get("case_id", draft.get("case_id"))
    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError("case.json 或 draft 必须提供非空 case_id")
    if "case_id" in draft and draft["case_id"] != case_id:
        raise ValueError("draft.case_id 与 case.json 不一致")
    contract = case.get("output_contract", {})
    if not isinstance(contract, dict):
        raise ValueError("output_contract 必须是字段名到类型/schema 描述的对象")

    result = copy.deepcopy(draft)
    result["case_id"] = case_id
    result["assertions_file"] = Path(os.path.relpath(Path(args.authority).resolve(), Path(args.output).resolve().parent)).as_posix()
    result["assertions_sha256"] = hashlib.sha256(Path(args.authority).read_bytes()).hexdigest()
    result["view_generator"] = GENERATOR
    assertions_view = choose_view("assertions", args.assertions_view, contract, draft)
    claims_view = choose_view("claims", args.claims_view, contract, draft)
    ids = [a["id"] for a in assertions]
    result["assertions"] = copy.deepcopy(assertions) if assertions_view == "objects" else ids
    include_claims = "claims" in contract or "claims" in draft or args.claims_view != "auto"
    if include_claims:
        result["claims"] = copy.deepcopy(assertions) if claims_view == "objects" else ids
    else:
        result.pop("claims", None)
    result["status"] = automatic_status(assertions) if args.status == "auto" else args.status
    coverage = result.get("coverage")
    coverage_conflict = (isinstance(coverage, dict)
                         and bool(va.coverage_pages(coverage.get("included")) & va.coverage_pages(coverage.get("excluded"))))
    coverage_incomplete = (not (isinstance(coverage, dict) and coverage.get("complete") is True
                                and isinstance(coverage.get("included"), list) and isinstance(coverage.get("excluded"), list))
                           or coverage_conflict)
    if result["status"] == "success" and coverage_incomplete:
        result["status"] = "partial"
        print("[warning] success 需要无冲突的 coverage.included/excluded 且 complete=true；已自动降级为 partial", file=sys.stderr)
    result.setdefault("sources", [])
    result.setdefault("uncertainty", [])
    result.setdefault("change_records", [])
    if result["status"] == "partial" and not result["uncertainty"] and not result.get("note"):
        if coverage_conflict:
            result["uncertainty"] = ["coverage.included 与 coverage.excluded 存在页面交集，不能声明 success。"]
        elif coverage_incomplete:
            result["uncertainty"] = ["coverage.included/excluded/complete=true 未完整填写，不能声明 success。"]
        else:
            unresolved = sorted({a.get("status") for a in assertions} & {"unverified", "uncertain", "out_of_scope"})
            result["uncertainty"] = [f"存在未完成或不确定断言状态: {unresolved}；详见权威断言文件。"]
    for field in contract:
        if field not in result:
            result[field] = None
            print(f"[warning] output_contract 字段 {field!r} 无草稿值，已写 null；请按契约补全", file=sys.stderr)
    atomic_write_bytes(args.output, serialize_json(result))
    print(f"[ok] 权威断言: {args.authority}（{len(assertions)} 条）")
    print(f"[ok] result: {args.output}; status={result['status']}; assertions={assertions_view}; "
          f"claims={claims_view if include_claims else 'omitted'}")
    print("[ok] 下一步必须用 validate_result.py 加 --source（表格另加 --table-index）做源文认证")


def main(argv=None):
    parser = argparse.ArgumentParser(description="从权威 assertions/NDJSON 生成 result 引用或对象兼容视图")
    parser.add_argument("--case", help="输入 case.json，用于 case_id/output_contract")
    parser.add_argument("--draft", help="瘦信封草稿，提供 sources/coverage/run_notes/paper_meta 等")
    parser.add_argument("--ndjson", action="append", default=[], help="分块 NDJSON，可重复；给出时重建 authority")
    parser.add_argument("--authority", required=True, help="唯一权威 assertions.json 路径")
    parser.add_argument("--output", required=True, help="输出 result.json 路径")
    parser.add_argument("--assertions-view", choices=["auto", "refs", "objects"], default="auto")
    parser.add_argument("--claims-view", choices=["auto", "refs", "objects"], default="auto")
    parser.add_argument("--status", choices=["auto", "success", "partial", "undetermined", "refused"], default="auto")
    args = parser.parse_args(argv)
    try:
        assemble(args)
    except (OSError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
