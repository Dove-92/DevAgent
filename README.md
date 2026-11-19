# DevAgent

面向研发协作场景的多 Agent 智能研发平台原型。当前定位是**本机单用户、单进程演示**，持续完善中。

DevAgent 把代码审查、仓库问答、测试生成和故障定位接入同一套任务与报告流程。用户提交研发材料，LangGraph 主控调用对应 Agent；结果保留证据、执行状态和限制，前端可以查看进度、历史报告、引用源码和生成的测试。

## 四个专业 Agent

| Agent | 输入与输出 | 当前边界 |
| --- | --- | --- |
| Code Review | 上传 Git Diff，缺陷 / 安全 / 规范三维并发审查，聚合带位置和证据的发现 | Diff-only；不读取仓库补充上下文，不自动修复 |
| Repo QA | 对已登记、已索引的固定提交提问，输出带源码引用的回答 | 本地 Python / Markdown 仓库；证据不足返回 partial |
| Test Gen | 指定提交、Python 目标和预期行为，生成场景与 pytest 并在 Docker 内执行 | 固定 python311-basic 环境；不自动安装目标依赖或反复修复生成结果 |
| Bug Locator | Traceback / 错误日志结合已验证源码，生成候选原因、证据和待确认项 | 候选是诊断建议；引用正确不代表推断一定正确 |

## 主控与工作流

- 显式任务直接进入对应 Agent；`auto` 最多进行一次结构化意图识别，缺少必要输入时返回澄清。
- 唯一组合流程是 `review_then_test`：Code Review → Test Gen。前一步失败停止，后一步失败保留已有结果。
- 会话使用进程内 MemorySaver，按用户、仓库和会话隔离；对话窗口有限，重启不恢复记忆。
- 所有任务通过 `POST /api/v1/unified/chat` 提交。前端四类表单复用这个入口，没有四套独立提交 API。

## 系统架构

```mermaid
flowchart TD
    UI[Vue 3 前端] --> API[FastAPI / JWT]
    API --> Reports[任务 / 报告 / SSE]
    Reports --> Master[LangGraph 主控]
    Master --> Review[Code Review]
    Master --> QA[Repo QA]
    Master --> TG[Test Gen]
    Master --> Bug[Bug Locator]
    QA --> RAG[BGE-M3 / Milvus / Reranker]
    Bug --> RAG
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

后端使用 Python 3.11、FastAPI、Pydantic、SQLAlchemy、PostgreSQL、LangGraph / LangChain；检索使用 BGE-M3、Milvus Dense + Sparse 混合检索和 BGE Reranker；模型通过 OpenAI 兼容适配器调用 DeepSeek。前端使用 Vue 3、TypeScript、Vite、Pinia、Element Plus。

- 固定 Git 提交、仓库白名单、只读快照、路径和归属校验，来源带文件、行号、提交和内容 hash。
- Python AST / Markdown 分块，混合检索、精排、直接符号证据和引用一致性校验。
- `done / partial / failed / interrupted` 区分任务完成、证据不足、执行失败和中断；后台任务先保存报告再发送终态。
- SSE 进度和终态事件，断流后查询已保存报告；不自动重复提交任务。
- 本地 MCP 仅提供 `read_file`、`search_code`、`run_pytest`，由可信代码决定调用，不开放任意 shell 工具。
- pytest 容器禁网、非 root、只读挂载、drop ALL capabilities、固定 seccomp，有限 CPU / 内存 / 进程数和超时。
- SQL 迁移由 Owner 显式执行，应用启动不建表；应用账号使用受限权限。

## 目录结构

```text
backend/          FastAPI、四个 Agent、主控、RAG、报告、本地 MCP
frontend/         Vue 源码、SSE 解析测试、依赖锁和构建配置
tests/            离线测试和显式启用的真实集成测试
scripts/          初始化、仓库登记、CLI、索引、沙箱构建与验证
scripts/migrations/  前向 SQL 迁移
docker/pytest/    固定测试镜像、入口和镜像锁
security/         seccomp、来源和第三方许可
skills/           测试生成规范
examples/         公开演示源码、Diff、Traceback
evaluation/       固定小样本清单、评分代码与带来源的资料
docs/             部署、设计、工程笔记、发布验证与完整文件清单
.env.example      配置模板；运行前必须填写
```

`data/`、`logs/`、模型权重、数据库文件和构建产物不随源码分发。完整列表见[发布文件清单](docs/release_manifest.md)。

## 环境要求

| 组件 | 说明 |
| --- | --- |
| Python | 3.11；历史验证使用 3.11.17，依赖见 requirements 和 constraints |
| PyTorch | 历史 GPU 验证使用 2.10.0 + CUDA 12.8；按硬件安装对应构建 |
| Node / npm | 锁文件按 npm ci 安装；本次工具链与构建结果见发布验证 |
| PostgreSQL | 15 系列；固定库名 devagent，应用角色 devagent_user |
| Milvus | 2.4 系列服务，客户端固定 pymilvus 2.4.9；集合 devagent_code |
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
6. 启动后端，安装并启动前端；登记演示仓库，需要问答 / 定位时先索引。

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

真实集成会创建临时夹具、调用模型或运行 Docker，必须在独立测试资源中按需启用；跳过不是通过。本次发布整理的实际结果和未验证项见[发布验证报告](docs/release_validation.md)。

历史开发中已验证四个 Agent 的真实模型 / 工具链路，也做过三个 Agent 的浏览器任务操作。原始环境记录、个人日志和运行报告继续保留在本地，不在首次上传清单中；这些历史结果不计作本轮回归成绩。小样本评测不是通用准确率。公开的工程结论见[工程笔记](docs/engineering_notes.md)。

## 当前限制与后续计划

- 本机单用户，单 FastAPI 进程；任务在进程内串行执行，最多接收两个未结束任务，没有分布式调度或重启续跑。
- 仓库登记和索引使用可信 CLI；限制为白名单内的普通本地 Git 仓库、Python / Markdown。没有远程 Git 托管平台接入。
- Code Review 仅基于上传 Diff；两个 revision 的完整仓库上下文审查尚未落地。
- 没有通用 Planner、团队权限体系、任意工作流或自动修复循环。
- 首次冷初始化可能让报告 GET 超过前端 30 秒超时；当前需要手动刷新，修复尚未纳入本次发布整理。
- 测试生成的断言可能偏宽；故障候选可能重复，修复建议可能改变语义，需要人工确认。
- SSE 无历史事件重放；内存会话重启丢失。Docker 共享宿主内核，不承诺敌对多租户隔离。
- 新机器服务部署、CPU 全链路和持续负载还需独立验收。

近期优先完善冷启动报告恢复、断言和诊断质量、文档与复现测试。公开功能范围与实现细节见[范围计划](docs/roadmap.md)和[技术设计](docs/architecture.md)。本地完整实施计划、设计与开发记录保留，首次上传不包含这些带环境细节的原始资料。

## 来源与许可状态

本项目包含从既有项目适配的实现。复用源码授权范围尚待维护者确认，因此本版**没有添加根 LICENSE，也不声明全项目 MIT 授权**。第三方代码、模型、依赖和上游资料各自适用其来源条款；详见[来源与第三方说明](THIRD_PARTY_NOTICES.md)。
