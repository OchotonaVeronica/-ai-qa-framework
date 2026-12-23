"""鉴权与健康检查接口自动化测试（YAML 数据驱动 + Token 越权校验）。"""

from __future__ import annotations

from typing import Any

import pytest

from core.api_client import APIClient
from core.config import load_yaml
from core.validators import LOGIN_RESPONSE_SCHEMA, assert_json_schema, assert_status_and_latency

AUTH_DATA = load_yaml("auth_cases.yaml")["login_cases"]


class TestAuthAndHealth:
    @pytest.mark.smoke
    def test_health_check(self, anon_client: APIClient) -> None:
        resp = anon_client.get("/health")
        assert_status_and_latency(resp, 200, max_latency_ms=500)
        body = resp.json()
        assert body["status"] == "ok"
        assert isinstance(body["timestamp"], (int, float))

    @pytest.mark.regression
    @pytest.mark.parametrize("case", AUTH_DATA, ids=[c["id"] for c in AUTH_DATA])
    def test_login_data_driven(self, anon_client: APIClient, case: dict[str, Any]) -> None:
        resp = anon_client.post(
            "/api/v1/auth/login",
            json={"username": case["username"], "password": case["password"]},
        )
        assert_status_and_latency(resp, case["expected_status"], max_latency_ms=500)
        if case["expect_token"]:
            body = resp.json()
            assert_json_schema(body, LOGIN_RESPONSE_SCHEMA)
            assert body["username"] == case["username"]

    @pytest.mark.smoke
    def test_protected_endpoint_requires_token(self, anon_client: APIClient) -> None:
        resp = anon_client.get("/api/v1/tasks")
        assert_status_and_latency(resp, 401, max_latency_ms=500)

    @pytest.mark.regression
    @pytest.mark.parametrize(
        "bad_header",
        [
            {"Authorization": "Bearer fake_invalid_token_12345"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer "},
        ],
        ids=["invalid_token", "wrong_scheme", "empty_bearer"],
    )
    def test_protected_endpoint_rejects_invalid_token(
        self, anon_client: APIClient, bad_header: dict[str, str]
    ) -> None:
        resp = anon_client.get("/api/v1/tasks", headers=bad_header)
        assert_status_and_latency(resp, 401, max_latency_ms=500)
