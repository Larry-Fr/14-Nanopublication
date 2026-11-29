#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 PyMuPDF page.find_tables() 生成待人工复核的 table-cells.json 候选索引。

示例：
  python scripts/build_table_cells.py --pdf /input/paper.pdf \
    --source-file paper.pdf --pages 5,7-8 --header-rows 1 \
    --table-id 5:1=Table2 --output /app/work/table-cells.json

本工具只生成候选单元格，不证明行列语义。row_path/header_path 必须对照渲染页
复核；空表头、合并单元格或不确定行层次不得直接用于 verified 断言。
核心校验器不依赖 PyMuPDF；仅本生成器需要可选依赖 ``pymupdf``。
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

GENERATOR = "scripts/build_table_cells.py"
STRATEGIES = ("lines", "text")
CAPTION_RE = re.compile(r"^Table\s+\d+\s*\.(?:\s+.*)?$")
GRAND_TOTAL_RE = re.compile(r"^grand\s+total\b", re.IGNORECASE)


def parse_pages(value):
    pages = set()
    for part in (value or "").split(","):
        part = part.strip()
        if not part:
            continue
        match = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not match:
            raise ValueError(f"页码范围非法: {part!r}；示例 5,7-8")
        start, end = int(match.group(1)), int(match.group(2) or match.group(1))
        if start < 1 or end < start:
            raise ValueError(f"页码范围非法: {part!r}")
        pages.update(range(start, end + 1))
    if not pages:
        raise ValueError("--pages 至少需要一页")
    return sorted(pages)


def parse_table_ids(values):
    """Parse unique ``page:index=id`` mappings (both numbers are 1-based)."""
    result = {}
    used_ids = {}
    for value in values or []:
        match = re.fullmatch(r"\s*(\d+)\s*:\s*(\d+)\s*=\s*([^=]+?)\s*", value or "")
        if not match:
            raise ValueError(f"--table-id 必须为 页码:表序号=表编号: {value!r}；示例 5:1=Table2")
        page, index = int(match.group(1)), int(match.group(2))
        table_id = match.group(3).strip()
        if page < 1 or index < 1 or not table_id:
            raise ValueError(f"--table-id 页码和表序号必须从 1 开始，且表编号非空: {value!r}")
        key = (page, index)
        if key in result:
            raise ValueError(f"--table-id 重复映射 {page}:{index}")
        if table_id in used_ids:
            old_page, old_index = used_ids[table_id]
            raise ValueError(
                f"--table-id 表编号重复: {table_id!r} ({old_page}:{old_index} 与 {page}:{index})"
            )
        result[key] = table_id
        used_ids[table_id] = key
    return result


def clean_label(value):
    return value.strip() if isinstance(value, str) else ""


def normalize_whitespace(value):
    """Normalize whitespace only; do not alter punctuation, digits, or case."""
    return re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""


def normalize_bbox(value):
    """Return a finite, positive-area [x0, y0, x1, y1], or None."""
    if value is None or isinstance(value, (str, bytes, dict)):
        return None
    try:
        items = list(value)
    except (TypeError, ValueError):
        return None
    if len(items) != 4 or any(isinstance(item, bool) or not isinstance(item, (int, float))
                              for item in items):
        return None
    bbox = [float(item) for item in items]
    if not all(math.isfinite(item) for item in bbox):
        return None
    x0, y0, x1, y1 = bbox
    if x1 <= x0 or y1 <= y0:
        return None
    return bbox


def detect_caption(matrix):
    """Conservatively detect a spanning first row such as ``Table 2. Title``."""
    if not isinstance(matrix, list) or not matrix or not isinstance(matrix[0], list):
        return None
    populated = [(index, clean_label(value)) for index, value in enumerate(matrix[0])
                 if clean_label(value)]
    if len(populated) != 1:
        return None
    column_index, text = populated[0]
    if not CAPTION_RE.fullmatch(text):
        return None
    return {"text": text, "row_index": 0, "column_index": column_index}


