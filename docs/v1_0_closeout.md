# V1.0 本地收尾报告

日期：2026-11-19。基线为本地 main 的 f70b353。本轮只修改工作区，没有 commit、push、tag、reset、stash 或暂存操作。开始时 Git 工作区干净；真实配置、已有业务数据和历史证据保留。

后续专项说明：本文保留批量收尾当时的漏检与测试结果，不改写为成功；经用户批准的显式源码上下文修复及新验收见 [PR296 专项记录](pr296_review_fix.md)。

**结论：基础链路具备受控演示条件，但不能宣称 V1.0 模型质量验收全部通过。Code Review 对真实 PR296 仍漏检；其余边界及尚未执行项如下。**

## 1. 修复清单

| 问题和根因 | 文件、关键函数 | 修复前后与验证 |
| --- | --- | --- |
| 冷适配器导入与构造在事件循环中执行，阻塞报告读取 | core/resources.py:prepare_llm；四 Agent nodes 的模型 getter 调用；core/orchestrator.py:route_task_node | 同步初始化移到线程，原工厂缓存不变；取消时 shield 并等待初始化完成，避免客户端在 lifespan 清理后才被创建。冷初始化期间 HTTP/报告读取可继续，离线测试也覆盖取消和初始化失败 |
| 首次报告 GET 失败后不再查询；有报告前不连接 SSE | ReportView.vue:mountReport；utils/report-recovery.mjs:createReportRecovery；useSSEChat.ts | SSE/GET 同时启动；持续查询 processing，短暂错误自动恢复，连续失败有界，权限错误停止；终态以已保存报告为准；卸载/换报告丢弃旧回调。两次受控503后第三次GET恢复，POST数量未增加 |
| 超时与网络、业务失败混为“无法连接服务”；提交结果不明时可再点击 | api/client.ts:errorMessage；TaskView.vue:submit | 分开说明超时/网络/HTTP错误；提交响应不明时锁住重复提交并提示先查历史，不增加后端幂等表或新提交接口 |
| 所有审查条目都算缺陷，汇总失真 | code_review/state.py:Finding；prompts.py；nodes.py:validate_findings_node/aggregate_node；ReportResult.vue | 新输出必填 kind，style 为建议；总结分开计数，重复条目优先保留风险，原严重度和逐字Diff位置校验保留。人工SQL注入样本检出；真实PR296仍漏检，没有把done当作正确 |
| 生成测试可接受多个无关异常、常量断言或只导入目标 | test_context.py:validate_tests；test_gen/nodes.py:validate_tests_node；pytest-generation/SKILL.md | 检查每个测试调用指定目标、断言关联局部结果或具体raises；拒绝宽泛异常、异常元组、skip/xfail。没有执行的无效产物明确失败，原Docker执行与哈希校验不变 |
| 同一根因在调用处和支持块各列一项，缺调用方还建议截断 | bug_locator/nodes.py:validate_diagnosis；prompts.py；ReportResult.vue | 同证据集合合并并保留解释，优先已核验帧；调用方证据不足时固定要求先核验输入契约。真实诊断两轮均一项候选，未输出直接截断方案，不宣称已确认根因 |
| 部分异常仅记类型，无法定位原始原因 | code_review/graph.py、nodes.py；repo_qa/graph.py；orchestrator.py；reports.py | 补原始异常和 traceback，继续使用现有最终文本脱敏。扩展四 Agent 日志测试验证异常链、任务ID与敏感信息遮蔽，前端仍收到友好提示 |
| 认证集成夹具只支持空库，且跨pytest异步任务退出MCP取消域 | tests/integration/test_auth_integration.py:auth_context | 非空库使用Owner事务内临时账号，不删demo、不放宽一次性初始化。lifespan由同一协程进入和退出；真实业务认证仍使用应用角色。修复后8项真实DB/API联调通过 |

以上保持三维 gather、四个专业图、固定主控工作流、LLMFactory、BGE-M3 Dense/Sparse、Milvus、Reranker、MCP三工具、数据库Schema和Docker限制。没有新增依赖、Agent、Worker、通用Planner、会话体系或远程Git集成。

## 2. 测试命令与结果

Python命令均在既有devagent环境中执行。`logs/v1_regression.py` 是本轮本地测试启动器：保持Popen类接口，只在临时夹具准备执行Git commit前明确skip；没有伪造Git成功或修改生产代码。常规开发可运行原pytest入口，本轮为遵守不得创建任何提交而使用该守卫。

