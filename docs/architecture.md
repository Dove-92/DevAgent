# 技术设计（当前实现公开版）

本文从已有代码整理，不包含作者机器路径、账号状态、服务 PID 或原始环境证据。功能范围见[首版计划](roadmap.md)。本地完整技术设计保持原有内容，本文件作为首次上传的公开摘要。

## 服务与状态流转

FastAPI create_app / lifespan 装配配置、日志、数据库池和 MCP。导入模块不连接数据库、不迁移或预热模型。Settings 仍校验真实模型目录和必要文件，健康接口也不能绕过配置。

提交请求经 JWT、用户启用状态和仓库归属校验，先提交 processing 报告，再保留后台 task 强引用。进程最多接收两个未结束任务，execution_lock 使实际执行串行。任务使用自己的短数据库会话，不共享请求 Session。

终态以 `WHERE status='processing'` 更新并核对影响行数，保存成功后发 result / error 与 done。重启后旧 processing 标为 interrupted，不恢复执行；停机取消并等待本进程任务。事件总线有界，不保存重放日志。

三张业务表为 users / repositories / reports。schema_migrations 是 Owner 专用技术表。迁移校验固定目标、权限、版本 checksum、结构指纹；不在启动执行，不接管未知同名表，不提供 drop / reset / downgrade。

## LangGraph 与专业图

主控的固定计划只有四种单任务和 `review_then_test`。显式任务绕过意图模型；auto 分类为支持任务、澄清或一般回复。身份来自 ExecutionContext，不让用户 payload 覆盖。MemorySaver 按 user + repo + session 隔离，对话窗口保留最近十轮；这不是持久化任务恢复。

| 图 | 节点顺序 |
| --- | --- |
| Code Review | Diff 解析 → 有界 Diff 上下文 → 三维 gather → Finding 引用校验 → 聚合 |
| Repo QA | 检索 → 充分性分支（生成 / 证据不足）→ 引用和快照校验 |
| Test Gen | 目标快照 → 一次生成场景和代码 → 静态校验 → 有效时执行 → 汇总 |
| Bug Locator | Traceback 解析 → 已验证帧和检索证据 → 诊断 / 证据不足 → 报告与快照校验 |

专业入口独立可调用，主控复用入口而非复制逻辑。Code Review 接收 patch，不读取仓库上下文。Test Gen 没有生成修复循环；失败、无测试、环境问题分开记录。

## 仓库与检索

仅支持白名单下普通本地 Git 目录，不接受 symlink / junction、外部对象库、worktree 或自定义 filter。只读固定 Git 操作读取提交 blob；限制文件类型、数量、单文件体积和 token 数，不执行被索引源码。

Python 使用 AST 保留函数、类 / 方法及行号；Markdown 按结构分块。块绑定 repository、commit、file_path、symbol、行号和 content_hash。索引状态与提交必须匹配。

BGE-M3 输出 1024 维 Dense 与 Sparse；Milvus 使用 HNSW COSINE 和 Sparse IP，两路权重 0.7 / 0.3，基础混合候选 10。路径 / 符号证据可补充候选并验证定义，最多补充同文件两块一层辅助定义；候选限制 20，原问题精排 Top 5。

语义分数阈值默认 0.75，不是答案正确概率。定义问题可使用经过验证的直接定义证据；仍要求回答充分性、来源编号及最终快照校验，证据不足为 partial。内容 hash / 行号正确只证明引用来源，不保证模型推断。

本地模型延迟加载、进程内单例复用，使用统一锁。CUDA 可用时走当前 GPU 分支，无 CUDA 时有 CPU 路径；没有自造 RAM / 显存门槛来代替真实错误。超时、取消、并发保护和 Docker 资源限制保留。首次上传保留通用仓库登记 / 索引 CLI；绑定原本机数据库 UUID 的一次性分阶段索引辅助文件继续留在本地，不在上传清单中，不改变四个 Agent 的工作流。

## HTTP、SSE 与 MCP

| 接口 | 行为 |
| --- | --- |
| GET /livez、/readyz | 存活；数据库只读就绪检查，模型能力不冒充已探测 |
| POST /api/v1/auth/login、GET /api/v1/auth/me | 密码登录、JWT 身份 |
| POST /api/v1/unified/chat | 202，创建实际任务，返回报告和事件地址 |
| GET /api/v1/reports、/{id}、/{id}/events | 归属过滤的列表、报告和 SSE |
| GET /api/v1/reports/{id}/artifact | 所有者、manifest 和 hash 校验后的生成测试 |
| GET /api/v1/repositories、/{id}/source | 仓库选择和固定提交源码读取 |

SSE 类型为 progress / token / result / error / done；具体节点未必发送 token，不能宣传所有 Agent 都是模型 token 实时流式输出。前端收到终态后以保存结果为准；没有 SSE 历史重放。

MCP 挂载 `/mcp/dev-tools/mcp`，独立 Key，仅 read_file / search_code / run_pytest。search_code 是有界字面搜索，RAG 向量检索仍在 core。可信调用携带用户 / 请求 / 会话 / Agent 上下文；模型不能选择任意工具、身份、镜像或命令。

## 测试执行与安全边界

目标源码和生成代码只导出到本报告的产物目录。固定镜像使用 build 输入 hash 和 image ID，seccomp 单独固定 hash。运行参数包括禁网、10001:10001、只读根与两个只读挂载、drop ALL、no-new-privileges、1 CPU、512 MiB、128 进程、有限 tmpfs 和 60 秒执行预算。

容器创建后 inspect 校验策略。执行结果检查 pytest 退出码、JUnit 计数和有界输出，不能用包装程序退出零替代测试成功。只清理本次精确容器 ID，取消与超时均保留安全约束。

JWT / MCP Key、请求体和异常有脱敏处理；应用账号权限受限，路径和来源属于可信边界。Docker 共享内核，本版是本机演示，不承诺敌对多租户隔离。

已知交互问题、验收范围和授权待确认项分别见[根 README](../README.md)、[发布验证](release_validation.md)和[来源说明](../THIRD_PARTY_NOTICES.md)。