def _header_grid(rows, header_rows, row_label_columns, column_count):
    """Forward-fill merged parent headers, without changing the source matrix."""
    grid = [list(row) for row in rows]
    for header_index in range(header_rows):
        previous = ""
        for column_index in range(row_label_columns, column_count):
            label = clean_label(grid[header_index][column_index])
            if label:
                previous = label
            elif previous:
                grid[header_index][column_index] = previous
    return grid


def _rectangular_flat_bboxes(matrix, cell_bboxes, column_count):
    """Allow the legacy flat mapping only for an exact rectangular shape."""
    if not isinstance(cell_bboxes, (list, tuple)) or not matrix:
        return None
    if any(not isinstance(row, list) or len(row) != column_count for row in matrix):
        return None
    if len(cell_bboxes) != len(matrix) * column_count:
        return None
    return cell_bboxes


def _shaped_bbox(table_rows, row_index, column_index):
    if not isinstance(table_rows, (list, tuple)) or row_index >= len(table_rows):
        return None
    row = table_rows[row_index]
    row_cells = getattr(row, "cells", None)
    if not isinstance(row_cells, (list, tuple)) or column_index >= len(row_cells):
        return None
    return normalize_bbox(row_cells[column_index])


def _readback(page, bbox, cell_text):
    """Attach bbox readback status, using whitespace-only text comparison."""
    if bbox is None:
        return "missing", None
    getter = getattr(page, "get_textbox", None) if page is not None else None
    if not callable(getter):
        return "unavailable", None
    try:
        value = getter(tuple(bbox))
    except Exception:
        return "missing", None
    if not isinstance(value, str):
        return "missing", None
    readback = normalize_whitespace(value)
    expected = normalize_whitespace(cell_text)
    if not readback and expected:
        return "missing", readback
    return ("match" if readback == expected else "mismatch"), readback


def matrix_to_cells(matrix, table_id, page, header_rows=1, row_label_columns=1,
                    cell_bboxes=None, table_rows=None, readback_page=None):
    """把 find_tables().extract() 矩阵转换为保守的候选单元格索引。

    ``table_rows`` 是 PyMuPDF 的 ``table.rows``；其二维 cells 形状优先于平坦的
    ``table.cells``。caption 被排除在语义矩阵之外，但 offset 和 bbox 仍使用原矩阵
    行号。offset 包含表头行，1 起。仅含行标签而无数据值的行被视作候选分节标题。
    """
    if not isinstance(matrix, list) or not matrix or not all(isinstance(row, list) for row in matrix):
        raise ValueError(f"{table_id}: 表格矩阵为空或不是二维数组")
    column_count = max(len(row) for row in matrix)
    if column_count == 0:
        raise ValueError(f"{table_id}: 表格没有列")

    caption = detect_caption(matrix)
    caption_offset = 1 if caption else 0
    semantic_matrix = matrix[caption_offset:]
    if type(header_rows) is not int or not 1 <= header_rows < len(semantic_matrix):
        raise ValueError(f"{table_id}: --header-rows 必须在 1 与矩阵行数-1 之间（caption 不计）")
    if type(row_label_columns) is not int or not 1 <= row_label_columns < column_count:
        raise ValueError(f"{table_id}: --row-label-columns 必须在 1 与列数-1 之间")

    rows = [row + [None] * (column_count - len(row)) for row in semantic_matrix]
    headers = _header_grid(rows, header_rows, row_label_columns, column_count)
    flat_bboxes = _rectangular_flat_bboxes(matrix, cell_bboxes, column_count)
    cells = []
    current_section = None
    for semantic_row_index in range(header_rows, len(rows)):
        original_row_index = semantic_row_index + caption_offset
        row = rows[semantic_row_index]
        if all(not clean_label(value) for value in row):
            continue
        labels = [clean_label(row[index]) for index in range(row_label_columns)]
        labels = [label for label in labels if label]
        data_values = row[row_label_columns:]
        is_grand_total = any(GRAND_TOTAL_RE.match(label) for label in labels)
        if labels and all(not clean_label(value) for value in data_values):
            current_section = None if is_grand_total else labels[-1]
            continue
        row_path = list(labels)
        if current_section and not is_grand_total and (not row_path or row_path[0] != current_section):
            row_path.insert(0, current_section)
        if is_grand_total:
            current_section = None
        row_key = labels[-1] if labels else ""
        for column_index in range(row_label_columns, column_count):
            header_path = [clean_label(headers[h][column_index]) for h in range(header_rows)]
            header_path = [label for label in header_path if label]
            # Vertically repeated merged labels do not add another semantic level.
            header_path = [label for index, label in enumerate(header_path)
                           if index == 0 or label != header_path[index - 1]]
            raw_text = row[column_index]
            cell_text = raw_text if isinstance(raw_text, str) else ""
            cell = {
                "table_id": table_id,
                "page": page,
                "physical_page": page,
                "pdf_page_index": page - 1,
                "row_key": row_key,
                "row_path": row_path,
                "header_path": header_path,
                "column_key": header_path[-1] if header_path else None,
                "cell_text": cell_text,
                "offset": {"row": original_row_index + 1, "column": column_index + 1},
                "extraction_method": "pymupdf.find_tables",
                "extraction_status": "candidate",
                "needs_review": True,
            }
            bbox = None
            if isinstance(table_rows, (list, tuple)):
                bbox = _shaped_bbox(table_rows, original_row_index, column_index)
            elif flat_bboxes is not None:
                flat_index = original_row_index * column_count + column_index
                bbox = normalize_bbox(flat_bboxes[flat_index])
            if bbox is not None:
                cell["bbox"] = bbox
            bbox_status, bbox_readback = _readback(readback_page, bbox, cell_text)
            cell["bbox_status"] = bbox_status
            cell["bbox_readback"] = bbox_readback
            cells.append(cell)
    return cells


