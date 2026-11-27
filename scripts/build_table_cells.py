#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 PyMuPDF page.find_tables() 生成待人工复核的 table-cells.json 候选索引。

示例：
  python scripts/build_table_cells.py --pdf /input/paper.pdf \
    --source-file paper.pdf --pages 5,7-8 --header-rows 1 \
    --table-id 5=Table2 --output /app/work/table-cells.json

本工具只生成候选单元格，不证明行列语义。row_path/header_path 必须对照渲染页
复核；空表头、合并单元格或不确定行层次不得直接用于 verified 断言。
核心校验器不依赖 PyMuPDF；仅本生成器需要可选依赖 ``pymupdf``。
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

GENERATOR = "scripts/build_table_cells.py"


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
    result = {}
    for value in values or []:
        if "=" not in value:
            raise ValueError(f"--table-id 必须为 页码=表编号: {value!r}")
        page, table_id = value.split("=", 1)
        if not page.isdigit() or int(page) < 1 or not table_id.strip():
            raise ValueError(f"--table-id 必须为 页码=表编号: {value!r}")
        result[int(page)] = table_id.strip()
    return result


def clean_label(value):
    return value.strip() if isinstance(value, str) else ""


def matrix_to_cells(matrix, table_id, page, header_rows=1, row_label_columns=1, cell_bboxes=None):
    """把 find_tables().extract() 矩阵转换为保守的候选单元格索引。

    offset 包含表头行，1 起。仅含行标签而无数据值的行被视作候选分节标题，
    并加入后续 row_path；此推断必须由人工对照渲染页确认。
    """
    if not isinstance(matrix, list) or not matrix or not all(isinstance(row, list) for row in matrix):
        raise ValueError(f"{table_id}: 表格矩阵为空或不是二维数组")
    column_count = max(len(row) for row in matrix)
    if column_count == 0:
        raise ValueError(f"{table_id}: 表格没有列")
    if type(header_rows) is not int or not 1 <= header_rows < len(matrix):
        raise ValueError(f"{table_id}: --header-rows 必须在 1 与矩阵行数-1 之间")
    if type(row_label_columns) is not int or not 1 <= row_label_columns < column_count:
        raise ValueError(f"{table_id}: --row-label-columns 必须在 1 与列数-1 之间")
    rows = [row + [None] * (column_count - len(row)) for row in matrix]
    cells = []
    current_section = None
    for row_index in range(header_rows, len(rows)):
        row = rows[row_index]
        labels = [clean_label(row[index]) for index in range(row_label_columns)]
        labels = [label for label in labels if label]
        data_values = row[row_label_columns:]
        if labels and all(not clean_label(value) for value in data_values):
            current_section = labels[-1]
            continue
        row_path = list(labels)
        if current_section and (not row_path or row_path[0] != current_section):
            row_path.insert(0, current_section)
        row_key = labels[-1] if labels else ""
        for column_index in range(row_label_columns, column_count):
            header_path = [clean_label(rows[h][column_index]) for h in range(header_rows)]
            header_path = [label for label in header_path if label]
            raw_text = row[column_index]
            cell_text = raw_text if isinstance(raw_text, str) else ""
            cell = {
                "table_id": table_id,
                "page": page,
                "row_key": row_key,
                "row_path": row_path,
                "header_path": header_path,
                "column_key": header_path[-1] if header_path else None,
                "cell_text": cell_text,
                "offset": {"row": row_index + 1, "column": column_index + 1},
                "extraction_method": "pymupdf.find_tables",
                "extraction_status": "candidate",
                "needs_review": True,
            }
            if isinstance(cell_bboxes, list):
                flat_index = row_index * column_count + column_index
                if flat_index < len(cell_bboxes) and isinstance(cell_bboxes[flat_index], (list, tuple)):
                    bbox = cell_bboxes[flat_index]
                    if len(bbox) == 4 and all(isinstance(x, (int, float)) for x in bbox):
                        cell["bbox"] = list(bbox)
            cells.append(cell)
    return cells


def extract_pdf(pdf_path, pages, table_ids, header_rows, row_label_columns):
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError("缺少可选依赖 PyMuPDF；请运行 python -m pip install pymupdf，或手工建立候选索引") from exc
    cells = []
    table_count = 0
    with fitz.open(pdf_path) as document:
        for page_number in pages:
            if page_number > len(document):
                raise ValueError(f"PDF 只有 {len(document)} 页，请求页 {page_number} 越界")
            page = document[page_number - 1]
            if not hasattr(page, "find_tables"):
                raise RuntimeError("当前 PyMuPDF 不支持 page.find_tables()；请升级到带表格提取功能的版本")
            found = page.find_tables()
            for table_index, table in enumerate(found.tables, 1):
                table_count += 1
                table_id = table_ids.get(page_number, f"p{page_number}-table-{table_index}")
                matrix = table.extract()
                cells.extend(matrix_to_cells(matrix, table_id, page_number, header_rows,
                                             row_label_columns, getattr(table, "cells", None)))
    if table_count == 0:
        raise ValueError("所选页面未检测到表格；请改用渲染页人工建索引，不要把空索引当成已验证")
    return cells, table_count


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
    parser.add_argument("--table-id", action="append", default=[], help="页码=表编号，可重复；缺省 p5-table-1")
    parser.add_argument("--header-rows", type=int, default=1, help="矩阵开头的表头行数，默认 1")
    parser.add_argument("--row-label-columns", type=int, default=1, help="矩阵开头的行标签列数，默认 1")
    parser.add_argument("--output", required=True, help="输出 table-cells.json")
    args = parser.parse_args(argv)
    try:
        cells, table_count = extract_pdf(args.pdf, parse_pages(args.pages), parse_table_ids(args.table_id),
                                         args.header_rows, args.row_label_columns)
        document = {
            "source_file": args.source_file or Path(args.pdf).name,
            "generator": GENERATOR,
            "extraction_status": "candidate",
            "needs_review": True,
            "review_note": "全部单元格为自动候选；须对照渲染页复核 row_path/header_path/合并单元格，不能把本文件当作人工语义证明。",
            "anchors": [],
            "cells": cells,
        }
        atomic_write_json(args.output, document)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(f"[ok] 检测到 {table_count} 张表，写出 {len(cells)} 个候选单元格: {args.output}")
    print("[warning] 候选索引仍需人工语义复核；空 header_path/row_key 不得直接用于 verified 绑定")
    return 0


if __name__ == "__main__":
    sys.exit(main())
