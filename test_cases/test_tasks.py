"""任务管理 CRUD、边界值、分页筛选与幂等性自动化测试。"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from core.api_client import APIClient
from core.config import load_yaml
from core.validators import TASK_LIST_SCHEMA, TASK_SCHEMA, assert_json_schema, assert_status_and_latency

TASK_DATA = load_yaml("task_cases.yaml")
CREATE_CASES = TASK_DATA["create_cases"]
LIST_FILTER_CASES = TASK_DATA["list_filter_cases"]


class TestTaskManagement:
    @pytest.mark.smoke
    def test_task_full_crud_lifecycle(
        self, api_client: APIClient, task_factory: Callable[..., dict[str, Any]]
    ) -> None:
        # 1. Create
        created = task_factory(title="crud_lifecycle_job", owner="user_crud", status="pending", priority=4)
        assert_json_schema(created, TASK_SCHEMA)
        task_id = created["id"]

        # 2. Read
        get_resp = api_client.get(f"/api/v1/tasks/{task_id}")
        assert_status_and_latency(get_resp, 200, max_latency_ms=500)
        assert_json_schema(get_resp.json(), TASK_SCHEMA)
        assert get_resp.json()["title"] == "crud_lifecycle_job"

        # 3. Update
        patch_resp = api_client.patch(
            f"/api/v1/tasks/{task_id}",
            json={"status": "done", "priority": 5, "title": "crud_lifecycle_job_done"},
        )
        assert_status_and_latency(patch_resp, 200, max_latency_ms=500)
        updated = patch_resp.json()
        assert_json_schema(updated, TASK_SCHEMA)
        assert updated["status"] == "done"
        assert updated["priority"] == 5

        # 4. Delete
        del_resp = api_client.delete(f"/api/v1/tasks/{task_id}")
        assert_status_and_latency(del_resp, 200, max_latency_ms=500)
        assert del_resp.json()["deleted"] is True

        # 5. Verify deleted & delete idempotency
        assert_status_and_latency(api_client.get(f"/api/v1/tasks/{task_id}"), 404, max_latency_ms=500)
        assert_status_and_latency(api_client.delete(f"/api/v1/tasks/{task_id}"), 404, max_latency_ms=500)

    @pytest.mark.regression
    @pytest.mark.parametrize("case", CREATE_CASES, ids=[c["id"] for c in CREATE_CASES])
    def test_create_task_data_driven(self, api_client: APIClient, case: dict[str, Any]) -> None:
        resp = api_client.post("/api/v1/tasks", json=case["payload"])
        assert_status_and_latency(resp, case["expected_status"], max_latency_ms=500)
        if case["expected_status"] == 201:
            body = resp.json()
            try:
                assert_json_schema(body, TASK_SCHEMA)
                assert body["title"] == case["payload"]["title"].strip()
                assert body["priority"] == case["payload"]["priority"]
            finally:
                api_client.delete(f"/api/v1/tasks/{body['id']}")

    @pytest.mark.regression
    @pytest.mark.parametrize("case", LIST_FILTER_CASES, ids=[c["id"] for c in LIST_FILTER_CASES])
    def test_list_tasks_filter_and_pagination(self, api_client: APIClient, case: dict[str, Any]) -> None:
        resp = api_client.get("/api/v1/tasks", params=case["params"])
        assert_status_and_latency(resp, case["expected_status"], max_latency_ms=500)
        if case["expected_status"] == 200:
            body = resp.json()
            assert_json_schema(body, TASK_LIST_SCHEMA)
            items = body["items"]
            assert body["count"] == len(items)
            assert len(items) <= case["params"].get("limit", 20)

            expected_owner = case["params"].get("owner")
            expected_status = case["params"].get("status")
            for item in items:
                if expected_owner:
                    assert item["owner"] == expected_owner
                if expected_status:
                    assert item["status"] == expected_status

            # 校验按 created_at 降序排列
            timestamps = [item["created_at"] for item in items]
            assert timestamps == sorted(timestamps, reverse=True)

    @pytest.mark.regression
    @pytest.mark.parametrize(
        "task_id,expected_status",
        [(0, 422), (-10, 422), (99999999, 404)],
        ids=["zero_id", "negative_id", "nonexistent_id"],
    )
    def test_get_task_boundary_and_not_found(
        self, api_client: APIClient, task_id: int, expected_status: int
    ) -> None:
        resp = api_client.get(f"/api/v1/tasks/{task_id}")
        assert_status_and_latency(resp, expected_status, max_latency_ms=500)
