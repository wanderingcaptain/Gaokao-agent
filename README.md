# 高考志愿规划 Agent

**高考志愿规划 Agent** 是一个面向高考生的志愿填报辅助系统，采用多智能体（Multi-Agent）架构。系统通过多轮对话逐步了解你的兴趣、成绩和报考偏好，再结合历年录取数据，帮你比较院校和专业，生成一份可以继续调整的个性化志愿表。

[项目截图](#项目截图) · [快速开始](#快速开始) · [录取数据覆盖范围](#随项目提供的录取数据) · [使用与接口](#使用与接口)

## 从一个问题到一张志愿表

> 我喜欢写代码，想在广州读大学。计算机科学与技术和软件工程有什么区别？如果愿意去外省，还能多考虑哪些学校？

**先聊兴趣和取舍。** 还没出分时，你就可以和主对话 Agent 聊聊喜欢的课程和想做的工作。它会根据你的回答继续追问，比如「如果留在广州只能选相近专业，而去外省能读你最想学的软件工程，你会怎么选？」

**再比较院校和专业。** 主对话 Agent 会根据你的问题分配任务。专业研究 Agent 帮你比较课程和发展方向。补充生源省份、选科和省位次后，招生研究 Agent 可以结合历年录取记录筛选院校。你还可以指定几所学校重点比较，或补充预算、排除某些城市，逐步缩小选择范围。

**确认后生成志愿表。** 信息足够时，系统会请你核对制表范围。你确认后，规划 Agent 会选出院校和专业，排好顺序，逐项说明推荐理由。方案通过校验后，你可以查看历史位次和「冲、稳、保」分层，继续在对话里调整，也可以下载或打印整张表。

目前可查询广东、辽宁、江苏三省共 **149,086 条**专业录取记录，江苏仅覆盖部分院校。整张志愿表的模拟编排目前面向广东考生。历史位次仅供参考，正式填报前请核对当年招生计划、选科要求和填报规则。

## 项目截图

以下两张截图来自同一次模拟填报。示例考生为广东物理类，省位次 10,000，想读计算机相关专业。

### 在对话里调整志愿

考生想把山东大学的计算机科学与技术从第 2 项移到第 3 项。系统先展示修改预览，等考生确认后再保存。

![志愿研究室中，考生提出调序要求，系统展示第 5 版志愿表的修改预览和确认按钮](docs/images/planning-chat.png)

### 查看新版本，对比每一项的变化

第 6 版中，山东大学已移到第 3 项。考生可以对比上一版，按「冲、稳、保」筛选这 50 项志愿，或点击校名查看历年录取记录和推荐理由。

![第 6 版志愿方案覆盖 30 所院校，包含 7 项冲、17 项稳、26 项保，左侧保留历次版本](docs/images/application-plan.png)

## 快速开始

首页 `/` 和 `/chat` 打开志愿研究室，传统填报表单可从 `/form` 进入。两个入口使用同一个账号。
研究室支持多对话、草稿恢复、后台研究、方案版本、来源查看和下载。可以先探索专业，有了省位次后再补考生条件。
历年录取查询、位次排序和候选对照可直接使用数据库。对话研究可配置 Qwen、DeepSeek 或本机 Ollama。

任务恢复、数据迁移和审核机制见 [架构说明](docs/architecture-v3.md)。工具权限和数据口径见 [工具清单](docs/tools.md)。

### 下载和双击启动

[下载含 Mac 和 Windows 启动脚本的项目 ZIP](https://github.com/wanderingcaptain/Gaokao-agent/archive/refs/heads/codex/multi-agent-v2.zip)，或克隆 `codex/multi-agent-v2` 分支。完整解压到可写目录。Git 源码版需要 Python 3.12，首次启动联网安装依赖、初始化本机数据库。网页和查询数据随项目提供，无需安装 Node.js 或单独下载数据库。

| 平台 | 项目根目录入口 | 浏览器地址 |
| --- | --- | --- |
| macOS | [启动高考Agent.command](启动高考Agent.command) | [打开工作台](http://127.0.0.1:8000/) |
| Windows 10 / 11 x64 | [启动高考Agent.bat](启动高考Agent.bat) | [打开工作台](http://127.0.0.1:8765/) |

- Mac 可用 `python3.12 --version` 检查环境。解压后若缺少执行权限，在项目目录运行 `chmod +x 启动高考Agent.command`，也可运行 `bash 启动高考Agent.command`。
- Windows 源码版可用 `py -3.12 --version` 检查 Python Launcher。另附运行时的便携版会优先使用 `runtime\python.exe`，无需安装 Python。可双击 [运行自检.bat](运行自检.bat) 检查数据和密钥读写。
- 使用时保持终端开启，按 Ctrl+C 停止。首次打开请注册自己的本地账号。点击「查历年录取」，选择招生省份和科类，例如用辽宁、历史类、辽宁大学、法学查询。查分无需 API Key。
- 如需 AI 对话，在右侧「系统设置 → 配置模型」填写个人 DeepSeek 密钥。Windows 使用当前系统账号加密保存，Mac 的界面配置只在服务运行期间有效。也可以按下方说明配置 `backend/.env`。

### 随项目提供的录取数据

快照包含 2,970 个院校及独立招生单位、149,086 条专业录取记录，物理类和历史类均有覆盖。院校目录数量与各省有记录的院校数量不同。

| 生源省份 | 年份 | 有专业录取记录的院校 | 记录数 |
| --- | --- | ---: | ---: |
| 广东 | 2021–2025 | 1,028 | 77,248 |
| 辽宁 | 2023–2025 | 994 | 42,544 |
| 江苏 | 2021–2025 | 305 | 29,294 |

江苏为部分院校数据。快照仅含院校和专业录取记录，不含用户账号、聊天、API 密钥、采集底表或一分一段表。目标年计划、报考资格和分省填报规则需另行核实。

Mac 默认使用 `backend/database/gaokao.db`。Windows 双击入口使用 `%LOCALAPPDATA%\GaokaoAgent\three-provinces-20261217` 下的数据库，沿用原 Windows 版账号。以下手动命令默认使用项目目录的数据库。

### 手动运行与开发

准备 Git 和 Python 3.12。前端构建、浏览器测试和夸克批量采集使用 Node.js。

### 1. 克隆项目并安装依赖

macOS / Linux

```bash
git clone --branch codex/multi-agent-v2 https://github.com/wanderingcaptain/Gaokao-agent.git
cd Gaokao-agent
python3.12 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
test -f backend/.env || cp backend/.env.example backend/.env
```

Windows PowerShell

```powershell
git clone --branch codex/multi-agent-v2 https://github.com/wanderingcaptain/Gaokao-agent.git
Set-Location Gaokao-agent
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
if (-not (Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
```

如需复现 macOS arm64 / Python 3.12 的开发环境，可将安装命令中的 `requirements.txt` 换成 `requirements.lock.txt`。

### 从夸克批量保存分数线和招生计划

在项目根目录用 Node.js 22.13 或以上版本运行 `npm ci`，并安装 Google Chrome。以下命令查询两所学校在江苏普通本科批的物理类数据。

```bash
node data_scraper/batch_collect.cjs --schools 北京大学,北京邮电大学 --provinces 江苏 --years 2025 --kinds group,major,plan
```

`group` 保存夸克的院校录取分数线（有专业组时保留组信息），`major` 保存专业录取线，`plan` 保存招生计划。省份指考生生源省。可用逗号指定多个省、年份和科类，例如 `--provinces 江苏,浙江`；科类通过 `--subjects` 指定，批次通过 `--batch` 指定，按当地页面的选项填写。不同省份采用不同批次或科类时分开运行。

用 `--school-source db` 替代 `--schools` 可只读使用当前项目数据库中的院校名；`--school-source codes` 使用仓库的院校代码名录。名录用于生成查询任务，每所学校是否在相应生源省招生要看当年数据。`--limit 10` 可选取名单的前十所学校试跑。

结果保存在 `data_scraper/output/quark/生源省/年份/院校/批次/科类/` 下，每个栏目一个 JSON，含查询条件、来源页面、采集时间和原始明细。可用 `--output` 指定其他目录。重跑时脚本校验并跳过已有结果，`--refresh` 会重新抓取并在成功后替换文件。栏目无数据、条件不符或页面加载失败时，脚本会打印失败任务，继续处理其余任务，最终以非零状态退出。

### 2. 配置 `backend/.env`

编辑刚复制的 `backend/.env`。使用千问聊天和生成志愿方案时，先填好下面四项。

| 变量 | 填法 |
| --- | --- |
| `LLM_PROVIDER` | 保留 `qwen` 作为默认供应商。 |
| `QWEN_API_KEY` | 填你自己申请的模型 API Key。 |
| `QWEN_BASE_URL` | 填与你的 Key 配套的 OpenAI 兼容 API 地址。模板使用百炼北京地域的共享地址。用了其他地域、工作空间或网关时，按服务商提供的地址填写。SDK 会追加 `/chat/completions`。 |
| `QWEN_MODEL` | 填账号有权限调用、支持工具调用的模型 ID。模板以 `qwen-plus` 为例。网关用户填该网关给出的模型 ID。 |

申请 Key 和确认接口地址可参考 [阿里云百炼 API Key 指南](https://help.aliyun.com/zh/model-studio/get-api-key)和 [Chat Completions 兼容接口说明](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)。

再生成一段随机字符串，填入 `JWT_SECRET_KEY`。各 API 进程使用同一个值。留空时服务会用进程内临时签名密钥，重启后需要重新登录。

```bash
.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(48))"
```

PowerShell 下将 `.venv/bin/python` 换成 `.\.venv\Scripts\python.exe`。`backend/.env` 已被 Git 忽略，实际密钥只保存在自己的环境中。提交配置示例请编辑 [backend/.env.example](backend/.env.example)。

| 可选项 | 用途 |
| --- | --- |
| `TAVILY_API_KEY` | 启用学费、课程、招生政策等公开网页查询。留空时本地历年录取查询照常可用，公开网页查询会提示不可用。[Tavily 文档](https://docs.tavily.com/) |
| `DATABASE_URL` | 保留 `sqlite:///./database/gaokao.db` 即可，由导入命令建库。相对路径以启动目录 `backend/` 为准。 |
| `PROFILES_DIR` | 默认 `./profiles`，存放传统表单画像。相对路径也从 `backend/` 计算。 |

### 3. 导入数据并启动

macOS / Linux

```bash
cd backend
../.venv/bin/python -m database.import_data
../.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Windows PowerShell

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m database.import_data
..\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

浏览器打开 [志愿研究室](http://127.0.0.1:8000/)，注册后可点「查历年录取」，用广东、物理类、计算机验证历史库。配置好模型后，填写考生条件并发一条对话验证模型。服务状态可查看 [健康检查](http://127.0.0.1:8000/api/health)，接口见 [Swagger](http://127.0.0.1:8000/docs)。

`database.import_data` 优先导入 [三省查询快照](backend/database/admissions.jsonl.gz)，保留已有院校、录取记录和用户数据，可重复执行。双击启动时用 `--if-needed` 跳过已导入的同一版本。缺少三省快照的旧数据目录仍可使用广东 JSON。若手动清空了录取表，请执行不带 `--if-needed` 的导入命令。
在 `backend/` 中运行 `python -m database.snapshot database/gaokao.db 新快照.jsonl.gz` 可从本地库导出新文件。导出只读取查询所需的两张表和指定字段。请在发布前核对来源、授权和数据范围。
同一院校、专业、科类和招生类型下的多专业组可能归集成一条历史记录。目标年度的专业组、选科、学费和计划需要官方资料。

### 可选模型与常见配置问题

- **DeepSeek**。填写 `DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`，官方接口可用模板中的 `DEEPSEEK_BASE_URL`。工作台可从模型菜单逐轮选用，也可以用 `LLM_PROVIDER=deepseek` 设为默认供应商。[DeepSeek API 文档](https://api-docs.deepseek.com/zh-cn/)
- **本机 Ollama**。先运行 Ollama，并用 `ollama pull qwen3:4b` 下载模型。设置 `LLM_PROVIDER=ollama`、`OLLAMA_BASE_URL=http://127.0.0.1:11434/v1` 和 `OLLAMA_MODEL=qwen3:4b`。回环地址无需配置密钥。Ollama 供传统填报和程序接口使用，工作台模型菜单提供 Qwen 和 DeepSeek。[Ollama 兼容接口](https://docs.ollama.com/api/openai-compatibility)
- **提示访问被拒、找不到模型或额度不足**。检查 Key、Base URL、模型名称是否属于同一服务商和账号，确认该模型的访问权限及可用额度。建议先只填写供应商专用变量。已导出的终端环境变量优先于 `.env`，其中 `LLM_API_KEY` 和 `LLM_BASE_URL` 会覆盖默认供应商对应配置，`LLM_MODEL` 用于未显式指定供应商的调用。修改后重启后端并刷新页面。
- **历年录取没有记录或端口已占用**。确认已导入历史库，并检查省份、科类及年份是否在覆盖范围内。若端口被占用，先检查原来的服务是否仍在运行。

### 运行与数据管理

启动时会创建缺失的数据库表。启动命令使用单个 Uvicorn worker，以兼容传统填报的单进程执行器。研究室默认随 API 启动数据库队列，关闭页面后研究可继续，服务重启后按租约和检查点恢复。若使用独立执行器，设置 `AGENT_EMBEDDED_WORKER=false`，另在 `backend/` 运行 `../.venv/bin/python -m services.run_worker`。

升级前备份数据库和画像目录。`python -m scripts.seed_test_data` 会重建院校、录取和一分一段数据，仅用于隔离测试库。

## 使用与接口

1. 登录后可以直接提问，或从「探索专业方向」「比较两个专业」「生成志愿表」开始。每段对话单独保留草稿。电脑上按 Enter 发送，Shift + Enter 换行，手机上点发送按钮提交。
2. 在「我的考生条件」中填写省份、科类、目标年与已知位次。用「查历年录取」搜索院校或专业，可按最近有记录年份的位次差排序，最多选三项对照。选中候选后可以放入对话，也可以点击「生成志愿方案」。
3. 提交制表需求后，核对「制表请求」并点击「确认并继续」。生成期间可以切换对话、刷新或停止。报告、审核和来源随对话保留。点击「查看本轮志愿方案」打开相应版本，也可用顶部的「志愿方案」进入 `/plans`。
4. 方案页支持按冲稳保、历史可覆盖情况和关键词筛选。可用空格分隔专业、城市等关键词，列表保留原序号。点击学校查看历年录取、推荐理由和待核实事项。打印和下载都包含当前版本的整张表，筛选仅影响浏览。
5. 最新版中点「调整志愿」或详情里的「调整此项」，可以新增、删除、调序、更换城市、增加专业或补齐空位。「放入对话」会把要求添加到原对话草稿，发送后核对修改预览，确认后才会保存新版本。也可直接说「把第 6 项移到第 2 项」。询问「为什么没有口腔医学」只查询原因。新版本可与上一版对比，旧版仍可查看。
6. 用 ⌘K 或 Ctrl+K 搜索对话标题。在「对话设置」中改名、复制链接或归档，链接只对该账号可用。归档把对话移出最近列表，保留消息和志愿方案。打开「归档」并恢复对话后可以继续提问和调整。

### 广东模拟志愿表

本项目将一条院校、专业和招生类型组合视为一个模拟志愿，普通整表至少覆盖 30 所不同学校，尽量填满 50 项。数量是测试约定，不能直接套用到官方院校专业组填报。只要求比较指定院校专业或从历史查询选中候选制表时，保留指定范围。

用户确认后，后端按科类、专业、地域、位次和硬约束筛选最多 150 个真实院校专业。规划 Agent 读取考生原话、画像、偏好和候选证据，自行选校、取舍专业、安排顺序，并提交每项推荐理由。后端核验名额、学校覆盖、历史可覆盖性、冲稳保分布、顺序和来源。未通过时把具体问题退回同一 Agent 修改，最多调用规划模型 5 次。候选不足 30 所、没有历史可覆盖项或最终校验失败时，保留原方案。

通过校验的方案按模型提交顺序写入数据库。对话、志愿方案页和下载内容都取自当前账号的已保存版本。单项或批量细改针对原对话的最新版，先展示预览，确认后复核并另存版本，旧版链接保留原内容。历史位次仅供参考，跨年原始分数只辅助比较，正式资格仍需核实。详见[志愿表工具说明](docs/tools.md#广东模拟整表与细改)。

### 分步填报与推荐接口

进入「分步填报」后，依次填写考试信息、喜欢和排除的专业、报考偏好、城市与预算。可以搜索专业、自定义城市并直接输入费用上限。提交前可返回已填写的步骤。当前标签页会暂存草稿，刷新后点「继续上次填写」即可恢复。退出或切换账号会清除此标签页的填报信息。

表单的「其他要求」用于初始分析。结果页可以查看历年位次趋势、按分层筛选、继续提问或从「历史记录」返回已保存的任务。展开「修改后续推荐使用的条件」，勾选应用修改后发送，会创建新的任务画像版本。点击「带入新对话」可用提交的填报信息开启独立对话。

- POST /api/v1/agent/tasks：画像编号 profile_uuid 和目标 goal。
- POST /api/v1/agent/tasks/{id}/messages：request_id、content，可选完整表单 profile。
- GET /api/v1/agent/tasks/{id}：对话、状态、画像版本、方案版本和工具执行摘要。
- POST /api/v1/agent/tasks/{id}/cancel：取消活动轮次。
- 原 /api/v1/recommend 保留为单轮兼容接口，调用同一个 Agent 引擎；多轮使用上述任务接口。

同一任务一次只能有一个活动轮次。相同 request_id 和消息内容重放已有 SSE；
相同编号、不同内容返回 409。SSE 包括 progress、waiting、answer、result、error，
附带 task_id、turn_id。断开浏览器连接不取消任务，可用取消接口停止。

## 工具与边界

工具包括读取画像、规则筛选、条件分页、查询历史详情、追问、提交草稿、校验、比较回答。
推荐必须通过校验；失败反馈给模型修正。工具参数执行服务端 JSON Schema 校验。
学校、专业和风险数据来自候选池，模型不能覆盖。
候选比较输出已查询对象的资料引用；历史方案通过版本保留。
研究室工具包含来源读取、候选详情、历史位次分析、比较及选科预检。广东整表直接扫描符合条件的院校专业。单独做招生研究时可分页，交接报告最多保留 50 个候选。工具权限、参数及数据口径见 [工具清单](docs/tools.md)。
v1 历史年份按省份/科类实际最近三年查询，不再固定为 2023–2025。

每轮最多 24 次模型决策、48 次工具执行、15 分钟；单次模型请求超时 60 秒。
AGENT_MAX_STEPS 和 AGENT_PAGE_SIZE 可配置。超过预算或模型失败时降级为规则备选，
不表示已经满足用户个性化目标。没有候选且无法追问时返回 insufficient_data。
任务终态区分 completed、waiting、degraded、insufficient_data、failed、cancelled。

当前规则只使用现有数据支持的限制与历史位次。预算、具体选科资格、当年招生章程和计划待核实；
risk_score 是历史启发式指标，不是录取概率。v1 无联网检索；v2 可配置 Tavily 搜索。系统不自动填报。

工作台输入框下方的模型名称分别取自 `QWEN_MODEL` 和 `DEEPSEEK_MODEL`。模型在每轮提交时锁定，由主 Agent 和子任务共同使用。

## 验证

本机开发者模式默认关闭。从项目根目录运行以下命令，登录后右侧栏会出现「开发者」。

```bash
cd backend
AGENT_DEV_MODE=true ../.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

面板显示本轮模型和工具调用、脱敏上下文及返回结果。后端把新任务的脱敏记录保留七天，同一账号刷新页面或重启服务后仍能查看。超长详情会标记截断。该模式用于直接访问本机服务，启用时使用回环监听地址。

真实模型评测和 Chrome 端到端验收使用 `backend/.env` 中的千问 API 配置。浏览器验收还需 Node.js、`npm ci` 和已安装的 Chrome。从项目根目录运行以下命令。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live
LLM_PROVIDER=qwen TAVILY_API_KEY='' GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live
LLM_PROVIDER=qwen TAVILY_API_KEY='' GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live --dev-inspector
```

单独验收 E03 历年录取直查时，运行下面两条命令。浏览器使用隔离历史快照，覆盖计算机相关、指定临床医学和医学相关三种输入。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite core --case E03 --max-calls 2
LLM_PROVIDER=qwen TAVILY_API_KEY='' GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live --history-lookup
```

单独验收 E08 指定候选的确认和制表时，运行以下命令。评测分开记录确认前与确认后的时间。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite core --case E08 --max-calls 4
LLM_PROVIDER=qwen TAVILY_API_KEY='' GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live --scoped-plan
```

验收学费金额缺失、两校比较，以及同一意图改写后的路由稳定性。稳定性套件每轮独立创建会话，并保存每条回复、调用次数、耗时和 token。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite core --case E04 --case E05
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite stability --repeat 2 --output /tmp/gaokao-stability.json
```

从 `backend` 目录运行以下命令，可用公开搜索和本地录取快照验证广东工业大学本科课程，需已有千问及 Tavily 配置。

```bash
LLM_PROVIDER=qwen ../.venv/bin/python -m scripts.evaluate_public_program --live
```

运行 E09–E19 的后续评测，再单独验收 E20 的浏览器交付。网关返回额度不足时停止后续验收。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite extended --output /tmp/gaokao-e09-e19.json
LLM_PROVIDER=qwen TAVILY_API_KEY='' GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live --delivery
```

单独验收 E13 时，固定数据评测检查四校确认范围和三条规则排除原因，Chrome 检查城市排除在草案和下载文本中的显示。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite extended --case E13 --max-calls 5
LLM_PROVIDER=qwen TAVILY_API_KEY='' GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live --excluded-plan
```

单独验收 E15 时，千问生成确认卡，确认后由后端报告两份学费来源的冲突并保存审核记录。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite extended --case E15 --max-calls 5
```

单独验收 E17 的位次中位数。用例核对目标年前参与计算的三个年份、每年位次和历史来源。

```bash
LLM_PROVIDER=qwen PYTHONPATH=backend .venv/bin/python -m scripts.evaluate_agent --mode live --suite extended --case E17 --max-calls 3
```

只验收公开学费查询时，使用 `backend/.env` 中已有的 Tavily 配置：

```bash
LLM_PROVIDER=qwen GAOKAO_TEST_BROWSER=chrome npm run test:browser -- --live --public-fact
```

Chrome 验收在隔离库中导入历史快照，验证制表确认、方案来源和下载。以下单元测试和脚本模型回归无需模型 API Key。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend .venv/bin/python -B -m unittest discover -s backend/tests -v
node --check frontend/chat.js
npm ci
npx playwright install chromium
npm run test:browser
```

已有 Chrome 时，脚本模型回归也可用 `GAOKAO_TEST_BROWSER=chrome npm run test:browser`。该回归使用隔离数据库，覆盖注册登录、
画像、录取查询及对照、断连重试、确认、报告下载、记忆管理、取消、归档、用户隔离、移动端、分步填报以及 50 项示例志愿的保存、修改、版本对比、打印和下载。
本机真实数据和供应商探测结果见 [工作台验收记录](docs/workbench-acceptance.md)。

页面字体、图标、校园背景和结果页图表均使用系统或项目内资源。更新 ECharts 版本后执行 `npm run build:vendor` 重新生成静态文件。
修改前端脚本或样式后执行 `npm ci && npm run build`。构建会生成 `frontend/styles.css` 并按文件内容更新三个页面引用的脚本和样式版本号，请一并提交生成的改动。
任务版本中的详情报告使用对应画像版本，避免调整条件后仍读取初始画像。
