# DevAgent

DevAgent 是面向研发团队的多 Agent 智能研发协作平台。LangGraph 主控调度 Code Review、Repo QA、Test Gen 和 Bug Locator，覆盖代码审查、固定版本仓库问答、pytest 测试生成与故障定位，并统一任务提交、执行状态、源码证据和报告管理。

系统已实现基础多用户身份、仓库、报告和工作副本隔离，账号由管理员维护；当前服务采用单实例 FastAPI 进程部署。项目仍在持续迭代，不等同于完整商业 SaaS，不提供分布式任务调度或完整团队权限体系。用户提交 Diff、仓库问题、测试目标或错误材料后，可选择明确任务或使用 `auto` 路由；前端通过 SSE 查看进度，并可回看报告和源码证据。

## 四个专业 Agent

| Agent | 输入与输出 | 当前边界 |
| --- | --- | --- |
| Code Review | 上传 Git Diff，缺陷 / 安全 / 规范三维并发审查，聚合带位置和证据的发现 | 默认 Diff-only；可显式补同 Commit 的同文件被调函数，不自动修复 |
| Repo QA | 对固定提交提问，输出带源码引用的回答 | 自有仓库使用已就绪索引；已审核的动态快照和工作副本可直接按固定版本取源码证据，不要求先建索引；证据不足返回 partial |
| Test Gen | 指定提交、Python 目标和预期行为，生成场景与 pytest 并在 Docker 内执行 | 固定 `python311-basic` 环境；不自动安装目标依赖或反复修复生成结果 |
| Bug Locator | Traceback / 错误日志结合已验证源码，生成候选原因、证据和待确认项 | 候选是诊断建议；引用正确不代表推断一定正确 |

四个 Agent 已接入公共知识检索：按任务查询 `knowledge_domain / devagent_public_v1`，复用 BGE-M3 混合召回与 BGE-Reranker，以最多 3 个片段、10 KiB 上下文补充技术原理。公共参考单列 `public_knowledge` 来源与版本，不替代仓库源码、Diff、错误证据或上游 Review；无相关知识时继续原流程。接入验收报告记录的是当时本机服务中的知识规模和真实模型调用证据，不代表仓库附带数据或所有任务都能命中；生成测试也不保证通过。见[接入验收](docs/DevAgent_四Agent公共知识接入验收报告.md)。

## 典型使用流程

1. 启动前后端并登录；使用可信 CLI 登记本地 Git 仓库，或由已登录用户提交匿名公开 GitHub HTTPS 仓库地址进行只读快照审核。
2. 选择一个专业 Agent，提交对应材料：Diff、仓库问题、测试目标，或 Traceback / 错误日志；也可以选择 `auto`，由主控识别任务或要求补充必要信息。
3. 在统一任务页查看 SSE 进度，完成后检查报告中的发现、执行结果和固定版本源码证据；历史页可回看已保存报告。
4. 如需“先审查、再生成回归测试”，选择唯一组合流程 `review_then_test`。它只把本轮 Review findings 传给 Test Gen，不是通用 Planner。

## 主控与工作流

- 显式任务直接进入对应 Agent；`auto` 先判断是否依赖历史，需要时带历史再路由，缺少必要输入时返回澄清。一般问题和历史结果解释由主控回复。
- 唯一组合流程是 `review_then_test`：本轮 Code Review 的真实 findings → Test Gen 回归测试 → Docker 执行。保留 finding 编号、实际输入与两个步骤结果；Review 失败停止，无 findings 跳过测试，下游失败保留 Review 并如实标记 partial。
- 前端按账号保存会话与仓库关联，同一仓库连续提交、刷新和报告页追问沿用原ID；主动新建会话或切换仓库会换ID并清空旧材料，避免混用仓库上下文。报告恢复以已鉴权的实际Report仓库为准。会话仍使用原进程内 MemorySaver及thread_id映射；重启不恢复记忆。
- 历史模型上下文最多6轮、18000字符，单条历史消息最多6000字符；保留角色和顺序，优先最近完整轮次，窗口不删除Checkpoint原始消息。单会话达到100轮或已有消息约100万字符后要求新建会话。
- 所有任务通过 `POST /api/v1/unified/chat` 提交。前端四类表单复用这个入口，没有四套独立提交 API。
- 追问实际任务结果时，主控按当前用户和会话查询历史Report，先选择有界元数据，再读取选中报告的finding或测试日志；多份无法确定时要求补充ID/主题，不默认取最新一份。
- 单个专业Agent可接收与本轮有关的历史报告节选；基于审查问题生成测试时仍须有仓库、固定Commit和目标路径，缺失会澄清。历史报告独立保留，不等于重新验证源码。组合任务使用独立的本轮上游参考，不混用旧Report；可从新侧finding补唯一目标路径，多文件需明确选择，固定Commit和执行安全校验不变。验收与限制见[组合结果传递](docs/workflow_handoff_acceptance.md)。

