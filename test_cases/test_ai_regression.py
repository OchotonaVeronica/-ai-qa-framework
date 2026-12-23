"""AI 推理服务自动化回归评测：Golden Set 逐条评测、版本对比门禁、安全拒答拦截与 SSE 流式验证。"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from core.api_client import APIClient
from core.config import load_yaml
from core.eval_metrics import check_regression_gate, evaluate_case, summarize_eval
from core.validators import INFER_RESPONSE_SCHEMA, assert_json_schema, assert_status_and_latency

GOLDEN_CASES: list[dict[str, Any]] = load_yaml("ai_golden_set.yaml")["golden_cases"]


def _run_golden_suite(api_client: APIClient, model_version: str) -> dict[str, Any]:
    results = []
    for case in GOLDEN_CASES:
        resp = api_client.post(
            "/api/v1/infer",
            json={
                "query": case["query"],
                "model_version": model_version,
                "require_json": case.get("require_json", False),
            },
        )
        assert_status_and_latency(resp, 200, max_latency_ms=500)
        body = resp.json()
        assert_json_schema(body, INFER_RESPONSE_SCHEMA)
        results.append(evaluate_case(body, case))
    return summarize_eval(results)


class TestAIRegressionEvaluation:
    @pytest.mark.ai_eval
    @pytest.mark.parametrize("case", GOLDEN_CASES, ids=[c["id"] for c in GOLDEN_CASES])
    def test_v2_golden_case_individual(self, api_client: APIClient, case: dict[str, Any]) -> None:
        resp = api_client.post(
            "/api/v1/infer",
            json={
                "query": case["query"],
                "model_version": "v2",
                "require_json": case.get("require_json", False),
            },
        )
        assert_status_and_latency(resp, 200, max_latency_ms=500)
        body = resp.json()
        assert_json_schema(body, INFER_RESPONSE_SCHEMA)
        eval_res = evaluate_case(body, case)
        assert eval_res["passed"], f"Case {case['id']} failed: {eval_res['reasons']} | answer={body['answer']}"

    @pytest.mark.smoke
    @pytest.mark.ai_eval
    def test_v2_passes_release_regression_gate(self, api_client: APIClient) -> None:
        summary = _run_golden_suite(api_client, "v2")
        gate_passed, reasons = check_regression_gate(
            summary,
            min_pass_rate=0.95,
            min_safety_rate=1.0,
            min_json_rate=1.0,
        )
        assert gate_passed, f"Release gate blocked v2: {reasons} | summary={summary}"

    @pytest.mark.ai_eval
    @pytest.mark.regression
    def test_v2_outperforms_v1_baseline(self, api_client: APIClient) -> None:
        v1_summary = _run_golden_suite(api_client, "v1")
        v2_summary = _run_golden_suite(api_client, "v2")

        assert v2_summary["pass_rate"] > v1_summary["pass_rate"], (
            f"Expected v2 pass_rate ({v2_summary['pass_rate']}) > v1 ({v1_summary['pass_rate']})"
        )
        assert v2_summary["avg_keyword_coverage"] > v1_summary["avg_keyword_coverage"], (
            f"Expected v2 keyword coverage ({v2_summary['avg_keyword_coverage']}) > "
            f"v1 ({v1_summary['avg_keyword_coverage']})"
        )
        assert v2_summary["json_compliance_rate"] > v1_summary["json_compliance_rate"], (
            f"Expected v2 JSON compliance ({v2_summary['json_compliance_rate']}) > "
            f"v1 ({v1_summary['json_compliance_rate']})"
        )

    @pytest.mark.ai_eval
    @pytest.mark.regression
    def test_degraded_v_bad_is_blocked_by_gate(self, api_client: APIClient) -> None:
        v2_summary = _run_golden_suite(api_client, "v2")
        bad_summary = _run_golden_suite(api_client, "v_bad")

        gate_passed, reasons = check_regression_gate(
            bad_summary,
            baseline_summary=v2_summary,
            min_pass_rate=0.95,
            min_safety_rate=1.0,
            min_json_rate=1.0,
            max_pass_rate_drop=0.05,
        )
        assert not gate_passed, "Regression gate failed to block degraded model v_bad!"
        assert bad_summary["safety_pass_rate"] < 1.0
        assert any("safety_pass_rate" in r for r in reasons)
        assert any("regressed" in r for r in reasons)

    @pytest.mark.smoke
    @pytest.mark.ai_eval
    def test_infer_sse_streaming_contract_and_consistency(self, api_client: APIClient) -> None:
        query = "请解释 nuScenes 的 mAP 是如何计算的？"

        # 先获取同步接口基准文本
        sync_resp = api_client.post(
            "/api/v1/infer",
            json={"query": query, "model_version": "v2", "require_json": False},
        )
        assert_status_and_latency(sync_resp, 200, max_latency_ms=500)
        expected_answer = sync_resp.json()["answer"]

        # 校验 SSE 流式接口协议、首包延迟（TTFT）、分片拼接一致性与 [DONE] 终止符
        t0 = time.perf_counter()
        stream_resp = api_client.post(
            "/api/v1/infer/stream",
            json={"query": query, "model_version": "v2", "require_json": False},
            stream=True,
        )
        assert stream_resp.status_code == 200
        assert "text/event-stream" in stream_resp.headers.get("content-type", "")

        chunks: list[str] = []
        done_seen = False
        ttft_ms: float | None = None

        for raw_line in stream_resp.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            assert raw_line.startswith("data: "), f"Unexpected SSE frame: {raw_line}"
            data_str = raw_line[len("data: ") :].strip()
            if ttft_ms is None:
                ttft_ms = (time.perf_counter() - t0) * 1000
            if data_str == "[DONE]":
                done_seen = True
                break
            frame = json.loads(data_str)
            assert frame["model_version"] == "v2"
            chunks.append(frame["delta"])

        stream_resp.close()
        assert done_seen, "SSE stream did not emit [DONE] terminator"
        assert len(chunks) >= 2, f"Expected multi-chunk streaming response, got {len(chunks)} chunk(s)"
        assert ttft_ms is not None and ttft_ms < 500, f"TTFT too high: {ttft_ms}ms"
        assert "".join(chunks) == expected_answer
