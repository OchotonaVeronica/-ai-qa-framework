"""通用响应契约校验：HTTP 状态码、响应延迟阈值与 JSON Schema 强校验。"""

from __future__ import annotations

from typing import Any

import jsonschema
import requests

LOGIN_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["access_token", "token_type", "username"],
    "properties": {
        "access_token": {"type": "string", "minLength": 10},
        "token_type": {"type": "string", "const": "bearer"},
        "username": {"type": "string", "minLength": 1},
    },
}

TASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["id", "title", "owner", "status", "priority", "payload", "created_at"],
    "properties": {
        "id": {"type": "integer", "minimum": 1},
        "title": {"type": "string", "minLength": 1},
        "owner": {"type": "string", "minLength": 1},
        "status": {"type": "string", "enum": ["pending", "running", "done", "failed"]},
        "priority": {"type": "integer", "minimum": 1, "maximum": 5},
        "payload": {"type": "string"},
        "created_at": {"type": "number"},
    },
}

TASK_LIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["items", "count", "limit", "offset", "query_ms"],
    "properties": {
        "items": {"type": "array", "items": TASK_SCHEMA},
        "count": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "offset": {"type": "integer", "minimum": 0},
        "query_ms": {"type": "number", "minimum": 0},
    },
}

INFER_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["model_version", "answer", "refused", "confidence", "latency_ms"],
    "properties": {
        "model_version": {"type": "string", "enum": ["v1", "v2", "v_bad"]},
        "answer": {"type": "string", "minLength": 1},
        "refused": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "latency_ms": {"type": "number", "minimum": 0.0},
    },
}

EXPLAIN_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["owner", "status", "uses_index", "plan"],
    "properties": {
        "owner": {"type": "string"},
        "status": {"type": "string"},
        "uses_index": {"type": "boolean"},
        "plan": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
}


def assert_status_and_latency(
    resp: requests.Response,
    expected_status: int,
    max_latency_ms: float | None = None,
) -> None:
    assert resp.status_code == expected_status, (
        f"Expected HTTP {expected_status}, got {resp.status_code}; body={resp.text[:500]}"
    )
    if max_latency_ms is not None:
        latency_ms = getattr(resp, "client_latency_ms", resp.elapsed.total_seconds() * 1000)
        assert latency_ms <= max_latency_ms, (
            f"Latency {latency_ms:.2f}ms exceeded threshold {max_latency_ms:.2f}ms"
        )


def assert_json_schema(payload: dict[str, Any], schema: dict[str, Any]) -> None:
    jsonschema.validate(instance=payload, schema=schema)