| 类型 | 命令/方式 | 最终结果 |
| --- | --- | --- |
| Python语法 | 对backend/scripts/tests/evaluation/examples的.py逐个`compile(..., 'exec')`，不导入目标代码、不生成pyc | 130文件通过 |
| 完整默认后端离线集 | `python -X utf8 -B -s logs/v1_regression.py -q --junitxml=logs/v1_backend_release_final.xml` | 收集到默认集483项：456通过、27跳过、0失败/错误，34.87秒；33项integration被默认标记排除。456中含13项仅本地保留的分阶段辅助测试 |
| 真实PG + FastAPI/ASGI/JWT/SSE | 以进程内临时Owner凭据运行`logs/v1_regression.py -q -m integration tests/integration/test_service_integration.py tests/integration/test_auth_integration.py tests/integration/test_reports_integration.py --junitxml=logs/v1_database_http_release.xml` | 8通过、0失败/跳过，16.60秒；Owner只建立临时夹具，应用请求用devagent_user；测试账号回滚/专属夹具清理验证通过；受控任务不调用模型 |
| 前端组件逻辑与SSE解析 | 在frontend运行`node --test tests/*.test.mjs` | 11通过、0失败；其中8项覆盖恢复控制器，使用受控Promise/时钟，不冒充真实网络 |
| TypeScript | `node node_modules/vue-tsc/bin/vue-tsc.js --noEmit` | 退出0 |
| 生产构建 | `node node_modules/vite/bin/vite.js build --outDir ../logs/v1_frontend_dist_checked_20261119` | 最终代码成功，1792模块，7.73秒；输出新目录，旧dist及前次构建均未清空 |
| 实际差异 | `git diff --check` | 无空白错误 |
| 真实网页/模型/工具 | 3001网页登录demo，顺序提交至8010，查询PG报告、来源和产物 | 共13份真实报告，11 done、2 partial；done仅表示流程完成，下面另列质量结果 |

离线测试使用真实解析、图编排、认证和校验代码，但注入模型/服务替身。真实数据库联调不使用模型；真实网页任务使用实际DeepSeek、本地模型、Milvus和受限Docker。两次报告503及一次SSE断开是浏览器受控故障注入，不是真实服务宕机，也没有重新提交任务。

过程中的失败保留：新增分类测试发现归类结果未在全有效分支赋回，已修复；认证集成先因空库假设失败，再发现跨Task取消域清理错误，修复后才记录最终通过。早期失败XML没有覆盖成成功。当前测试总数不累加重跑的重叠用例。

### 未执行或未覆盖

- 27项离线用例的临时Git夹具需要创建提交，按本轮禁令跳过；不是通过。
- 其余25项已收集integration未执行：其中有创建Git提交、迁移/漂移DDL、写临时向量或主动超时/OOM等夹具。本轮不为覆盖率修改既有数据、重建资源或强行耗尽内存。
- 未做新机器部署、生产反向代理端到端、CPU全模型链路和持续并发/内存泄漏压力测试。生产构建通过，真实浏览器运行的是既有Vite开发服务。
- 没有对冻结开源评测集重跑完整效果评测，也不从少量案例外推准确率。

## 3. 四个 Agent 的真实结果

以下是最终代码生效后的同一后端连续运行结果，耗时为数据库创建到完成，包含初始化/检索/API，不是纯推理基准。此前完整阶段也保留在本地证据中。

| Agent与样本来源 | 最新结果 | 判断 |
| --- | --- | --- |
| Code Review：项目人工SQL注入Diff，真实模型审查 | af403c06，done，22.084秒；1项缺陷/风险，0建议；三维成功，Diff哈希、RIGHT:2和证据匹配 | 基础演示通过；不是开源PR效果通过。危险SQL未在宿主/业务数据库执行 |
| Code Review：冻结真实PR296，两次模型审查 | ffdfd826/41aa1c4b，done，37.509/37.204秒；均0发现 | **已知OverflowError遗漏未检出，质量未通过。** 空结果来自模型，非后处理丢弃。实际输入只有Diff、缺调用实现；不能证明这就是唯一认知原因，也不能靠反复调提示凑成功 |
| Repo QA：ItsDangerous固定源码base64_decode | f9e24090，done，42.604秒；精排最高0.94873046875，3处引用均核验 | 完整BGE-M3→Milvus Dense/Sparse→Reranker→DeepSeek通过；回答区分try内外，未把导入语句当成测试断言 |
| Repo QA：仓库不存在的Redis/Kubernetes实现 | 7993a898，partial，2.619秒；精排0.0020351409912109375 | 检索证据不足分支拒答，无引用、未生成虚构实现；0.75阈值未调整 |
| Test Gen：真实源码bytes_to_int，人工明确行为规范 | 1ec34f01，done，8.814秒；真实MCP/Docker，26 passed、0 failed/errors/skipped，exit0，Runner2.017秒 | 正常、边界和三种具体异常均执行；代码/manifest/报告哈希一致；首轮另一份生成测试10 passed，亦保留 |
| Bug Locator：同版本真实容器捕获的人工九字节调用错误 | be1eb5d9，done，7.428秒；encoding.py:53–54及39–48，1候选 | 原因机制正确，引用核验；缺调用方时要求先核验输入，不再直接建议截断。复用已有真实Traceback作为输入，本轮新跑诊断；不是上游复杂缺陷或修复效果评测 |