def table_quality(cells):
    total = len(cells)
    empty = sum(not normalize_whitespace(cell.get("cell_text")) for cell in cells)
    nonempty = total - empty
    nonempty_headers = sum(bool(cell.get("header_path")) for cell in cells)
    valid_bboxes = sum(normalize_bbox(cell.get("bbox")) is not None for cell in cells)
    status_counts = {}
    for cell in cells:
        status = cell.get("bbox_status", "missing")
        status_counts[status] = status_counts.get(status, 0) + 1
    errors = []
    if nonempty == 0:
        errors.append("no usable cells")
    if total == 0 or empty * 100 > total * 30:
        errors.append("empty cell_text exceeds 30%")
    if nonempty_headers == 0:
        errors.append("no nonempty headers")
    return {
        "cell_count": total,
        "usable_cell_count": nonempty,
        "nonempty_cell_count": nonempty,
        "empty_cell_count": empty,
        "empty_cell_ratio": (empty / total if total else 1.0),
        "nonempty_header_cell_count": nonempty_headers,
        "valid_bbox_count": valid_bboxes,
        "bbox_status_counts": status_counts,
        "passed": not errors,
        "errors": errors,
    }


def enforce_quality(table):
    quality = table["quality"]
    if not quality["passed"]:
        raise ValueError(f"{table['table_id']}: 候选质量检查失败: {', '.join(quality['errors'])}")


def _matrix_signature(matrix):
    return json.dumps(matrix, ensure_ascii=False, separators=(",", ":"), default=str)


def _candidate_order(candidate):
    bbox = candidate.get("bbox")
    if bbox is None:
        prefix = (1, 0.0, 0.0, 0.0, 0.0)
    else:
        prefix = (0, bbox[1], bbox[0], bbox[3], bbox[2])
    return prefix + (candidate["signature"], STRATEGIES.index(candidate["strategy"]),
                     candidate["detection_index"])


def _area(bbox):
    return (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])


