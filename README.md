# Isleworks

一个受《小岛经济学》启发的经济模拟实验：6 位居民在资源、体力与时间约束下捕鱼、采集、分段制网、交易和借贷，运行 30 个模拟日。

项目目录：`/Users/lhl/Projects/Isleworks`。当前规格见 [MVP v0.2](docs/product-specs/自主经济模拟系统_借贷与生存约束_MVP_v0.2.md)，结果与限制见 [v0.2 实施记录](docs/exec-plans/completed/v0.2-借贷与生存约束.md)；最新日内交互设计见 [日内交易方案](docs/design-docs/日内交易借贷与居民决策优化方案_v0.1.md)。

## 本地启动

需要 Python 3.11 或更新版本；核心运行不依赖第三方库。以下命令均在项目根目录执行：

```sh
cd /Users/lhl/Projects/Isleworks
PYTHONPATH=src python3.11 -m isleworks serve
```

打开 <http://127.0.0.1:8765>，点击“新建实验”，可选择“规则居民”或“模型居民”，新实验默认使用 v0.3 世界。更新代码后请停止旧进程、重新运行上述启动命令并刷新页面；旧实验保留创建时的规则版本和居民模式。

在新建表单的“世界参数”中可设置每人初始食物（0–100 条鱼，最多三位小数）、捕鱼丰度（40%、60%、80%、100%、120%），以及渔网、捕鱼冲击和借贷开关。默认与 v0.2 平稳海湾一致；切换情景会重置参数，也可使用“恢复当前情景默认值”。冲击开启时在第 15–17 天生效。设置用于新实验，创建后在“本轮世界参数”查看，历史实验和续跑保持各自归档的配置。

对照时可以先只把丰度从 80% 降至 60%，其他参数保持一致，再观察借款申请、放款、缺粮和资源变化；居民不会被强制借贷。相同种子不能保证模型居民的输出完全相同，模型对照需要多轮观察。

- **规则居民**：使用确定性策略，不调用居民决策模型。
- **模型居民**：使用服务端本机配置的 Strict 模型生成居民计划。填写运行天数（1–30）和调用次数上限（1–1800），勾选费用确认后启航。可先用 3 天、90 次请求做短实验；浏览器不填写或接收密钥、模型地址。
- 页面显示真实居民模式、决策调用已用/上限/剩余次数。五个决策阶段及重试都消耗次数；没有请求或公告时可跳过相应阶段。次数上限不是金额上限，也不保证每位居民每天都能获得模型计划。
- 暂停会等待当前模拟日完成。模型实验的“继续（模型调用）”和“走一天（模型调用）”沿用原始预算，不增加或重置次数；模型或协议配置变化会拒绝续跑。阶段调用失败或预算耗尽时，交易阶段降级为不参与，劳动阶段降级为休息。

居民卡显示体力、次日劳动额度、跨日制网进度及计划来源，借贷公告显示请求、合约、偿还及违约。像素岛屿展示居民的计划活动，可查看历史日期；地图位置和人物移动是视觉示意。点击“数据统计”查看同一运行的食物、人口、交易和活动趋势；“计划主要活动人数”与“实际执行劳动时段”采用不同口径。

岛屿页面底部展示事实报告和模型复盘。两种居民模式结束时均默认生成模型复盘，使用本机配置，每轮独立预算最多 2 次请求，可能产生费用；不占居民决策次数。页面自动更新复盘状态、结论、证据及资源调整建议。配置缺失或复盘失败不会改变世界结果。

Windows PowerShell：

```powershell
cd <你的 Isleworks 仓库目录>
$env:PYTHONPATH = "src"
py -3.11 -m isleworks serve
```

## 命令行实验

```sh
# 默认规则基线，完整运行 30 日
PYTHONPATH=src python3.11 -m isleworks run --scenario baseline --seed 42

# 对照实验：关闭借贷 / 没有渔网 / 第 15–17 日捕鱼减产
PYTHONPATH=src python3.11 -m isleworks run --scenario no-credit --no-llm-review
PYTHONPATH=src python3.11 -m isleworks run --scenario no-nets
PYTHONPATH=src python3.11 -m isleworks run --scenario fishing-shock

# 查看归档与逐日重放；将 RUN_ID 替换成运行时打印的 ID
PYTHONPATH=src python3.11 -m isleworks list
PYTHONPATH=src python3.11 -m isleworks show RUN_ID
PYTHONPATH=src python3.11 -m isleworks replay RUN_ID
PYTHONPATH=src python3.11 -m isleworks review RUN_ID
```

