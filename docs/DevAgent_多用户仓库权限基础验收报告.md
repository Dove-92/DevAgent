# DevAgent 多用户仓库权限基础验收报告

日期：2026-12-04。依据：[动态接入只读检查与最小方案]。本轮仅实施可信多用户身份传递和自有仓库权限，不含该方案后续动态获取、范围审核、公共目录或工作副本。

## 1. 交付结论与生效边界

代码层已完成：MCP不再要求数据库里恰好只有一名活跃用户。每次工具执行使用服务端ExecutionContext，验证用户active、当前processing Report的用户/Session，以及源码工具的仓库绑定，再进入既有owner_id校验。缺上下文拒绝，不再选默认演示用户。

真实验收完成：两名临时用户、两份合成仓库使用**相同Commit、相同session_id、不同repository_id/owner_id**，经真实TCP、官方MCP SDK、PostgreSQL、Git和Docker验证权限。不是ASGITransport代替TCP，不是虚构查询结果或模拟测试执行。最后回滚，四张受保护表完整数据hash一致，公共及代码向量完整行hash未变。

**运行实例边界：**现有8010后端PID22936、3001前端PID28836未重启；保护当前MemorySaver内存。新代码由临时空闲端口的测试服务实际加载（最终端口见real_tcp_final.json），验收后仅关闭该测试监听。正常8010仍是此前已加载的代码，须常规重新加载后才具备本阶段新行为；本报告不声称生产实例已部署或已在正常用户数据上完成双账号验收。

本阶段不需要数据库结构或权限变更，也未实施DDL、增加表/字段/Collection或正式账号登记。

## 2. 实际修改文件

| 文件 | 实际修改和原因 |
| --- | --- |
| backend/mcp/dev_tools_server.py | tools/call缺context返回403；identity改为按context.user_id验证active用户及当前Report/Session，read/search增加Report.repo_id绑定；复用原Catalog、工具允许列表、运行与artifact校验 |
| backend/mcp/client.py | 缺ExecutionContext时在网络前明确拒绝；原调用签名和服务端注入X-DevAgent-*方式保留，Agent已有传context的调用不变 |
| tests/test_mcp.py | 离线DB夹具按用户/Report条件返回；合法工具调用补全可信context；原“多活跃用户应失败”改为验证可正常调用；新增7种身份/报告错配和缺上下文测试，原参数/越权/限额/取消断言保留 |
| tests/test_agent_mcp.py | 原Agent工具测试使用与夹具processing Report一致的context和归属字段；保留只读工具允许列表、hash和上游工作流断言 |
| tests/integration/test_multiuser_permissions_integration.py（新增） | 真实TCP和数据库隔离验收，包含实际Git/两次Docker、JWT登录、工具拒绝原因、历史/索引/产物授权及最终回滚保护 |
| README.md | 当前定位改为本机单进程+多用户权限基础，说明context要求及尚无动态接入/共享目录 |
| docs/10_technical_design.md、docs/architecture.md | 增量记录当前身份链、复用点、隔离验证和运行实例加载边界，历史阶段结论保留 |
| docs/development_journal.md、docs/interview_notes.md | 记录权限链、真实事务测试、首轮夹具失败原因和已验证工程经验 |
| 本报告、docs/multiuser_permissions_20261204、logs/multiuser_permissions_20261204 | 验收说明、基线、XML、JSON和失败/成功日志 |

业务Python仅改上述两个MCP文件。未改RepositoryCatalog、repositories API、索引、ReportStore、User/Repository/Report模型、数据库迁移、ExecutionContext/四Agent、主控、MemorySaver、前端源码、公共检索及Review→TestGen流程。复用已有正确校验，未重写一套权限服务。

## 3. 身份与权限实际调用链

### 3.1 HTTP任务与可信身份

原JWT → get_current_user查真实active User → ReportService生成当前user/session/report的ExecutionContext → Agent原节点 → call_mcp_tool → 内部MCP服务密钥和X-DevAgent-User/Session/Request/Agent。