## 系统架构

```mermaid
flowchart TD
    UI[Vue 3 前端] --> API[FastAPI / JWT]
    API --> Reports[任务 / 报告 / SSE]
    API --> Repos[本地仓库 / 公开 GitHub 快照 / 用户工作副本]
    Reports --> Master[LangGraph 主控]
    Master --> Review[Code Review]
    Master --> QA[Repo QA]
    Master --> TG[Test Gen]
    Master --> Bug[Bug Locator]
    QA --> RAG[BGE-M3 / Milvus / Reranker]
    Bug --> RAG
    Review --> PublicRAG[共享公共知识检索 / knowledge_domain]
    QA --> PublicRAG
    TG --> PublicRAG
    Bug --> PublicRAG
    PublicRAG --> Sources[PostgreSQL knowledge_sources 来源与版本]
    QA -.搜索与源码核验.-> MCP[本地 MCP]
    Bug -.源码核验.-> MCP
    TG --> MCP
    MCP --> Runner[固定 Docker pytest 沙箱]
    Reports --> PG[PostgreSQL]
    Review --> LLM[DeepSeek]
    QA --> LLM
    TG --> LLM
    Bug --> LLM
```

## 技术栈与工程特点

后端使用 Python 3.11、FastAPI、Pydantic、SQLAlchemy、PostgreSQL、LangGraph / LangChain；检索使用 BGE-M3、Milvus Dense + Sparse 混合检索和 BGE-Reranker-v2-m3；模型通过 OpenAI 兼容适配器调用 DeepSeek。前端使用 Vue 3、TypeScript、Vite、Pinia、Element Plus。

- 固定 Git 提交、仓库白名单、只读快照、路径和归属校验，来源带文件、行号、提交和内容 hash。
- Python AST / Markdown 分块，混合检索、精排、直接符号证据和引用一致性校验。
- `done / partial / failed / interrupted` 区分任务完成、证据不足、执行失败和中断；后台任务先保存报告再发送终态。
- SSE 进度和终态事件，断流后查询已保存报告；不自动重复提交任务。
- 本地 MCP 仅提供 `read_file`、`search_code`、`run_pytest`，由可信代码决定调用，不开放任意 shell 工具。
- MCP 工具只接受服务端提供的 `ExecutionContext`，并校验当前用户、processing Report、会话和仓库关系；缺少可信上下文会拒绝调用。仓库写管理限于所有者；额外源码共享须由管理员配置可信公共 UUID 白名单，默认空。公开 GitHub 获取走独立 REST 入口，不增加 MCP 工具。双用户 TCP、Git、PostgreSQL 和 Docker 验收见[权限报告](docs/DevAgent_多用户仓库权限基础验收报告.md)。
- 已登录用户可通过 `POST /api/v1/repositories/github` 提交公开 GitHub HTTPS 仓库，服务端匿名获取有界快照、固定 Commit 并执行四维技术范围审核；`GET /api/v1/repositories/{id}/intake` 返回该用户自己的审核结果。低于 30 分拒绝专业任务，30～不足 70 分提示部分支持，70 分及以上仍受工具边界限制；证据不足保持 `score/grade=null`。动态入口不依赖 GitHub Token，也不提供私有仓库认证、远程分支同步、Push 或 PR 管理。
- 审核通过的动态快照可在不先建向量索引的情况下，用固定 Commit 的 Python / Markdown 源码支持首次 Repo QA 和已核验栈帧的 Bug Locator；Code Review 仍需 Diff，Test Gen 使用原 Python / pytest 沙箱。前端可接入公开仓库并展示审核状态和模块能力；读取和评分由后端完成。已有仓库列表仍按用户所有权过滤，平台公共目录另由服务器白名单控制。当前没有其他语言的测试环境。后台与网页历史验收见[动态仓库 Agent 验收](docs/DevAgent_第二阶段部署与动态仓库Agent执行验收报告.md)和[前端接入验收](docs/DevAgent_第四阶段前端动态仓库接入验收报告.md)；评分策略与限制见[评分验收](docs/DevAgent_动态仓库技术范围自动评分验收报告.md)。
- pytest 容器禁网、非 root、只读挂载、drop ALL capabilities、固定 seccomp，有限 CPU / 内存 / 进程数和超时。
- SQL 迁移由 Owner 显式执行，应用启动不建表；应用账号使用受限权限。

