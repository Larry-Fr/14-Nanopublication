#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nanopublication 结构、源文回链与表格绑定校验（仅 Python 标准库）。

最终产物：
  python validate_assertions.py /app/output/result.json \
    --source paper.pdf=/app/work/pages.json \
    --table-index paper.pdf=/app/work/table-cells.json --strict

独立断言文件也可用同一命令校验。--source 可重复；单来源时可省略
``paper.pdf=``。输入原文索引可为逐页字符串数组、{pages:[...]}、逐页对象
（page/text/paragraphs）或纯文本。表格索引是单元格级 JSON，不用自由文本
offset 猜测行列关系。

退出码：0=通过；1=校验错误（strict 下 warning 也失败）；2=文件/用法错误。
无 --source 时，只有 unverified 可接受，其他断言状态报 E_SOURCE_REQUIRED；只有显式 --structure-only
才跳过源文核验，且该模式不能作为最终产物的真实性证明。
"""
import argparse
import copy
import hashlib
import json
import math
import re
import sys
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from pathlib import Path

__version__ = "0.4.0"

PREDICATES = {
    "is_a", "part_of", "composed_of", "has_property", "has_role",
    "exists", "identified_as", "expresses",
    "greater_than", "less_than", "equal_to", "different_from", "similar_to",
    "correlates_with", "associated_with",
    "causes", "inhibits", "activates", "mediates", "predicts", "requires",
    "has_value", "measured_by", "observed_in",
    "precedes", "follows", "occurs_during", "converts_to",
    "reported_in", "derived_from",
}
EVIDENCE_TYPES = {"direct", "indirect", None}
CONFIDENCE_LEVELS = {"high", "medium", "low"}
CONFIDENCE_BASES = {
    "direct_quote", "direct_paraphrase", "indirect_inference",
    "figure_extraction", "table_extraction", "author_stated",
    "multiple_consistent", None,
}
ASSERTION_STATUSES = {"verified", "unverified", "conflict", "uncertain", "out_of_scope"}
RESULT_STATUSES = {"success", "partial", "undetermined", "refused"}
CLAIM_TYPES = {"empirical", "author_opinion", "definition", "corollary", "hypothesis"}
QUALITY_FLAGS = {
    "over_broad", "under_specified", "insufficient_evidence",
    "subject_confusion", "wrong_relation", "missing_source",
    "missing_locator", "conflict_evidence", "ocr_uncertain",
    "merged", "cross_figure", "indirect_inference", "text_layer_corruption",
    "table_binding_uncertain", "source_unavailable",
}
TABLE_HUMAN_REVIEW_STATUSES = {"pending", "confirmed", "rejected"}
ASSERTION_REQUIRED = {
    "id", "statement", "claim_type", "subject", "predicate", "object", "evidence",
    "evidence_locator", "source_metadata", "confidence_basis", "status",
}
EVIDENCE_REQUIRED = {"fragment", "quote", "evidence_type", "minimal_sufficient"}
SOURCE_METADATA_REQUIRED = {"title", "authors", "year"}
NUMBER_RE = re.compile(r"(?<![\w.,])[-+]?\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?")
NUMBER_LOCALES = {"auto", "decimal_point", "decimal_comma"}
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def load_vocab(path):
    if path is None:
        return None
    p = Path(path)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return {
            "predicates": {x["id"] for x in data["predicates"]},
            "evidence_types": {x["id"] for x in data["evidence_types"]} | {None},
            "confidence_levels": {x["id"] for x in data["confidence_levels"]},
            "confidence_bases": {x["id"] for x in data["confidence_bases"]} | {None},
            "assertion_statuses": {x["id"] for x in data["assertion_statuses"]},
            "result_statuses": {x["id"] for x in data["result_statuses"]},
            "quality_flags": {x["id"] for x in data["quality_flags"]},
            "claim_types": {x["id"] for x in data.get("claim_types", [])} or CLAIM_TYPES,
        }
    except Exception:
        return None


def emit(errors, warnings, severity, code, msg):
    line = f"[{code}] {msg}"
    (errors if severity == "error" else warnings).append(line)


def norm_text(value):
    """只修复排版差异；绝不把 6→±、2→– 等语义修复混入原值。"""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", text)
    text = text.translate(str.maketrans({
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
        "\u2014": "-", "\u2212": "-", "\u00a0": " ",
    }))
    return re.sub(r"\s+", " ", text).strip()


def norm_key(value):
    return norm_text(value).casefold()


def sha256_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def valid_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def validate_hash_file(record, path_key, hash_key, base_dir, tag, errors, warnings):
    path_value, hash_value = record.get(path_key), record.get(hash_key)
    if not isinstance(path_value, str) or not path_value.strip():
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_PATH", f"{tag}.{path_key}: 必须给出图像文件路径")
        return
    if not isinstance(hash_value, str) or not SHA256_RE.fullmatch(hash_value):
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_HASH", f"{tag}.{hash_key}: 应为图像原始字节的 64 位 SHA-256")
        return
    path = Path(path_value)
    if not path.is_absolute():
        path = base_dir / path
    try:
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_READ", f"{tag}.{path_key}: 无法读取 {path}: {exc}")
        return
    if actual.lower() != hash_value.lower():
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_HASH_MISMATCH", f"{tag}.{path_key}: 文件 SHA-256 与声明不一致")


def valid_bbox(value):
    return (isinstance(value, list) and len(value) == 4
            and all(type(x) in (int, float) and math.isfinite(x) for x in value)
            and value[0] < value[2] and value[1] < value[3])


def validate_render_evidence(ev, locator, base_dir, tag, errors, warnings, structure_only=False):
    claimed = ev.get("rendering_verified") is True
    evidence = ev.get("render_evidence")
    if not claimed and evidence is None:
        return
    if not isinstance(evidence, dict):
        if claimed:
            emit(errors, warnings, "error", "E_RENDER_EVIDENCE_REQUIRED",
                 f"{tag}.evidence.render_evidence: rendering_verified=true 必须附可审计图像证据")
        return
    required = {"page", "bbox", "image_path", "image_sha256", "rendered_at"}
    missing = required - set(evidence)
    if missing:
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_SHAPE", f"{tag}.render_evidence: 缺少 {sorted(missing)}")
    page = evidence.get("page")
    if type(page) is not int or page < 1:
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_PAGE", f"{tag}.render_evidence.page: 必须为 1 起整数")
    else:
        pages = page_values(locator) or []
        if pages and page not in pages:
            emit(errors, warnings, "error", "E_RENDER_EVIDENCE_PAGE", f"{tag}.render_evidence.page={page} 不在 locator.pages 中")
    bbox = evidence.get("bbox")
    if not valid_bbox(bbox):
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_BBOX", f"{tag}.render_evidence.bbox: 必须为四个有限数 [x0,y0,x1,y1] 且面积大于 0")
    if not valid_timestamp(evidence.get("rendered_at")):
        emit(errors, warnings, "error", "E_RENDER_EVIDENCE_TIME", f"{tag}.render_evidence.rendered_at: 必须为含时区的 ISO 8601 时间")
    if not structure_only:
        validate_hash_file(evidence, "image_path", "image_sha256", base_dir, f"{tag}.render_evidence", errors, warnings)
        crop_path, crop_hash = evidence.get("crop_path"), evidence.get("crop_sha256")
        if crop_path is not None or crop_hash is not None:
            if crop_path is None or crop_hash is None:
                emit(errors, warnings, "error", "E_RENDER_CROP_PAIR", f"{tag}.render_evidence: crop_path/crop_sha256 必须成对出现")
            else:
                validate_hash_file(evidence, "crop_path", "crop_sha256", base_dir, f"{tag}.render_evidence", errors, warnings)


def suspect_text_layer_corruption(raw):
    if not isinstance(raw, str):
        return False
    if "\ufffd" in raw or any(ord(ch) < 32 and ch not in "\n\r\t" for ch in raw):
        return True
    # 高置信度 PLoS 腐蚀：p<0.03→p ,0.03；∼14%→,14%；∼8.7→,8.7。
    if re.search(r"(?i)\bp\s*,\s*\d+\.\d+", raw):
        return True
    if re.search(r"(?<![\d.,]),\s*\d+(?:\.\d+)?\s*%", raw):
        return True
    if re.search(r"(?<![\d.,]),\s*\d+\.\d+", raw):
        return True
    # 某些 PDF 将 ±811 SD 腐蚀为 6811 SD；普通整数仍不据此自动改写。
    if re.search(r"(?i)\b\d{3,}\s*(?:SD|SE)\b", raw):
        return True
    return False


def reject_json_constant(value):
    raise ValueError(f"JSON 不允许非有限数值 {value}")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=reject_json_constant)


def _page_number(obj, fallback):
    for key in ("page", "page_number", "pageNumber", "number"):
        value = obj.get(key)
        if type(value) is int:
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    return fallback


def _paragraphs(obj, page):
    result = {}
    raw = obj.get("paragraphs")
    if isinstance(raw, list):
        for i, item in enumerate(raw, 1):
            if isinstance(item, str):
                result[(page, i)] = item
            elif isinstance(item, dict):
                idx = item.get("paragraph", item.get("index", i))
                text = item.get("text", item.get("content", ""))
                if type(idx) is int and isinstance(text, str):
                    result[(page, idx)] = text
    elif isinstance(raw, dict):
        for key, value in raw.items():
            try:
                idx = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(value, str):
                result[(page, idx)] = value
            elif isinstance(value, dict) and isinstance(value.get("text"), str):
                result[(page, idx)] = value["text"]
    return result


class SourceDocument:
    def __init__(self, alias, pages, paragraphs=None, provenance=None, sentences=None):
        self.alias = alias
        self.pages = pages
        self.paragraphs = paragraphs or {}
        self.provenance = provenance or {}
        self.sentences = sentences or {}

    @classmethod
    def from_path(cls, spec, fallback_alias):
        alias, path = split_binding(spec, fallback_alias)
        p = Path(path)
        try:
            raw = p.read_text(encoding="utf-8")
        except Exception as exc:
            raise ValueError(f"无法读取原文索引 {path}: {exc}") from exc
        try:
            data = json.loads(raw, parse_constant=reject_json_constant)
        except json.JSONDecodeError:
            data = raw
        pages, paragraphs = parse_pages(data)
        if not pages:
            raise ValueError(f"原文索引没有可用页面: {path}")
        declared_alias = data.get("source_file") if isinstance(data, dict) else None
        if declared_alias is not None and (not isinstance(declared_alias, str) or not declared_alias.strip()):
            raise ValueError(f"原文索引 source_file 必须是非空字符串: {path}")
        provenance = source_provenance(data)
        return cls(alias or declared_alias or fallback_alias, pages, paragraphs, provenance, parse_sentence_index(data))


def parse_sentence_index(data):
    """读取 paragraphs[].sentences 的结构化句索引；(page,paragraph,sentence)→text。"""
    result = {}
    raw_pages = data.get("pages") if isinstance(data, dict) else data
    if not isinstance(raw_pages, list):
        return result
    for page_position, page_item in enumerate(raw_pages, 1):
        if not isinstance(page_item, dict):
            continue
        page = _page_number(page_item, page_position)
        paragraphs = page_item.get("paragraphs")
        if not isinstance(paragraphs, list):
            continue
        for paragraph_position, paragraph in enumerate(paragraphs, 1):
            if not isinstance(paragraph, dict):
                continue
            paragraph_id = paragraph.get("paragraph", paragraph.get("index", paragraph_position))
            sentences = paragraph.get("sentences")
            if type(paragraph_id) is not int or not isinstance(sentences, list):
                continue
            for sentence_position, sentence in enumerate(sentences, 1):
                sentence_id = sentence_position
                text = sentence
                if isinstance(sentence, dict):
                    sentence_id = sentence.get("sentence", sentence.get("index", sentence_position))
                    text = sentence.get("text", sentence.get("content"))
                if type(sentence_id) is int and isinstance(text, str):
                    result[(page, paragraph_id, sentence_id)] = text
    return result


def source_provenance(data):
    """读取 pages.json 的 PDF 身份与逻辑页→物理页映射；不据此推断语义正确。"""
    if not isinstance(data, dict):
        return {}
    provenance = {key: data.get(key) for key in ("pdf_sha256", "pdf_page_count", "page_offset") if key in data}
    page_map = {}
    raw_pages = data.get("pages")
    if isinstance(raw_pages, list):
        offset = data.get("page_offset")
        for index, item in enumerate(raw_pages, 1):
            logical = _page_number(item, index) if isinstance(item, dict) else index
            physical = item.get("pdf_page") if isinstance(item, dict) else None
            if isinstance(item, dict) and type(physical) is not int and type(item.get("pdf_page_index")) is int:
                physical = item["pdf_page_index"] + 1
            if type(physical) is not int and type(offset) is int:
                physical = logical + offset
            if type(physical) is int:
                page_map[logical] = physical
    elif type(data.get("page_offset")) is int:
        for key in data:
            if str(key).isdigit():
                logical = int(key)
                page_map[logical] = logical + data["page_offset"]
    provenance["page_map"] = page_map
    return provenance


def parse_pages(data):
    pages, paragraphs = {}, {}
    if isinstance(data, str):
        chunks = data.split("\f")
        return ({i: text for i, text in enumerate(chunks, 1)}, {})
    if isinstance(data, dict) and "pages" in data:
        data = data["pages"]
    if isinstance(data, dict):
        converted = []
        for key, value in data.items():
            if str(key).isdigit():
                converted.append({"page": int(key), "text": value})
        data = converted
    if isinstance(data, list):
        for i, item in enumerate(data, 1):
            if isinstance(item, str):
                pages[i] = item
            elif isinstance(item, dict):
                page = _page_number(item, i)
                text = item.get("text", item.get("raw_text", item.get("content")))
                if not isinstance(text, str):
                    pars = _paragraphs(item, page)
                    paragraphs.update(pars)
                    text = "\n".join(pars[k] for k in sorted(pars))
                else:
                    paragraphs.update(_paragraphs(item, page))
                pages[page] = text
    return pages, paragraphs


def split_binding(spec, default_alias="paper.pdf"):
    """支持 alias=path；未给 alias 时使用 default_alias。"""
    if "=" in spec:
        alias, path = spec.split("=", 1)
        if alias and path:
            return alias, path
    return default_alias, spec


class SourceRegistry:
    def __init__(self, specs):
        self.docs = {}
        self.single = None
        for spec in specs or []:
            doc = SourceDocument.from_path(spec, "paper.pdf")
            if doc.alias in self.docs:
                raise ValueError(f"原文 source_file 重复绑定: {doc.alias}")
            self.docs[doc.alias] = doc
            self.single = doc

    def get(self, source_file):
        # 即使只有一个文件也不容忍 source_file 拼错，防止跨来源错锚。
        return self.docs.get(source_file)


class PdfDocument:
    def __init__(self, alias, path, sha256, page_count):
        self.alias = alias
        self.path = Path(path)
        self.sha256 = sha256
        self.page_count = page_count

    @classmethod
    def from_path(cls, spec):
        alias, path = split_binding(spec, "paper.pdf")
        p = Path(path)
        try:
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError as exc:
            raise ValueError(f"无法读取 PDF {p}: {exc}") from exc
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError("--pdf 页数/页面认证需要可选依赖 PyMuPDF；请安装 pymupdf") from exc
        try:
            with fitz.open(p) as document:
                count = len(document)
        except Exception as exc:
            raise ValueError(f"无法打开 PDF {p}: {exc}") from exc
        return cls(alias, p, digest, count)


class PdfRegistry:
    def __init__(self, specs):
        self.docs = {}
        for spec in specs or []:
            doc = PdfDocument.from_path(spec)
            if doc.alias in self.docs:
                raise ValueError(f"PDF source_file 重复绑定: {doc.alias}")
            self.docs[doc.alias] = doc

    def get(self, source_file):
        return self.docs.get(source_file)


class TableRegistry:
    def __init__(self, specs):
        self.cells = {}
        self.anchors = {}
        self.provenance = {}
        self.any = False
        self._duplicate_warned = set()
        self._duplicate_value_warned = set()
        for spec in specs or []:
            alias, path = split_binding(spec, "paper.pdf")
            data = read_json(path)
            declared = data.get("source_file") if isinstance(data, dict) else None
            if declared is not None and (not isinstance(declared, str) or not declared.strip()):
                raise ValueError(f"表格索引 source_file 必须是非空字符串: {path}")
            alias = declared or alias
            if isinstance(data, dict):
                self.provenance[alias] = {key: data.get(key) for key in
                                          ("pdf_sha256", "pdf_page_count", "page_provenance") if key in data}
            flattened = flatten_table_cells(data)
            self.cells.setdefault(alias, []).extend(flattened)
            self.anchors.setdefault(alias, []).extend(flatten_table_anchors(data))
            self.any = True

    def for_source(self, source_file):
        return self.cells.get(source_file, [])

    def anchor(self, source_file, anchor_id, table_id):
        for item in self.anchors.get(source_file, []):
            if (norm_key(item.get("anchor_id")) == norm_key(anchor_id)
                    and norm_key(item.get("table_id")) == norm_key(table_id)):
                return item
        return None

    def row_key_is_ambiguous(self, source_file, table_id, pages, row_key, source_map=None):
        rows = set()
        for cell in self.for_source(source_file):
            if not table_cell_matches_pages(cell, pages, source_map):
                continue
            if norm_key(cell.get("table_id")) != norm_key(table_id) or norm_key(cell.get("row_key")) != norm_key(row_key):
                continue
            offset = cell.get("offset")
            rows.add(offset.get("row") if isinstance(offset, dict) else id(cell))
        return len(rows) > 1

    def emit_duplicate_warnings(self, source_file, errors, warnings):
        if source_file in self._duplicate_warned:
            return
        self._duplicate_warned.add(source_file)
        seen = {}
        for cell in self.for_source(source_file):
            row_path = cell.get("row_path") or [cell.get("row_key")]
            if not isinstance(row_path, list) or not isinstance(cell.get("header_path"), list):
                continue
            offset = cell.get("offset") if isinstance(cell.get("offset"), dict) else {}
            key = (norm_key(cell.get("table_id")), cell.get("page"),
                   tuple(norm_key(x) for x in row_path),
                   tuple(norm_key(x) for x in cell["header_path"]))
            location = (offset.get("row"), offset.get("column"), norm_text(cell.get("cell_text")))
            if key in seen and seen[key] != location:
                emit(errors, warnings, "warning", "W_TABLE_DUPLICATE_KEY",
                     f"表格索引 {source_file}: (table_id,page,row_path,header_path) 重复且指向不同单元格: {key}")
            else:
                seen[key] = location
    def emit_duplicate_value_warnings(self, source_file, errors, warnings):
        """同一物理行的显著重复值可能来自同步错列；仅作人工复核信号。"""
        rows = {}
        for cell in self.for_source(source_file):
            offset = cell.get("offset") if isinstance(cell.get("offset"), dict) else {}
            row = offset.get("row")
            value = norm_text(cell.get("cell_text"))
            if type(row) is not int or len(value) < 4 or not re.search(r"[A-Za-z0-9]", value):
                continue
            column = offset.get("column")
            if type(column) is not int:
                emit(errors, warnings, "warning", "W_TABLE_INDEX_SHAPE",
                     f"表格索引 {source_file}: {cell.get('table_id')} 的 offset.column 非法: {column!r}")
                continue
            key = (norm_key(cell.get("table_id")), cell.get("page"), row, value.casefold())
            rows.setdefault(key, set()).add(column)
        for key, columns in rows.items():
            warning_key = (source_file,) + key
            warned = getattr(self, "_duplicate_value_warned", set())
            if len(columns) > 1 and warning_key not in warned:
                warned.add(warning_key)
                self._duplicate_value_warned = warned
                emit(errors, warnings, "warning", "W_TABLE_DUPLICATE_VALUE",
                     f"表格索引 {source_file}: {key[:3]} 的值 {key[3]!r} 重复出现于列 {sorted(columns)}；可能是合法重复，也可能是同步错列，须对照 PDF")


def flatten_table_cells(data):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if not isinstance(data, dict):
        return []
    for key in ("cells", "table_cells"):
        if isinstance(data.get(key), list):
            return [x for x in data[key] if isinstance(x, dict)]
    result = []
    tables = data.get("tables")
    if isinstance(tables, list):
        for table in tables:
            if not isinstance(table, dict):
                continue
            for cell in table.get("cells", []):
                if isinstance(cell, dict):
                    item = copy.deepcopy(cell)
                    for key in ("table_id", "page"):
                        item.setdefault(key, table.get(key))
                    result.append(item)
    return result


def normalize_table_anchor(anchor):
    item = copy.deepcopy(anchor)
    anchor_id, alias = item.get("anchor_id"), item.get("table_anchor_id")
    if anchor_id is None and alias is not None:
        item["anchor_id"] = alias
    elif anchor_id is not None and alias is not None and norm_key(anchor_id) != norm_key(alias):
        raise ValueError(f"表格锚 anchor_id 与 table_anchor_id 冲突: {anchor_id!r} != {alias!r}")
    return item


def flatten_table_anchors(data):
    if not isinstance(data, dict):
        return []
    anchors = data.get("anchors")
    if isinstance(anchors, list):
        return [normalize_table_anchor(x) for x in anchors if isinstance(x, dict)]
    result = []
    tables = data.get("tables")
    if isinstance(tables, list):
        for table in tables:
            if not isinstance(table, dict):
                continue
            for anchor in table.get("anchors", []):
                if isinstance(anchor, dict):
                    item = normalize_table_anchor(anchor)
                    for key in ("table_id", "page"):
                        item.setdefault(key, table.get(key))
                    result.append(item)
    return result


def page_values(locator):
    values = []
    raw = locator.get("pages", []) if isinstance(locator, dict) else []
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        return None
    for item in raw:
        if type(item) is int:
            values.append(item)
        elif isinstance(item, str):
            match = re.fullmatch(r"\s*(\d+)\s*(?:[-–—]\s*(\d+)\s*)?", item)
            if not match:
                return None
            start = int(match.group(1))
            end = int(match.group(2) or start)
            if end < start:
                return None
            values.extend(range(start, end + 1))
        else:
            return None
    return values


def number_tokens(text):
    text = text or ""
    tokens = []
    for match in NUMBER_RE.finditer(text):
        token = match.group(0)
        prefix = text[:match.start()].rstrip()
        suffix = text[match.end():]
        # 疾病/型号命名（如“2 型糖尿病”）不是独立测量值。
        if re.match(r"^\s*型", suffix):
            continue
        # 断言交叉引用（D-01/A-99）不是测量值；单字符减法式 x-1 不在此排除。
        if re.search(r"[A-Za-z]+-$", prefix) and re.fullmatch(r"\d{2,}", token):
            continue
        # 章节/图表编号与出版年不是数据值锚。
        if re.search(r"(?:Table|Figure|Fig\.?|Section|Page|表|图|第)\s*$", prefix, re.I):
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", token.lstrip("+-")):
            continue
        tokens.append(token)
    # 仅为已检出的前导逗号腐蚀补数值锚；后续仍强制 rendered+render_evidence。
    for match in re.finditer(r"(?<![\d.,]),\s*(\d+(?:\.\d+)?)(?=\s*%|\s+[A-Za-z])", text):
        tokens.append(match.group(1))
    return tokens


def _grouped_integer(value, separator):
    """分组符号只接受 1–3 位首组 + 后续三位组；0,123 优先按小数处理。"""
    unsigned = value.lstrip("+-")
    if unsigned.startswith("0") and len(unsigned) > 1:
        return False
    pattern = r"\d{1,3}(?:" + re.escape(separator) + r"\d{3})+"
    return re.fullmatch(pattern, unsigned) is not None


def decimal_variants(token, number_locale="auto"):
    """把一种表面数字解析为十进制值，不再无条件删除逗号。

    auto 下，0,7/12,50 是小数；1,233,500 是千分位；0,123 也是小数。
    三位小数逗号与千分位存在固有歧义（如 12,500），默认按千分位，
    可由 evidence_locator.number_locale=decimal_comma 显式覆盖。
    """
    if number_locale not in NUMBER_LOCALES:
        return set()
    match = re.fullmatch(r"([-+]?)(\d[\d.,]*)(?:[eE]([-+]?\d+))?", token or "")
    if not match:
        return set()
    sign, body, exponent = match.group(1), match.group(2), match.group(3) or ""
    normalized = None
    if "." in body and "," in body:
        # 两种分隔符同时出现时，最右侧为小数点，另一种必须为合法千分位。
        decimal_mark = "," if body.rfind(",") > body.rfind(".") else "."
        grouping_mark = "." if decimal_mark == "," else ","
        if body.count(decimal_mark) != 1:
            return set()
        integer, fraction = body.rsplit(decimal_mark, 1)
        if not fraction or not _grouped_integer(integer, grouping_mark):
            return set()
        normalized = integer.replace(grouping_mark, "") + "." + fraction
    elif "," in body:
        if number_locale == "decimal_point":
            if _grouped_integer(body, ","):
                normalized = body.replace(",", "")
        elif number_locale == "decimal_comma":
            if body.count(",") == 1 and body.rsplit(",", 1)[1]:
                normalized = body.replace(",", ".")
        elif _grouped_integer(body, ","):
            normalized = body.replace(",", "")
        elif body.count(",") == 1 and body.rsplit(",", 1)[1]:
            normalized = body.replace(",", ".")
    elif "." in body:
        if number_locale == "decimal_comma" and _grouped_integer(body, "."):
            normalized = body.replace(".", "")
        elif body.count(".") == 1 and body.rsplit(".", 1)[1]:
            normalized = body
        elif number_locale == "auto" and _grouped_integer(body, "."):
            normalized = body.replace(".", "")
    else:
        normalized = body
    if normalized is None:
        return set()
    try:
        value = Decimal(sign + normalized + (("e" + exponent) if exponent else ""))
    except InvalidOperation:
        return set()
    if not value.is_finite():
        return set()
    return {value, abs(value)}


def missing_numbers(assertion, evidence_text="", condition_anchor_text="", anchor_groups=None):
    anchors = set()
    locator = assertion.get("evidence_locator") or {}
    locale = locator.get("number_locale", "auto") if isinstance(locator, dict) else "auto"
    if anchor_groups is None:
        anchor_groups = [(evidence_text, locale)]
        if condition_anchor_text:
            anchor_groups.append((condition_anchor_text, locale))
    for text, anchor_locale in anchor_groups:
        if not isinstance(text, str):
            continue
        for token in number_tokens(text):
            anchors.update(decimal_variants(token, anchor_locale))
    # 兼容旧调用；新调用已在 anchor_groups 中按各定位分别加入 rendered。
    ev = assertion.get("evidence") or {}
    if isinstance(ev, dict) and ev.get("rendering_verified") is True and isinstance(ev.get("rendered_fragment"), str):
        for token in number_tokens(ev["rendered_fragment"]):
            anchors.update(decimal_variants(token, "auto"))
    missing = []
    pieces = [assertion.get(k) for k in ("statement", "subject", "object", "scope")]
    conditions = assertion.get("conditions", [])
    if isinstance(conditions, list):
        pieces.extend(conditions)
    source = " ".join(str(value or "") for value in pieces)
    for token in number_tokens(source):
        variants = decimal_variants(token, "auto")
        if variants and not any(value in anchors for value in variants):
            missing.append(token)
    return sorted(set(missing))


def evidence_raw(ev):
    return ev.get("raw_fragment") if ev.get("raw_fragment") is not None else ev.get("fragment")


def evidence_anchor_text(ev):
    raw = evidence_raw(ev)
    pieces = [raw if isinstance(raw, str) else ""]
    additional = ev.get("additional_fragments", [])
    if isinstance(additional, list):
        pieces.extend(x for x in additional if isinstance(x, str))
    # rendered_fragment 仅在明确人工/视觉复核后才可作为语义数值锚。
    if ev.get("rendering_verified") is True and isinstance(ev.get("rendered_fragment"), str):
        pieces.append(ev["rendered_fragment"])
    return "\n".join(pieces)


def assertion_numeric_anchor_groups(assertion):
    """保留每段证据自己的 number_locale，避免跨断言/补充片段串用。"""
    ev = assertion.get("evidence") or {}
    loc = assertion.get("evidence_locator") or {}
    if not isinstance(ev, dict):
        return []
    default_locale = loc.get("number_locale", "auto") if isinstance(loc, dict) else "auto"
    groups = []
    raw = evidence_raw(ev)
    if isinstance(raw, str):
        groups.append((raw, default_locale))
    fragments = ev.get("additional_fragments")
    locators = assertion.get("additional_locators")
    if isinstance(fragments, list):
        for index, fragment in enumerate(fragments):
            if not isinstance(fragment, str):
                continue
            local_loc = locators[index] if isinstance(locators, list) and index < len(locators) else None
            local_locale = (local_loc.get("number_locale", default_locale)
                            if isinstance(local_loc, dict) else default_locale)
            groups.append((fragment, local_locale))
    if ev.get("rendering_verified") is True and isinstance(ev.get("rendered_fragment"), str):
        groups.append((ev["rendered_fragment"], "auto"))
    return groups


def validate_offset(locator, raw_fragment, source, tag, errors, warnings):
    offset = locator.get("offset")
    if not isinstance(offset, dict):
        return
    if offset.get("unit") != "char":
        emit(errors, warnings, "error", "E_OFFSET_UNIT", f"{tag}.offset.unit: 仅支持 char")
        return
    page, start, end = offset.get("page"), offset.get("start"), offset.get("end")
    if any(type(x) is not int for x in (page, start, end)) or start < 0 or end <= start:
        emit(errors, warnings, "error", "E_OFFSET_SHAPE", f"{tag}.offset: page/start/end 必须为合法整数边界")
        return
    if source is None:
        return
    text = source.pages.get(page)
    if text is None:
        emit(errors, warnings, "error", "E_PAGE_OUT_OF_RANGE", f"{tag}.offset.page={page} 不存在")
        return
    if end > len(text):
        emit(errors, warnings, "error", "E_OFFSET_OUT_OF_RANGE", f"{tag}.offset: end={end} 超过页文本长度 {len(text)}")
        return
    if raw_fragment is not None and text[start:end] != raw_fragment:
        emit(errors, warnings, "error", "E_OFFSET_MISMATCH", f"{tag}.offset: 切片与 raw_fragment/fragment 不一致")


def validate_quote_and_pages(a, source, tag, errors, warnings):
    ev = a.get("evidence") or {}
    if not isinstance(ev, dict):
        ev = {}
    loc = a.get("evidence_locator") or {}
    if not isinstance(loc, dict):
        loc = {}
    raw = evidence_raw(ev)
    quote = ev.get("quote")
    pages = page_values(loc)
    if pages is None or any(page < 1 for page in pages):
        emit(errors, warnings, "error", "E_PAGE_FORMAT", f"{tag}.evidence_locator.pages: 页码/范围格式非法")
        pages = []
    if a.get("status") == "verified" and not pages:
        emit(errors, warnings, "error", "E_PAGE_REQUIRED",
             f"{tag}.evidence_locator.pages: verified 必须给出至少一个实际页码")
    if source is None:
        return
    # 页码边界与片段是否存在无关；空证据/降级断言也不能伪造第 99 页。
    for page in pages:
        if page not in source.pages:
            emit(errors, warnings, "error", "E_PAGE_OUT_OF_RANGE",
                 f"{tag}.evidence_locator.pages: 第 {page} 页越界/缺失（可用 {len(source.pages)} 页）")
    if not raw:
        return
    candidates = [source.pages[p] for p in pages if p in source.pages]
    if not pages:
        candidates = list(source.pages.values())
    found = any(norm_text(raw) in norm_text(text) for text in candidates)
    if not found:
        code = "E_QUOTE_NOT_FOUND" if quote is True else "E_FRAGMENT_NOT_FOUND"
        emit(errors, warnings, "error", code,
             f"{tag}.evidence: raw_fragment/fragment 不是指定页原文子串（quote=false 也不能豁免源文锚定）")
    paragraph = loc.get("paragraph")
    if a.get("status") == "verified" and source.paragraphs and paragraph is None:
        emit(errors, warnings, "warning", "W_PARAGRAPH_MISSING",
             f"{tag}.evidence_locator.paragraph: 原文索引含段落层级，但本断言未给段落；跨块句子须显式记录或说明")
    if type(paragraph) is int and source.paragraphs:
        matched_paragraphs = [text for (page, idx), text in source.paragraphs.items()
                              if idx == paragraph and (not pages or page in pages)]
        if not matched_paragraphs:
            emit(errors, warnings, "error", "E_PARAGRAPH_NOT_FOUND",
                 f"{tag}.evidence_locator.paragraph={paragraph} 不在段落索引中")
        elif not any(norm_text(raw) in norm_text(text) for text in matched_paragraphs):
            emit(errors, warnings, "error", "E_PARAGRAPH_MISMATCH",
                 f"{tag}.evidence: 引文不在声明的段落中")
    sentence = loc.get("sentence")
    sentences = getattr(source, "sentences", {})
    if a.get("status") == "verified" and sentences and sentence is None:
        emit(errors, warnings, "warning", "W_SENTENCE_MISSING",
             f"{tag}.evidence_locator.sentence: 原文索引含句子层级，但本断言未给句序号")
    if sentence is not None and sentences:
        paragraph_id = loc.get("paragraph")
        candidate_pages = pages or sorted({key[0] for key in sentences})
        matched_sentences = [text for (page, para, idx), text in sentences.items()
                             if page in candidate_pages and (paragraph_id is None or para == paragraph_id) and idx == sentence]
        if not matched_sentences:
            emit(errors, warnings, "error", "E_SENTENCE_NOT_FOUND",
                 f"{tag}.evidence_locator.sentence: 找不到 pages={candidate_pages}, paragraph={paragraph_id}, sentence={sentence}")
        elif not any(norm_text(raw) in norm_text(text) for text in matched_sentences):
            emit(errors, warnings, "error", "E_SENTENCE_MISMATCH",
                 f"{tag}.evidence: minimal/verified 引文不在声明句中；跨句证据应使用 additional_fragments")


def validate_additional_evidence(a, sources, tag, errors, warnings, structure_only=False):
    """补充片段也逐条回链，防止把伪造数值藏进 additional_fragments。"""
    ev = a.get("evidence") or {}
    if not isinstance(ev, dict):
        ev = {}
    fragments = ev.get("additional_fragments", [])
    locators = a.get("additional_locators", [])
    if fragments is None:
        fragments = []
    if locators is None:
        locators = []
    if not isinstance(fragments, list) or any(not isinstance(x, str) or not x.strip() for x in fragments):
        emit(errors, warnings, "error", "E_ADDITIONAL_FRAGMENT", f"{tag}.evidence.additional_fragments: 必须是非空字符串数组")
        return
    if not isinstance(locators, list) or any(not isinstance(x, dict) for x in locators):
        emit(errors, warnings, "error", "E_ADDITIONAL_LOCATOR", f"{tag}.additional_locators: 必须是 locator 对象数组")
        return
    if len(fragments) != len(locators):
        emit(errors, warnings, "error", "E_ADDITIONAL_ALIGNMENT",
             f"{tag}: additional_fragments 与 additional_locators 必须等长并按索引一一对应")
        return
    if structure_only:
        return
    for i, (fragment, locator) in enumerate(zip(fragments, locators)):
        local_tag = f"{tag}.additional[{i}]"
        source = sources.get(locator.get("source_file")) if sources is not None else None
        if source is None:
            emit(errors, warnings, "error", "E_SOURCE_REQUIRED",
                 f"{local_tag}: 补充片段没有可核验原文，不能作为数值/事实锚")
            continue
        pseudo = {
            "status": "verified",
            "evidence": {"fragment": fragment, "quote": True},
            "evidence_locator": locator,
        }
        validate_quote_and_pages(pseudo, source, local_tag, errors, warnings)
        validate_offset(locator, fragment, source, local_tag, errors, warnings)


def declared_physical_page(item):
    physical = item.get("physical_page") if isinstance(item, dict) else None
    if type(physical) is int:
        return physical
    if isinstance(item, dict) and type(item.get("pdf_page_index")) is int:
        return item["pdf_page_index"] + 1
    return None


def table_cell_matches_pages(cell, pages, source_map=None):
    if not pages:
        return True
    physical = declared_physical_page(cell)
    if physical is not None:
        source_map = source_map or {}
        return physical in [source_map.get(page, page) for page in pages]
    return cell.get("page") in pages


def _table_cell_matches(binding, cell, pages, source_map=None):
    if norm_key(binding.get("table_id")) != norm_key(cell.get("table_id")):
        return False
    if not table_cell_matches_pages(cell, pages, source_map):
        return False
    if norm_key(binding.get("row_key")) != norm_key(cell.get("row_key")):
        return False
    binding_rows = binding.get("row_path")
    if binding_rows is not None:
        cell_rows = cell.get("row_path")
        if not isinstance(binding_rows, list) or not isinstance(cell_rows, list):
            return False
        if [norm_key(x) for x in binding_rows] != [norm_key(x) for x in cell_rows]:
            return False
    cell_headers = cell.get("header_path", [])
    if not isinstance(cell_headers, list):
        return False
    if [norm_key(x) for x in binding.get("header_path", [])] != [norm_key(x) for x in cell_headers]:
        return False
    if norm_key(binding.get("column_key")) != norm_key(cell.get("column_key")):
        return False
    if norm_text(binding.get("cell_text")) != norm_text(cell.get("cell_text")):
        return False
    if not isinstance(binding.get("offset"), dict) or not isinstance(cell.get("offset"), dict):
        return False
    if binding["offset"] != cell["offset"]:
        return False
    return True


def validate_table(a, table_registry, source, tag, errors, warnings, structure_only=False):
    cb = a.get("confidence_basis") or {}
    if not isinstance(cb, dict):
        cb = {}
    loc = a.get("evidence_locator") or {}
    if not isinstance(loc, dict):
        loc = {}
    binding = loc.get("table_binding")
    statement_mentions_table = re.search(r"(?i)\bTable\s*\d+|表\s*\d+", str(a.get("statement") or "")) is not None
    table_signal = (cb.get("basis") == "table_extraction" or bool(loc.get("table")) or binding is not None)
    if not table_signal:
        if statement_mentions_table:
            ev = a.get("evidence") or {}
            raw = evidence_raw(ev) if isinstance(ev, dict) else None
            row_like = (isinstance(raw, str) and "\n" not in raw and len(number_tokens(raw)) >= 2
                        and re.search(r"(?i)\bTable\s*\d+|表\s*\d+", str(loc.get("section") or "")))
            if row_like and a.get("status") == "verified":
                emit(errors, warnings, "error", "E_TABLE_BINDING_REQUIRED",
                     f"{tag}: 单行表格数值证据必须有 table_binding；无法证明行列关系时降级 uncertain")
            elif not re.search(r"(?i)footnote|脚注", str(loc.get("section") or "")):
                emit(errors, warnings, "warning", "W_TABLE_BINDING_RECOMMENDED",
                     f"{tag}: statement 提及表号但未绑定单元格；若只是表脚注/正文引用可说明，否则须人工复核")
        return
    if not isinstance(binding, dict):
        severity = "error" if a.get("status") == "verified" else "warning"
        emit(errors, warnings, severity, "E_TABLE_BINDING_REQUIRED",
             f"{tag}: 表格定位/表号引用必须有结构化 table_binding；改为 direct_quote 不能豁免，无法定位时降级 uncertain")
        return
    if cb.get("basis") != "table_extraction":
        emit(errors, warnings, "error", "E_TABLE_BASIS_MISMATCH",
             f"{tag}: 使用 table/table_binding 时 confidence_basis.basis 必须为 table_extraction")
    ev = a.get("evidence") or {}
    if not isinstance(ev, dict):
        ev = {}
    required = {"table_id", "row_key", "column_key", "header_path", "cell_text", "offset", "binding_note", "human_review_status"}
    missing = required - set(binding)
    if missing:
        emit(errors, warnings, "error", "E_TABLE_BINDING_SHAPE", f"{tag}.table_binding: 缺少 {sorted(missing)}")
        return
    if not isinstance(binding.get("header_path"), list) or not binding["header_path"] or any(not isinstance(x, str) or not x.strip() for x in binding["header_path"]):
        emit(errors, warnings, "error", "E_TABLE_BINDING_HEADER", f"{tag}.table_binding.header_path: 必须是非空字符串数组")
        return
    if norm_key(binding["header_path"][-1]) != norm_key(binding.get("column_key")):
        emit(errors, warnings, "error", "E_TABLE_BINDING_HEADER", f"{tag}.table_binding: column_key 必须等于 header_path 末级")
    row_path = binding.get("row_path")
    if row_path is not None:
        if not isinstance(row_path, list) or not row_path or any(not isinstance(x, str) or not x.strip() for x in row_path):
            emit(errors, warnings, "error", "E_TABLE_ROW_PATH", f"{tag}.table_binding.row_path: 必须是非空字符串数组")
            row_path = None
        elif norm_key(row_path[-1]) != norm_key(binding.get("row_key")):
            emit(errors, warnings, "error", "E_TABLE_ROW_PATH", f"{tag}.table_binding: row_path 末项必须等于 row_key")
    if not isinstance(binding.get("offset"), dict) or type(binding["offset"].get("row")) is not int or type(binding["offset"].get("column")) is not int:
        emit(errors, warnings, "error", "E_TABLE_BINDING_OFFSET", f"{tag}.table_binding.offset: 必须含 1 起 row/column 整数")
    if not isinstance(binding.get("binding_note"), str) or not binding["binding_note"].strip():
        emit(errors, warnings, "error", "E_TABLE_BINDING_NOTE", f"{tag}.table_binding.binding_note: 必须说明行×列绑定")
    review_status = binding.get("human_review_status")
    if not isinstance(review_status, str) or review_status not in TABLE_HUMAN_REVIEW_STATUSES:
        emit(errors, warnings, "error", "E_TABLE_HUMAN_REVIEW",
             f"{tag}.table_binding.human_review_status: 必须为 pending/confirmed/rejected；自动校验不能替代人工语义复核")
    if review_status == "confirmed":
        if not (isinstance(binding.get("human_reviewer"), str) and binding["human_reviewer"].strip()):
            emit(errors, warnings, "error", "E_TABLE_HUMAN_REVIEWER",
                 f"{tag}.table_binding: confirmed 必须记录真实人工复核者；Agent 视觉检查不得冒充人工")
        if not valid_timestamp(binding.get("human_reviewed_at")):
            emit(errors, warnings, "error", "E_TABLE_REVIEW_TIME",
                 f"{tag}.table_binding: confirmed 必须提供含时区的 ISO 8601 human_reviewed_at")
    if review_status == "rejected" and a.get("status") == "verified":
        emit(errors, warnings, "error", "E_TABLE_REVIEW_REJECTED",
             f"{tag}: 人工复核已拒绝该行列绑定，不得保持 verified")

    combined = evidence_anchor_text(ev)
    anchor_id = binding.get("table_anchor_id")
    using_shared_anchor = anchor_id is not None
    if anchor_id is not None and (not isinstance(anchor_id, str) or not anchor_id.strip()):
        emit(errors, warnings, "error", "E_TABLE_ANCHOR_ID", f"{tag}.table_binding.table_anchor_id: 必须是非空字符串")
        using_shared_anchor = False
    elif using_shared_anchor and not structure_only:
        anchor = table_registry.anchor(loc.get("source_file"), anchor_id, binding.get("table_id")) if table_registry else None
        if anchor is None:
            emit(errors, warnings, "error", "E_TABLE_ANCHOR_REQUIRED",
                 f"{tag}.table_binding: 未在 --table-index 中找到 table_anchor_id={anchor_id!r}")
        else:
            fragment = anchor.get("fragment")
            if not isinstance(fragment, str) or not fragment.strip():
                emit(errors, warnings, "error", "E_TABLE_ANCHOR_FRAGMENT", f"{tag}.table_binding: 共享表锚缺少非空 fragment")
            else:
                combined += "\n" + fragment
                if source is not None:
                    pseudo = {
                        "status": "verified", "evidence": {"fragment": fragment, "quote": True},
                        "evidence_locator": {"source_file": loc.get("source_file"), "pages": [anchor.get("page")]},
                    }
                    validate_quote_and_pages(pseudo, source, f"{tag}.table_anchor", errors, warnings)
                    validate_offset(anchor, fragment, source, f"{tag}.table_anchor", errors, warnings)
    for label, value in [("row_key", binding.get("row_key")), ("cell_text", binding.get("cell_text"))]:
        if not isinstance(value, str) or not value.strip() or norm_text(value) not in norm_text(combined):
            emit(errors, warnings, "error", "E_TABLE_CELL_NOT_IN_EVIDENCE",
                 f"{tag}.table_binding.{label}: 未在证据片段/补充片段中锚定")
    if isinstance(row_path, list) and not (using_shared_anchor and structure_only):
        for label in row_path:
            if norm_text(label) not in norm_text(combined):
                emit(errors, warnings, "error", "E_TABLE_ROW_NOT_IN_EVIDENCE",
                     f"{tag}.table_binding.row_path: 行标签 {label!r} 未在证据或共享表锚中锚定")
    if not (using_shared_anchor and structure_only):
        for header in binding.get("header_path", []):
            if not isinstance(header, str) or not header.strip() or norm_text(header) not in norm_text(combined):
                emit(errors, warnings, "error", "E_TABLE_HEADER_NOT_IN_EVIDENCE",
                     f"{tag}.table_binding.header_path: 表头 {header!r} 未在证据或共享表锚中锚定")
    if a.get("status") == "verified" and not structure_only:
        if table_registry is None or not table_registry.any:
            emit(errors, warnings, "error", "E_TABLE_INDEX_REQUIRED",
                 f"{tag}: verified 表格断言需要 --table-index 单元格级索引；否则降级 uncertain")
        elif source is not None:
            pages = page_values(loc) or []
            cells = table_registry.for_source(loc.get("source_file"))
            table_registry.emit_duplicate_warnings(loc.get("source_file"), errors, warnings)
            if row_path is None and table_registry.row_key_is_ambiguous(
                    loc.get("source_file"), binding.get("table_id"), pages, binding.get("row_key"),
                    source.provenance.get("page_map", {})):
                emit(errors, warnings, "error", "E_TABLE_ROW_PATH_REQUIRED",
                     f"{tag}.table_binding: row_key 在同表多行重复，必须提供根→叶 row_path 以区分同名行")
            if not any(_table_cell_matches(binding, cell, pages, source.provenance.get("page_map", {})) for cell in cells):
                emit(errors, warnings, "error", "E_TABLE_BINDING_MISMATCH",
                     f"{tag}: row_path/row_key × header_path × cell_text × offset 与表格索引不一致（疑似行/列错绑）")
    if table_registry is not None and table_registry.any:
        table_registry.emit_duplicate_value_warnings(loc.get("source_file"), errors, warnings)


SEMANTIC_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "in", "on", "for", "to", "from", "by",
    "with", "without", "is", "are", "was", "were", "be", "been", "this", "that",
    "these", "those", "than", "as", "at", "into", "their", "its", "our", "we",
    "study", "studies", "result", "results", "value", "values", "figure", "table",
}


def content_tokens(value):
    return [token.casefold() for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", str(value or ""))
            if token.casefold() not in SEMANTIC_STOPWORDS and not token.isdigit()]


def validate_semantic_cues(a, tag, errors, warnings):
    """可解释的词法风险检查；不是自动语义证明，也不替代人工阅读。"""
    if a.get("status") != "verified":
        return
    ev = a.get("evidence") or {}
    if not isinstance(ev, dict):
        return
    evidence = evidence_anchor_text(ev)
    loc = a.get("evidence_locator") or {}
    binding = loc.get("table_binding") if isinstance(loc, dict) else None
    if isinstance(binding, dict):
        for key in ("row_path", "header_path"):
            labels = binding.get(key)
            if isinstance(labels, list):
                evidence += "\n" + " ".join(str(label) for label in labels)
    evidence_fold = evidence.casefold()
    for field, code in (("subject", "W_SUBJECT_NOT_IN_EVIDENCE"), ("object", "W_OBJECT_NOT_IN_EVIDENCE")):
        tokens = content_tokens(a.get(field))
        if tokens and not any(token in evidence_fold for token in tokens):
            emit(errors, warnings, "warning", code,
                 f"{tag}.{field}: 关键英文词元未在证据中出现；可能存在无关引文或角色混淆，须人工复核")

    claim_text = " ".join(str(a.get(key) or "") for key in ("statement", "subject", "scope"))
    universal = re.search(r"\b(?:all|every|each)\b|所有|全部|普遍|任一|任何", claim_text, re.I)
    scope_in_evidence = re.search(
        r"\b(?:all|every|each|overall|grand\s+total)\b|所有|全部|普遍|任一|任何|总体", evidence, re.I)
    if universal and not scope_in_evidence:
        severity = "error" if a.get("status") == "verified" else "warning"
        emit(errors, warnings, severity, "E_SCOPE_MISMATCH",
             f"{tag}: 断言含全称/总体范围词，但证据未体现该范围；应收窄 statement，或标 over_broad 并降级")

    predicate = a.get("predicate")
    # 仅显式比较结构触发硬错误；lower-dose 等无关修饰词不能判反向。
    positive = re.search(r"\b(?:greater|higher|more)(?:\s+[\w-]+){0,4}\s+than\b|高于|大于|多于", evidence, re.I)
    negative = re.search(r"\b(?:lower|less|fewer)(?:\s+[\w-]+){0,4}\s+than\b|低于|小于|少于", evidence, re.I)
    if predicate == "greater_than" and negative and not positive:
        emit(errors, warnings, "error", "E_RELATION_DIRECTION",
             f"{tag}: greater_than 与证据中的反向/降低词冲突；须核对主宾和方向")
    if predicate == "less_than" and positive and not negative:
        emit(errors, warnings, "error", "E_RELATION_DIRECTION",
             f"{tag}: less_than 与证据中的反向/提高词冲突；须核对主宾和方向")


def validate_assertion(a, vocab, errors, warnings, idx=None, source=None,
                       table_registry=None, structure_only=False, base_dir=None, condition_anchor_groups=None):
    base_dir = base_dir or Path.cwd()
    tag = f"assertion[{idx}]" if idx is not None else "assertion"
    if not isinstance(a, dict):
        emit(errors, warnings, "error", "E_ASSERTION_TYPE", f"{tag}: 不是对象")
        return
    missing = ASSERTION_REQUIRED - set(a)
    if missing:
        emit(errors, warnings, "error", "E_REQUIRED", f"{tag}: 缺少必填字段 {sorted(missing)}")
    for field in ("id", "statement", "subject", "predicate", "object"):
        if field in a and (not isinstance(a[field], str) or not a[field].strip()):
            emit(errors, warnings, "error", "E_EMPTY_FIELD", f"{tag}.{field}: 应为非空字符串")
    pred = a.get("predicate")
    if isinstance(pred, str) and pred not in (vocab["predicates"] if vocab else PREDICATES):
        emit(errors, warnings, "error", "E_PREDICATE", f"{tag}.predicate: {pred!r} 不在受控词表")
    if "claim_type" in a:
        claim_type = a["claim_type"]
        if not isinstance(claim_type, str) or claim_type not in (vocab["claim_types"] if vocab else CLAIM_TYPES):
            emit(errors, warnings, "error", "E_CLAIM_TYPE", f"{tag}.claim_type: {claim_type!r} 不在受控词表")
    if "negation" in a and not isinstance(a["negation"], bool):
        emit(errors, warnings, "error", "E_NEGATION_TYPE", f"{tag}.negation: 应为 boolean")
    if "conditions" in a and (not isinstance(a["conditions"], list) or any(not isinstance(x, str) for x in a["conditions"])):
        emit(errors, warnings, "error", "E_CONDITIONS_TYPE", f"{tag}.conditions: 应为字符串数组")
    if "condition_refs" in a and (not isinstance(a["condition_refs"], list)
                                  or any(not isinstance(x, str) or not x.strip() for x in a["condition_refs"])):
        emit(errors, warnings, "error", "E_CONDITION_REFS_TYPE", f"{tag}.condition_refs: 应为非空断言 ID 字符串数组")
    if "scope" in a and a["scope"] is not None and not isinstance(a["scope"], str):
        emit(errors, warnings, "error", "E_SCOPE_TYPE", f"{tag}.scope: 应为字符串或 null")

    ev = a.get("evidence")
    if not isinstance(ev, dict):
        emit(errors, warnings, "error", "E_EVIDENCE_TYPE", f"{tag}.evidence: 应为对象")
        ev = {}
    emissing = EVIDENCE_REQUIRED - set(ev)
    if emissing:
        emit(errors, warnings, "error", "E_EVIDENCE_REQUIRED", f"{tag}.evidence: 缺少 {sorted(emissing)}")
    et = ev.get("evidence_type")
    if (et is not None and not isinstance(et, str)) or et not in (vocab["evidence_types"] if vocab else EVIDENCE_TYPES):
        emit(errors, warnings, "error", "E_EVIDENCE_KIND", f"{tag}.evidence.evidence_type: {et!r} 非法")
    if not isinstance(ev.get("minimal_sufficient"), bool):
        emit(errors, warnings, "error", "E_MINIMAL_TYPE", f"{tag}.evidence.minimal_sufficient: 应为 boolean")
    if not isinstance(ev.get("quote"), bool):
        emit(errors, warnings, "error", "E_QUOTE_TYPE", f"{tag}.evidence.quote: 应为 boolean")
    frag = ev.get("fragment")
    if frag is not None and not isinstance(frag, str):
        emit(errors, warnings, "error", "E_FRAGMENT_TYPE", f"{tag}.evidence.fragment: 应为字符串或 null")
    raw = evidence_raw(ev)
    if raw is not None and not isinstance(raw, str):
        emit(errors, warnings, "error", "E_RAW_FRAGMENT_TYPE", f"{tag}.evidence.raw_fragment: 应为字符串或 null")
        raw = frag if isinstance(frag, str) else None
    if ev.get("raw_fragment") is not None and ev.get("fragment") != ev.get("raw_fragment"):
        emit(errors, warnings, "error", "E_RAW_FRAGMENT_MISMATCH",
             f"{tag}.evidence: fragment 是 raw_fragment 的兼容别名，二者不得混放不同值")
    rendered = ev.get("rendered_fragment")
    if rendered is not None:
        if not isinstance(rendered, str) or not rendered.strip():
            emit(errors, warnings, "error", "E_RENDERED_FRAGMENT", f"{tag}.evidence.rendered_fragment: 应为非空字符串或 null")
        if ev.get("raw_fragment") is None:
            emit(errors, warnings, "error", "E_RENDERED_REQUIRES_RAW", f"{tag}.evidence: rendered_fragment 必须同时显式保留 raw_fragment")
        if ev.get("rendering_verified") is not True:
            emit(errors, warnings, "error", "E_RENDERING_UNVERIFIED",
                 f"{tag}.evidence: rendered_fragment 需 rendering_verified=true；否则只能 note 记录，不能作数值锚")
        if not isinstance(ev.get("normalization_note"), str) or not ev["normalization_note"].strip():
            emit(errors, warnings, "error", "E_NORMALIZATION_NOTE", f"{tag}.evidence: rendered_fragment 必须说明原值→渲染值差异")
        if not isinstance(ev.get("text_sha256"), str):
            emit(errors, warnings, "error", "E_RAW_HASH_REQUIRED", f"{tag}.evidence: rendered_fragment 必须同时提供 raw 的 text_sha256")
    if ev.get("rendering_verified") is True and rendered is None:
        emit(errors, warnings, "error", "E_RENDERED_FRAGMENT_REQUIRED", f"{tag}.evidence: rendering_verified=true 时 rendered_fragment 不得为空")
    text_hash = ev.get("text_sha256")
    if text_hash is not None:
        if not isinstance(text_hash, str) or not SHA256_RE.fullmatch(text_hash):
            emit(errors, warnings, "error", "E_HASH_FORMAT", f"{tag}.evidence.text_sha256: 应为 64 位十六进制")
        elif isinstance(raw, str) and text_hash.lower() != sha256_text(raw):
            emit(errors, warnings, "error", "E_HASH_MISMATCH", f"{tag}.evidence.text_sha256: 不等于 raw_fragment 的 UTF-8 SHA-256")
    if et == "indirect" and not (isinstance(ev.get("inference_path"), str) and ev["inference_path"].strip()):
        emit(errors, warnings, "error", "E_INFERENCE_PATH", f"{tag}.evidence: indirect 必须填写 inference_path")
    if et == "direct" and ev.get("inference_path") is not None:
        emit(errors, warnings, "warning", "W_DIRECT_INFERENCE", f"{tag}.evidence: direct 时 inference_path 应为 null")

    loc = a.get("evidence_locator")
    if not isinstance(loc, dict):
        emit(errors, warnings, "error", "E_LOCATOR_TYPE", f"{tag}.evidence_locator: 应为对象")
        loc = {}
    if not isinstance(loc.get("source_file"), str) or not loc.get("source_file", "").strip():
        emit(errors, warnings, "error", "E_SOURCE_FILE", f"{tag}.evidence_locator.source_file: 不能为空")
    if loc.get("ocr") is not None and not isinstance(loc["ocr"], bool):
        emit(errors, warnings, "error", "E_OCR_TYPE", f"{tag}.evidence_locator.ocr: 应为 boolean")
    if loc.get("number_locale", "auto") not in NUMBER_LOCALES:
        emit(errors, warnings, "error", "E_NUMBER_LOCALE",
             f"{tag}.evidence_locator.number_locale: 应为 auto/decimal_point/decimal_comma")

    sm = a.get("source_metadata")
    if not isinstance(sm, dict):
        emit(errors, warnings, "error", "E_SOURCE_METADATA", f"{tag}.source_metadata: 应为对象")
        sm = {}
    smissing = SOURCE_METADATA_REQUIRED - set(sm)
    if smissing:
        emit(errors, warnings, "error", "E_SOURCE_METADATA_REQUIRED", f"{tag}.source_metadata: 缺少 {sorted(smissing)}")
    authors = sm.get("authors")
    if not isinstance(authors, list) or not authors or any(not isinstance(x, str) or not x.strip() for x in authors):
        emit(errors, warnings, "error", "E_AUTHORS", f"{tag}.source_metadata.authors: 至少一个非空作者；未知用 ['unknown']")
    if "title" in sm and sm["title"] is not None and not isinstance(sm["title"], str):
        emit(errors, warnings, "error", "E_SOURCE_TITLE", f"{tag}.source_metadata.title: 应为字符串或 null")
    if "year" in sm and sm["year"] is not None and (type(sm["year"]) is not int or not 1000 <= sm["year"] <= 9999):
        emit(errors, warnings, "error", "E_YEAR", f"{tag}.source_metadata.year: 应为 1000–9999 的整数或 null")
    idents = [sm.get(k) for k in ("paper_id", "doi", "arxiv_id", "pmid", "url")]
    if not any(isinstance(x, str) and x.strip() for x in idents):
        emit(errors, warnings, "error", "E_SOURCE_IDENTIFIER", f"{tag}.source_metadata: 至少一个非空 paper_id/doi/arxiv_id/pmid/url")

    cb = a.get("confidence_basis")
    if not isinstance(cb, dict):
        emit(errors, warnings, "error", "E_CONFIDENCE", f"{tag}.confidence_basis: 应为对象")
        cb = {}
    if "level" not in cb or "basis" not in cb:
        emit(errors, warnings, "error", "E_CONFIDENCE_REQUIRED", f"{tag}.confidence_basis: 缺少 level 或 basis")
    level = cb.get("level")
    basis = cb.get("basis")
    if not isinstance(level, str) or level not in (vocab["confidence_levels"] if vocab else CONFIDENCE_LEVELS):
        emit(errors, warnings, "error", "E_CONFIDENCE_LEVEL", f"{tag}.confidence_basis.level: {level!r} 非法")
    if (basis is not None and not isinstance(basis, str)) or basis not in (vocab["confidence_bases"] if vocab else CONFIDENCE_BASES):
        emit(errors, warnings, "error", "E_CONFIDENCE_BASIS", f"{tag}.confidence_basis.basis: {basis!r} 非法")
    st = a.get("status")
    if not isinstance(st, str) or st not in (vocab["assertion_statuses"] if vocab else ASSERTION_STATUSES):
        emit(errors, warnings, "error", "E_STATUS", f"{tag}.status: {st!r} 非法")
    if st == "verified":
        if cb.get("basis") is None:
            emit(errors, warnings, "error", "E_VERIFIED_BASIS", f"{tag}: verified 不得 basis=null")
        if not raw:
            emit(errors, warnings, "error", "E_VERIFIED_FRAGMENT", f"{tag}: verified 必须有原文片段")
        if et not in ("direct", "indirect"):
            emit(errors, warnings, "error", "E_VERIFIED_EVIDENCE", f"{tag}: verified 必须 direct/indirect")
    if source is None and not structure_only and st != "unverified":
        emit(errors, warnings, "error", "E_SOURCE_REQUIRED",
             f"{tag}: 未提供该 source_file 的可核验原文；只能标 unverified，不得标 {st!r}。请提供 --source 或降级")
    if st in ("unverified", "out_of_scope"):
        if raw is not None or ev.get("rendered_fragment") is not None or ev.get("additional_fragments"):
            emit(errors, warnings, "error", "E_DOWNGRADED_EVIDENCE", f"{tag}: {st} 时 raw/fragment/rendered/additional 证据必须为空")
        if ev.get("fragment") is not None or ev.get("evidence_type") is not None:
            emit(errors, warnings, "error", "E_DOWNGRADED_EVIDENCE", f"{tag}: {st} 时 fragment/evidence_type 必须为 null")
        if cb.get("basis") is not None:
            emit(errors, warnings, "error", "E_DOWNGRADED_BASIS", f"{tag}: {st} 时 basis 必须为 null")
    if st == "verified" and ev.get("minimal_sufficient") is False:
        binding = loc.get("table_binding") if isinstance(loc, dict) else None
        shared_anchor = isinstance(binding, dict) and bool(binding.get("table_anchor_id"))
        if not shared_anchor and (not ev.get("additional_fragments") or not a.get("additional_locators")):
            emit(errors, warnings, "error", "E_INSUFFICIENT_VERIFIED",
                 f"{tag}: minimal_sufficient=false 时 verified 必须有补充片段/位置或已声明的共享 table_anchor_id，否则降级")
    if cb.get("basis") == "direct_quote" and ev.get("quote") is not True:
        emit(errors, warnings, "error", "E_BASIS_QUOTE_MISMATCH", f"{tag}: direct_quote 要求 quote=true")
    # direct_paraphrase 描述 statement 的表述方式；raw 证据仍须回链，quote=false 不是造假豁免。

    qf = a.get("quality_flags", [])
    if not isinstance(qf, list):
        emit(errors, warnings, "error", "E_QUALITY_FLAGS", f"{tag}.quality_flags: 应为数组")
        qf = []
    else:
        allowed = vocab["quality_flags"] if vocab else QUALITY_FLAGS
        for flag in qf:
            if not isinstance(flag, str) or flag not in allowed:
                emit(errors, warnings, "error", "E_QUALITY_FLAG", f"{tag}.quality_flags: {flag!r} 非法")
    if "cross_figure" in qf and (not a.get("additional_locators") or not ev.get("additional_fragments")):
        emit(errors, warnings, "error", "E_CROSS_FIGURE", f"{tag}: cross_figure 必须同时有 additional_fragments/additional_locators")
    if "table_binding_uncertain" in qf and st == "verified":
        emit(errors, warnings, "error", "E_TABLE_UNCERTAIN_VERIFIED",
             f"{tag}: table_binding_uncertain 表示无法可靠绑定，不得同时标 verified；人工 pending 本身不等于此 flag")
    if et == "indirect" and "indirect_inference" not in qf:
        emit(errors, warnings, "warning", "W_INDIRECT_FLAG", f"{tag}: indirect 建议标记 indirect_inference")

    validate_render_evidence(ev, loc, base_dir, tag, errors, warnings, structure_only)
    corruption_suspected = suspect_text_layer_corruption(raw)
    if raw and ("text_layer_corruption" in qf or corruption_suspected):
        if corruption_suspected and "text_layer_corruption" not in qf:
            emit(errors, warnings, "warning", "W_TEXT_CORRUPTION_FLAG",
                 f"{tag}: 检出高风险文本层腐蚀特征，应标记 text_layer_corruption")
        if not (isinstance(rendered, str) and rendered.strip() and ev.get("rendering_verified") is True):
            emit(errors, warnings, "error", "E_TEXT_CORRUPTION_UNRESOLVED",
                 f"{tag}: 已标记/检出文本层符号腐蚀，必须查看渲染页并填写 rendered_fragment 与 render_evidence；否则降级 uncertain")

    if raw:
        numeric_groups = assertion_numeric_anchor_groups(a) + list(condition_anchor_groups or [])
        nums = missing_numbers(a, anchor_groups=numeric_groups)
        if nums:
            emit(errors, warnings, "error", "E_NUMBER_NOT_ANCHORED",
                 f"{tag}: statement/object/scope/conditions 数值未在 raw、已核验 rendered、additional_fragments 或 condition_refs 证据中锚定: {nums}")
    validate_semantic_cues(a, tag, errors, warnings)
    if not structure_only and source is not None:
        validate_quote_and_pages(a, source, tag, errors, warnings)
    validate_offset(loc, raw if isinstance(raw, str) else None, None if structure_only else source, tag, errors, warnings)
    validate_table(a, table_registry, source, tag, errors, warnings, structure_only)


def assertion_keys(a):
    if not isinstance(a, dict):
        return None, None
    sm = a.get("source_metadata") or {}
    if not isinstance(sm, dict):
        sm = {}
    source_id = next((sm.get(k) for k in ("doi", "paper_id", "arxiv_id", "pmid", "url")
                      if isinstance(sm.get(k), str) and sm.get(k)), "")
    raw_conditions = a.get("conditions", [])
    if not isinstance(raw_conditions, list):
        raw_conditions = []
    conditions = tuple(sorted(norm_key(x) for x in raw_conditions if isinstance(x, str)))
    semantic = (
        norm_key(source_id), norm_key(a.get("subject")), norm_key(a.get("predicate")),
        bool(a.get("negation", False)), norm_key(a.get("object")), conditions,
        norm_key(a.get("scope")),
    )
    statement = (norm_key(source_id), norm_key(a.get("statement")))
    return semantic, statement


def iter_assertions(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("assertions"), list) and all(isinstance(x, dict) for x in data["assertions"]):
            return data["assertions"]
        if "statement" in data and "predicate" in data:
            return [data]
    return None


def _validate_result_view(value, ids, authority, field, errors, warnings):
    """ID 引用与完整对象都只是 assertions_file 的生成视图。"""
    if not isinstance(value, list):
        emit(errors, warnings, "error", "E_RESULT_VIEW", f"result.{field} 必须是 ID 数组或完整断言对象数组")
        return
    if all(isinstance(x, str) and x.strip() for x in value):
        if value != ids:
            emit(errors, warnings, "error", "E_RESULT_REF_MISMATCH",
                 f"result.{field} 的 ID/顺序必须与 assertions_file 完全一致")
        return
    if all(isinstance(x, dict) for x in value):
        if value != authority:
            emit(errors, warnings, "error", "E_RESULT_VIEW_MISMATCH",
                 f"result.{field} 完整对象视图与 assertions_file 漂移；请用 assemble_result.py 重新生成，禁止手工双写")
        return
    emit(errors, warnings, "error", "E_RESULT_VIEW",
         f"result.{field} 不得混用 ID/对象，也不得嵌入非对象值；空数组可表示无产出")


def load_result_assertions(data, base_dir, errors, warnings):
    """始终从 assertions_file 读取权威实体，再核对 claims/assertions 生成视图。"""
    filename = data.get("assertions_file")
    if not isinstance(filename, str) or not filename.strip():
        emit(errors, warnings, "error", "E_ASSERTIONS_FILE", "result.assertions_file 必须指向权威 assertions.json")
        return []
    path = Path(filename)
    if not path.is_absolute():
        path = base_dir / path
    try:
        authority = read_json(path)
    except Exception as exc:
        emit(errors, warnings, "error", "E_ASSERTIONS_FILE_READ", f"无法读取 assertions_file={path}: {exc}")
        return []
    assertions = iter_assertions(authority)
    if assertions is None or not isinstance(authority, list):
        emit(errors, warnings, "error", "E_ASSERTIONS_FILE_SHAPE", "assertions_file 必须直接包含断言对象数组")
        return assertions or []
    ids = [a.get("id") for a in assertions if isinstance(a, dict)]
    if len(ids) != len(assertions):
        emit(errors, warnings, "error", "E_ASSERTIONS_FILE_SHAPE", "assertions_file 每一项都必须是含 id 的断言对象")
    if "assertions" not in data:
        emit(errors, warnings, "error", "E_RESULT_REFS", "result.assertions 缺少；应由 assemble_result.py 生成 ID 或对象视图")
    else:
        _validate_result_view(data["assertions"], ids, authority, "assertions", errors, warnings)
    if "claims" in data:
        _validate_result_view(data["claims"], ids, authority, "claims", errors, warnings)
    object_views = [name for name in ("assertions", "claims")
                    if isinstance(data.get(name), list) and data[name] and all(isinstance(x, dict) for x in data[name])]
    if object_views and data.get("view_generator") != "scripts/assemble_result.py":
        emit(errors, warnings, "error", "E_UNTRACKED_VIEW",
             f"完整对象视图 {object_views} 必须由 scripts/assemble_result.py 生成并标记 view_generator，禁止模型手工双写")
    declared_hash = data.get("assertions_sha256")
    if declared_hash is not None:
        if not isinstance(declared_hash, str) or not SHA256_RE.fullmatch(declared_hash):
            emit(errors, warnings, "error", "E_AUTHORITY_HASH_FORMAT", "result.assertions_sha256 应为 64 位十六进制")
        else:
            try:
                actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                if declared_hash.lower() != actual_hash:
                    emit(errors, warnings, "error", "E_AUTHORITY_HASH_MISMATCH",
                         "result.assertions_sha256 与权威文件字节不一致；请重新组装瘦信封")
            except OSError as exc:
                emit(errors, warnings, "error", "E_ASSERTIONS_FILE_READ", f"无法哈希 assertions_file={path}: {exc}")
    return assertions


def coverage_pages(entries):
    pages = set()
    if not isinstance(entries, list):
        return pages
    for item in entries:
        if not isinstance(item, str):
            continue
        match = re.fullmatch(r"\s*(?:p(?:age)?s?\.?\s*|第\s*)(\d+)(?:\s*[-–—]\s*(\d+))?\s*页?\s*", item, re.I)
        if not match:
            continue
        start, end = int(match.group(1)), int(match.group(2) or match.group(1))
        if end >= start:
            pages.update(range(start, end + 1))
    return pages


def validate_result_coverage(result, assertions, errors, warnings):
    coverage = result.get("coverage")
    if not isinstance(coverage, dict):
        return
    included = coverage_pages(coverage.get("included"))
    excluded = coverage_pages(coverage.get("excluded"))
    contradictory = included & excluded
    if contradictory:
        emit(errors, warnings, "error", "E_COVERAGE_CONFLICT",
             f"coverage.included 与 coverage.excluded 同时包含页面: {sorted(contradictory)}")
    for i, assertion in enumerate(assertions):
        if not isinstance(assertion, dict):
            continue
        locators = [assertion.get("evidence_locator")]
        additional = assertion.get("additional_locators")
        if isinstance(additional, list):
            locators.extend(additional)
        used = set()
        for locator in locators:
            if isinstance(locator, dict):
                used.update(page_values(locator) or [])
        overlap = used & excluded
        if overlap:
            emit(errors, warnings, "error", "E_COVERAGE_EXCLUDED",
                 f"assertion[{i}] 使用了 coverage.excluded 明确排除的页面: {sorted(overlap)}")
        # 仅当 included 使用显式页码时做机器交叉检查；章节名不能伪转成页码。
        if included:
            missing = used - included
            if missing:
                emit(errors, warnings, "error", "E_COVERAGE_INCLUDED",
                     f"assertion[{i}] 使用了未列入 coverage.included 的页面: {sorted(missing)}")


def validate_document(data, vocab, errors, warnings, strict=False, sources=None,
                      tables=None, base_dir=None, structure_only=False, pdfs=None):
    base_dir = base_dir or Path.cwd()
    is_result = isinstance(data, dict) and "case_id" in data
    if is_result:
        if not isinstance(data.get("case_id"), str) or not data["case_id"].strip():
            emit(errors, warnings, "error", "E_CASE_ID", "result.case_id: 应为非空字符串")
        st = data.get("status")
        if not isinstance(st, str) or st not in (vocab["result_statuses"] if vocab else RESULT_STATUSES):
            emit(errors, warnings, "error", "E_RESULT_STATUS", f"result.status: {st!r} 非法")
        for field in ("sources", "uncertainty", "change_records"):
            if not isinstance(data.get(field), list):
                emit(errors, warnings, "error", "E_RESULT_REQUIRED", f"result.{field}: 必填且必须为数组")
        result_sources = data.get("sources") if isinstance(data.get("sources"), list) else []
        if st == "success" and not result_sources:
            emit(errors, warnings, "error", "E_RESULT_SOURCES", "result.status=success 时 sources 不能为空")
        for i, item in enumerate(result_sources):
            if not isinstance(item, dict) or not isinstance(item.get("source_file"), str) or not item.get("source_file", "").strip():
                emit(errors, warnings, "error", "E_RESULT_SOURCE", f"result.sources[{i}].source_file: 必填且非空")
                continue
            if sources is not None:
                doc = sources.get(item["source_file"])
                if doc is None:
                    emit(errors, warnings, "error", "E_RESULT_SOURCE", f"result.sources[{i}]: 没有对应 --source 原文索引")
                else:
                    if item.get("page_count") is not None:
                        actual_pages = max(doc.pages) if doc.pages else 0
                        if item["page_count"] != actual_pages:
                            emit(errors, warnings, "error", "E_RESULT_PAGE_COUNT",
                                 f"result.sources[{i}].page_count={item['page_count']} 与原文索引最大页码 {actual_pages} 不一致")
                    for key in ("pdf_sha256", "pdf_page_count", "page_offset"):
                        if key in item and key in doc.provenance and item[key] != doc.provenance[key]:
                            emit(errors, warnings, "error", "E_PDF_PROVENANCE_MISMATCH",
                                 f"result.sources[{i}].{key} 与 pages.json 不一致")
        assertions = load_result_assertions(data, base_dir, errors, warnings)
    else:
        assertions = iter_assertions(data)
    if assertions is None:
        emit(errors, warnings, "error", "E_DOCUMENT_SHAPE", "无法识别输入：需断言数组、单条断言、示例包裹或 result 信封")
        return 0
    ids, semantic_seen, statement_seen = [], {}, {}
    by_id = {a.get("id"): a for a in assertions if isinstance(a, dict) and isinstance(a.get("id"), str)}
    condition_anchors = {}
    for i, assertion in enumerate(assertions):
        if not isinstance(assertion, dict) or "condition_refs" not in assertion:
            continue
        refs = assertion.get("condition_refs")
        if not isinstance(refs, list):
            continue
        anchors = []
        for ref in refs:
            if not isinstance(ref, str):
                continue
            if ref == assertion.get("id"):
                emit(errors, warnings, "error", "E_CONDITION_REF_SELF", f"assertion[{i}].condition_refs 不得引用自身")
                continue
            target = by_id.get(ref)
            if target is None:
                emit(errors, warnings, "error", "E_CONDITION_REF_UNKNOWN", f"assertion[{i}].condition_refs 引用了不存在的 {ref!r}")
            elif target.get("status") != "verified":
                emit(errors, warnings, "error", "E_CONDITION_REF_STATUS", f"assertion[{i}].condition_refs 目标 {ref!r} 必须为 verified")
            else:
                anchors.extend(assertion_numeric_anchor_groups(target))
        condition_anchors[i] = anchors
    for i, assertion in enumerate(assertions):
        source = None
        if isinstance(assertion, dict) and sources is not None:
            locator = assertion.get("evidence_locator") or {}
            if not isinstance(locator, dict):
                locator = {}
            source = sources.get(locator.get("source_file"))
        validate_assertion(assertion, vocab, errors, warnings, i, source, tables, structure_only, base_dir,
                           condition_anchors.get(i, []))
        if isinstance(assertion, dict):
            validate_additional_evidence(assertion, sources, f"assertion[{i}]", errors, warnings, structure_only)
        if not isinstance(assertion, dict):
            continue
        if isinstance(assertion.get("id"), str):
            ids.append(assertion["id"])
        semantic, statement = assertion_keys(assertion)
        for key, seen, code in ((semantic, semantic_seen, "E_DUPLICATE_ASSERTION"),
                                (statement, statement_seen, "E_DUPLICATE_STATEMENT")):
            if key is None:
                continue
            if key in seen:
                emit(errors, warnings, "error", code,
                     f"assertion[{i}] 与 assertion[{seen[key]}] 内容重复（id: {assertion.get('id')}）")
            else:
                seen[key] = i
    duplicate_ids = sorted({x for x in ids if ids.count(x) > 1})
    if duplicate_ids:
        emit(errors, warnings, "error", "E_DUPLICATE_ID", f"断言 id 重复: {duplicate_ids}")
    if is_result:
        st = data.get("status")
        statuses = [a.get("status") for a in assertions if isinstance(a, dict)]
        if st == "success":
            if not assertions:
                emit(errors, warnings, "error", "E_EMPTY_SUCCESS", "result.status=success 但断言为空；应为 undetermined/partial")
            coverage = data.get("coverage")
            if not isinstance(coverage, dict):
                emit(errors, warnings, "error", "E_COVERAGE_REQUIRED", "result.status=success 必须提供 coverage.included/excluded/complete")
            else:
                if not isinstance(coverage.get("included"), list) or not isinstance(coverage.get("excluded"), list):
                    emit(errors, warnings, "error", "E_COVERAGE_REQUIRED", "coverage.included/excluded 必须为数组")
                if coverage.get("complete") is not True:
                    emit(errors, warnings, "error", "E_COVERAGE_INCOMPLETE", "result.status=success 要求 coverage.complete=true；否则用 partial")
            if any(x in ("unverified", "uncertain", "out_of_scope") for x in statuses):
                emit(errors, warnings, "error", "E_SUCCESS_UNVERIFIED", "success 不得包含 unverified/uncertain/out_of_scope；应改 partial")
        if st == "partial" and not data.get("uncertainty") and not data.get("note"):
            emit(errors, warnings, "error", "E_PARTIAL_LIMIT", "partial 必须在 uncertainty 或 note 说明局限")
        if any(x == "conflict" for x in statuses) and not data.get("uncertainty"):
            emit(errors, warnings, "error", "E_CONFLICT_NOTE", "含 conflict 断言时 result.uncertainty 必须说明冲突双方")
        validate_result_coverage(data, assertions, errors, warnings)
    if not structure_only:
        validate_pdf_provenance(data if is_result else None, sources, pdfs, tables, errors, warnings)
    return len(assertions)


def validate_pdf_provenance(result, sources, pdfs, tables, errors, warnings):
    """用实际 PDF 认证哈希、物理页与可用 bbox；不证明断言或表格语义。"""
    if pdfs is None:
        return
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("PDF 认证需要 PyMuPDF") from exc
    for alias, pdf in pdfs.docs.items():
        source = sources.get(alias) if sources is not None else None
        if source is None:
            emit(errors, warnings, "error", "E_PDF_SOURCE_REQUIRED", f"--pdf {alias} 没有对应 --source 原文索引")
            continue
        declared_hash = source.provenance.get("pdf_sha256")
        if declared_hash is None:
            emit(errors, warnings, "warning", "W_PDF_IDENTITY_UNDECLARED",
                 f"{alias}: pages.json 未声明 pdf_sha256；本次虽读取实际 PDF，但索引未绑定其身份")
        elif not isinstance(declared_hash, str) or declared_hash.lower() != pdf.sha256.lower():
            emit(errors, warnings, "error", "E_PDF_HASH_MISMATCH", f"{alias}: pages.json 的 pdf_sha256 与实际 PDF 不一致")
        declared_count = source.provenance.get("pdf_page_count")
        if declared_count is not None and declared_count != pdf.page_count:
            emit(errors, warnings, "error", "E_PDF_PAGE_COUNT_MISMATCH",
                 f"{alias}: pages.json pdf_page_count={declared_count}，实际为 {pdf.page_count}")
        if isinstance(result, dict):
            for index, item in enumerate(result.get("sources") or []):
                if not isinstance(item, dict) or item.get("source_file") != alias:
                    continue
                if item.get("pdf_sha256") is not None and str(item["pdf_sha256"]).lower() != pdf.sha256.lower():
                    emit(errors, warnings, "error", "E_PDF_HASH_MISMATCH",
                         f"result.sources[{index}].pdf_sha256 与实际 PDF 不一致")
                if item.get("pdf_page_count") is not None and item["pdf_page_count"] != pdf.page_count:
                    emit(errors, warnings, "error", "E_PDF_PAGE_COUNT_MISMATCH",
                         f"result.sources[{index}].pdf_page_count 与实际 PDF 不一致")
        with fitz.open(pdf.path) as document:
            for logical, text in source.pages.items():
                physical = source.provenance.get("page_map", {}).get(logical, logical)
                if type(physical) is not int or not 1 <= physical <= pdf.page_count:
                    emit(errors, warnings, "error", "E_PDF_PAGE_MAPPING",
                         f"{alias}: 逻辑页 {logical} 映射到不存在的物理页 {physical}")
                    continue
                actual = norm_text(document[physical - 1].get_text())
                indexed = norm_text(text)
                if bool(indexed) != bool(actual):
                    emit(errors, warnings, "error", "E_PDF_PAGE_TEXT_MISMATCH",
                         f"{alias}: 逻辑页 {logical}→物理页 {physical} 一侧文本为空、另一侧非空；不能认证该索引页")
                    continue
                if not indexed:
                    continue
                if indexed not in actual and actual not in indexed:
                    similarity = SequenceMatcher(None, indexed, actual, autojunk=False).ratio()
                    if similarity < 0.35:
                        emit(errors, warnings, "error", "E_PDF_PAGE_TEXT_MISMATCH",
                             f"{alias}: 逻辑页 {logical}→物理页 {physical} 的文本相似度 {similarity:.3f} 过低；检查封面/页偏移")
            if tables is not None:
                table_prov = tables.provenance.get(alias, {})
                if table_prov.get("pdf_sha256") is None:
                    if tables.for_source(alias):
                        emit(errors, warnings, "warning", "W_TABLE_PDF_IDENTITY_UNDECLARED",
                             f"{alias}: 表格索引未声明 pdf_sha256；索引一致不等于已绑定实际 PDF")
                elif str(table_prov["pdf_sha256"]).lower() != pdf.sha256.lower():
                    emit(errors, warnings, "error", "E_TABLE_PDF_HASH_MISMATCH",
                         f"{alias}: 表格索引 pdf_sha256 与实际 PDF 不一致")
                if table_prov.get("pdf_page_count") is not None and table_prov["pdf_page_count"] != pdf.page_count:
                    emit(errors, warnings, "error", "E_TABLE_PDF_PAGE_COUNT_MISMATCH",
                         f"{alias}: 表格索引 pdf_page_count={table_prov['pdf_page_count']}，实际为 {pdf.page_count}")
                source_map = source.provenance.get("page_map", {})
                for cell in tables.for_source(alias):
                    bbox, cell_text = cell.get("bbox"), cell.get("cell_text")
                    if not valid_bbox(bbox) or not isinstance(cell_text, str) or not cell_text.strip():
                        if bbox is not None and not valid_bbox(bbox):
                            emit(errors, warnings, "error", "E_TABLE_PDF_BBOX",
                                 f"{alias}: {cell.get('table_id')} {cell.get('offset')} 的 bbox 必须为四个有限数且面积大于 0")
                        continue
                    logical = cell.get("page")
                    physical = declared_physical_page(cell)
                    if physical is None:
                        physical = source_map.get(logical, logical)
                    if type(physical) is not int or not 1 <= physical <= pdf.page_count:
                        emit(errors, warnings, "error", "E_TABLE_PDF_PAGE", f"{alias}: 表格单元格页映射非法: {logical}→{physical}")
                        continue
                    readback = document[physical - 1].get_textbox(bbox)
                    if norm_text(readback) != norm_text(cell_text):
                        emit(errors, warnings, "error", "E_TABLE_PDF_CELL_MISMATCH",
                             f"{alias}: {cell.get('table_id')} {cell.get('offset')} 的 cell_text 与 PDF bbox 回读不一致")


def to_ndjson(assertions, out_path):
    out = Path(out_path)
    out.write_text("\n".join(json.dumps(a, ensure_ascii=False) for a in assertions) + "\n", encoding="utf-8")
    return len(assertions)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Nanopublication 结构 + 源文 + 表格绑定校验")
    ap.add_argument("file", nargs="?", default="/app/output/assertions.json", help="输入 JSON 文件")
    ap.add_argument("--vocab", default=None, help="受控词表 JSON（默认同目录）")
    ap.add_argument("--source", action="append", default=[], help="原文/段落索引，可重复；格式 source_file=pages.json")
    ap.add_argument("--table-index", action="append", default=[], help="单元格级表格索引，可重复；格式 source_file=tables.json")
    ap.add_argument("--pdf", action="append", default=[], help="实际 PDF 身份/物理页认证，可重复；格式 source_file=paper.pdf；需 PyMuPDF")
    ap.add_argument("--to-ndjson", default=None, help="从权威断言数组导出 NDJSON")
    ap.add_argument("--strict", action="store_true", help="warning 也计为失败")
    ap.add_argument("--structure-only", action="store_true", help="仅结构/数值自检；不得用于最终 verified 认证")
    args = ap.parse_args(argv)
    path = Path(args.file)
    if not path.exists():
        print(f"[error] 文件不存在: {args.file}", file=sys.stderr)
        return 2
    try:
        data = read_json(path)
        sources = SourceRegistry(args.source) if args.source else None
        tables = TableRegistry(args.table_index) if args.table_index else None
        pdfs = PdfRegistry(args.pdf) if args.pdf else None
    except Exception as exc:
        print(f"[error] 输入/索引读取失败: {exc}", file=sys.stderr)
        return 2
    vocab_path = args.vocab
    if vocab_path is None:
        sibling = Path(__file__).resolve().parent / "controlled-vocabularies.json"
        if sibling.exists():
            vocab_path = str(sibling)
    vocab = load_vocab(vocab_path)
    if vocab is None:
        print("[warning] 未找到受控词表，使用内嵌回退词表", file=sys.stderr)
    errors, warnings = [], []
    try:
        n = validate_document(data, vocab, errors, warnings, args.strict, sources, tables,
                              path.resolve().parent, args.structure_only, pdfs)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[error] PDF/源文校验执行失败: {exc}", file=sys.stderr)
        return 2
    if args.structure_only:
        warnings.append("[W_STRUCTURE_ONLY] 未做源文真实性认证；最终 verified 产物不得使用本模式")
    if args.to_ndjson:
        try:
            assertions = (load_result_assertions(data, path.resolve().parent, [], []) if isinstance(data, dict) and "case_id" in data
                          else iter_assertions(data))
            if assertions is None:
                raise ValueError("无法识别权威断言数组")
            k = to_ndjson(assertions, args.to_ndjson)
            print(f"[ok] 导出 NDJSON: {args.to_ndjson}（{k} 条）")
        except Exception as exc:
            print(f"[error] NDJSON 导出失败: {exc}", file=sys.stderr)
            return 2
    print(f"[info] 断言数量: {n}; 错误: {len(errors)}; 警告: {len(warnings)}; 模式: {'structure-only' if args.structure_only else 'source-grounded'}")
    for line in errors:
        print(f"  [error] {line}")
    for line in warnings:
        print(f"  [warning] {line}")
    if errors or (args.strict and warnings):
        return 1
    print("[ok] 校验通过" if not args.structure_only else "[ok] 仅结构检查通过（非源文认证）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
