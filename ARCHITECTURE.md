# Isleworks 架构地图

## 系统边界

Isleworks 是本地运行的经济模拟项目：按配置创建岛屿，以居民计划驱动每日资源变动、市场交易和事件记录，再通过命令行或本地网页观察归档。Python、CLI、网页的新建入口默认 0.3.0 的 6 名居民、30 天场景；旧归档保留其规则版本，0.1 仅支持历史只读查看；食物及价格使用整数毫鱼，1,000 毫鱼等于 1 条鱼。项目的核心运行要求 Python 3.11 或更高版本，不声明第三方运行依赖。入口和配置见 [CLI](src/isleworks/interfaces/cli.py)、[领域模型](src/isleworks/domain/__init__.py)、[构建配置](pyproject.toml)。

## 模块与入口

| 模块 | 职责 | 入口 |
| --- | --- | --- |
| 领域模型 | 场景、居民、计划、事件和世界状态的数据结构及校验 | [domain](src/isleworks/domain/__init__.py) |
| 决策与模型 | 规则计划、模型决策编译和模型网关 | [agents](src/isleworks/agents/__init__.py)、[decision](src/isleworks/agents/decision.py)、[llm](src/isleworks/llm/__init__.py) |
| 世界与市场 | 根据意图计算一天的经济行为、撮合交易并产生事件 | [engine](src/isleworks/engine/__init__.py)、[ledger](src/isleworks/engine/ledger.py)、[market](src/isleworks/market/__init__.py) |
| 信用 | 校验请求条款与确定性请求身份；放款和还款由引擎协调并经 ledger 原子变更 | [credit](src/isleworks/credit/__init__.py)、[ledger](src/isleworks/engine/ledger.py) |
| 运行协调 | 创建、推进、重放和复盘一次运行 | [runner](src/isleworks/runner/__init__.py) |
| 归档 | 使用 SQLite 保存配置、运行、每日快照、决策、调用和报告 | [storage](src/isleworks/storage/__init__.py) |
| 统计与复盘 | 从事件生成事实指标，校验模型复盘和参数建议 | [analysis](src/isleworks/analysis/__init__.py)、[evolution](src/isleworks/evolution/__init__.py) |
| 用户接口 | 命令行入口、本地 HTTP 观察器、像素岛屿与统计页面 | [CLI](src/isleworks/interfaces/cli.py)、[server](src/isleworks/interfaces/server.py)、[网页入口](src/isleworks/interfaces/web/index.html)、[统计页](src/isleworks/interfaces/web/statistics.html) |

## 关键链路

### 创建与推进运行

[CLI](src/isleworks/interfaces/cli.py) 或 [网页服务](src/isleworks/interfaces/server.py) 创建运行；[Runner](src/isleworks/runner/__init__.py) 协调居民决策和世界推进；[引擎](src/isleworks/engine/__init__.py) 按已保存规则版本推进体力、工程、市场、消费和信用结算，生成每日状态与事件并通过 [Store](src/isleworks/storage/__init__.py) 归档。运行的测试入口包括 [引擎测试](tests/isleworks/test_engine.py) 与 [验收测试](tests/isleworks/test_acceptance.py)。

### 观察、统计与复盘

网页的新建接口可选择规则或模型居民；模型创建及续跑须明确确认费用，Manager 在服务端按实验创建独立网关，并同步检查模型身份。续跑从归档请求记录恢复原始次数预算；观察接口仅投影已用、上限和剩余次数，密钥与请求内容不会发送到浏览器。自动复盘独立最多两次请求。

本地网页服务读取归档，观察接口返回有限数量的居民代表并支持按 ID 查询；统计由 [analysis](src/isleworks/analysis/__init__.py) 从已提交数据计算。轮次结束后 [Runner](src/isleworks/runner/__init__.py) 保存事实报告，并按运行配置触发 [模型复盘](src/isleworks/evolution/__init__.py)；模型建议不直接改变世界配置。相关验证见 [统计测试](tests/isleworks/test_statistics.py)、[观察器规模测试](tests/isleworks/test_observer_scale.py) 和 [自动复盘测试](tests/isleworks/test_auto_review.py)。

