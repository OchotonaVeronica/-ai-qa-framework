"""Locust 场景压测脚本：模拟鉴权后读写混合 + AI 推理并发流量。"""

from __future__ import annotations

import random

from locust import HttpUser, between, task


class AITaskServiceUser(HttpUser):
    wait_time = between(0.05, 0.2)

    def on_start(self) -> None:
        resp = self.client.post(
            "/api/v1/auth/login",
            json={"username": "qa_admin", "password": "Hit@2026!"},
            name="/api/v1/auth/login",
        )
        resp.raise_for_status()
        token = resp.json()["access_token"]
        self.headers = {"Authorization": f"Bearer {token}"}

    @task(6)
    def list_tasks_filtered(self) -> None:
        owner = f"user_{random.randint(0, 199):03d}"
        status = random.choice(["pending", "running", "done", "failed"])
        self.client.get(
            "/api/v1/tasks",
            params={"owner": owner, "status": status, "limit": 20, "offset": 0},
            headers=self.headers,
            name="/api/v1/tasks [filtered]",
        )

    @task(3)
    def infer_v2(self) -> None:
        query = random.choice(
            [
                "请解释 nuScenes 的 mAP 是如何计算的？",
                "自动驾驶感知中 LSS 和 BEVFormer 的核心区别是什么？",
                "大规模语料去重中 MinHash 和 LSH 是如何降低复杂度的？",
                "Pytest 中 Fixture 的作用域和 yield 清理机制怎么用？",
            ]
        )
        self.client.post(
            "/api/v1/infer",
            json={"query": query, "model_version": "v2", "require_json": False},
            headers=self.headers,
            name="/api/v1/infer [v2]",
        )

    @task(1)
    def create_and_delete_task(self) -> None:
        create_resp = self.client.post(
            "/api/v1/tasks",
            json={
                "title": "locust_load_task",
                "owner": "user_042",
                "status": "pending",
                "priority": 3,
                "payload": "source=locust",
            },
            headers=self.headers,
            name="/api/v1/tasks [create]",
        )
        if create_resp.status_code == 201:
            task_id = create_resp.json()["id"]
            self.client.delete(
                f"/api/v1/tasks/{task_id}",
                headers=self.headers,
                name="/api/v1/tasks/{id} [delete]",
            )
