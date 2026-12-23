# 所需环境清单与一键复现指南（Environment Manifest）

本项目采用**零外部收费 API 依赖 + 本地可控靶场服务**设计，任何装有 Python 3.10+ 的机器（Windows / Linux / macOS）均可离线完整复现全部接口测试、AI 回归评测与数据库索引优化压测。

---

## 1. 基础运行环境要求

| 组件 | 最低要求 | 本地验证版本 | 用途说明 |
| :--- | :--- | :--- | :--- |
| **Python** | `>= 3.10` | `3.11.7` | 测试框架与 FastAPI 靶场运行时 |
| **pip** | `>= 23.0` |随 Python 自带 | Python 依赖包安装 |
| **SQLite** | `>= 3.35`（Python 内置 `sqlite3`） | 内置 | 30,000 行压测数据与 `EXPLAIN QUERY PLAN` 验证 |
| **Git** | `>= 2.30` | `2.54.0` | 版本控制与 GitHub Actions 触发 |
| **Java + Allure CLI**（可选） | JDK 8+ / Allure 2.x | 可选 | 将 `allure-results/` 渲染为交互式 HTML 报告 |

---

## 2. Python 依赖包清单（对应 `requirements.txt`）

| 依赖包 | 版本约束 | 所属层级 | 核心作用 |
| :--- | :--- | :--- | :--- |
| `fastapi` | `>= 0.110.0` | 被测靶场服务 | 提供鉴权、任务 CRUD、AI 版本化推理与 SSE 流式接口 |
| `uvicorn` | `>= 0.29.0` | 被测靶场服务 | ASGI 服务容器（pytest fixture 内自动拉起隔离实例） |
| `pydantic` | `>= 2.6.0` | 被测靶场服务 | 请求体强类型与边界值校验 |
| `requests` | `>= 2.31.0` | 测试核心层 | HTTP Session 连接池复用、Bearer 鉴权与自动重试 |
| `pytest` | `>= 8.0.0` | 测试执行层 | Fixture 生命周期管理、参数化驱动与 Mark 分层筛选 |
| `pytest-xdist` | `>= 3.5.0` | 并发加速层 | 多进程并行执行用例（`pytest -n auto`） |
| `allure-pytest` | `>= 2.13.5` | 测试报告层 | 生成结构化测试结果与请求/响应附件 |
| `PyYAML` | `>= 6.0.1` | 数据驱动层 | 加载 `data/*.yaml` 接口与 AI Golden Set 用例集 |
| `jsonschema` | `>= 4.21.0` | 契约校验层 | 对响应体结构、字段类型和枚举范围做强契约校验 |
| `locust` | `>= 2.24.0` | 性能压测层 | 分布式/Web UI 场景压测脚本（`perf/locustfile.py`） |

> 精确锁定版本见同目录 `requirements-lock.txt`（由本地实际跑通环境导出）。

---

## 3. 快速安装步骤

### 方式 A：标准虚拟环境安装（推荐）

```bash
# 1. 创建并激活虚拟环境
python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
# Linux / macOS
# source .venv/bin/activate

# 2. 安装全部依赖（国内网络可追加 -i https://pypi.tuna.tsinghua.edu.cn/simple）
pip install -r requirements.txt
```

### 方式 B：按锁定版本严格复现

```bash
pip install -r requirements-lock.txt
```

---

## 4. 可选环境变量说明

不配置任何环境变量即可直接运行（默认由 `conftest.py` 自动在本地随机空闲端口启动隔离服务）：

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `QA_BASE_URL` | 空（自动本地启动） | 指向外部已部署服务地址（如 `http://127.0.0.1:8000`） |
| `QA_TARGET_DB` | worker 独立临时文件 | 指定 SQLite 数据库文件路径 |
| `QA_SEED_ROWS` | 测试 `3000` / 压测 `30000` | 初始化写入的仿真任务数据行数 |
| `QA_WITH_INDEX` | `true` | 启动时是否默认开启联合索引 `idx_tasks_owner_status_created` |
| `QA_USERNAME` | `qa_admin` | 默认鉴权测试账号 |
| `QA_PASSWORD` | `Hit@2026!` | 默认鉴权测试密码 |
| `QA_TIMEOUT_SEC` | `10.0` | 单次 HTTP 请求超时时间（秒） |

---

## 5. 一键运行命令速查

```bash
# 1. 仅跑核心冒烟用例（CI PR 门禁）
pytest -m smoke

# 2. 运行全量回归（串行）
pytest

# 3. 多进程并发运行全量回归（进程级隔离端口与 DB）
pytest -n auto

# 4. 仅运行 AI 回归评测与 SSE 流式验证
pytest -m ai_eval

# 5. 生成 Allure 原始报告数据
pytest -n auto --alluredir=allure-results
# 如已安装 Allure CLI：allure serve allure-results

# 6. 一键复现 30,000 行数据库索引优化前后压测 + AI 版本对比基准
python perf/run_benchmark.py

# 7. 启动靶场服务并用 Locust 做交互式压测
uvicorn target_app.main:app --host 127.0.0.1 --port 8000
locust -f perf/locustfile.py --host http://127.0.0.1:8000
```
