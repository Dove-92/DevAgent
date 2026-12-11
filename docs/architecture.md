# 技术设计（当前实现公开版）

本文从已有代码整理，不包含作者机器路径、账号状态、服务 PID 或原始环境证据。功能范围见[首版计划](roadmap.md)。本地完整技术设计保持原有内容，本文件作为首次上传的公开摘要。

## 服务与状态流转

FastAPI create_app / lifespan 装配配置、日志、数据库池和 MCP。导入模块不连接数据库、不迁移或预热模型。Settings 仍校验真实模型目录和必要文件，健康接口也不能绕过配置。

提交请求经 JWT、用户启用状态和仓库归属校验，先提交 processing 报告，再保留后台 task 强引用。进程最多接收两个未结束任务，execution_lock 使实际执行串行。任务使用自己的短数据库会话，不共享请求 Session。

终态以 `WHERE status='processing'` 更新并核对影响行数，保存成功后发 result / error 与 done。重启后旧 processing 标为 interrupted，不恢复执行；停机取消并等待本进程任务。事件总线有界，不保存重放日志。

三张业务表为 users / repositories / reports。schema_migrations 是 Owner 专用技术表。迁移校验固定目标、权限、版本 checksum、结构指纹；不在启动执行，不接管未知同名表，不提供 drop / reset / downgrade。

## LangGraph 与专业图

主控的固定计划只有四种单任务和 `review_then_test`。显式任务绕过意图模型；auto先只看当前问题，判断任务与needs_history，需要历史时再带窗口重新路由；一般问题或历史结果解释由同一模型工厂生成主控回复。身份来自ExecutionContext，不让用户payload覆盖。MemorySaver按user + session隔离，thread_id为`user:<user_id>:session:<session_id>`，仓库属于单轮任务输入，切换仓库不拆会话。同线程锁覆盖读Checkpoint和执行整轮。

前端Pinia会话store用按登录用户名分开的localStorage键保存当前ID，首次提交才创建；报告页从原鉴权GET恢复session_id，追问仍POST原unified/chat，SSE恢复不提交任务或新建会话。存储键不是授权凭证，后端继续用JWT/当前有效用户和报告、仓库owner过滤。

模型只在需要历史时读最近最多6个完整Human/AI轮次，历史总长最多18000字符，单条最多6000字符并标记省略；复制消息而不改原始Checkpoint。State的last_task保留最近实际执行或等待补材料任务的类型、仓库、输入和状态，一般问答不覆盖它；本轮plan/step_results/result/error等重新初始化，避免把历史成功当成本轮结果。单会话达到200条消息（正常100轮）或已有消息约100万字符后拒绝继续并要求新建，原历史保留。MemorySaver仍是进程内存，不承诺重启恢复。

2026-11-30阶段三、四增加按需Report关联：ReportService把绑定可信用户、会话和当前请求的候选/详情/本轮输入登记回调注入ExecutionContext。候选SQL只读最多20份元数据和少量路径，另取1条判断截断；详情始终再按owner+session校验。显式ID、对话里程序记录的关联ID、唯一主题或唯一候选可定位；不明确或截断无法判断则澄清，不按最新记录兜底。聊天消息附报告ID等小引用；不向MemorySaver复制整批Report。

选中的Report投影为HistoricalTaskContext：来源ID、任务类型、finding编号、状态、必要输入与实际结果（上限24000字符；审查未指定编号时最多8条finding）。精确编号位置直接格式化实际finding，不从聊天猜；测试失败分析读取实际execution和日志。单专业任务通过现有Runtime接收独立历史参考，Repo QA/Bug Locator用目标补充检索，四Agent生成时均收到历史与本轮源码分开的消息；历史位置不能冒充本轮核验来源。

TestGen可复用现有AST元数据聚焦历史问题所在函数：仅在路径、RIGHT侧代码范围和实际读取的固定版本源码完全匹配、且用户没有指定symbol时选最小包含函数。不匹配则不自动套用历史位置。生成代码继续经原目标调用/异常检查，再在原固定Docker中执行；生成失败与真实测试失败分开报告。

