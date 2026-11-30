# nav-sextant · 基金六分仪

自用基金决策系统：**多维 Agent 并行分析 → Bull/Bear 辩论 → 确定性风控 → 末端信号守卫**，输出每日操作信号；配套信号复盘（准不准、比随机好多少）、决策日志（人工执行留痕）与运行保障（自动调度 / 备份 / 看门狗）。

定位：**自动决策、人工执行**——系统每日无人值守产出可执行的 BUY/SELL/HOLD 决策与操作参数，人负责最后下单并在系统中记录执行。

## 架构（v0.2.6）

```text
AKShare 数据采集（净值/持仓/指数估值/新闻，重试退避 + 交易日历）
        ↓ SQLite（WAL，每日 gzip 备份）
因子引擎（T-1 净值估算（按基金类型切换：指数基金基准全暴露 / 主动基金前十大加权）· 多周期波动调整动量 · 估值分位三级降级）
        ↓
Agent 扇出（ThreadPoolExecutor 并行，统一 JSON 契约）
  ├─ 技术面 Agent（动量因子驱动，纯量化）
  ├─ 估值面 Agent（PE/PB 历史分位 + ERP，纯量化）
  ├─ 消息面 Agent（LLM 解读新闻，超时/非法输出回退中性，fail-closed）
  └─ 风险面 Agent（波动率/VaR/回撤/急跌预警，纯量化）
        ↓
编排层（置信度 × 数据质量加权合成，可选 IC 自适应调权：因子 IC 检验
  显著反向时自动降权/反向使用，灰度中，A/B 验证工具见复盘页）
        ↓
Bull/Bear 辩论层（LLM 多空对辩 → 保守仲裁，可否决信号）
        ↓
风控审核层（确定性硬约束，Agent/辩论均无权越过）
  单基仓位上限 · 组合最大回撤 · 现金缓冲
        ↓
末端信号守卫（费率磨损防护）
  抖动抑制（冷却期内反向信号压 HOLD）· 最小交易幅度（小额调仓压 HOLD）
        ↓
告警触达（actionable 推送：方向/目标仓位/金额估算/一句话理由/15:00 截单提醒）
        ↓
决策日志（人工执行记录：执行/跳过/金额，成交净值按执行日自动回查）
        ↓
Web 工作台 9 视图（Vite + Vue3 + TS + Element Plus + ECharts）
  仪表盘 · 每日信号（含执行入口）· 信号历史（含决策日志）· 持仓 · 回测
  信号复盘（复盘/打乱对照/记分卡/IC 对照）· 导入 · 日志 · 设置
```

核心原则：**预测层只输出数值，决策层消费契约，LLM 可以否决信号但永远无法越过风控红线**。

## 快速开始

依赖用 [uv](https://docs.astral.sh/uv/) 管理（`pyproject.toml` + `uv.lock`），前端为标准 Vite 工程：

```bash
cd nav-sextant
uv sync                               # 后端依赖
cd frontend && npm install && cd ..   # 前端依赖

cd frontend && npm run build          # 产物 dist/ 由 FastAPI 自动托管

# 启动面板
uv run uvicorn backend.api.app:app --host 127.0.0.1 --port 8317
# 打开 http://127.0.0.1:8317
```

测试：`uv run pytest`（156 个用例，无网络依赖）；前端类型检查：`npx vue-tsc -b --noEmit`。

## 配置

配置已**全部中心化入数据库**，网页「设置」页维护、保存即生效（改调度时段/权重/阈值无需重启）。`config.yaml` 仅剩一项引导配置：数据库路径。

设置页可维护：LLM 接口（OpenAI 兼容）、策略参数与风控红线、动量/估值窗口、末端守卫（抖动冷却/最小交易幅度）、IC 调权开关、辩论层、内置调度（含备份保留天数）、告警推送（飞书/企微/邮件）、回测费率、自选基金增删。

## 每日自动运行

两种方式（当前推荐内置调度）：

1. **内置调度**：设置页开启「内置每日调度」（如 18:00、仅交易日），随服务常驻运行，保存即热生效；跑完自动 gzip 备份数据库
2. **crontab**：`0 18 * * 1-5 cd /path/to/nav-sextant && uv run python scripts/daily_run.py >> .tmp/cron.log 2>&1`

看门狗（可选，crontab 每晨一次）：服务不可达 / 调度未跑（心跳超 26h）/ 最近运行全失败时经 webhook 推送告警：

```bash
30 8 * * * cd /path/to/nav-sextant && uv run python scripts/watchdog.py >> .tmp/watchdog.log 2>&1
```

## 接口一览（40 个）

| 接口 | 说明 |
| ---- | ---- |
| GET /api/meta · /api/overview · /api/runtime | 版本、总览、运行状态（调度/心跳/备份） |
| GET/POST/DELETE /api/funds | 自选基金增删 |
| GET /api/signals/latest · /api/signals/history/{code} | 最新信号、历史 |
| GET /api/agent-logs | Agent 分析日志（含辩论记录） |
| GET/POST/DELETE /api/executions | 执行记录（决策日志）+ 执行统计 |
| GET /api/account · POST/DELETE /api/dividends | 账户核算：流水推演摊薄成本、已实现/浮动、XIRR 归因；分红登记 |
| GET /api/review/signals · /shuffle · /agents · /ic · /slippage · /estimate | 信号复盘、打乱对照、记分卡、IC 调权 A/B、执行滑点、估算误差 |
| GET /api/nav/{code} · /api/holdings/{code} · /api/penetrate/{code} | 净值、持仓、持仓穿透估值 |
| GET /api/estimate/{code} | 盘中实时估算 |
| GET /api/index/kline/{code} · /api/index/history/{code} · /api/fund/performance/{code} · /api/portfolio/profit | K 线、指数/基金走势、组合收益 |
| GET/POST/DELETE /api/position(s) · /api/positions/ledger · /api/import/text · /api/import/image | 持仓维护、对账、截图/文本导入 |
| GET /api/factors/eval/{code} | 因子 IC 检验报告 |
| GET/PUT/DELETE /api/settings/{section} | 配置读写（即时生效） |
| POST /api/backtest/{code} · /api/pipeline/run | 回测、手动触发流水线 |

## 信号复盘（这套系统到底准不准）

- **复盘统计**：历史 BUY/SELL 按 T 信号 → T+1 净值入场 → N 日方向化收益验证，信号衰减曲线定有效期
- **打乱对照（shuffle test）**：同方向组合、随机入场日构造零分布，真实信号 z 检验——p ≤ 0.05 才算真含择时信息
- **分 Agent 记分卡**：四路 Agent 各自命中率与方向化收益，「贡献最大/拖后腿」直接指向降权对象
- **IC 调权 A/B**：对历史每个信号日用 ≤当日 数据重放三路确定性 Agent，仅比开/关 IC 调权两臂——默认开关决策的数据依据

## 已知限制

- T-1 净值估算基于前十大重仓股 + 指数涨跌近似，精度有限，仅作辅助输入
- 估值分位三级降级：自有 PE 历史 → 蛋卷近 10 年外部分位 → 价格分位代理；行业指数自有 PE 历史仍在积累
- 复盘/IC 对照结论受样本量约束（当前净值历史约一年），报告对不足样本明确标注「样本不足」而非强行下结论
- 个人单机使用，未做鉴权（如需远程查看请自行加反代鉴权）