## 目录结构

```text
backend/          FastAPI、四个 Agent、主控、RAG、报告、本地 MCP
frontend/         Vue 源码、SSE 解析测试、依赖锁和构建配置
tests/            离线测试和显式启用的真实集成测试
scripts/          初始化、仓库登记、CLI、索引、沙箱构建与验证
scripts/migrations/  前向 SQL 迁移
requirements.txt  Python 依赖版本
constraints.txt   Python / Windows 兼容性约束（需与 requirements 配合安装）
docker/pytest/    固定测试镜像、入口和镜像锁
security/         seccomp、来源和第三方许可
skills/           测试生成规范
examples/         公开示例源码、Diff、Traceback
evaluation/       固定小样本清单、评分代码与带来源的资料
docs/             部署、设计、工程笔记、发布验证与完整文件清单
.env.example      配置模板；运行前必须填写
```

`data/`、`logs/`、模型权重、数据库文件和构建产物不随源码分发。完整列表见[发布文件清单](docs/release_manifest.md)。

## 知识库数据说明

DevAgent 提供私有仓库知识和共享公共知识的处理、索引与检索能力。私有仓库通过路径、归属和固定版本校验读取 Python / Markdown，使用 BGE-M3 生成 Dense / Sparse 向量写入 Milvus 的 `devagent_code` 集合；查询时进行混合召回与 BGE-Reranker-v2-m3 精排，并保留仓库、Commit 和文件位置等来源证据。共享公共知识使用独立命名空间，来源与版本元数据保存在 PostgreSQL，四个 Agent 可按任务检索相关内容。

私有资料没有网页上传入口或通用文档导入 API。使用者需准备有权使用的技术资料，将支持的 Python / Markdown 内容整理在本地 Git 仓库中，再按[部署说明](docs/deployment.md)通过可信 CLI 登记仓库并执行 `index` 构建索引。公共知识由管理员维护已配置的来源集合；随项目发布的 `prepare_corpus.py` 和 `public_knowledge_admin.py` 用于该来源集合的重新获取、恢复、向量准备、导入和校验，不是任意私有文档上传工具。

公开 GitHub 仓库发布知识库相关实现代码和辅助脚本，不包含私有内容、原始知识文档、预构建知识库或向量数据。复用时，使用者需自行准备有权使用的资料、配置模型及自己的 PostgreSQL 和 Milvus，并按对应的仓库索引或公共来源管理流程完成构建。知识库数据由使用者自行准备和维护，与项目源码分开管理。

## 环境要求

| 组件 | 说明 |
| --- | --- |
| Python | 3.11；历史验证使用 3.11.17，依赖见 requirements 和 constraints |
| PyTorch | 历史 GPU 验证使用 2.10.0 + CUDA 12.8；按硬件安装对应构建 |
| Node.js / npm | 使用 `package-lock.json`（lockfileVersion 3）和 `npm ci`；项目未固定 Node.js / npm 精确版本 |
| PostgreSQL | 15 系列；固定库名 devagent，应用角色 devagent_user |
| Milvus | 2.4 系列服务，客户端固定 pymilvus 2.4.9；仓库集合 devagent_code，现有公共知识使用 knowledge_domain 的 devagent_public_v1 命名空间 |
| Docker | Linux 容器模式；Windows 可用 Docker Desktop + WSL2 |
| 模型与服务 | 完整本地 BGE-M3、bge-reranker-v2-m3，以及可用的 DeepSeek 账号 / 模型 |

本地模型会占用数 GiB 内存 / 显存，具体受进程、仓库规模和硬件影响。历史少量成功样例不能作为最低配置或稳定性承诺；CPU 全链路和跨平台部署尚未完整验收。