默认归档在 `runs/isleworks.sqlite3`，已加入 Git 忽略。可在子命令前通过 `--db /path/to/archive.sqlite3` 指定独立归档。重放使用已保存的意图，不再次请求模型。暂停后的实验用 `resume RUN_ID` 继续。

## v0.3 世界规则与版本兼容

新实验默认使用 `0.3.0`：每人初始 1 鱼、捕鱼丰度 80%；营养体力决定每天最多四块或三块生产劳动；制网需要累计四点进度、可跨日完成，渔网增产 20%、可用 50 个捕鱼块。

每日依次进行商品公告、借款申请、放贷响应、贷款结算、购买意向、商品结算、劳动与消费。公告对所有活跃居民可见，交易阶段不占劳动块；居民看到结算结果后才安排劳动。放款日为 D 日，到期为 D+3 日，利息按整数毫鱼向下取整，消费后偿还。居民可以选择不参与，公告不保证成交；模型失败和预算耗尽会记录阶段降级。

规则居民使用透明的确定性政策，模型居民自主决定；两者都不保证出现交易。用户点击暂停后，在完成当天所有阶段后暂停，期间仍可能调用模型。当前阶段、公开公告、成交和独立模型预算可在网页观察；过程中的数据可能尚未进入日终快照。

```sh
# 规则居民且关闭复盘：完全离线
PYTHONPATH=src python3.11 -m isleworks serve --no-llm-review
```

新建网页与命令行实验使用 v0.3；已有 0.1/0.2 归档保留其原始版本，不会按新规则静默改写。0.1 旧归档可只读查看事实与快照，但不再支持新建、续跑、规则重放或新模型复盘；模型协议变化的其他旧运行也不能混用协议续跑，建议新建实验。日内阶段和调用结果会单独持久化；恢复已完成阶段不会重复结算，离线重放不调用模型。服务异常中断时，仅在能够确认先前进程已退出后才开放恢复。

## DeepSeek 居民决策

居民按公告、借款申请、放贷响应、购买和劳动分别生成结构化决策。程序绑定居民身份及公告 ID，核对物理约束、余额和风险；缺粮风险可被居民知情接受。交易和借贷不由模型直接修改账本。

新运行默认使用 DeepSeek Strict 工具 `submit_decision`。基本配置仍只有三个变量：

```dotenv
DEEPSEEK_API_KEY=
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
```

首次配置时复制 `.env.example` 为 `.env`，然后用编辑器填写密钥；已有文件直接编辑，无需重新复制。PowerShell 对应命令为 `Copy-Item .env.example .env`。

```sh
cp .env.example .env
```

应用通过原有加载模块读取当前工作目录的 `.env`，请从项目根目录启动。支持 `KEY=VALUE`、可选引号、空行和整行注释，不执行变量展开。CLI > 系统环境 > `.env` > 默认值；旧 ENDPOINT 别名继续兼容。`.env` 被 Git 忽略，密钥不作为命令行参数，也不应提交或发送到聊天。