def _same_table(left, right):
    left_bbox, right_bbox = left.get("bbox"), right.get("bbox")
    if left_bbox is not None and right_bbox is not None:
        x0 = max(left_bbox[0], right_bbox[0])
        y0 = max(left_bbox[1], right_bbox[1])
        x1 = min(left_bbox[2], right_bbox[2])
        y1 = min(left_bbox[3], right_bbox[3])
        intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
        smaller = min(_area(left_bbox), _area(right_bbox))
        return smaller > 0 and intersection / smaller >= 0.60
    return left["signature"] == right["signature"]


def _candidate_score(candidate):
    quality = candidate["quality"]
    problems = sum(quality["bbox_status_counts"].get(status, 0)
                   for status in ("mismatch", "missing"))
    return (
        quality["nonempty_cell_count"],
        -quality["empty_cell_count"],
        quality["valid_bbox_count"],
        quality["bbox_status_counts"].get("match", 0),
        -problems,
        quality["nonempty_header_cell_count"],
    )


def select_candidates(candidates, strategy):
    """Select deterministic per-page candidates; auto deduplicates strategy hits."""
    usable = [candidate for candidate in candidates
              if strategy != "auto" or candidate["quality"]["nonempty_cell_count"] > 0]
    if strategy != "auto":
        return sorted(usable, key=_candidate_order)
    groups = []
    for candidate in sorted(usable, key=_candidate_order):
        for group in groups:
            if any(_same_table(candidate, other) for other in group):
                group.append(candidate)
                break
        else:
            groups.append([candidate])
    selected = [max(group, key=_candidate_score) for group in groups]
    return sorted(selected, key=_candidate_order)


def _make_candidate(table, page, page_number, strategy_name, detection_index,
                    header_rows, row_label_columns):
    temporary_id = f"p{page_number}-{strategy_name}-{detection_index}"
    matrix = table.extract()
    # Validate before quality scoring so malformed candidates cannot look merely empty.
    if not isinstance(matrix, list) or not matrix:
        raise ValueError(f"{temporary_id}: 表格矩阵为空")
    cells = matrix_to_cells(
        matrix, temporary_id, page_number, header_rows, row_label_columns,
        getattr(table, "cells", None), getattr(table, "rows", None), page,
    )
    return {
        "matrix": matrix,
        "caption": detect_caption(matrix),
        "cells": cells,
        "quality": table_quality(cells),
        "bbox": normalize_bbox(getattr(table, "bbox", None)),
        "strategy": strategy_name,
        "detection_index": detection_index,
        "signature": _matrix_signature(matrix),
    }


def _anchors_for(table_id, candidate, header_rows):
    anchors = []
    page = candidate["cells"][0]["page"] if candidate["cells"] else candidate["page"]
    page_index = page - 1
    caption = candidate["caption"]
    if caption:
        anchors.append({
            "anchor_id": f"{table_id}-caption",
            "table_id": table_id,
            "kind": "caption",
            "page": page,
            "physical_page": page,
            "pdf_page_index": page_index,
            "fragment": normalize_whitespace(caption["text"]),
            "offset": {"row": 1, "column": caption["column_index"] + 1},
        })
    caption_offset = 1 if caption else 0
    header_values = []
    for row in candidate["matrix"][caption_offset:caption_offset + header_rows]:
        header_values.extend(clean_label(value) for value in row if clean_label(value))
    fragment = normalize_whitespace(" ".join(header_values))
    if fragment:
        anchors.append({
            "anchor_id": f"{table_id}-header",
            "table_id": table_id,
            "kind": "header",
            "page": page,
            "physical_page": page,
            "pdf_page_index": page_index,
            "fragment": fragment,
            "offset": {"row": caption_offset + 1, "column": 1},
            "header_rows": header_rows,
        })
    return anchors


def _pymupdf_version(fitz):
    version = getattr(fitz, "__version__", None) or getattr(fitz, "VersionBind", None)
    if version is None:
        version_info = getattr(fitz, "version", None)
        if isinstance(version_info, (list, tuple)) and version_info:
            version = version_info[0]
    return str(version) if version is not None else None


