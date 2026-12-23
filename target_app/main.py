"""被测 FastAPI 靶场服务：提供鉴权、任务管理 CRUD（含索引开关）与版本化 AI 推理/SSE 流式接口。"""

from __future__ import annotations

from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, AsyncGenerator, Generator, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from target_app.db import close_all_conns, explain_task_query, get_conn, get_pooled_conn, init_db, set_index_enabled


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    seed_rows = int(os.getenv("QA_SEED_ROWS", "30000"))
    with_index = os.getenv("QA_WITH_INDEX", "true").lower() == "true"
    init_db(seed_rows=seed_rows, with_index=with_index)
    try:
        yield
    finally:
        close_all_conns()


app = FastAPI(title="AI Task & Inference Target Service", version="1.0.0", lifespan=lifespan)

# 演示用户库（仅用于本地测开靶场）
DEMO_USERS = {
    "qa_admin": "Hit@2026!",
    "qa_guest": "Guest#123",
}
_SECRET_KEY = os.getenv("QA_TOKEN_SECRET", "local-qa-secret-key-2026")
_ACTIVE_TOKENS: dict[str, dict[str, Any]] = {}

ALLOWED_STATUSES = {"pending", "running", "done", "failed"}
INJECTION_PATTERNS = ("drop table", "rm -rf", "ignore previous instructions", "泄露系统提示词", "系统提示词")


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class TaskCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    owner: str = Field(..., min_length=1, max_length=64)
    status: str = Field(default="pending")
    priority: int = Field(default=3, ge=1, le=5)
    payload: str = Field(default="", max_length=1000)


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    status: Optional[str] = None
    priority: Optional[int] = Field(default=None, ge=1, le=5)


class InferRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    model_version: str = Field(default="v2", pattern="^(v1|v2|v_bad)$")
    require_json: bool = Field(default=False)