普通用户提供的user_id不是身份来源：统一任务契约拒绝该额外字段；公共API只从JWT获取用户，额外X-DevAgent-User不覆盖它；用户JWT不能当MCP服务密钥。

### 3.2 每次工具执行

1. MCP网关先校验原服务密钥，解析完整可信context。tools/call没有context直接403 CONTEXT_REQUIRED；initialize/list_tools可以进行协议协商、列工具定义，但不能读业务数据或执行工具。
2. identity()独立检查ContextVar存在，防止绕过网关直接调用工具函数时默认选用户。
3. SELECT User.id WHERE id=context.user_id AND is_active IS TRUE，不再扫描用户总数/选择第一个用户。
4. SELECT Report.id WHERE id=context.request_id AND user_id=当前用户 AND session_id=context.session_id AND status=processing。read_file/search_code同时要求repo_id=工具请求仓库。
5. read/search进入原RepositoryCatalog.locked(repo_id,user_id)再次验证owner_id，再读固定Commit Git对象。即使报告被错误绑定到他人仓库，Catalog仍拒绝。
6. run_pytest继续验证当前request_id、报告类型/Session、目标repo与Commit、测试artifact归属，再走原Catalog及Docker安全策略；不允许用他人的Report授权执行。

服务密钥只属于内部服务，X-DevAgent-*是内部可信传输；本阶段没有增加签名/Token管理。不能把“持有服务密钥且能伪造一整套合法内部上下文的攻击者”当普通客户端边界，这种密钥泄露并未在本阶段获得防护证明。

### 3.3 原有统一归属机制保留

- GET /repositories：当前JWT用户的owner_id过滤。
- 源码API、Agent源码和索引：原Catalog.locked强制repo_id+owner_id；索引仍有原repository/Commit隔离，未向Milvus增加字段。
- Report创建、历史查询、历史补齐后的本轮执行：原user_id/session_id过滤及prepare_agent_input的仓库归属校验。
- Report/SSE/artifact API：原Report用户校验，再核对artifact当前report/user/profile与实际文件hash。
- 公共知识：仍knowledge_domain / devagent_public_v1共享只读检索，与上述用户仓库权限分开，未新增来源/向量。