跨轮TestGen可从选中的Review finding补路径/预期，从已知输入补repo和固定Commit；缺失则澄清，补材料时保留并重读同一报告引用。调用专业Agent前，只对本轮processing Report重新校验owner/仓库并登记解析后的payload，原提交保留在input.submitted，原MCP按完整报告输入与artifact继续校验。单任务step.input保存实际执行输入，顶层history_reference标记引用；原历史记录不更新。四专业图、输入Schema和Checkpointer策略未重建。

2026-12-01阶段五接通唯一固定组合的本轮结果传递：主控验证本轮ReviewResponse，从canonical findings选择同一目标路径的RIGHT项，保留原编号及完整定位/证据/建议，通过ExecutionContext.upstream_review传给TestGen。它复用有界参考契约，但有独立字段和模型消息，不是历史Report查询。无finding跳过TestGen；多路径未指定、仅LEFT或上下文超限均不猜目标。固定context_commit与测试Commit须一致，生成前核对实际源码证据和显式symbol；安全校验不放宽。

组合step.input记录两步真实输入，TestGen的upstream_reference/finding_indices关联同一Report内Review原项。仅登记本轮processing报告嵌套payload.test_gen，保留code_review与submitted，原MCP/manifest校验继续使用。两个Agent结果、场景、artifact、execution计数/日志分别保存，finish按实际状态汇总；测试失败不自动等于产品缺陷。见[阶段五验收](workflow_handoff_acceptance.md)。

| 图 | 节点顺序 |
| --- | --- |
| Code Review | Diff 解析 → 有界上下文（显式选择时补同版本直接被调函数）→ 三维 gather → Finding 引用校验 → 聚合 |
| Repo QA | 检索 → 充分性分支（生成 / 证据不足）→ 引用和快照校验 |
| Test Gen | 目标快照 → 一次生成场景和代码 → 静态校验 → 有效时执行 → 汇总 |
| Bug Locator | Traceback 解析 → 已验证帧和检索证据 → 诊断 / 证据不足 → 报告与快照校验 |

专业入口独立可调用，主控复用入口而非复制逻辑。Code Review 默认接收 patch，不读仓库；经确认新增的可选 `context_commit` 必须与 repo_id 同时提供。后端核验归属、干净 HEAD 和 Diff 新侧一致性，只选择最多4个变更Python文件内、4个直接被调函数及必要导入（最多8块/12KiB，每函数最多80行），不递归追调用链；整体上下文仍48KiB。HTTP执行复用原MCP只读工具核验。Finding仍使用DiffSourceRef，参考源码另存ReviewResult.context_sources，不混用行号。Test Gen 没有生成修复循环；失败、无测试、环境问题分开记录。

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

## V1.0 本地整改（2026-11-19）

- `core/resources.py:prepare_llm` 将同步 LLM 适配器导入/构造放在线程中，取消时等待初始化结束后再交给 lifespan 关闭客户端。五处调用入口共用它；LLMFactory 缓存及 BGE/Reranker 加载、单例和锁保持原样，没有新增 Worker 或资源阈值。
- `Finding.kind` 新增 defect / suggestion；模型新输出必须分类，历史数据仍可读取。style 归为 suggestion，聚合分开计数，引用、严重度边界和单维失败占位继续校验；分类不是运行证明。
- `frontend/src/utils/report-recovery.mjs` 同时启动 SSE 与首次读取。processing 时持续短轮询；读取失败最多连续恢复六次，间隔最多15秒，成功读取后重置失败计数。401/403/404停止；done 后重新读取已保存报告，未保存终态只报警。epoch 防止旧页面回调污染新报告。重试只涉及 GET/SSE，提交结果不明时阻止再次点击提交。
- `core/test_context.py:validate_tests` 保留语法/导入校验，增加目标符号调用、局部结果与断言关联、具体异常类型及 skip/xfail 检查。拒绝异常元组和宽泛捕获；这是面向独立直接调用测试的静态筛查，不是完整语义分析或安全沙箱。拒绝结果沿用原静态失败响应，具体原因在 log_summary；执行隔离仍由原 Runner 保证。
- `bug_locator/nodes.py:validate_diagnosis` 按相同完整证据集合合并候选，保留不同解释和不确定性，优先栈帧位置。少于两个不同已核验帧来源时，建议限定为先检查调用方参数和契约，避免无依据的截断等语义更改。来源核验不等于根因已确认；不同证据集合的语义重复仍不能穷尽识别。

