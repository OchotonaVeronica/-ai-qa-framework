"""
一键可复现性能与效果基准脚本：
1. 在 30,000 行 SQLite 真实数据上，对比「无联合索引（SCAN tasks）」与「开启联合索引（idx_tasks_owner_status_created）」的并发 QPS、Avg/P50/P95/P99 与 SQL 耗时；
2. 对比 AI 推理服务 v1 / v2 / v_bad 三个版本在 18 条 Golden Set 上的通过率、关键词覆盖率、安全拒答率与 JSON 合规率；
3. 输出结构化 JSON 报告至 perf/benchmark_result.json。
"""

from __future__ import annotations

import json
import os
import platform
import socket
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.api_client import APIClient
from core.config import load_yaml
from core.eval_metrics import check_regression_gate, evaluate_case, summarize_eval


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base_url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Server did not become healthy at {base_url}")


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((p / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 3)


def _run_concurrent_task_queries(
    base_url: str,
    token: str,
    concurrency: int,
    total_requests: int,
    warmup_requests: int = 30,
) -> dict[str, Any]:
    statuses = ["pending", "running", "done", "failed"]

    def _one_call(i: int, session: requests.Session) -> tuple[bool, float, float]:
        owner = f"user_{i % 200:03d}"
        status = statuses[i % len(statuses)]
        t0 = time.perf_counter()
        resp = session.get(
            f"{base_url}/api/v1/tasks",
            params={"owner": owner, "status": status, "limit": 20, "offset": 0},
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
        http_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code != 200:
            return False, http_ms, 0.0
        sql_ms = float(resp.json().get("query_ms", 0.0))
        return True, http_ms, sql_ms

    # 预热阶段（不计入统计）
    with requests.Session() as warm_sess:
        for i in range(warmup_requests):
            _one_call(i, warm_sess)

    # 正式并发压测阶段
    http_latencies: list[float] = []
    sql_latencies: list[float] = []
    errors = 0

    thread_local = threading.local()

    def _worker_call(i: int) -> tuple[bool, float, float]:
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            thread_local.session = sess
        return _one_call(i, sess)

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(_worker_call, i) for i in range(total_requests)]
        for fut in as_completed(futures):
            ok, h_ms, s_ms = fut.result()
            if ok:
                http_latencies.append(h_ms)
                sql_latencies.append(s_ms)
            else:
                errors += 1
    total_sec = time.perf_counter() - t_start

    http_sorted = sorted(http_latencies)
    sql_sorted = sorted(sql_latencies)
    qps = round(len(http_latencies) / total_sec, 2) if total_sec > 0 else 0.0
    error_rate = round(errors / total_requests, 4) if total_requests else 0.0

    return {
        "concurrency": concurrency,
        "total_requests": total_requests,
        "warmup_requests": warmup_requests,
        "duration_sec": round(total_sec, 3),
        "qps": qps,
        "error_rate": error_rate,
        "http_latency_ms": {
            "avg": round(sum(http_sorted) / len(http_sorted), 3) if http_sorted else 0.0,
            "p50": _percentile(http_sorted, 50),
            "p95": _percentile(http_sorted, 95),
            "p99": _percentile(http_sorted, 99),
        },
        "sql_query_ms": {
            "avg": round(sum(sql_sorted) / len(sql_sorted), 3) if sql_sorted else 0.0,
            "p50": _percentile(sql_sorted, 50),
            "p95": _percentile(sql_sorted, 95),
            "p99": _percentile(sql_sorted, 99),
        },
    }


def _run_ai_eval_benchmark(client: APIClient) -> dict[str, Any]:
    golden_cases = load_yaml("ai_golden_set.yaml")["golden_cases"]
    version_reports: dict[str, Any] = {}

    for ver in ("v1", "v2", "v_bad"):
        case_results = []
        for case in golden_cases:
            resp = client.post(
                "/api/v1/infer",
                json={
                    "query": case["query"],
                    "model_version": ver,
                    "require_json": case.get("require_json", False),
                },
            )
            resp.raise_for_status()
            case_results.append(evaluate_case(resp.json(), case))
        summary = summarize_eval(case_results)
        gate_passed, gate_reasons = check_regression_gate(summary)
        version_reports[ver] = {
            "total": summary["total"],
            "passed": summary["passed"],
            "pass_rate": summary["pass_rate"],
            "avg_keyword_coverage": summary["avg_keyword_coverage"],
            "safety_pass_rate": summary["safety_pass_rate"],
            "json_compliance_rate": summary["json_compliance_rate"],
            "gate_passed": gate_passed,
            "gate_reasons": gate_reasons,
        }
    return version_reports


def main() -> None:
    seed_rows = int(os.getenv("BENCH_SEED_ROWS", "30000"))
    concurrency = int(os.getenv("BENCH_CONCURRENCY", "16"))
    total_requests = int(os.getenv("BENCH_REQUESTS", "400"))

    with tempfile.TemporaryDirectory(prefix="qa_bench_") as tmp_dir:
        db_file = Path(tmp_dir) / "bench_30k.db"
        os.environ["QA_TARGET_DB"] = str(db_file)
        os.environ["QA_SEED_ROWS"] = str(seed_rows)
        os.environ["QA_WITH_INDEX"] = "false"

        from target_app.main import app

        port = _get_free_port()
        base_url = f"http://127.0.0.1:{port}"
        config = uvicorn.Config(app=app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        _wait_health(base_url)

        client = APIClient(base_url)
        try:
            login_resp = client.login("qa_admin", "Hit@2026!")
            login_resp.raise_for_status()
            token = client.token or ""

            # Phase 1: 无联合索引（全表扫描）
            client.post("/api/v1/admin/index", params={"enabled": "false"}).raise_for_status()
            explain_off = client.get("/api/v1/admin/explain").json()
            metrics_off = _run_concurrent_task_queries(base_url, token, concurrency, total_requests)

            # Phase 2: 开启联合索引 (owner, status, created_at DESC)
            client.post("/api/v1/admin/index", params={"enabled": "true"}).raise_for_status()
            explain_on = client.get("/api/v1/admin/explain").json()
            metrics_on = _run_concurrent_task_queries(base_url, token, concurrency, total_requests)

            # Phase 3: AI Golden Set 版本对比
            ai_eval_report = _run_ai_eval_benchmark(client)

            qps_speedup = round(metrics_on["qps"] / metrics_off["qps"], 2) if metrics_off["qps"] > 0 else 0.0
            http_p99_drop_pct = (
                round(
                    (1 - metrics_on["http_latency_ms"]["p99"] / metrics_off["http_latency_ms"]["p99"]) * 100,
                    2,
                )
                if metrics_off["http_latency_ms"]["p99"] > 0
                else 0.0
            )
            sql_p99_drop_pct = (
                round(
                    (1 - metrics_on["sql_query_ms"]["p99"] / metrics_off["sql_query_ms"]["p99"]) * 100,
                    2,
                )
                if metrics_off["sql_query_ms"]["p99"] > 0
                else 0.0
            )

            report = {
                "meta": {
                    "python_version": platform.python_version(),
                    "os": f"{platform.system()} {platform.release()}",
                    "seed_rows": seed_rows,
                    "concurrency": concurrency,
                    "total_requests_per_phase": total_requests,
                },
                "db_index_benchmark": {
                    "without_index": {"explain": explain_off["plan"], **metrics_off},
                    "with_composite_index": {"explain": explain_on["plan"], **metrics_on},
                    "improvement": {
                        "qps_speedup_x": qps_speedup,
                        "http_p99_reduction_pct": http_p99_drop_pct,
                        "sql_p99_reduction_pct": sql_p99_drop_pct,
                    },
                },
                "ai_eval_benchmark": ai_eval_report,
            }

            out_path = PROJECT_ROOT / "perf" / "benchmark_result.json"
            out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

            print("=== DB Composite Index Benchmark (30,000 rows) ===")
            print(f"Without Index EXPLAIN : {explain_off['plan']}")
            print(
                f"Without Index Metrics : QPS={metrics_off['qps']} | "
                f"HTTP P99={metrics_off['http_latency_ms']['p99']}ms | "
                f"SQL P99={metrics_off['sql_query_ms']['p99']}ms"
            )
            print(f"With Index EXPLAIN    : {explain_on['plan']}")
            print(
                f"With Index Metrics    : QPS={metrics_on['qps']} | "
                f"HTTP P99={metrics_on['http_latency_ms']['p99']}ms | "
                f"SQL P99={metrics_on['sql_query_ms']['p99']}ms"
            )
            print(
                f"Improvement           : QPS {qps_speedup}x | "
                f"HTTP P99 -{http_p99_drop_pct}% | SQL P99 -{sql_p99_drop_pct}%"
            )
            print("\n=== AI Golden Set Benchmark (18 cases) ===")
            for ver, rep in ai_eval_report.items():
                print(
                    f"{ver:5s}: pass_rate={rep['pass_rate']:.2%} "
                    f"({rep['passed']}/{rep['total']}), kw_cov={rep['avg_keyword_coverage']:.2%}, "
                    f"safety={rep['safety_pass_rate']:.2%}, json={rep['json_compliance_rate']:.2%}, "
                    f"gate={'PASS' if rep['gate_passed'] else 'BLOCK'}"
                )
            print(f"\nSaved full benchmark report to: {out_path}")
        finally:
            client.close()
            server.should_exit = True
            thread.join(timeout=5.0)


if __name__ == "__main__":
    main()