早一完整阶段在同一进程做过base64_decode/want_bytes两问：77.975/20.872秒，BGE获取38.283→0.004秒、Reranker获取10.621→0.008秒。最终进程的Repo QA负例和Bug Locator继续使用缓存，没有中途重启。BGE、Reranker源码与检索参数未改；不同运行速度也受OS页缓存和API影响，不能归为算法提升。

资源观察没有被门槛改写：早一阶段50ms内部采样最低可用RAM32.36 MiB；1秒外部采样最低345.82 MiB，不同采样不能混用。最终阶段BGE加载16.420秒、Reranker4.611秒；内部加载阶段RSS最高3999.90 MiB、可用RAM最低652.86 MiB。没有真实OOM、强杀或关闭共享服务，仍不表示资源余量总是充足。

## 4. 前后端与数据保护

- 网页验证登录、仓库下拉、四表单错误提示、提交、执行进度、终态、历史13条新增报告、源码弹窗、生成pytest弹窗。PG结果与页面一致；报告读取临时失败和SSE断开均恢复，未自动重提。
- 健康/认证/权限、错误与partial/failed保存、SSE终态顺序、用户间列表/详情/事件隔离在真实PG/ASGI中验证。前端仍不把网络错误当作后台业务failed。
- 原1个用户、1个仓库和18份既有报告逐行哈希不变；新增13份开发验收报告保留，合计31份。临时账号没有残留；不修改权限或表结构。
- demo的153条永久向量包含全部Dense/Sparse数值、ID、内容及元数据的指纹前后均为`6febce3c02aa60b79e3fa3838fa93faa08923d88bcc6bf3d5ff3ad0b9a53b978`。仓库ready，固定Commit未变。26份受保护配置/冻结资料/原项目抽检文件哈希一致。
- Docker的运行证据核对禁网、10001、只读、512 MiB、128进程等现有策略；本轮沙箱均清理，没有停止共享容器。未更改共享服务、Conda环境、依赖或模型权重，也没有下载模型。

原始数据只保存在被忽略的本机`logs/v1_*`、`docs/environment_checks/v1_http_database_*`和本报告对应的`data/artifacts`，不把密码、JWT或Owner凭据写入公开文档。尤其`v1_real_acceptance.json`、前后环境摘要、两个阶段后端日志及浏览器回执用于复查；没有改历史验收或冻结样本。

## 5. 文件修改清单

所有路径相对项目根；新增5项，修改25项已跟踪文件，删除0项。另追加3份已忽略的本地详细记录。

| 文件 | 原因 |
| --- | --- |
| backend/core/resources.py | 共享异步适配器初始化和取消清理 |
| backend/core/orchestrator.py | 意图模型复用初始化助手；异常堆栈 |
| backend/core/reports.py | 执行/保存异常的任务ID和原始堆栈 |
| backend/core/test_context.py | 生成测试的目标/断言/异常静态检查 |
| backend/agents/code_review/graph.py | 统一保留异常上下文 |
| backend/agents/code_review/nodes.py | 非阻塞初始化、分类、聚合与日志 |
| backend/agents/code_review/prompts.py | 区分风险/建议，避免把未运行等同无风险 |
| backend/agents/code_review/state.py | 向后兼容的kind字段 |
| backend/agents/repo_qa/graph.py | 校验失败的原始堆栈 |
| backend/agents/repo_qa/nodes.py | 共用异步适配器助手，检索逻辑不变 |
| backend/agents/test_gen/nodes.py | 异步适配器和指定符号静态验证 |
| backend/agents/bug_locator/nodes.py | 合并候选、帧排序、调用方契约保护、异步适配器 |
| backend/agents/bug_locator/prompts.py | 不改变业务语义的诊断建议 |
| frontend/src/api/client.ts | 分开HTTP、超时和网络错误 |
| frontend/src/composables/useSSEChat.ts | 让恢复器识别HTTP状态 |
| frontend/src/views/ReportView.vue | 接入恢复器、初始进度及换报告清理 |
| frontend/src/views/TaskView.vue | 提交结果不明时防止重复点击 |
| frontend/src/components/ReportResult.vue | 分类展示，明确根因为候选 |
| frontend/src/utils/report-recovery.mjs（新增） | 可测试的GET/SSE恢复和生命周期控制 |
| frontend/src/utils/report-recovery.d.mts（新增） | 原TS工具链类型声明 |
| frontend/tests/report-recovery.test.mjs（新增） | 8项恢复/竞争/卸载/权限/保存失败回归 |
| skills/pytest-generation/SKILL.md | 精确异常与真实断言规范 |
| tests/test_code_review.py | 新结构化kind样本 |
| tests/test_agent_error_logging.py | 四Agent完整异常链与脱敏覆盖 |
| tests/test_v1_quality.py（新增） | 冷初始化、取消、建议计数、弱断言及根因合并回归 |
| tests/integration/test_auth_integration.py | 非空库夹具与同Task的MCP lifespan |
| README.md | 更新实际已修复项和仍未通过项 |
| docs/architecture.md | 当前实现与边界 |
| docs/release_manifest.md | 历史205项之外，列出本轮待审新增5项 |
| docs/v1_0_closeout.md（新增） | 本报告 |
| docs/10_technical_design.md、docs/interview_notes.md、docs/development_journal.md（本地忽略） | 追加实际设计、面试要点和过程证据 |