真实运行结果及限制见 [V1.0 收尾报告](v1_0_closeout.md)。首次上传的历史验证保留在 [发布验证](release_validation.md)，不是本轮成绩；授权待确认项见[来源说明](../THIRD_PARTY_NOTICES.md)。


## 公共知识来源管理（2026-12-03增量）

管理员来源由现有PostgreSQL中的knowledge_sources管理，主键为namespace/document_id/version_id；完整URL、Commit、版本、分类、解析范围和片段来源关系在这张表中。原三张业务表不变，新增表通过所有者显式迁移002创建，应用角色仅获所需DML、没有DDL。原三表迁移结构校验保留，新表结构另行实查。

Milvus仍使用knowledge_domain的devagent_public_v1命名空间保存原35文档/324向量，devagent_code的153条仓库向量不变。管理员按数据库来源记录获取指定官网页面或固定Commit文件；不镜像整站/整库。仅保留必要正文版本快照、审核摘要和原始实习资料；临时采集在处理后清理。检索通过数据库追溯版本和代码/文档位置，不再依赖永久prepared或向量下载缓存。

本阶段没有重新向量化/导入，也没有实现自动后台更新。已有17题真实检索在清理后仍命中来源，弱命中不当作答案质量保证。后续四个Agent接入公共知识的实际范围见[四 Agent 公共知识接入验收报告](DevAgent_四Agent公共知识接入验收报告.md)。


### 公共知识整理与显式多分类检索（2026-12-03）

现有来源管理机制增量登记3份去敏的本地研究摘要、15向量，当前38文档/339向量；官方范围仍13仓库/9官网，没有新增官方来源、数据库结构或Collection。原65份实习资料、原324公共向量和153仓库向量不变，四Agent仍未接公共检索。

管理员脚本支持重复--category，显式选择多个主分类；一个分类仍严格等值过滤，默认仍按固定公共namespace检索。跨主题PSI可明确组合privacy+interop，不自动扩分类。模型、权重、Top10召回/Top5精排及切分不变；原17题仍命中来源，Git/Kuscia依然弱命中，不能当作答案质量通过。四个Agent的接入边界见[验收报告](DevAgent_四Agent公共知识接入验收报告.md)。

### 四 Agent 复用公共知识（2026-12-04）

上述“四Agent未接公共检索”是12-03历史状态。现在管理员原只读检索已提取到backend/core/public_knowledge.py，管理员和四Agent共用；来源仍knowledge_sources，片段仍knowledge_domain/devagent_public_v1，38文档/339向量未变，不新增采集、模型或Collection。

四Agent在原生成节点按本轮技术词/语言、源码/Diff/异常及已有Review提示选择主分类，原BGE-M3 Dense/Sparse Top10、0.7/0.3混合、原Reranker Top5、0.75阈值不变；最多3完整片段/10KiB。公共参考独立编号、独立PublicKnowledgeReference版本/URL/片段hash，不混入仓库SourceRef或历史Report；无相关知识或检索失败则警告并继续原能力。RepoQA源码证据不足仍partial；Bug告警背景不变成根因位置证据；TestGen原上游传递和沙箱不变。

四个独立真实有知识任务均done、参考进入实际模型消息并体现用途；TestGen该场景Docker7通过，另一次无参考降级9通过1失败并保持partial。原17题仍来源Top5命中17/17，Git/Kuscia弱分数未解决。接口/模型/日志和限制见[本次接入验收](DevAgent_四Agent公共知识接入验收报告.md)，不把来源命中或引用标记当回答准确率。

### 多用户自有仓库权限基础（2026-12-04）

MCP不再查询“唯一活跃演示用户”。工具执行先验证服务密钥及完整服务端ExecutionContext，再按user_id查active用户；同时验证当前processing Report的user_id/session_id，read/search还核对repo_id，随后仍由RepositoryCatalog按owner_id限制实际源码。run_pytest沿用当前报告/会话/仓库和artifact授权。客户端无context、网关缺context、直接调用工具缺context均拒绝；普通JWT和请求payload不能代替内部可信身份。

