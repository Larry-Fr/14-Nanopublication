#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本 Skill 捆绑 Schema 的 Draft 7 标准库回退校验器。

只在 jsonschema 不可用时由 validate_result.py 调用。支持两个捆绑 Schema 实际
使用的关键字；遇到未知校验关键字会报错，不把未检查实例标成通过。日期时间的
语义由 validate_assertions.py 另行检查，format 在此仅作注解。
"""
import json
import re


_METADATA = {"$schema", "$id", "title", "description", "default", "definitions", "format"}
_SUPPORTED = {
    "$ref", "type", "required", "properties", "additionalProperties", "items",
    "enum", "const", "allOf", "anyOf", "if", "then", "else", "contains",
    "minLength", "minItems", "maxItems", "uniqueItems", "minimum", "maximum", "pattern",
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def resolve_ref(root, reference):
    if not isinstance(reference, str) or not reference.startswith("#/"):
        raise ValueError(f"回退校验器只支持本地 JSON Pointer $ref，收到 {reference!r}")
    value = root
    for raw_part in reference[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(value, dict) or part not in value:
            raise ValueError(f"无法解析 $ref: {reference}")
        value = value[part]
    return value


def type_matches(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return type(value) is int
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    raise ValueError(f"不支持的 JSON Schema type: {expected!r}")


def iter_errors(instance, schema, root=None, path="$"):
    """产生可读错误字符串；schema 必须是对象，root 用于本地 $ref。"""
    if root is None:
        root = schema
    if not isinstance(schema, dict):
        raise ValueError(f"{path}: 回退校验器只支持对象 Schema")
    unknown = set(schema) - _SUPPORTED - _METADATA
    if unknown:
        raise ValueError(f"{path}: 回退校验器不支持关键字 {sorted(unknown)}")
    if "$ref" in schema:
        yield from iter_errors(instance, resolve_ref(root, schema["$ref"]), root, path)
        return
    if "type" in schema:
        expected = schema["type"]
        expected_types = expected if isinstance(expected, list) else [expected]
        if not any(type_matches(instance, item) for item in expected_types):
            yield f"{path}: 期望 type={expected}，实际为 {type(instance).__name__}"
            return
    if "enum" in schema:
        allowed = {canonical(item) for item in schema["enum"]}
        if canonical(instance) not in allowed:
            yield f"{path}: {instance!r} 不在 enum 中"
    if "const" in schema and canonical(instance) != canonical(schema["const"]):
        yield f"{path}: {instance!r} != const {schema['const']!r}"
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            yield f"{path}: 字符串长度小于 {schema['minLength']}"
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            yield f"{path}: 字符串不匹配 pattern {schema['pattern']!r}"
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            yield f"{path}: 数值小于 minimum={schema['minimum']}"
        if "maximum" in schema and instance > schema["maximum"]:
            yield f"{path}: 数值大于 maximum={schema['maximum']}"
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            yield f"{path}: 数组少于 minItems={schema['minItems']}"
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            yield f"{path}: 数组超过 maxItems={schema['maxItems']}"
        if schema.get("uniqueItems") is True:
            values = [canonical(item) for item in instance]
            if len(values) != len(set(values)):
                yield f"{path}: 数组项不唯一"
        if "contains" in schema and not any(not list(iter_errors(item, schema["contains"], root, path)) for item in instance):
            yield f"{path}: 没有数组项满足 contains"
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(instance):
                yield from iter_errors(item, items, root, f"{path}/{index}")
        elif items is not None:
            raise ValueError(f"{path}: 回退校验器不支持数组形式 items")
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                yield f"{path}: 缺少必填字段 {key!r}"
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ValueError(f"{path}: properties 必须为对象")
        for key, subschema in properties.items():
            if key in instance:
                yield from iter_errors(instance[key], subschema, root, f"{path}/{key}")
        additional = schema.get("additionalProperties", True)
        extra = set(instance) - set(properties)
        if additional is False:
            for key in sorted(extra):
                yield f"{path}: 不允许附加字段 {key!r}"
        elif additional is not True:
            raise ValueError(f"{path}: 回退校验器只支持布尔 additionalProperties")
    for subschema in schema.get("allOf", []):
        yield from iter_errors(instance, subschema, root, path)
    if "anyOf" in schema:
        alternatives = schema["anyOf"]
        if not any(not list(iter_errors(instance, option, root, path)) for option in alternatives):
            yield f"{path}: 不满足任何 anyOf 分支"
    if "if" in schema:
        condition_matches = not list(iter_errors(instance, schema["if"], root, path))
        branch = "then" if condition_matches else "else"
        if branch in schema:
            yield from iter_errors(instance, schema[branch], root, path)