def _pdf_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_pdf_details(pdf_path, pages, table_ids, header_rows, row_label_columns,
                        strategy="auto", source_file=None, fitz_module=None):
    """Build the complete candidate document without writing it.

    ``fitz_module`` is an intentional test seam; normal callers leave it unset so the
    optional PyMuPDF import remains local to PDF extraction.
    """
    if strategy not in ("auto",) + STRATEGIES:
        raise ValueError(f"未知表格策略: {strategy!r}")
    if fitz_module is None:
        try:
            import fitz  # PyMuPDF
        except ImportError as exc:
            raise RuntimeError("缺少可选依赖 PyMuPDF；请运行 python -m pip install pymupdf，或手工建立候选索引") from exc
    else:
        fitz = fitz_module

    pdf_hash = _pdf_sha256(pdf_path)
    output_tables = []
    output_cells = []
    anchors = []
    page_mappings = []
    warnings = []
    final_ids = set()
    with fitz.open(pdf_path) as document:
        page_count = len(document)
        for page_number in pages:
            if page_number > page_count:
                raise ValueError(f"PDF 只有 {page_count} 页，请求页 {page_number} 越界")
            page = document[page_number - 1]
            if not hasattr(page, "find_tables"):
                raise RuntimeError("当前 PyMuPDF 不支持 page.find_tables()；请升级到带表格提取功能的版本")
            candidates = []
            actual_strategies = STRATEGIES if strategy == "auto" else (strategy,)
            for strategy_name in actual_strategies:
                try:
                    found = page.find_tables(strategy=strategy_name)
                except Exception as exc:
                    message = f"第 {page_number} 页 {strategy_name} 策略失败: {exc}"
                    if strategy == "auto":
                        warnings.append(message)
                        continue
                    raise RuntimeError(message) from exc
                tables = getattr(found, "tables", found)
                if tables is None:
                    tables = []
                for detection_index, table in enumerate(tables, 1):
                    try:
                        candidate = _make_candidate(
                            table, page, page_number, strategy_name, detection_index,
                            header_rows, row_label_columns,
                        )
                    except (TypeError, ValueError, RuntimeError) as exc:
                        if strategy == "auto":
                            warnings.append(f"第 {page_number} 页 {strategy_name} 候选 {detection_index} 被忽略: {exc}")
                            continue
                        raise
                    candidate["page"] = page_number
                    candidates.append(candidate)
            selected = select_candidates(candidates, strategy)
            page_table_ids = []
            for table_index, candidate in enumerate(selected, 1):
                table_id = table_ids.get((page_number, table_index), f"p{page_number}-t{table_index}")
                if table_id in final_ids:
                    raise ValueError(f"最终表编号重复: {table_id!r}")
                final_ids.add(table_id)
                page_table_ids.append(table_id)
                for cell in candidate["cells"]:
                    cell["table_id"] = table_id
                metadata = {
                    "table_id": table_id,
                    "page": page_number,
                    "physical_page": page_number,
                    "pdf_page_index": page_number - 1,
                    "table_index": table_index,
                    "strategy": candidate["strategy"],
                    "requested_strategy": strategy,
                    "bbox": candidate["bbox"],
                    "matrix_row_count": len(candidate["matrix"]),
                    "matrix_column_count": max((len(row) for row in candidate["matrix"]), default=0),
                    "header_rows": header_rows,
                    "row_label_columns": row_label_columns,
                    "caption": candidate["caption"]["text"] if candidate["caption"] else None,
                    "extraction_status": "candidate",
                    "needs_review": True,
                    "quality": candidate["quality"],
                }
                enforce_quality(metadata)
                output_tables.append(metadata)
                output_cells.extend(candidate["cells"])
                anchors.extend(_anchors_for(table_id, candidate, header_rows))
            page_mappings.append({
                "page": page_number,
                "physical_page": page_number,
                "pdf_page_index": page_number - 1,
                "table_count": len(selected),
                "table_ids": page_table_ids,
            })
        for requested_page, requested_index in table_ids:
            if requested_page not in pages or requested_index > next(
                    (mapping["table_count"] for mapping in page_mappings
                     if mapping["page"] == requested_page), 0):
                raise ValueError(f"--table-id 指向未检测到的表: {requested_page}:{requested_index}")

    if not output_tables:
        raise ValueError("所选页面未检测到可用表格；auto 已拒绝全空候选，请改用渲染页人工建索引")
    if not output_cells:
        raise ValueError("所选页面没有可用单元格；不要把空索引当成已验证")
    status_counts = {}
    for cell in output_cells:
        status = cell.get("bbox_status", "missing")
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "source_file": source_file or Path(pdf_path).name,
        "pdf_sha256": pdf_hash,
        "pdf_page_count": page_count,
        "page_mappings": page_mappings,
        "generator": GENERATOR,
        "strategy": strategy,
        "pymupdf_version": _pymupdf_version(fitz),
        "table_count": len(output_tables),
        "tables": output_tables,
        "quality": {
            "cell_count": len(output_cells),
            "bbox_status_counts": status_counts,
            "all_tables_passed": True,
        },
        "extraction_status": "candidate",
        "needs_review": True,
        "review_note": "全部单元格为自动候选；须对照渲染页复核 row_path/header_path/合并单元格，不能把本文件当作人工语义证明。",
        "anchors": anchors,
        "cells": output_cells,
        "warnings": warnings,
    }