只改MCP客户端/服务端，复用既有API、Catalog、索引和Report归属机制，未增加Schema或共享仓库读策略，未改主控/四Agent/公共检索。双用户相同Commit、相同session_id但不同仓库UUID的真实TCP/SQL/Git隔离通过；各自真实Docker3项通过。测试记录保留在一个未提交事务，最终回滚，四张受保护表完整数据hash一致。全套离线597通过，其他43个既有integration本轮未重跑。细节及运行实例加载边界见[验收报告](DevAgent_多用户仓库权限基础验收报告.md)。

### 公开GitHub快照与技术事实（2026-12-04，第二阶段）

经用户批准，003迁移仅给repositories增加source_url与source_metadata对象列，旧来源不补造；所有者执行，应用权限不扩大。POST /repositories/github以当前JWT用户调用独立Git HTTPS获取模块，GET /repositories/{id}/intake按owner读来源。原Catalog登记与Git对象读取继续复用；source_metadata保存默认分支、实际完整SHA、目录及有界静态证据，indexed_commit不挪用。

获取匿名、禁凭证助手/重定向/hooks/子模块递归，只接受github.com根仓库URL；检查公共DNS，直连时固定解析结果，或使用服务端既有无凭证HTTPS代理，始终验证GitHub TLS。只取一个Commit的有界浅快照，不是全历史镜像或大仓库partial-clone能力；Git操作90秒预算、缓存64MiB、解包文件32MiB/单文件4MiB/4000项。审核最多24文件/256KiB，区分导入/配置声明与词语/文档提及，文档主题名称不当框架依赖。

score/grade固定null，状态awaiting_scoring_policy，30%规则及中高分界没有自动实现；没有调用Agent/模型、索引、Report或改会话，不提供新前端。两用户真实TCP/GitHub/SQL获取隔离通过，635项离线回归通过；第一阶段真实MCP/Docker再次通过。正常8010仍未加载这些代码，未重启。证据、失败与限制见[动态仓库评分验收](DevAgent_动态仓库技术范围自动评分验收报告.md)。

### 技术范围四维评分及最小准入（2026-12-04后续）

上段空分数为获取阶段的历史状态。现由原assess_repository采样源码、依赖和目录，再调用repository_scoring的scope-v1静态规则；D/T/P/A分别0～100，固定0.30/0.25/0.20/0.25聚合，低于30为low，30～不足70为medium，70起high。源码模块、语言、导入、符号、路径/行范围及SHA256提供依据；模块级潜在支持独立列四Agent，不把领域相关性等同测试执行能力。评分是有界工程规则，不是经过统计校准的成功率。

sufficient才有正式分数；缺构建声明、采样模块、可解析源码、子模块/LFS等材料时为partial/insufficient，score/grade=null，不自动拒绝。完整有界非技术文本可正式低分；陌生文件、技术文档、单README不能靠缺源码直接当0。后端类型化生成source_metadata.assessment.scoring，和实际fetched_commit绑定；旧记录不补评分，不新增Schema、来源或向量。

经单独授权，仅ReportStore.create、prepare_agent_input及Catalog.locked原归属校验位置，在确认当前owner后调用共用准入函数；证据充分且正式分数<30抛专用错误，HTTP403带友好原因。>=30、空分数和旧记录不被该门槛拦截；身份、路径、索引和原任务条件仍独立生效。保留低分审核记录供owner查看；绑定低分仓库的请求在建Report前拒绝，一般对话可不绑定该仓库。没有修改主控、四Agent、MemorySaver、会话或Review→TestGen，也没有实现第三阶段。

最终659项非integration通过；五类真实公开快照及双用户SQL/TCP准入、原公开获取和MCP/Docker分别验证。原业务数据、Schema及339/153向量不变。正常8010/3001未重启，新评分只在隔离实例真实验证，未部署到原进程。原诗歌候选因技术词/陌生文本文件保持null的失败与局限不隐藏，详见[评分验收](DevAgent_动态仓库技术范围自动评分验收报告.md)。

### 第二阶段部署与动态快照直接执行（2026-12-04后续）