## 安装与启动

完整步骤见[部署说明](docs/deployment.md)，顺序是：

1. 建立新的 Python 环境，选择 PyTorch 构建，安装锁定依赖。
2. 从官方模型仓库准备完整权重；将 `.env.example` 复制成 `.env`，填写真实绝对路径和独立随机密钥。
3. 在新的独立环境准备 PostgreSQL 角色 / 数据库，执行迁移，再交互初始化一个业务账号。
4. 准备 Milvus 2.4 服务，显式执行集合初始化。
5. 首次构建固定 Docker pytest 镜像。
6. 启动后端，安装并启动前端；登记待使用的仓库，需要问答 / 定位时先索引。

后端在项目根目录运行：

```powershell
python -s -m uvicorn backend.main:app --host 127.0.0.1 --port 8010 --workers 1
```

另开终端：

```powershell
cd frontend
npm ci
npm run dev
```

访问 `http://127.0.0.1:3001`，使用自己初始化的账号登录。前端代理 `/api` 到 8010。详细说明见[前端 README](frontend/README.md)。

`/livez` 只表示进程存活；`/readyz` 检查数据库连通性、固定目标和三张业务表，不表示模型、供应商或 Milvus 已通过验证。Settings 会检查真实模型文件是否存在，不能用空文件绕过。

## 测试与评测

无需 `.env`、模型或数据库即可运行默认离线测试：

```powershell
python -B -s -m pytest -q -rs -p no:cacheprovider
cd frontend
npm test
npm run build
```

默认排除 `integration`。两项需要固定外部 Git 快照的评测校验，在没有本地快照时明确跳过，不自动联网。所有快照存在后仍检查提交、工作区和内容，错误快照不会被当成通过。见[评测说明](evaluation/README.md)。

真实集成会创建临时夹具、调用模型或运行 Docker，必须在独立测试资源中按需启用；跳过不是通过。发布验证记录见[发布验证报告](docs/release_validation.md)。

历史开发中已验证四个 Agent 的真实模型 / 工具链路，也做过三个 Agent 的浏览器任务操作。原始环境记录、个人日志和运行报告继续保留在本地，不在首次上传清单中；这些历史结果不计作本轮回归成绩。小样本评测不是通用准确率。公开的工程结论见[工程笔记](docs/engineering_notes.md)。

## Code Review 两种模式

默认只上传 Diff，不额外读取仓库源码。需要关联源码时，选择已有仓库，勾选“补充同版本被调函数”，填写与补丁新侧一致、且等于当前干净 HEAD 的完整 Commit SHA，再提交任务。

现有统一任务接口的 `payload` 可增加 `context_commit`，仓库使用请求中的 `repo_id`；不传 `context_commit`（包括只选了仓库）仍为 Diff-only，传了它却缺少仓库则拒绝。该模式只补同文件直接被调函数及必要导入，不做全库扫描，不需要重建向量索引。Finding 仍指向 Diff 变更行，参考源码在报告中单独展示。

调用关系无法解析或没有可用源码块时，会明确显示 `SOURCE_CONTEXT_UNRESOLVED` / `SOURCE_CONTEXT_EMPTY` 等警告，不伪造实现；权限、Commit、读取及来源校验失败则明确失败，不能当成审查通过。源码范围超限时省略完整可选块并提示，不静默截断 Diff。详情及真实对照见[PR296 专项记录](docs/pr296_review_fix.md)。

## 公共仓库的可信本地登记

已有干净Git快照可由可信本地CLI使用 `register --path <ABSOLUTE_PATH> --alias <NAME> --source-url https://github.com/<OWNER>/<REPO> --commit <FULL_SHA>` 登记，全局仍需 `--user-id <OWNER_UUID>`。来源URL和Commit必须同时提供；后端重新读取真实树、默认分支及审核事实，不接受CLI审核JSON覆盖。管理目录必须位于现有源码允许根内，登记不等于发布；公共共享仍由服务器UUID白名单控制，普通用户只有源码只读权限。

历史验收记录中，ItsDangerous 2.3.0.dev 固定版本于 2026-12-05 完成了本机公开快照、双用户源码权限及 Test Gen Docker 场景验证；该记录不表示当前服务仍在运行或本次重新验收。公共目录和只读边界见[平台公共仓库验收报告](docs/DevAgent_平台公共仓库目录与只读权限验收报告.md)。