def extract_pdf(pdf_path, pages, table_ids, header_rows, row_label_columns,
                strategy="auto", fitz_module=None):
    """Backward-compatible two-value extraction API."""
    document = extract_pdf_details(
        pdf_path, pages, table_ids, header_rows, row_label_columns,
        strategy=strategy, fitz_module=fitz_module,
    )
    return document["cells"], document["table_count"]


def atomic_write_json(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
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


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成待人工复核的 PDF 表格单元格候选索引")
    parser.add_argument("--pdf", required=True, help="实际 PDF 文件")
    parser.add_argument("--source-file", default=None, help="断言中的 source_file；默认取 PDF 文件名")
    parser.add_argument("--pages", required=True, help="1 起页码，如 5,7-8")
    parser.add_argument("--table-id", action="append", default=[],
                        help="页码:表序号=表编号，可重复；缺省 p5-t1")
    parser.add_argument("--strategy", choices=("auto",) + STRATEGIES, default="auto",
                        help="表格检测策略；auto 每页运行 lines 和 text 并选择较优候选")
    parser.add_argument("--header-rows", type=int, default=1, help="矩阵开头的表头行数，默认 1（caption 不计）")
    parser.add_argument("--row-label-columns", type=int, default=1, help="矩阵开头的行标签列数，默认 1")
    parser.add_argument("--output", required=True, help="输出 table-cells.json")
    args = parser.parse_args(argv)
    try:
        document = extract_pdf_details(
            args.pdf, parse_pages(args.pages), parse_table_ids(args.table_id),
            args.header_rows, args.row_label_columns, strategy=args.strategy,
            source_file=args.source_file,
        )
        warnings = document.pop("warnings")
        for warning in warnings:
            print(f"[warning] {warning}", file=sys.stderr)
        status_counts = document["quality"]["bbox_status_counts"]
        mismatch_count = status_counts.get("mismatch", 0)
        missing_count = status_counts.get("missing", 0)
        if mismatch_count or missing_count:
            print(f"[warning] bbox readback 复核计数: mismatch={mismatch_count}, missing={missing_count}",
                  file=sys.stderr)
        atomic_write_json(args.output, document)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(f"[ok] 检测到 {document['table_count']} 张表，写出 {len(document['cells'])} 个候选单元格: {args.output}")
    print("[warning] 候选索引仍需人工语义复核；空 header_path/row_key 不得直接用于 verified 绑定")
    return 0


if __name__ == "__main__":
    sys.exit(main())