上述未部署状态为历史。用户明确接受当次进程内Checkpoint丢失后，核对processing=0、无已连接SSE/任务，再仅重启8010；003已生效，不重复迁移。后续必要代码加载也逐次检查无任务及无其他用户新会话。当前正常8010运行新代码，3001原进程保留；MemorySaver仍是原进程内实现，不新增持久化或交接机制。

四Agent入口复用Catalog owner校验，通过dynamic_source.agent_snapshot读取已保存正式审核，要求公共快照sufficient且>=30，并验证实际HEAD与审核Commit。证据不足是REPOSITORY_ASSESSMENT_REQUIRED等待补证，不当低分，也不进入模型。旧本地仓库保留旧路径。范围提示独立于源码、公共知识与历史Report，不替代任何实际工具边界。

Repo QA仅在获准公共快照缺少匹配ready索引时，复用Git对象/原AST与Markdown切分，按本轮路径、符号和MCP提示临时组装可核验源码；不向Milvus写入，不伪造语义分数。无法唯一定位就partial，没有具体目标时只提供README范围。旧本地库仍走原索引和BGE召回/精排。Bug Locator在有真实帧源码而无索引时直接pack_context，不再丢弃；仅对动态快照的固定沙箱/workspace前缀做已提交文件名映射，不读取外部宿主路径。frame_index和verified_source_id明确区分，引用仍由硬校验约束。

Review使用提供的Diff和获准固定快照，未指定context_commit时可取登记Commit；TestGen保持Python目标、完整模块名、静态检查和原Docker沙箱，不支持语言明确未执行。原Review→TestGen结果传递、主控、会话、MemorySaver、Report机制和公共检索实现均未改。真实组合本轮2条findings进入实际TestGen输入，7项Docker测试通过；Review过滤了无证据条目，因此总报告仍partial。独立TestGen10通过、无索引QA/Bug与双用户真实MCP/报告/产物隔离通过。

最终676项离线通过、51 integration在该命令取消选择；正常8010另有25份REST/SSE场景报告，13done/7partial/5failed，含预期拒绝及保留的模型失败，不能当准确率。原122报告、原用户/仓库完整行和38来源不变；339公共向量、153代码向量全行hash不变。新增2个标记验收账号、5个自有快照、29份报告，未清理。取证启动器运行同一backend.main:app，真实模型回调仅限验收账号，采集开关已关闭；服务保持运行。详细证据和未通过项见[统一验收](DevAgent_第二阶段部署与动态仓库Agent执行验收报告.md)。

## 2026-12-04：第四阶段前端动态接入

TaskView沿用当前页面及统一任务API，增加公开GitHub获取入口，复用既有 /repositories/github 与自有 /repositories/{id}/intake；审核组件只展示后端固定Commit、评分、缺证及模块边界，低分或待补证禁用专业提交。该阶段已有列表仍按owner过滤；后续公共目录和只读访问边界见[平台公共仓库验收](DevAgent_平台公共仓库目录与只读权限验收报告.md)。

前端在原账号/session存储旁保存仓库关联。同仓库不换ID，切换仓库或主动新建时换ID、清空旧材料；恢复报告使用其实际repo_id，报告追问显式携带该仓库。线程映射、MemorySaver、历史Report、主控与Agent没有变化。获取/详情迟到响应在卸载后不再恢复仓库会话，避免退出/换账号后旧结果覆盖选择。正常3001/8010真实网页、模型与工具验收结果及限制见[第四阶段报告](DevAgent_第四阶段前端动态仓库接入验收报告.md)。

## 2026-12-04后续：平台公共仓库目录与只读授权

经明确批准，已实现默认空的PUBLIC_REPOSITORY_IDS服务器UUID白名单、独立公共列表/详情接口和前端公共分组。GET /repositories仍按当前owner过滤。Catalog新增read_locked：当前active用户是owner或在已生效的可信白名单中才允许源码读取；进入锁前后重查。只读会话仅暴露record，无连接和set_status；原locked及index_repository/向量写管理保留owner边界。

ReportStore.create和prepare_agent_input仅替换仓库可读条件，通过API传入当前app Settings；Report所有权/字段、Session、MemorySaver和历史机制不改。MCP源码、动态快照预检、Review上下文、QA/Bug源码及TestGen快照/执行前核验切到同一只读Catalog，不改模型、节点策略、评分或工具定义。生成物写当前用户Report产物目录，不写公共Git原目录。