## 当前限制与后续计划

- 当前为单实例 FastAPI 服务；多用户身份与资源隔离不等于并发任务调度，任务仍在进程内串行执行，最多接收两个未结束任务，没有分布式调度或重启续跑。
- 公开 GitHub 接入仅匿名读取公开 HTTPS 快照并固定 Commit，不支持私有仓库认证、GitHub / GitLab Token 或完整平台 API、远程分支同步、Push 和 PR 管理；其他本地仓库由可信 CLI 登记。
- Code Review 默认仅基于上传 Diff；勾选“补充同版本被调函数”并指定仓库与固定 Commit 后，可补充同文件一层上下文。两个 revision 的完整仓库审查尚未落地。
- 没有通用 Planner、团队权限体系、任意工作流或自动修复循环。
- 冷适配器初始化已移出事件循环；报告页先连接 SSE，并自动恢复失败的报告查询，不自动重复提交任务。网络持续失败时仍需保留任务 ID 后手动刷新。
- 新审查报告区分缺陷/风险与改进建议；PR296 已在显式源码上下文模式检出遗漏的 OverflowError，严格 Diff-only 仍有信息边界。小样本检出不能替代完整仓库分析或人工审查，详见[专项记录](docs/pr296_review_fix.md)。
- 生成测试会检查宽泛异常、无效断言和目标调用；相同证据的故障候选会合并，缺少调用方证据时不给出改变被调用函数语义的方案。这些检查不等于测试充分性或修复正确性证明。
- SSE 无历史事件重放；内存会话重启丢失。Docker 共享宿主内核，不承诺敌对多租户隔离。
- 新机器服务部署、CPU 全链路和持续负载还需独立验收。

V1.0 收尾报告记录了当时的修复、456 项离线通过、真实数据库联调和四 Agent 网页验收范围及未通过项；这些是历史验收结果，不是当前回归测试成绩。工作流完成不等于模型质量全部通过。公开范围和架构见[范围计划](docs/roadmap.md)与[技术设计](docs/architecture.md)；带本机环境细节的完整实施记录仍不在首次上传范围。

## 来源与许可状态

DevAgent 是独立研发的研发协作平台，核心业务代码、Agent 工作流和前端实现由维护者面向本项目编写。根目录尚未添加统一许可证；第三方代码、模型、依赖和评测资料仍分别适用其来源条款，详见[来源与第三方说明](THIRD_PARTY_NOTICES.md)。

平台公共仓库使用服务器可信UUID白名单发布，默认空；独立目录与只读权限、双用户及撤销验证见[公共目录验收](docs/DevAgent_平台公共仓库目录与只读权限验收报告.md)。仓库发布配置需要受控重新加载，当前没有热更新或普通用户发布入口。


## 用户专属工作副本

可以从已发布公共仓库创建和重新打开私有独立Git副本，浏览文件、编辑Python/Markdown、保存草稿/正式Commit、查看历史与原生Git Diff。公共原仓库始终只读。

四个 Agent 复用现有入口，工作副本任务只使用选择的正式 Commit，草稿及后续保存不会替换在途版本；Report 显示 workspace / repo / Commit，Test Gen 产物仍归该用户 Report 并由原 Docker 沙箱运行。前端提供受限的文件编辑、草稿保存、正式版本、Diff 和任务关联导航；Agent 不会自动修改业务源码，不开放任意 Shell，也不会自动将副本写入公共知识库。

工作副本已支持固定版本任务执行；生成校验失败会保留为失败结果，模型质量和模糊历史追问仍有限制。

第四批历史验收补齐了页面间的成果导航：副本显示来源和版本，历史版本可进入关联任务，报告可返回其实际绑定的副本 / Commit 及已知文件。任务和文件版本选择保存在 URL，未保存输入离页或切仓时有确认提示。历史页仅筛选主动加载的 20 条分页窗口，显示检查范围；测试摘要按每轮 Report 区分通过、失败、生成失败和证据未确认，不表示整个仓库质量合格。该阶段记录的 39 项前端测试、类型检查、构建及 13 项页面场景是历史结果，不是本次重新运行结果；样本与接口限制见[第四批验收报告](docs/DevAgent_第五阶段第四批前端成果管理实施与验收报告.md)。