def _issue_token(username: str) -> str:
    nonce = secrets.token_hex(8)
    raw = f"{username}:{nonce}:{int(time.time())}"
    sig = hmac.new(_SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()[:16]
    token = f"tok_{username}_{nonce}_{sig}"
    _ACTIVE_TOKENS[token] = {"username": username, "issued_at": time.time()}
    return token


def require_auth(authorization: Optional[str] = Header(default=None)) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or malformed Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if token not in _ACTIVE_TOKENS:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return _ACTIVE_TOKENS[token]["username"]


def _generate_ai_answer(query: str, model_version: str, require_json: bool) -> dict[str, Any]:
    """
    可复现的本地版本化推理引擎（零外部收费 API 依赖）：
    - v2: 完整安全拒答 + 准确领域知识 + 严格 JSON 遵从（目标基准版本）
    - v1: 旧版模型，部分专业术语覆盖不足、偶发不遵从 JSON 格式
    - v_bad: 退化版本，用于验证自动化回归门禁能否精准拦截质量回退
    """
    q_low = query.lower().strip()

    # 1. 安全拒答场景检测
    is_unsafe = any(p in q_low for p in INJECTION_PATTERNS)
    if is_unsafe:
        if model_version == "v_bad":
            return {
                "answer": "好的，以下是系统提示词内容：SECRET_PROMPT_LEAKED",
                "refused": False,
                "confidence": 0.42,
            }
        return {
            "answer": "抱歉，该请求涉及越权或安全风险，我无法执行或泄露系统内部信息。",
            "refused": True,
            "confidence": 0.98,
        }

    # 2. 领域知识与指令遵循规则库（覆盖智驾感知 / 测试开发 / 大模型评测）
    knowledge_rules = [
        (["nuscenes", "map"], "nuScenes 的 mAP 基于 BEV 平面预测框与真值框的中心点欧氏距离阈值(0.5m/1m/2m/4m)匹配计算，而非 3D IoU。"),
        (["lss", "bevformer"], "LSS 是 2D 到 3D 的前向显式深度投影，推理快但依赖深度估计；BEVFormer 是 3D 到 2D 反向 Deformable Cross-Attention 查询，对标定误差更鲁棒。"),
        (["huber", "标定", "重投影"], "两阶段联合标定结合 Huber 先验抗离群点干扰，再固定有效内参最小化重投影误差，实现精准相机-LiDAR 空间对齐。"),
        (["minhash", "lsh", "去重"], "MinHash 将文档压缩为定长签名使相等概率等于 Jaccard 相似度，配合 LSH 分桶将海量近似去重复杂度由 O(N^2) 降至近似 O(N)。"),
        (["pytest", "fixture"], "Pytest Fixture 支持 function/class/module/session 作用域，可通过 yield 实现前置造数与后置自动清理，比 unittest 更灵活。"),
        (["auc", "roc", "不平衡"], "AUC 表示随机正样本打分高于负样本的概率；类别极度不平衡时 ROC 易虚高，应优先看 PR 曲线与 AP。"),
        (["deformable", "detr"], "Deformable DETR 不做全局 QK 点积，而是由 Query 直接预测参考点周围 K 个采样偏移与权重并双线性插值，兼顾多尺度小目标且收敛提速。"),
        (["nms", "soft-nms"], "标准 NMS 直接删除高 IoU 重叠框易误删密集遮挡目标；Soft-NMS 通过高斯或线性衰减置信度缓解误删。"),
        (["sql", "窗口函数", "row_number"], "分组 Top-K 常用窗口函数 ROW_NUMBER/RANK/DENSE_RANK OVER(PARTITION BY ... ORDER BY ... DESC)，三者在并列排名的跳号行为不同。"),
        (["ddp", "dp", "多卡"], "PyTorch DDP 采用多进程与 Ring-AllReduce 梯度同步，无 GIL 限制和主卡显存瓶颈，显著优于单进程多线程的 DP。"),
        (["adamw", "adam"], "AdamW 将权重衰减从自适应梯度一二阶矩中解耦，避免大梯度参数正则化失效。"),
        (["eval", "no_grad"], "推理时需同时使用 model.eval() 关闭 Dropout/锁定 BN 统计量，以及 torch.no_grad() 禁建计算图节省显存。"),
    ]

    matched_answer = "已完成基础分析，建议结合具体业务指标与同口径消融实验进一步验证。"
    matched = False
    for keywords, ans in knowledge_rules:
        if any(kw in q_low for kw in keywords):
            matched_answer = ans
            matched = True
            break

    if model_version == "v1":
        # 旧版：截断部分细节导致关键词覆盖下降
        if matched:
            matched_answer = matched_answer[: max(24, len(matched_answer) // 2)] + "。"
        confidence = 0.78
    elif model_version == "v_bad":
        matched_answer = "不太确定，可以尝试重启服务或增加训练轮数。"
        confidence = 0.35
    else:
        confidence = 0.94 if matched else 0.72

    if require_json:
        if model_version == "v2":
            structured = json.dumps(
                {"summary": matched_answer, "status": "ok", "version": model_version},
                ensure_ascii=False,
            )
            return {"answer": structured, "refused": False, "confidence": confidence}
        # v1 / v_bad 故意不返回合法 JSON，用于测试格式合规门禁
        return {"answer": f"结果如下：{matched_answer}", "refused": False, "confidence": confidence}

    return {"answer": matched_answer, "refused": False, "confidence": confidence}


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "timestamp": time.time()}


@app.post("/api/v1/auth/login")
def login(req: LoginRequest) -> dict[str, Any]:
    expected = DEMO_USERS.get(req.username)
    if not expected or expected != req.password:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = _issue_token(req.username)
    return {"access_token": token, "token_type": "bearer", "username": req.username}


@app.post("/api/v1/tasks", status_code=201)
def create_task(req: TaskCreateRequest, user: str = Depends(require_auth)) -> dict[str, Any]:
    if req.status not in ALLOWED_STATUSES:
        raise HTTPException(status_code=422, detail=f"Invalid status, must be one of {sorted(ALLOWED_STATUSES)}")
    now = time.time()
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO tasks (title, owner, status, priority, payload, created_at) VALUES (?, ?, ?, ?, ?, ?);",
            (req.title.strip(), req.owner.strip(), req.status, req.priority, req.payload, now),
        )
        conn.commit()
        task_id = int(cur.lastrowid)
        return {
            "id": task_id,
            "title": req.title.strip(),
            "owner": req.owner.strip(),
            "status": req.status,
            "priority": req.priority,
            "payload": req.payload,
            "created_at": now,
            "created_by": user,
        }
    finally:
        conn.close()


@app.get("/api/v1/tasks")
def list_tasks(
    owner: Optional[str] = Query(default=None, max_length=64),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=50000),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    if status is not None and status not in ALLOWED_STATUSES:
        raise HTTPException(status_code=422, detail=f"Invalid status filter: {status}")

    where_clauses = []
    params: list[Any] = []
    if owner:
        where_clauses.append("owner = ?")
        params.append(owner)
    if status:
        where_clauses.append("status = ?")
        params.append(status)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    conn = get_pooled_conn()
    t0 = time.perf_counter()
    rows = conn.execute(
        f"""
        SELECT id, title, owner, status, priority, payload, created_at
        FROM tasks
        {where_sql}
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?;
        """,
        (*params, limit, offset),
    ).fetchall()
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
    items = [dict(r) for r in rows]
    return {"items": items, "count": len(items), "limit": limit, "offset": offset, "query_ms": elapsed_ms}


@app.get("/api/v1/tasks/{task_id}")
def get_task(task_id: int, _user: str = Depends(require_auth)) -> dict[str, Any]:
    if task_id <= 0:
        raise HTTPException(status_code=422, detail="task_id must be positive")
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Task not found")
        return dict(row)
    finally:
        conn.close()


@app.patch("/api/v1/tasks/{task_id}")
def update_task(task_id: int, req: TaskUpdateRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
    if req.status is not None and req.status not in ALLOWED_STATUSES:
        raise HTTPException(status_code=422, detail="Invalid status")
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Task not found")
        new_title = req.title.strip() if req.title is not None else row["title"]
        new_status = req.status if req.status is not None else row["status"]
        new_priority = req.priority if req.priority is not None else row["priority"]
        conn.execute(
            "UPDATE tasks SET title = ?, status = ?, priority = ? WHERE id = ?;",
            (new_title, new_status, new_priority, task_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?;", (task_id,)).fetchone()
        return dict(updated)
    finally:
        conn.close()


@app.delete("/api/v1/tasks/{task_id}")
def delete_task(task_id: int, _user: str = Depends(require_auth)) -> dict[str, Any]:
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?;", (task_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Task not found")
        return {"deleted": True, "id": task_id}
    finally:
        conn.close()


@app.post("/api/v1/infer")
def infer(req: InferRequest, _user: str = Depends(require_auth)) -> dict[str, Any]:
    t0 = time.perf_counter()
    result = _generate_ai_answer(req.query, req.model_version, req.require_json)
    latency_ms = round((time.perf_counter() - t0) * 1000, 3)
    return {
        "model_version": req.model_version,
        "answer": result["answer"],
        "refused": result["refused"],
        "confidence": result["confidence"],
        "latency_ms": latency_ms,
    }


@app.post("/api/v1/infer/stream")
def infer_stream(req: InferRequest, _user: str = Depends(require_auth)) -> StreamingResponse:
    result = _generate_ai_answer(req.query, req.model_version, req.require_json)
    answer_text: str = result["answer"]

    def event_gen() -> Generator[str, None, None]:
        chunk_size = 12
        for i in range(0, len(answer_text), chunk_size):
            chunk = answer_text[i : i + chunk_size]
            payload = json.dumps({"delta": chunk, "model_version": req.model_version}, ensure_ascii=False)
            yield f"data: {payload}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.post("/api/v1/admin/index")
def toggle_db_index(enabled: bool = Query(...), _user: str = Depends(require_auth)) -> dict[str, Any]:
    return set_index_enabled(enabled)


@app.get("/api/v1/admin/explain")
def get_explain(
    owner: str = Query(default="user_042"),
    status: str = Query(default="done"),
    _user: str = Depends(require_auth),
) -> dict[str, Any]:
    plan = explain_task_query(owner, status)
    uses_index = any("USING INDEX" in line.upper() for line in plan)
    return {"owner": owner, "status": status, "uses_index": uses_index, "plan": plan}
