"""统一 HTTP 接口客户端：支持 Session 复用、Bearer 鉴权、自动重试、耗时记录与 Allure 附件。"""

from __future__ import annotations

import json
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    import allure  # type: ignore
except ImportError:  # pragma: no cover
    allure = None


class APIClient:
    def __init__(self, base_url: str, timeout: float = 10.0, max_retries: int = 2) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        retry_strategy = Retry(
            total=max_retries,
            backoff_factor=0.2,
            status_forcelist=[502, 503, 504],
            allowed_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=32, pool_maxsize=32)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.token: str | None = None

    def set_token(self, token: str | None) -> None:
        self.token = token
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        else:
            self.session.headers.pop("Authorization", None)

    def login(self, username: str, password: str) -> requests.Response:
        resp = self.request("POST", "/api/v1/auth/login", json={"username": username, "password": password})
        if resp.status_code == 200:
            self.set_token(resp.json()["access_token"])
        return resp

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        stream: bool = False,
        timeout: float | None = None,
    ) -> requests.Response:
        url = f"{self.base_url}{path}" if path.startswith("/") else f"{self.base_url}/{path}"
        body = json_body if json_body is not None else json
        t0 = time.perf_counter()
        resp = self.session.request(
            method=method.upper(),
            url=url,
            params=params,
            json=body,
            headers=headers,
            stream=stream,
            timeout=timeout or self.timeout,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
        setattr(resp, "client_latency_ms", elapsed_ms)

        if not stream:
            self._attach_allure(method.upper(), url, params, body, resp, elapsed_ms)
        return resp

    def get(self, path: str, **kwargs: Any) -> requests.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> requests.Response:
        return self.request("POST", path, **kwargs)

    def patch(self, path: str, **kwargs: Any) -> requests.Response:
        return self.request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> requests.Response:
        return self.request("DELETE", path, **kwargs)

    def close(self) -> None:
        self.session.close()

    @staticmethod
    def _attach_allure(
        method: str,
        url: str,
        params: dict[str, Any] | None,
        body: dict[str, Any] | None,
        resp: requests.Response,
        elapsed_ms: float,
    ) -> None:
        if allure is None:
            return
        try:
            summary = {
                "method": method,
                "url": url,
                "params": params,
                "request_body": body,
                "status_code": resp.status_code,
                "latency_ms": elapsed_ms,
                "response_text": resp.text[:1500],
            }
            allure.attach(
                json.dumps(summary, ensure_ascii=False, indent=2),
                name=f"{method} {url} ({resp.status_code})",
                attachment_type=allure.attachment_type.JSON,
            )
        except Exception:
            pass