撤销通过移除UUID并重新加载Settings生效，非热更新；新访问重新校验，旧页面也无法绕过。正常8010默认空已部署，正向发布/撤销只在隔离配置的新合成仓库上验证。实际数据、双用户与真实模型/Docker证据见[验收报告](DevAgent_平台公共仓库目录与只读权限验收报告.md)。

### 后续：正式公共源码的独立管理与可信登记

可信register CLI现可成对提供--source-url/--commit，后端重新核验实际Git树、默认分支及原审核事实，不接收审核JSON覆盖。独立管理目录位于既有源码根的public_catalog下；管理归属只使用owner_id，没有新增平台角色。正式ItsDangerous的2.3.0.dev固定快照已独立登记，并在隔离真实服务完成双用户、撤销及两轮TestGen/Docker验收；公共目录的发布配置与只读边界见[平台公共仓库验收](DevAgent_平台公共仓库目录与只读权限验收报告.md)。

2026-12-05后续：用户批准正常加载，现已在正常8010发布唯一ItsDangerous UUID，并经3001代理、双用户、正常撤销/恢复及真实TestGen/Docker验收；公共目录/API生效不依赖新架构或数据重建。浏览器登录后的可视验收仍需由维护者手动完成；公开目录的验收边界见[平台公共仓库验收报告](DevAgent_平台公共仓库目录与只读权限验收报告.md)。


### 第五阶段第一批：独立用户副本（2026-12-05，正常部署待确认）

已增加公共固定Git的owner专属副本创建/列出/打开接口及任务页入口。每份副本是独立普通Git，位于现有允许根的workcopies/<user>/<workspace>，通过RepositoryCatalog登记新owner记录；来源关系保存在source_metadata，不新增Schema或向量数据。同源同Commit重复打开返回已有副本。公共撤销阻止新建，已有私有副本不删除。该阶段仅支持只读查看；后续编辑、版本保存、Agent执行及成果导航的范围见[工作副本成果管理验收](DevAgent_第五阶段第四批前端成果管理实施与验收报告.md)。


2026-12-06部署补充：第一批已在正常8010完成双用户真实Git/SQL/TCP、幂等、重启及撤销/恢复验证；正常3001保持运行，网页恢复待管理员手动登录。工作副本此阶段仍仅创建和只读查看；后续编辑、版本保存及Agent执行验收见[工作副本成果管理验收](DevAgent_第五阶段第四批前端成果管理实施与验收报告.md)。


## 工作副本版本增量

独立Git工作树持久化用户草稿，正式版本使用原生Git提交，文件写入/保存均校验owner和预期版本；公共原仓库不变。第二批正常服务验收通过，第三批源码版本绑定验收进行中，详见统一验收报告。


## 2026-12-07：私有副本的正式版本任务

副本任务在创建Report时固定workspace/repository/Commit，沿原主控与可信ExecutionContext调用四Agent。草稿与后续正式版本不会替换在途任务的Git对象；TestGen产物仍归当前用户Report并在原只读Docker快照运行。无新Schema、依赖或RAG。正常服务真实模型/MCP/Docker已验证，第三批网页操作已在管理员手动登录后验证，包括固定版本任务、报告追问、新会话与Docker测试结果展示；限制及失败见统一验收报告。

## 2026-12-07：第四批前端成果导航

复用原TaskView/WorkcopyEditor/HistoryView/ReportView，通过Router query记录repo、workspace、task_commit、file和file_commit；query只作导航意图，原后端仍核验归属和固定Git对象。取消离页/切仓时不改变输入或会话，历史文件只读，缺失/冲突绑定不猜HEAD。历史页沿原20条Report分页主动扩展并按ID去重，仅在已加载窗口筛选；展示实际执行任务及各轮TestGen证据，不把Report done或Review partial等同测试结论。没有新接口、依赖、版本管理或会话体系。39项前端测试、类型/构建和正常服务B1～B13通过，未验证场景及原100条版本窗口限制见[第四批验收](DevAgent_第五阶段第四批前端成果管理实施与验收报告.md)。