按照 [DeepSeek Strict 文档](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/#strict-模式beta)，程序把官方根地址映射到 `/beta/chat/completions`，设置 `strict: true`、关闭思考模式并指定工具。配置中不写请求后缀。官方 `/v1` 路径不用于本项目的 Strict 决策；自定义网关需要明确支持的 Beta 路由，程序不会猜测或静默切换模式。

**v0.3 已使用模拟 Strict 工具响应完成离线链路验证；真实模型端到端尚未验证。** 网页的“模型居民”与下列命令行入口复用同一居民决策链路，均通过程序使用本机配置，可能产生模型费用。网页“规则居民”不执行居民模型决策，但结束时默认会调用模型复盘：

```sh
# 建议先执行单居民 Strict 测试，最多两次请求，不推进世界、不写实验归档
ISLEWORKS_LIVE_DECISION_TEST=1 PYTHONPATH=src python3.11 -m unittest discover -s tests/isleworks -p test_model_decision.py -v

# 六居民、三日短实验；阶段及重试均计入调用预算
PYTHONPATH=src python3.11 -m isleworks run --mode llm --allow-paid --days 3 --max-calls 90

# 完整实验示例；900 是请求次数预算，重试也计入，不是金额上限
PYTHONPATH=src python3.11 -m isleworks run --mode llm --allow-paid --max-calls 900

# 仅用于显式开发对照，启动新实验；运行失败不会自动切到此路径
PYTHONPATH=src python3.11 -m isleworks run --mode llm --allow-paid --days 3 --max-calls 36 --decision-output json_object
```

失败策略：

- 每次阶段输出遇到确定的格式或动作错误时，可带着具体反馈重试；风险重评可能触发额外请求，所有请求和重试均计入原预算。
- 单个居民未得到有效计划，降级为四块休息且无订单，照常消费；其他居民继续。
- 预算耗尽后停止新请求，各交易阶段降级为不参与，劳动阶段降级为休息。世界不因此暂停，但可因饥饿全员退出而提前坍缩。
- 鉴权、服务能力或不确定请求导致该运行的模型通道关闭，后续需要生成计划的居民休息，不自动更换模型或增加预算。
- 账本不变量、关键持久化故障和用户主动中断仍可停止世界推进。

运行结果中的 `metrics.decision_sources` 区分模型休息块、规则休息块、失败休息块及降级居民日；观察器的居民卡片也会标明“降级休息”。已提交与待提交决策分别计数，降级不算作模型输出成功。

新实验记录协议、提示词、编译器、预检与适配版本、实际模式和路由。续跑必须匹配原设置和预算；可从已审计成功响应恢复尚未落库的决策，避免重复请求。旧实验可查看与诊断；不同协议不能混用，请新建模型实验。

轮次完成或经济坍缩时，先归档确定性事实报告，再自动生成 LLM 复盘，两份报告分别保存。复盘使用 JSON 输出接口，独立于居民 Strict 模式，每轮最多 2 次请求（含纠错），不随刷新页面重复调用。网页会显示生成中、已完成、失败或配置不可用，并展示有证据引用的判断、资源调整建议、假设与风险。建议不会自动应用到世界。

要完全离线运行，选择规则居民并显式关闭自动 LLM 复盘：

```sh
PYTHONPATH=src python3.11 -m isleworks serve --no-llm-review
PYTHONPATH=src python3.11 -m isleworks run --no-llm-review
```

`serve --no-llm-review` 仅关闭自动复盘；网页若明确选择“模型居民”并确认费用，仍会调用居民模型。

`review RUN_ID` 可查看事实报告；已有模型复盘会复用缓存，不重复收费。旧手动命令保留兼容，正常实验无需执行。参数建议可另做规则配对筛选：

```sh
PYTHONPATH=src python3.11 -m isleworks screen RUN_ID
```

复盘校验失败会记录具体字段路径；已移除每条判断最多 8 条证据的错误限制，所有证据仍须存在于引擎提供的集合。对于旧版本保存的完整失败响应，修复后可离线重新校验恢复，并保留原失败记录。

资源建议只做规则配对筛选，不自动采纳；真实 LLM 配对验证和正式采纳流程尚未完成。

## 查看模型失败原因

运行结果的 `metrics.failure_summary` 会汇总失败次数、错误阶段、字段路径及最近失败。查看完整的已归档诊断：

```sh
PYTHONPATH=src python3.11 -m isleworks diagnose RUN_ID

# 如需查看经过脱敏、限长的失败输出片段
PYTHONPATH=src python3.11 -m isleworks diagnose RUN_ID --include-response
```

这些命令离线读取归档，不加载 `.env`，不发起模型请求。每次失败会关联居民、模拟日、请求 ID 和重试次数，并区分网络、HTTP、响应结构、JSON 解析、动作前置检查等阶段，多项独立错误记录在 errors 列表中。字段错误示例：

```json
{
  "resident_id": "r3",
  "day": 2,
  "error_detail": {
    "stage": "validation",
    "code": "missing_field",
    "path": "$.days[0].orders[0].price",
    "message": "Required field is missing"
  }
}
```

解析和校验失败后的下一次尝试会收到具体修正反馈，总尝试次数仍最多两次，并计入原有预算。降级决策会保存失败请求的关联信息；诊断会标明该决策是否已提交到世界。失败输出片段最多 2000 字符，记录前进行密钥脱敏；默认查询不展示片段、提示词或配置。

旧归档保留原样，只能显示已有的异常类别；未记录的字段原因和输出不能事后恢复。

## 模型配置连通性测试

在根目录配置好 `.env` 后，可显式运行一次真实模型测试：

```sh
ISLEWORKS_LIVE_TEST=1 PYTHONPATH=src python3.11 -m unittest discover -s tests/isleworks -p test_model_connection.py -v
```

测试通过应用现有配置入口加载设置，不直接访问 `.env`，最多发出一次请求，限制输出为 64 token，不打印密钥、配置值或模型响应，也不写入实验归档。普通测试默认跳过该项。失败时仅报告 HTTP 状态或网络错误类别；不会关闭 TLS 校验或自动换用其他模型。

## 模块与验证

`domain` 定义数据契约；`engine` / `market` / `credit` 执行经济规则与信用结算；`agents` / `llm` 生成与验证计划；`storage` 保存 SQLite 归档；`analysis` / `evolution` 提供事实统计和受约束建议；`runner` 协调推进；`interfaces` 提供 CLI 与本地观察器。

食物和价格使用整数毫鱼（1000 单位 = 1 条鱼），交易和日终快照可审计。这是玩具经济模型，参数与实验结果不代表现实经济规律。

```sh
PYTHONPATH=src python3.11 -m unittest discover -s tests/isleworks -v
```

本次 v0.2 只运行离线验证，真实模型测试默认跳过。当前保守规则策略提出过借款请求，但五种子对照中没有贷款成交；成功放款、利息、违约和 Strict 决策链路由独立离线用例验证，不据此宣称信用提高了经济表现。浏览器连接工具不可用，未完成视觉截图验收。


## 居民决策配置与 Token 用量

项目根目录的 `config.toml` 配置模型决策调度，每项附有注释。默认 `[agent] decision_mode = "daily_base"`，每天先生成基础决策，关键事件才追加调用。以下跨日复用参数仅用于 `decision_mode = "staged"` 对照模式：

- `labor_valid_days = 2`：劳动计划包含生成当天共有效两天，第三天重新决策；沿用不会续期。
- `abstention_valid_days = 2`：明确不参与某阶段的意向最长两天；新公告或相关状态变化会提前失效。
- `enabled = false`：关闭跨日复用；没有模型明确授权的决策也不会自动复用。
- `[agent.budget]` 配置每轮居民决策的 token 预算和每居民每天每阶段的请求上限，格式纠错及风险复议共用预算。

默认启动方式保持不变。可为新实验或网页服务指定另一份 TOML：

```sh
PYTHONPATH=src python3.11 -m isleworks run --config /path/to/config.toml --mode rules --no-llm-review
PYTHONPATH=src python3.11 -m isleworks serve --config /path/to/config.toml --no-llm-review
```

服务在新建实验时读取配置；实验保存完整策略和哈希，续跑不读取文件的新值。显式指定的文件不存在、未知字段或非法值会报错；默认文件不存在时使用内置默认值。模型连接与密钥仍在 `.env` 中设置，不要写入 TOML。

模型仍通过分阶段结构化接口决策，不运行 ReAct 工具循环。食物预测由引擎计算，只有实际缺粮风险保留一次自主复议；不再为了模型填写错误的结余数字额外调用。公开公告仍可见，自借在模型输出预检时拒绝。

网页调用预算区域展示输入/输出 tokens、缓存命中、每居民每天平均用量、复用次数和缺失 usage 次数；`show` 输出的 `metrics.model_usage` 和运行结果也包含分阶段、纠错/复议分类统计。缺失 usage 不表示免费，token 预算采用调用前保守估算和返回后对账，不是精确金额上限。

旧版 v0.3 模型协议的归档保持可查看和重放；旧版未完成运行需新建实验，不能在续跑时静默切换本次策略。实际模型成本和经济行为的对照结论仍需单独授权真实实验。

### 查看每位居民每次决策的 Token

重启网页服务后，导航中的「决策 Token」（`/usage.html`）可选择实验、居民、日期和阶段。默认按已知总 tokens 从高到低排列；展开一项，查看首次请求、格式/前提纠错、风险复议和其中每次请求的输入、输出、缓存及失败码。复用、跳过和规则决策没有请求时显示 0；缺失供应商 usage 时标记未知/已知下限，不能等同于免费。

一次决策定义为同一居民、同一天、同一阶段，可能包含多次请求；自动复盘单独统计。缓存命中已经包含在输入 tokens 中，不重复相加。输入字段只展示字符大小帮助定位上下文膨胀，不展示完整提示词、私人状态或凭据，也不把字符数当成 token 分摊。

CLI 同样可离线查看（读取归档，不调用模型）：

```sh
PYTHONPATH=src python3.11 -m isleworks tokens RUN_ID --limit 25
PYTHONPATH=src python3.11 -m isleworks tokens RUN_ID --resident r5 --day 4 --phase labor
PYTHONPATH=src python3.11 -m isleworks tokens RUN_ID --page 2 --limit 25
```

查看 2026-12-01 的六轮对比实验时，需指定独立数据库：

```sh
PYTHONPATH=src python3.11 -m isleworks --db runs/token-comparison-2026-12-01/comparison.sqlite3 serve --no-llm-review
```

API：`GET /api/runs/RUN_ID/token-usage?resident=r5&day=4&phase=labor&page=1&limit=25`。分页每页最多 100 项，查询仅返回计数和诊断元数据，不发送模型输入输出正文。


### 每日基础决策与事件调用

新实验默认使用 `resident-runtime-v2` 的 `daily_base` 模式：每名居民日初一次生成商品公告、备用劳动计划和市场关注方式。平静、无纠错且条件未变化的一天，可以只调用一次模型。公开新机会、居民明确要求重新考虑融资、合格借款请求、自身实际成交、工具/工程/劳动额度/债务或缺粮风险变化，会在原经济阶段追加决策。

备用计划只授权当天；它不会因为配置了两天有效期而自动执行到明天。跨日复用保留在 `staged` 模式供对照，两个机制不要混淆。新模式的资金和消费规则不变，也没有 ReAct/Harness 工具循环。

借款阶段可同时提交指定卖单、数量、价格上限和是否必须本人本笔贷款到账的条件购买。程序只在贷款结算后、实际资金和卖单条件满足时提交原购买流程，不更换标的、不追买。没有授权时仍可追加购买决策；实际资产改变后重新考虑劳动。

「决策 Token」页新增 `daily_base` 请求和来源引用。公告或劳动派生记录不重复计费，条件购买费用计入原融资决策；纠错、风险反馈仍按每次实际请求计数。

可在 `config.toml` 中显式改成 `[agent] decision_mode = "staged"` 做逐阶段对照。模式、配置和 schema 身份在新建实验时冻结，改文件不改变旧实验。旧 v1 未完成实验不能静默升级为 v2，需新建；所有历史归档继续可读和重放。

离线无交易策略验证中，同样六居民五天，关闭跨日复用的 staged 发出 72 次模拟请求，daily_base 为 30 次。该数字是调用路径测试，不是供应商真实 Token 节省比例。完整说明见[实施记录](docs/exec-plans/completed/每日基础决策与事件调用.md)。


真实短轮次对比已完成：相同参数下三对实验，逐阶段模式 298 次请求、369,140 tokens；每日基础模式 165 次请求、269,826 tokens，分别下降约 44.6% 和 26.9%。条件购买未真实触发，经济行为仍有缺粮/退出信号，不据此宣称完整模拟质量达标，见[真实测试分析报告](docs/exec-plans/completed/每日基础决策真实模型对比实验_2026-12-01.md)。