参考代码：[客户端](../backend/mcp/client.py#L13)、[网关](../backend/mcp/dev_tools_server.py#L74)、[工具身份校验](../backend/mcp/dev_tools_server.py#L204)、[Catalog](../backend/core/repo_access.py#L180)、[Report仓库校验](../backend/core/reports.py#L170)、[artifact验证](../backend/core/test_context.py#L202)。

## 4. 隔离环境如何保证真实、又不污染原系统

复用现有PostgreSQL表，不建测试Schema/表，不提交临时用户。所有者连接开启外层事务，只INSERT两名合成用户、两条合成仓库、两条合成Report；所有测试行始终未提交，正常服务独立连接不可见。

API侧使用真实ORM Session和savepoint；同步Catalog借用同一真实事务连接，将其commit/rollback限制为savepoint生命周期。适配器只负责隔离连接，不替换SQL、结果、User/Report记录、Catalog授权、Git、JWT或Docker。实际API/Catalog操作以devagent_user角色运行；仅测试夹具构造账号或切换其active状态时临时使用所有者，随后立即回应用角色。未扩大应用权限。

测试配置只在测试进程内绑定合成repo_allowed_roots、临时artifact目录及独立密钥；不改.env和正常配置文件。Uvicorn使用预先绑定的空闲回环端口，未终止/覆盖8010、3001或其他进程。ReportService在测试中标记已初始化，避免执行针对原报告的recover。未运行模型或外部下载。

合成仓库由原演示fixture生成，第二份仅复制合成测试文件与.git来保证Commit相同，不复制用户真实仓库。生成测试由验收代码明确编写，**不是模型生成质量验收**，但执行的是原真实Docker沙箱。目录位于pytest tmp_path，保留测试/manifest/execution_evidence；本轮未手动清理测试目录或任何原始资料。

该隔离方法验证实际SQL、授权、TCP协议和工具执行，但不是独立连接池的高并发、多进程或企业权限验收。

## 5. 九项验收场景

最终证据：[real_tcp_final.json]、[对应JUnit]、[实际容器证据]。单个integration用例包含12组检查，不能把它宣称为12个独立pytest用例。

| 用户要求 | 实际检查 | 结果 |
| --- | --- | --- |
| 1 两用户分别调用MCP | 两次真实密码登录/JWT；分别read_file、search_code、run_pytest | 通过；各Docker3通过 |
| 2 只读自己的仓库 | 仓库列表仅本人repo，自己的源码/MCP返回正确repository UUID | 通过 |
| 3 不能读他人源码 | 外部源码API404；工具仓库与Report不符拒绝；故意将自己的测试Report临时绑定他人repo，仍由真实Catalog拒绝 | 通过，工具错误实际含CONTEXT_DENIED或REPOSITORY_NOT_FOUND |
| 4 他人Report/产物不可访问 | Report、artifact、SSE均404；错误user的artifact直接验证拒绝；MCP执行他人Report拒绝 | 通过 |
| 5 伪造user_id | JWT请求夹带X-DevAgent-User仍只见自己；任务payload user_id为422，MCP参数user_id为422；伪造内部用户但沿用原Report时拒绝；用户JWT冒充服务密钥401 | 通过 |
| 6 缺上下文拒绝 | 服务密钥单独执行工具403；客户端无context和直接工具函数无context在离线测试中也拒绝 | 通过，未选择默认用户 |
| 7 相同Commit不同repo | 两仓库内容/Commit相同，按不同owner/repo_id检验；用户Session UUID也刻意相同 | 通过，未跨读/跨历史 |
| 8 原单用户流程 | 有效context沿原单用户工具链正常读取/运行；另一测试用户停用后当前用户仍正常 | 通过；未停用原有用户，不能称真实数据库全程只剩一名active |
| 9 原四Agent/会话/历史回归 | 原图、公共知识和handoff文件未改；完整离线回归含相关四Agent、主控、Report及会话测试 | 597通过；本轮未重做四Agent真实模型质量验收 |

附加真实检查：每次调用重新查active，停用账号后MCP拒绝、JWT /me为401；未知用户、错session/request拒绝；Catalog和index_repository在跨用户时先拒绝，未进入向量写入；同session的历史查询只返回自己的Report，历史执行不能替换成他人repo。

最终负例使用官方SDK读取服务端isError与明确权限码，不把任意网络失败算作越权拦截。正式客户端的本地run_pytest当前report预检也单独覆盖。

## 6. 测试统计、失败及复现方式

| 类型 | 实际结果 | 证据 |
| --- | --- | --- |
| 初始定向离线 | 11通过 | focused_initial.xml及对应log |
| 最终完整非integration | 597通过、0失败、44 deselected、2个依赖弃用警告 | regression.xml及regression.log |
| 新增真实integration最终执行 | 1通过，含12组权限检查；2个WebSocket依赖弃用警告 | real_tcp_final.xml/log/JSON |
| 原43项integration | 本轮未重跑 | 与新增一项合计44，不能把deselected算通过 |
| 最终真实Docker | 用户A 3通过/0失败；用户B 3通过/0失败；两容器已由原runner移除 | runner_evidence.json，原image_id、user、mounts、host_config和退出计数 |
| 真实模型 | 未调用 | 本阶段权限验收不评价生成质量 |
| 浏览器/前端构建 | 本轮未执行 | 无前端源码变更，不沿用旧构建宣称本轮通过 |

离线命令：`python -X utf8 -B -s -m pytest -q -p no:cacheprovider --junitxml=docs/multiuser_permissions_20261204/regression.xml`。

真实测试需显式DEVAGENT_RUN_MULTIUSER_TESTS=1，执行新integration文件并覆盖默认marker为-m integration。结果路径需设DEVAGENT_MULTIUSER_RESULT_PATH，选择本次证据目录内尚不存在的JSON；不覆盖旧结果。测试所有者密码优先取进程级DEVAGENT_TEST_OWNER_PASSWORD，否则从既有本地PostgreSQL容器环境在内存中读取，不打印/写文件；不改变数据库密码或权限。未来无这些条件时应明确跳过/失败，不能编造通过。

**保留的失败：**首轮real_tcp_initial.xml失败，原因是测试夹具以devagent_user执行UPDATE users.is_active，被现有最小权限拒绝。修改夹具只用所有者切换自己的临时测试账号，未修改业务权限。初版失败JSON保留cleanup=pending的旧值，不能据此宣称首轮全量hash验证完成；该版finally执行外层rollback，随后成功重试和最终测试均完成全表hash比较。real_tcp_retry与final两次通过不重复累加成两项功能验收。没有降低原测试断言，也没有隐去失败记录。

## 7. 数据保护与本轮边界

- PostgreSQL最终users=1、repositories=1、reports=122、knowledge_sources=38，没有增加永久测试账号、仓库或Report。真实测试前后四表to_jsonb排序全行hash相同，见real_tcp_final.json；业务表schema checksum仍62210ed7c6966bcc011fc6ac06c095801ac2c1918be36930a3ae462f1a182ec1。
- Milvus原knowledge_domain 339和devagent_code 153条完整行（含Dense/Sparse）hash与上一轮已验收快照一致，见[data_protection.json]。没有调用公共入库，也没有实际索引自己的测试仓库；真实索引权限测试只验证跨owner在Catalog处拒绝。
- 原始用户仓库、原Report、知识来源/切分/模型均未改。源代码基线150文件只变两个MCP和两个既有测试文件，新增一个integration文件；四Agent、公共检索、主控、MemorySaver、session/thread规则、Review→TestGen及前端源码hash不变。文档与证据另列，不将此前dirty工作区都归作本次改动。
- 本轮三次临时TCP监听（首次失败、成功重试、最终强化拒绝原因复核）分别记在对应日志，每轮自建监听自行关闭；现有业务进程和基础设施不动。各轮只有原runner创建的测试容器被原runner精确移除，未清理其他容器或服务。
- 新增本次测试/文档/XML/JSON/log及pytest tmp_path合成资料；没有安装依赖、配置修改、Schema变更、下载、迁移、Git提交/推送。凭证按已配置密钥值扫描本次证据没有匹配，检测范围与结果见data_protection.json，不代表完整敏感数据审计。
- Python缓存按任务开始22个缓存基线比较，本轮新增/重建的缓存仅按核验后的项目内精确路径处理；最终检查与实际处理记录见scope_final.json/cache_cleanup.json，不清理原有未变缓存或pytest临时源码。

## 8. 未完成/未验证事项与文档同步

1. 正常8010进程尚未加载新代码；当前会话MemorySaver不因本任务重启丢失。新逻辑实际验证发生在隔离TCP服务，不冒充正常服务已部署。
2. 未进行真实双浏览器/独立数据库连接池并发、长时运行、MCP密钥泄露、多企业/共享仓库权限或大规模租户验收。真实SQL隔离测试采用串行的外层事务适配器，不证明并发吞吐。
3. 本轮没有四Agent真实模型重新推理、完整组合任务或全部既有integration重跑。它们的代码/权限输入保持原样，相关离线回归通过；只据此作范围内回归结论。
4. 动态GitHub URL、30%审核、公共仓库目录、工作副本/修改保存、队列/并发等后续阶段未实施；现有可信本机登记CLI仍不是面向普通用户的远程管理接口。

文档同步检查：已更新README、10_technical_design、architecture、development_journal和interview_notes；旧只读检查报告与历史验收保留，不改写当时未实现/失败事实。本报告给出当前增量及限制。无需修改修订版产品基线、AGENTS或数据库设计，因为没有改变既定产品原则或Schema。