## 配置与限制

- 本地启动、离线模式、模型配置与诊断命令以 [README](README.md) 为入口。
- 当前观察器的像素坐标和移动是展示示意；它们不是经济引擎中的真实地理路径。参见 [实施记录](docs/exec-plans/completed/IMPLEMENTATION.md)。
- 默认规则基线和模型辅助运行的含义、已知限制与实验验证状态，分别参见 [README](README.md) 和 [实施记录](docs/exec-plans/completed/IMPLEMENTATION.md)。
- 后续设计与已实现行为需要区分；方案入口见 [文档索引](docs/index.md)。

## v0.2 数据边界

体力、在制工程、请求与合约随日终快照一并原子落库，不另建可能不同步的信用副账。0.1.0 序列化不加入新字段，保持旧配置与状态哈希；0.2.0 决策协议、提示词、预检身份及配置哈希独立绑定。观察器只返回有限代表与各最多 24 条请求/合约，居民模型只能看到自己的账户与允许公开的条款及履约事实。实现与验证见 [v0.2 实施记录](docs/exec-plans/completed/v0.2-借贷与生存约束.md)。


## v0.3 日内阶段与恢复

[日内运行器](src/isleworks/runner/intraday.py) 依次协调公告、借款、响应、放款、购买和劳动；[阶段引擎](src/isleworks/engine/intraday.py) 通过账本结算实际资源，[阶段归档](src/isleworks/storage/intraday.py) 保留决策、状态及哈希，恢复不重复结算。观察器只公开公告和成交事实，已完成日才进入日终统计。规则居民使用明确的简化策略，模型居民使用分阶段结构化决策；程序风险反馈不强制禁止缺粮计划。


## 居民决策运行层（resident-runtime-v1）

新 v0.3 运行在创建时读取根目录 [config.toml](config.toml)，并冻结策略、预算及哈希；加载与校验见 [runtime_config](src/isleworks/runtime_config.py)。[resident_runtime](src/isleworks/agents/resident_runtime.py) 负责阶段观察投影、有限记忆和授权复用判定。授权、起始日、到期日及失效依据与最终阶段决策保存在同一条记录中，不增加第二份资产账本。

同阶段仍由 Runner 调用结构化决策接口；引擎预测负责计算，资产变更仍在引擎内。新公告使相关空操作意向失效，自身结算和工具/工程/劳动额度变化会使劳动意向提前重评。有限 ReAct 和 Harness 集成不属于当前实现。

[用量汇总](src/isleworks/analysis/usage.py) 从供应商记录统计 tokens、缓存、纠错及复议，并区分新决策、复用、跳过、规则与降级；浏览器只接收计数。旧归档不改哈希，不在续跑中升级协议。


## resident-runtime-v2：日基础决策与事件调用

新模型实验默认采用 `daily_base`，`staged` 保留逐阶段对照；模式和契约哈希在创建时冻结。日基础决策是 announcement 经济阶段内先收集的私有决策记录，并非新增交易窗口；只有所有基础公告收集后才统一发布。经济 PHASES 和账本结算顺序保持稳定，历史重放不需要改写旧事件。

[daily_decisions](src/isleworks/agents/daily_decisions.py) 定义组合契约、行动事实和有限条件授权；[日内运行器](src/isleworks/runner/intraday.py) 处理请求恢复、事件唤醒和来源派生。基础决策与附带授权存入原 intraday_decisions，使用独立 daily_base 身份；派生公告和备用劳动引用来源，不重复请求或计费。

放款和交易仍只有引擎可以改变资产。条件购买先验证本人的本日贷款状态、指定卖单、价格、数量和实际余额，再进入既有竞争流程。失效不会改买其他商品；计划无效、风险改变或实际成交时劳动前重评。Token 明细保留 source_decision 引用。