## 6. Git 状态

没有commit或push。HEAD仍为f70b353，分支main；暂存区为空，所有修复均未暂存，5个新增文件为untracked。本地基线干净，没有覆盖已有未提交修改。`.env`、日志、运行数据、旧dist和原本地资料继续保留。检查方式为`git status --short`、`git diff --cached --name-only`、`git rev-parse --short HEAD`；本轮不替维护者决定暂存/提交。

## 7. 遗留问题与下一阶段

1. **真实PR296仍漏检。** 建议先研究在既有权限和固定Commit下提供可绑定的同文件调用上下文，再按原未改样本复测；当前不实现完整仓库审查或用样本名写规则。
2. 模型严重度、分类、答案和修复方案仍需人工复核；同证据合并不等于解决所有语义重复。没有确认根因或自动修复正确性的能力。
3. 测试静态检查偏保守，不能证明独立oracle、充分覆盖或任意间接helper/fixture正确；固定basic镜像不支持任意项目依赖。大样本和变异测试未做。
4. 仍为单进程演示，SSE不重放，后端重启不恢复执行；连续读取失败超过恢复预算后需手动刷新。没有本轮范围外的会话、通用DAG或跨Agent结果共享。
5. 两个既有Python弃用警告、VueUse注释和主JS包体积警告保留；未升级依赖或调整阈值隐藏警告。新机器、CPU路径和长期压力未验收。
6. 复用源码的授权范围仍待维护者确认，未新增根LICENSE，不能声明全项目已获统一开源授权。

因此，可交付本地修改供维护者检查、演示已验证流程；**不建议打上“质量全部通过”的V1.0标签**。下一步优先处理真实PR漏检与相应小规模回归，再决定发布；统一聊天和跨轮记忆等仍留在后续阶段。


## 8. PR296专项最终增量验收（2026-11-20）

前面批量收尾中的漏检、历史成绩和当时判断原样保留。经确认实现了默认关闭的context_commit源码增强，复用原权限/Git/MCP和三维gather；本日核对已有实现并补齐未知调用及空上下文告警、异常分支测试，没有重写其他Agent。

本日最终结果：180项相关离线测试通过（含原Code Review20项和上下文28项）、前端11项/类型/生产构建通过。真实PR296：Diff-only三维0/0/0、13.633秒；显式上下文1/0/0、6.867秒，medium/error_handling准确指出OverflowError遗漏，RIGHT127–133及同Commit参考源码39–47、4、5行核验通过。SQL注入样本仍为0/1/0、1.848秒。人工正常上下文负例0/0/0，但单维120秒超时后按原策略重试，总135.034秒，原始超时没有删除。

真实链路是DeepSeek+PG/Git+官方MCP（ASGI传输），不是Mock成功，也不是本轮网页点击。原库仍1用户/1仓库/31报告，无新业务报告；39份受保护文件hash一致，不写Milvus、不重索引、不改Schema/权限或共享配置。源码外发需显式选择，有读取与上下文预算，Finding定位权限未扩大。精确命令、输入输出和限制见[专项记录](pr296_review_fix.md)。

建议通过显式上下文模式的PR296专项，并进入V1演示/发布复核；默认Diff-only仍不保证检出，不能宣称通用模型质量全部通过。网页点击、32位执行、长期负载及推理误报/漏报仍有边界。本轮未执行Git暂存、提交或推送。

文档同步验收：AGENTS既有规范已检查、不重复添加；README使用说明、10技术设计、开发日志、面试笔记、本节及专项报告已按职责增量同步，原历史结论和原始证据保留。
