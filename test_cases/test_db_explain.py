"""数据库执行计划验证：真实复现无索引全表扫描 (SCAN) 与联合索引 (SEARCH USING INDEX) 的一致性。"""

from __future__ import annotations

import pytest

from core.api_client import APIClient
from core.validators import EXPLAIN_RESPONSE_SCHEMA, assert_json_schema, assert_status_and_latency


class TestDatabaseQueryPlan:
    @pytest.mark.db
    @pytest.mark.regression
    def test_explain_query_plan_without_vs_with_composite_index(self, api_client: APIClient) -> None:
        query_params = {"owner": "user_042", "status": "done", "limit": 20, "offset": 0}
        try:
            # 1. 关闭联合索引：验证 EXPLAIN 退化为全表扫描 SCAN tasks
            off_resp = api_client.post("/api/v1/admin/index", params={"enabled": "false"})
            assert_status_and_latency(off_resp, 200, max_latency_ms=1000)

            explain_off = api_client.get(
                "/api/v1/admin/explain", params={"owner": "user_042", "status": "done"}
            )
            assert_status_and_latency(explain_off, 200, max_latency_ms=500)
            explain_off_body = explain_off.json()
            assert_json_schema(explain_off_body, EXPLAIN_RESPONSE_SCHEMA)
            assert explain_off_body["uses_index"] is False
            assert any("SCAN tasks" in line for line in explain_off_body["plan"])

            res_without_index = api_client.get("/api/v1/tasks", params=query_params)
            assert_status_and_latency(res_without_index, 200, max_latency_ms=1000)
            ids_without_index = [item["id"] for item in res_without_index.json()["items"]]

            # 2. 开启联合索引：验证 EXPLAIN 命中 idx_tasks_owner_status_created
            on_resp = api_client.post("/api/v1/admin/index", params={"enabled": "true"})
            assert_status_and_latency(on_resp, 200, max_latency_ms=1500)

            explain_on = api_client.get(
                "/api/v1/admin/explain", params={"owner": "user_042", "status": "done"}
            )
            assert_status_and_latency(explain_on, 200, max_latency_ms=500)
            explain_on_body = explain_on.json()
            assert_json_schema(explain_on_body, EXPLAIN_RESPONSE_SCHEMA)
            assert explain_on_body["uses_index"] is True
            assert any("idx_tasks_owner_status_created" in line for line in explain_on_body["plan"])

            res_with_index = api_client.get("/api/v1/tasks", params=query_params)
            assert_status_and_latency(res_with_index, 200, max_latency_ms=500)
            ids_with_index = [item["id"] for item in res_with_index.json()["items"]]

            # 3. 索引优化不得改变业务查询结果集与排序顺序
            assert len(ids_with_index) > 0
            assert ids_with_index == ids_without_index
        finally:
            # 兜底恢复索引开启状态
            api_client.post("/api/v1/admin/index", params={"enabled": "true"})
