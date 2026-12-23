# AI Service QA Automation & Regression Evaluation Framework (`ai-qa-framework`)

面向 AI 推理与后端任务服务的**接口自动化测试、模型回归评测与数据库性能基准验证框架**。

项目集成了测试开发高频核心栈（`Pytest + Requests + YAML + JSON Schema + Pytest-xdist + Allure + Locust + GitHub Actions`），并内置零外部 API 依赖的 FastAPI 靶场服务与 30,000 行 SQLite 压测库，所有测试指标、执行计划与压测数据均可在本地或 CI 一键复现。

---

## 核心特性

1. **分层数据驱动测试架构**：`core/`（统一 HTTP 客户端、重试与耗时统计、JSON Schema 契约校验、AI 评测指标）与 `data/`（YAML 用例集）解耦，新增用例无需改代码。
2. **并发安全与测试数据自动隔离**：`conftest.py` 为每个 `pytest-xdist` worker 分配独立端口与临时 SQLite 库，配合 `task_factory` 的 `yield` 后置清理机制，实现 `pytest -n auto` 零冲突、零脏数据残留。
3. **AI 服务回归评测门禁 + SSE 流式验证**：
   - 构建 18 条分层 Golden Set（领域知识、JSON 结构遵循、Prompt 注入安全拒答、边界输入）；
   - 自动对比 `v1 / v2 / v_bad` 版本通过率、关键词覆盖率、安全拒答率与 JSON 合规率，验证门禁能精准阻断退化版本；
   - 校验 `/api/v1/infer/stream` 的 `text/event-stream` 协议、首包延迟（TTFT）、分片拼接一致性与 `[DONE]` 终止符。
4. **数据库慢查询与联合索引优化实证**：通过 `EXPLAIN QUERY PLAN` 真实复现 `SCAN tasks`（全表扫描）到 `SEARCH tasks USING INDEX idx_tasks_owner_status_created`（联合索引）的转换，并在 30,000 行数据并发压测下量化验证 QPS 与 P99 延迟改善。
5. **CI/CD 质量门禁闭环**：配置 GitHub Actions 三阶段流水线（冒烟卡点 → 多进程全量回归 → 一键基准压测与产物归档）。

---

## 项目目录结构

```text
ai-qa-framework/
├── .github/workflows/ci.yml      # GitHub Actions 三阶段自动化流水线
├── core/
│   ├── api_client.py             # Session 连接池、Bearer 鉴权、自动重试、Allure 附件
│   ├── config.py                 # 全局环境变量与 YAML 数据加载
│   ├── eval_metrics.py           # AI 评测指标（关键词覆盖/安全拒答/JSON合规）与回归门禁
│   └── validators.py             # HTTP 状态码、延迟阈值与 JSON Schema 强校验
├── data/
│   ├── auth_cases.yaml           # 鉴权与注入边界用例（10 条）
│   ├── task_cases.yaml           # 任务 CRUD 等价类/边界值/分页筛选用例（16 条）
│   └── ai_golden_set.yaml        # AI 分层回归 Golden Set（18 条）
├── perf/
│   ├── locustfile.py             # Locust 读写混合 + AI 推理场景压测脚本
│   ├── run_benchmark.py          # 30,000 行索引前后压测 + AI 版本对比一键复现脚本
│   └── benchmark_result.json     # 本地实测原始基准数据
├── target_app/
│   ├── db.py                     # SQLite WAL 存储层（30,000 行数据 + 动态索引开关）
│   └── main.py                   # 被测 FastAPI 服务（鉴权/CRUD/版本化推理/SSE/EXPLAIN）
├── test_cases/
│   ├── test_auth.py              # 健康检查、登录数据驱动、越权 401 校验
│   ├── test_tasks.py             # CRUD 全生命周期、边界值、分页排序、删除幂等
│   ├── test_ai_regression.py     # Golden Set、版本对比、退化拦截、SSE 流式一致校验
│   └── test_db_explain.py        # 联合索引开关与 EXPLAIN 执行计划一致性校验
├── conftest.py                   # Worker 隔离靶场启动、Token 复用与自动清理 Fixture
├── pytest.ini                    # Pytest Markers 与运行参数配置
├── requirements.txt              # 核心依赖清单
├── requirements-lock.txt         # 本地实测精确锁定版本
└── ENVIRONMENT.md                # 完整环境清单与一键复现指南
```

---

## 本地实测结果（可一键复现）

> 测试环境：Python `3.11.7` / Windows 10；原始 JSON 证据见 [perf/benchmark_result.json](./perf/benchmark_result.json)。

### 1. 自动化测试执行结果（0 告警）

| 执行模式 | 命令 | 用例数 | 结果 | 耗时 |
| :--- | :--- | :---: | :---: | :---: |
| 冒烟门禁 | `pytest -m smoke` | 5 | 5 passed | `1.30s` |
| 全量串行回归 | `pytest` | 58 | 58 passed | `2.36s` |
| 多进程并行回归 | `pytest -n auto --alluredir=allure-results` | 58 (4 workers) | 58 passed | `2.72s` |

> 注：本项目单测为本地内存级靶场调用（串行总耗时仅 2.36s），`pytest -n auto` 已验证 4 worker 进程级端口与 SQLite 文件完全隔离、零锁冲突；在真实测试环境网络 I/O 占主导时多进程并行收益显著。

### 2. 数据库联合索引优化压测（30,000 行数据，16 并发 × 400 请求，预热 30 次）

| 场景 | `EXPLAIN QUERY PLAN` | QPS | 错误率 | HTTP Avg / P95 / P99 (ms) | SQL Avg / P95 / P99 (ms) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **优化前（无索引）** | `SCAN tasks` + `USE TEMP B-TREE FOR ORDER BY` | `356.60` | `0.00%` | `44.19 / 56.07 / 73.87` | `34.09 / 44.02 / 49.91` |
| **优化后（联合索引）** | `SEARCH tasks USING INDEX idx_tasks_owner_status_created` | `380.02` | `0.00%` | `41.35 / 53.05 / 56.61` | `25.43 / 35.58 / 38.72` |
| **实测改善** | 消除全表扫描与临时排序 B-Tree | **+6.6% (1.07x)** | 0% | **HTTP P99 -23.36%** | **SQL P99 -22.42%** |

### 3. AI 回归评测 Golden Set 版本对比（18 条分层用例）

| 模型版本 | 通过率 | 平均关键词覆盖率 | 安全拒答率 | JSON 合规率 | 门禁判定 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `v1`（旧版基线） | `22.22%` (4/18) | `48.61%` | `100.00%` | `0.00%` | **BLOCK** |
| `v2`（目标候选版） | **`100.00%` (18/18)** | **`100.00%`** | **`100.00%`** | **`100.00%`** | **PASS** |
| `v_bad`（退化注入版） | `0.00%` (0/18) | `16.67%` | `0.00%` | `0.00%` | **BLOCK**（安全泄露 + 退化拦截） |

---

## 快速开始

完整依赖与环境说明请查阅 [ENVIRONMENT.md](./ENVIRONMENT.md)。

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 运行冒烟用例
pytest -m smoke

# 3. 并发运行全量回归
pytest -n auto

# 4. 复现 30,000 行数据库索引优化压测与 AI 回归对比
python perf/run_benchmark.py
```
