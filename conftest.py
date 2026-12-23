"""Pytest 全局 Fixture：进程隔离的本地靶场服务启动、Token 复用与数据自动造数/清理。"""

from __future__ import annotations

import os
import socket
import threading
import time
from typing import Any, Callable, Generator

import pytest
import requests
import uvicorn

from core.api_client import APIClient
from core.config import get_settings


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_health(base_url: str, timeout_sec: float = 15.0) -> None:
    deadline = time.time() + timeout_sec
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            resp = requests.get(f"{base_url}/health", timeout=1.0)
            if resp.status_code == 200:
                return
        except Exception as exc:  # pragma: no cover
            last_err = exc
        time.sleep(0.1)
    raise RuntimeError(f"Target service at {base_url} failed to start within {timeout_sec}s: {last_err}")


@pytest.fixture(scope="session")
def live_server_url(tmp_path_factory: pytest.TempPathFactory) -> Generator[str, None, None]:
    """
    若指定了 QA_BASE_URL，直接复用外部被测环境；
    否则为当前 pytest worker 启动独立端口 + 独立 SQLite 文件的本地 FastAPI 服务，确保 pytest -n auto 并发零冲突。
    """
    settings = get_settings()
    if settings.base_url:
        yield settings.base_url.rstrip("/")
        return

    db_dir = tmp_path_factory.mktemp("qa_worker_db")
    db_file = db_dir / "target_app_test.db"
    os.environ["QA_TARGET_DB"] = str(db_file)
    os.environ.setdefault("QA_SEED_ROWS", "3000")
    os.environ["QA_WITH_INDEX"] = "true"

    # 延迟导入，确保 target_app 使用当前 worker 的隔离数据库路径
    from target_app.main import app

    port = _get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    config = uvicorn.Config(app=app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    _wait_for_health(base_url)
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


@pytest.fixture(scope="session")
def auth_token(live_server_url: str) -> str:
    settings = get_settings()
    client = APIClient(live_server_url, timeout=settings.timeout_sec, max_retries=settings.max_retries)
    try:
        resp = client.login(settings.username, settings.password)
        assert resp.status_code == 200, f"Session login failed: {resp.status_code} {resp.text}"
        return str(resp.json()["access_token"])
    finally:
        client.close()


@pytest.fixture(scope="function")
def anon_client(live_server_url: str) -> Generator[APIClient, None, None]:
    settings = get_settings()
    client = APIClient(live_server_url, timeout=settings.timeout_sec, max_retries=settings.max_retries)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture(scope="function")
def api_client(live_server_url: str, auth_token: str) -> Generator[APIClient, None, None]:
    settings = get_settings()
    client = APIClient(live_server_url, timeout=settings.timeout_sec, max_retries=settings.max_retries)
    client.set_token(auth_token)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture(scope="function")
def task_factory(api_client: APIClient) -> Generator[Callable[..., dict[str, Any]], None, None]:
    """数据造数工厂：记录用例内创建的任务 ID，用例结束后自动清理测试脏数据。"""
    created_ids: list[int] = []

    def _create(**overrides: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": "auto_fixture_task",
            "owner": "user_fixture",
            "status": "pending",
            "priority": 3,
            "payload": "created_by=fixture",
        }
        payload.update(overrides)
        resp = api_client.post("/api/v1/tasks", json=payload)
        assert resp.status_code == 201, f"Fixture task creation failed: {resp.status_code} {resp.text}"
        data = resp.json()
        created_ids.append(int(data["id"]))
        return data

    try:
        yield _create
    finally:
        for task_id in reversed(created_ids):
            api_client.delete(f"/api/v1/tasks/{task_id}")
