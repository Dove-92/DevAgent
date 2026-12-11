# DevAgent 第二阶段部署与动态仓库 Agent 执行验收报告

日期：2026-12-04。依据：AGENTS.md、当前产品/技术架构、第二阶段评分验收，以及用户明确接受当次进程内Checkpoint丢失、允许受控重启8010的后续授权。

## 1. 交付结论

第二阶段已加载**正常8010后端**，真实GitHub获取、固定Commit、评分、双用户隔离及三个准入点已验证。第三阶段已实现已审核公共快照的固定源码执行：Repo QA与Bug Locator不再因首次未建索引直接退出；Review和TestGen复用原源码、Diff、上游finding及Docker链路。没有另起独立验收服务冒充正常后端。

核心真实结果：

- 两名验收用户分别接入同一公开仓库，引用归属各自repo_id；跨源码、报告、产物及MCP访问被拒绝。
- Repo QA在not_indexed/indexed_commit=NULL下基于真实函数源码回答；Bug Locator基于真实Docker异常日志与固定源码给出候选位置。
- 独立TestGen真实生成并执行 **10通过**；组合任务本轮 **2条finding**逐字段进入实际TestGen模型消息，场景保留编号，Docker **7通过**。
- 组合总Report仍为**partial**：Review security维度过滤了未能核验的finding，不能把测试通过包装成整轮完全成功。
- 公共unittest知识真实命中0.951171875，来源/版本保留，实际进入模型消息并在答案独立引用P1。
- 最终Python离线 **676通过、0失败/0跳过，51 integration取消选择**；另运行前端会话/恢复两个测试文件 **11通过**。本轮正常8010产生25份REST/SSE场景报告，状态为 **13 done、7 partial、5 failed**，含预期拒绝、模型失败及复测，不能称25项全过或回答准确率。

最终8010 PID26724、3001 PID28836保持运行；livez/readyz及前端页面200，认证代理访问正常。没有重构主控、MemorySaver、Report或会话机制；权重/分级、公共检索、数据库模型/迁移及前端源码与任务起始一致。

## 2. 第二阶段实际部署

### 2.1 重启安全与迁移

先核查发现旧8010为PID22936、单worker且无reload，MemorySaver没有导出/恢复入口，因此原先按用户要求暂停。用户随后明确接受原Checkpoint丢失，才继续。原session_id、PostgreSQL历史Report不会因此删除，但不能宣称原messages/last_task已恢复。

每次加载前检查processing=0、8010没有Established连接（因此无连接中的SSE），无执行子任务；Windows conhost是控制台宿主，查明后不当专业任务。结合现有“先创建processing记录，再调度、执行完成后保存终态”的链路确认无在途任务；没有假称能从接口直接枚举内存任务字典/Checkpoint。后续加载另核对没有非验收新增会话；已记录的旧用户本地回归任务有单独新session/Report，不混为其他用户活动。

加载记录：

| 原PID→新PID | 原因 | 证据 |
| --- | --- | --- |
| 22936→21184 | 获准加载第二阶段代码 | [restart] |
| 21184→36540 | 第三阶段首次加载及真实输入取证 | [phase3_reload] |
| 36540→34728 | 固定沙箱路径、TestGen模块约束及取证字段修正 | [final_reload] |
| 34728→26724 | 明确栈帧序号与来源ID，保留引用硬校验 | [delivered_reload] |

一次检查因conhost保守中止，另一次旧监听尚未消失时没有覆盖启动，确认端口空闲后才继续。只动8010；未重启前端、PostgreSQL、Milvus或其他基础设施。后续清除的均为本次验收产生的短期内存会话，没有新业务会话被强行中断。最后没有再次重启以切回启动命令，保留新会话内存。

迁移003只读核对：version3/repository_sources，checksum `1856439904f1b785674c105f1c5d0c42659ef032aee7ca816e1d57f7814516c0`；source_url可空text、source_metadata非空jsonb已存在，未重复迁移或授予权限。迁移日志由原所有者只读查询，应用账号未提权。

### 2.2 正常8010接入与评分

[live_phase2.json]保留两个实际密码登录、完整接入响应和JSON审核：

| 来源 | 实际Commit | 评分/状态 | 归属及结果 |
| --- | --- | --- | --- |
| https://github.com/pallets/itsdangerous | 672971d66a2ef9f85151e53283113f33d642dabd | 70.25/high/sufficient | A、B各自独立repo UUID及缓存 |
| https://github.com/RobertHardyRss/Cheesey-Poems | 68d362064086b3c7a8efa535ec0fd906247262bb | 0/low/sufficient | A可查看审核，专业任务拒绝 |
| https://github.com/octocat/Hello-World | 7fd1a60b01f91b314f59955a4e4d4e80d8edf11d | null/null/insufficient | 保持待补证，不当低分 |
| https://github.com/microsoft/SEAL | 61cc4c779e4fac2ef13f8d3daab716298d345e2e | 58.125/medium/sufficient | A的受限能力验收，见medium_intake.json |

这是5条登记记录、4个不同公开来源；未新增公共知识来源。source_metadata由正常后端生成，客户端owner_id/source_metadata覆盖422；非法非GitHub地址最终重查422。权重与30/70分界未改。

三个门槛均经正常8010验证：

1. 低分绑定POST任务→ReportStore.create在插入前403，友好返回REPOSITORY_SCOPE_REJECTED。
2. 低分源码GET→Catalog.locked拒绝403。
3. 独立标记的失败历史夹具（不含伪造finding/Agent成果）→真实模型选择历史、主控调用record_task_input→prepare_agent_input抛RepositoryScopeRejected，阻止专业入口。实际报告878cde11-2fbd-4f0c-b652-fa0757ee598e及日志phase3_backend_20261204.stdout.log:125–135留证。

第三点属于异步历史执行，公共Report仍被现有主控包装为AGENT_EXECUTION_FAILED，详细友好原因在日志；**不能宣称所有历史拦截的最终用户提示都已完善**。本轮未修改该主控错误转换。

## 3. 第三阶段真实调用链

```text
正常8010 JWT/active用户
 → 原Report创建与仓库owner/低分校验
 → 原Orchestrator计划、MemorySaver及历史/上游上下文
 → 四Agent入口 agent_snapshot
    → 当前owner记录 → 正式审核/固定Commit/干净HEAD
 → Review: 用户Diff + 原固定源码补充
 → QA: 匹配ready索引走原RAG；批准公共快照缺索引走临时源码块
 → TestGen: 原目标读取/生成/静态校验/快照/MCP Docker
 → Bug: 已核验栈帧；缺索引时直接组装真实帧源码
 → 原公共知识检索 + 真实模型（参考类型分开）
 → 原结构化响应 → 原Report保存/SSE
```

### 3.1 审核与源码边界

RepositoryRecord只增加内存中的source_metadata引用，不改表。approved_snapshot要求公共快照正式sufficient且score≥30；pending/空分数返回REPOSITORY_ASSESSMENT_REQUIRED，明确等待补证，不是低分，也不调用专业模型。旧本地source_metadata={}保持原前置条件。请求Commit/context_commit与登记Commit不符即拒绝，当前HEAD须干净且一致。

repository_scope为专业图瞬时字段，通过独立消息传递能力限制；medium结果显示SCOPE_MEDIUM。源码仍仅.py/.md，非Python测试不生成/不执行，不能把C++领域相关度当工具能力。公共知识、历史Report、当前源码和当轮上游Review各自独立，不复制339向量或全部历史。

### 3.2 Repo QA首次无索引

原retrieve_node会在发MCP搜索前要求ready，prepare_retrieval也直接报INDEX_NOT_READY；现在批准公共快照可从metadata取得fetched_commit，调用原read_file/search_code及Git对象。

临时路径复用chunk_source、direct_definitions/local_helpers、verify_chunk、assemble_context，优先明确路径/唯一符号与可信工具提示。不写Milvus，不建全文向量索引。最多30文件/300片段；以512KiB累计预算限制入块，单文件仍有原1MiB硬限（检查累计前可能读到最后一文件，不宣称总I/O严格≤512KiB），最终最多3完整来源/24KiB。缺失/歧义请求partial；无具体目标仅解释README，不猜整个仓库。旧本地库仍按原ready索引规则。

直接证据的top_score=null、reranked=0，DIRECT_SOURCE明确说明；没有给确定性源码捏造Reranker分数。源码引用带repo UUID、Commit、文件/行/hash，生成后再次验证版本。所有5个动态登记最终仍not_indexed、indexed_commit=NULL。

### 3.3 Bug首次无索引

原逻辑读到帧后因索引未ready提前返回，新的批准公共分支将已核验direct chunks交原pack_context；没有真帧仍不以语义相似度冒充错误证据。

真实沙箱日志为/workspace/src/...，仅对固定/workspace/前缀映射到该Commit的Git文件名，再核对行/函数/正文；其他绝对路径、..、外部库/测试driver帧不读取。来源编号与帧编号明确分开：同函数的帧0/4可以都对应verified_source_id=1，allowed_source_ids来自实际入模来源列表。没有将模型错误ID自动修正成合法ID，硬引用校验保留。

### 3.4 Review和TestGen

Review仍需客户端提供Diff；动态快照可按登记Commit补原源码上下文。验收提供的是**真实固定源码的整文件/函数新增侧展示片段，不是声称实际上游PR差异，也没有修改仓库**。没有自动获取base/head差异或新增远程平台API。

TestGen继续原Python目标、完整模块路径、静态断言/异常检查、固定Docker及产物一致性验证。完整模块/直接目标调用规则现在也明确用于独立任务；不放宽导入、断言、异常、跳过或执行限制，不新增自动修复循环。非Python明确TARGET_UNSUPPORTED，不能伪造已执行。Review→TestGen转换、来源关联、历史选择和主控汇总源码未改。

## 4. 四Agent实际结果

公开动态Python源均为上述itsdangerous Commit及src/itsdangerous/encoding.py；输入、完整响应、SSE见同名JSON。

| Agent | 实际场景 | 实际结果及证据 |
| --- | --- | --- |
| Code Review独立 | 固定文件新增侧Diff及context_commit | dd77adcc-6ea3-4278-ae91-54995fde657c，done，结构化findings保留真实Diff位置；[dynamic_review]。这些意见不自动等于已确认产品缺陷 |
| Repo QA独立 | base64_decode、want_bytes的实现/默认参数，未建索引 | 23301326-da02-4cdb-b723-88a304191b6f、5f135866-331d-497b-9ac7-b9c7e8b39460均done，实际源码SourceRef；[observed_qa] |
| TestGen独立 | base64_decode的有效str/bytes、padding、具体BadData等场景 | 2827d468-8e16-46cf-b193-7cdfb18fc7bc，done，真实Docker10通过/0失败/0错误/0跳过；[observed_testgen] |
| Bug Locator独立 | 实际固定沙箱非法输入产生的原始traceback，未建索引 | 42159970-d711-4057-8833-4b2d4ecc86a1，done，候选指向base64_decode L28–38并保留调用方未核验等限制；[delivered_bug] |

Bug输入由单独标记的runtime_probe真实通过正常8010 MCP执行Docker得到：故意传入非法单字符a，捕获并打印原始异常后重新抛出，pytest实际1失败。该探针代码是验收编写，**不是Agent生成的测试，也不是产品缺陷确认**；Bug本身没有重新执行代码，诊断不声称修复成功。[runtime_probe]保留源码版本、代码、执行日志和出处。

## 5. 组合工作流与真实结果传递

最终报告900fd6b6-8229-4a76-a716-21ec31a7b710：[delivered_workflow]。

1. 使用当前实际函数Diff与固定源码调用真实Review，保留2条有效finding。
2. 从原主控实际输出生成的upstream_review含当前Report UUID、finding index、路径/行号、evidence、condition与suggestion。
3. LangChain模型开始回调记录TestGen实际消息。closeout逐字段比较其上游块与当前Review.findings（除新增index外）完全一致，引用Report UUID就是当前轮，不是历史报告。
4. TestGen场景描述保留finding#1/#2，源文件/Commit一致；生成代码artifact SHA256与保存报告一致，实际Docker7通过。
5. Review security维度因部分Diff证据不可核验为partial/INVALID_FINDING，其他维度完成；最终总Report保持partial，Review和TestGen都保留，没有把测试绿认作整个Review全通过或问题已修复。

[closeout.json]的handoff同时记录实际消息匹配、finding_indices=[1,2]、场景及执行计数。原两次整文件组合生成了只断言常量的测试，被静态校验拦截、未执行；这些失败未覆盖，也未降低校验。最后限定到真实函数片段，减少无关目标，不伪造finding。

## 6. 公共知识、历史及连续追问

正常8010报告b1f630ff-fdac-4140-b3d6-5f448d16d7f5：[public_unittest_qa]，done。

实际命中knowledge_domain/devagent_public_v1的Python 3.11 unittest selected assertions，score=0.951171875；URL为https://docs.python.org/3.11/library/unittest.html，document/version/chunk/hash保留。真实输入含“独立的公共技术参考”P1，答案用[公共知识P1]解释assertRaises；源码事实仍用[来源1]/[来源2]，不混入源码证据ID。没有改阈值、Embedding、Reranker或增加来源；其他不相关任务确实出现PUBLIC_KNOWLEDGE_EMPTY并按源码能力继续，不强行凑引用。

历史/会话通过例：history_followup、observed_history均基于原会话实际问答返回done；最终当前进程的85d9e92a-60dc-45ed-8f51-74c6c2ed7b56在相同session继续解释want_bytes，done且未再执行专业任务，[final_dialogue_followup]。主控文件/MemorySaver/历史Report机制未改。

并非每个追问都成功：delivered_followup、public_unittest_followup要求读取具体报告时返回澄清partial；实际记录保留，不声称所有指代选择均稳定。另AST解释任务引用没按方括号输出，两次校验后failed，未把无效回答作为成功返回。

## 7. 用户隔离、准入及中间范围

[live_mcp_permissions]通过正常8010官方MCP SDK验证：自有固定源码读取成功；同Commit的他库读取拒绝；伪造当前user对应他人Report拒绝；带服务密钥但缺可信上下文的实际tools/call为403。不是仅靠Mock，未引入新认证或权限模型。

A/B实际分别完成新仓库无索引问答；跨intake/source/report/artifact均404。最终组合产物A下载200且hash匹配，B下载404；非法GitHub地址422、低分任务最终再次403，[final_api_checks]。

证据不足的Hello-World intake仍null/null。正常专业请求f4d64502-34a3-4b1c-a146-d41ce5689f83被REPOSITORY_ASSESSMENT_REQUIRED等待补证，未调用专业模型，没有低分误判或绕过。

SEAL为58.125/medium：README范围问答c739ee40-f462-442e-92dc-682217b20836 done并带SCOPE_MEDIUM；C++ TestGen请求524dbf3f-bca2-4aca-ace8-bac82ae029fa明确TARGET_UNSUPPORTED/未执行。没有因含非Python模块拒绝整个仓库，也没有宣称C++测试已完成。语言/模块支持仍受原白名单及工具限制。

## 8. 原有本地链路与自动化统计

旧本地仓库source_url=NULL、原index ready与Commit保留；正常8010对其base64_decode问答1b26f801-b03d-496b-8206-f8f5687db02f done，仍用原仓库RAG与源码验证，[observed_local_qa]。首轮错误地询问该库没有的AccountStore.create得到partial，属于验收输入不匹配，未修改产品来绕过。

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 最终全套Python非integration | 676通过，0失败/0跳过，51取消选择，2条现有依赖弃用警告 | regression_release.xml；logs/phase3_regression_release.log |
| 新直接源码/审核/路径/编号单元 | 新增17项，包含真实临时Git读取；仍属离线测试，不冒充正常API | tests/test_dynamic_source.py及最终全套JUnit |
| 原Agent相关阶段检查 | 162通过；后续引用/路径相关70通过 | focused.xml、bug_citation_focused.xml |
| 前端会话/恢复测试 | 两文件11通过，无失败 | logs/phase3_frontend_tests.log；未声称完整前端14项或重新构建 |
| 正常8010 REST/SSE报告场景 | 25份：13done/7partial/5failed，含预期拒绝与失败复测 | closeout.json.cases逐项列ID、模型调用、SSE及状态 |
| 正常MCP/数据保护 | 自有成功、跨用户/伪造用户/缺上下文拒绝；原数据hash不变 | live_mcp_permissions.json、closeout.json |
| 真实Docker | 独立生成10通过、组合7通过；另验收编写非法输入探针1失败 | 各Report JSON、data/artifacts对应execution_evidence.json |

51项取消选择不是51通过/跳过；没有重跑全部既有integration。真实业务通过上面正常8010另行验证，未用独立Uvicorn测试服务、ASGI替身、模拟模型或模拟执行结果替代。25状态不当准确率；本轮没有模型自然生成后执行失败的新增完整样本，执行期负向计数来自明确标记的实际探针，生成阶段失败则有真实记录。

## 9. 中途失败与当前未通过项

| 问题 | 实际表现及处理 |
| --- | --- |
| 旧离线图替身缺新增预检数据 | 首次focused真实库查不到随机repo；只在已使用模型/检索替身的旧夹具显式提供旧仓库空元数据，原断言不降，不对安全/集成全局跳过 |
| 临时Git CRLF | 新测试初轮5失败，广回归7失败/665通过含相关夹具；修为临时仓库LF/局部autocrlf=false，不改实际Git干净校验。后续全套676通过 |
| 独立TestGen忽略src完整模块 | 6053a899-6038-44b9-93bf-6c62848d6a34 static syntax_failed，未执行；明确原完整模块提示后新任务10通过，不改旧失败 |
| 整文件组合测试不直接调用目标 | c8f1b24f-dce9-4939-9b89-a7014e05d638、290d46d6-ef0e-4d4f-9404-625429018471被TEST_ASSERTION拦截，代码/Review保留，未执行；函数范围新组合7通过但整体partial |
| Bug沙箱绝对路径 | d62eaa5d-bbd9-471d-81ef-63f16ea02ada partial；新增受限固定挂载映射，其他外部路径仍拒绝 |
| Bug把帧号当来源号 | 80f24668-3b25-41db-a6aa-55b3b0c0d2d5两次INVALID_CITATION；显式合法来源ID/映射后新任务done，验证器不放宽 |
| 首次模型审计整段脱敏 | 早轮messages=[REDACTED]不能当完整输入；后续取证字段修正、凭证脱敏和测试账号限制保留，旧文件不覆盖 |
| QA复杂输出/引用不稳定 | a0dcfc00-b2ff-4efc-9449-10d8c59633b3没有按[来源N]输出，failed；不把模型草稿当正确回答。另一次明确异常/公共参考问题done，不构成所有问题均修复 |
| 部分具体Report追问澄清 | 两次partial，保留；其他相同会话追问done。未修改主控选择策略来追求全通过 |
| 历史低分异常提示 | 硬拦截成立，异步Report仍通用AGENT_EXECUTION_FAILED，日志有明确原因；用户提示改进未实施 |
| 审核task_scope文字 | 仍沿用阶段二的索引前置描述；本轮执行新增直接路径，未重写旧审核或改评分。文档已明确当前行为，提示文字尚待单独同步 |

源码支持仍是Python/Markdown及提供的文本Diff；无具体目标的宽泛问答、未采样范围、私库、大仓库超原预算、其他语言构建/执行、高并发、前端GitHub页面、可写工作副本及成果提交未验证/未实现，按范围未提前做。没有以这些限制为由新建表、索引系统或依赖。

## 10. 实际修改文件与原因

| 文件 | 本次修改 |
| --- | --- |
| backend/core/dynamic_source.py（新增） | 正式快照准入、固定版本、独立能力提示、临时源码证据选择，不写向量 |
| backend/core/repo_access.py | RepositoryRecord承接已有查询的source_metadata；owner/锁/白名单原逻辑保留 |
| backend/agents/contracts.py | 仅AgentState增加可选瞬时repository_scope，不改公开结果/历史/上游契约 |
| 四Agent graph.py | 入口审核/Commit复核和受限能力提示；Review可采用登记Commit，TestGen不支持语言明确未执行 |
| repo_qa/nodes.py | 无索引公共快照分支、MCP固定版本及结果复核；原ready RAG不改 |
| bug_locator/nodes.py | 保留并组装真实帧、受限/workspace映射、区分帧与来源编号、固定版本复核 |
| bug_locator/prompts.py | 显式合法来源ID与帧/来源区别，不改验证器 |
| code_review/nodes.py、test_gen/nodes.py | 独立范围提示；TestGen明确完整模块和真实目标调用，不放宽校验/沙箱 |
| tests/test_dynamic_source.py（新增） | 17项直接证据、缺证、外库/版本/语言、路径和编号回归 |
| tests/conftest.py及6个旧测试文件 | 明确的旧图替身fixture补新预检的旧元数据；不降低原断言。完整7文件见source_scope.json |
| README、10_technical_design、architecture、development_journal、interview_notes | 同步已部署能力、失败、实际边界及可复核工程经验 |
| 执行记录、只读最小方案状态指引、本报告及证据/日志目录 | 保留前置暂停、后续授权、实际取证与失败，不用文档替代功能 |

与开始159个源文件基线比，18个已有文件修改（11业务、7测试）、新增2个，最终161，无缺失。主控、MemorySaver、Report、评分/事实提取、公共检索/模型、MCP客户端/服务端、数据库/迁移、配置和前端源码hash不变；没有新增Agent或依赖。原工作区已有大量未提交修改，本清单以本次基线差异为准，不把历史git diff冒充本次。

## 11. 数据保护、取证运行方式与副作用

[closeout.json]逐行验证：原用户1、仓库1、Report122完整JSON行hash相同，原记录全在；knowledge_sources38全行相同。Schema校验和仍`6d499739e3e72b9b309d96a5252521209706f17126c667c18347aa7405221a59`。6个仓库工作树均clean且HEAD匹配审核/原indexed Commit，[source_integrity]。

Milvus knowledge_domain仍38文档/339向量，devagent_code仍153向量，含dense/sparse的完整行hash与原基线逐行相同。没有用户源码进入公共库或创建新代码索引，没有清理、重建、迁移、权限扩大或重跑Embedding。

本次实际新增并保留：

- 2个accept_phase3_标记账号，随机密码未写入报告/日志；数据库现users=3，原账号未改。
- 5条自有仓库登记和只读Git快照，现repositories=6；没有可编辑开发工作副本。
- 29条Report，现reports=151：25份REST/SSE场景，另第二阶段历史夹具及实际拦截各1、真实非法输入探针1、真实MCP权限探针1。夹具明确不声称Agent执行/成果。旧用户的两份本地回归是新UUID/新session并在证据中标识，不改旧报告。
- 6组新artifact目录：包含生成失败代码和实际执行证据，不覆盖旧产物；实际沙箱只创建/回收自己的容器，不处理其他容器。
- docs/deployment_phase3_20261204下原始响应、SSE、审计输入、JUnit、脚本、基线和校验；logs中分轮保留的后端/驱动/失败日志。没有提交或推送Git。

当前正常进程由`python -X utf8 -B -s -m docs.deployment_phase3_20261204.serve_observed`启动，内部Uvicorn加载同一backend.main:app/127.0.0.1:8010/单worker。它是本轮验收观测入口，**不是替代服务或模型**：原生LangChain回调与实际MCP调用记录仅允许两个标记账号；生产日志原保护未改，凭证字符串仍脱敏。capture_enabled.txt已disabled，不再采集；没有为了切回普通命令再次重启而丢失新会话。后续普通启动仍可用README原uvicorn命令，但重启会按原设计丢Checkpoint。

Python字节码起始21项，结束发现6项本次新建/改写（4个graph、contracts、repo_errors），按可靠hash基线及安全文件检查单独清理，不动其他缓存、依赖、源码或业务数据；结果见cache_cleanup/final_check。本轮未重跑真实浏览器点击、前端构建/类型检查或全部既有integration，不将过去成绩当作本轮新验证。

## 12. 最终验收判断与文档同步

第二阶段部署和第三阶段的核心后端链路已真实跑通：合法公开接入→正式审核→当前owner固定源码→首次无索引QA/栈帧定位→真实模型/公共参考→TestGen/Docker→当前Review结果传递→结构化Report/SSE。数据隔离和原数据完整性有正常服务及指纹证据。

**不判为所有业务提示全量无失败通过**：Review证据过滤使组合partial；部分模型生成/引用失败、具体报告追问澄清及历史拒绝的通用提示仍有记录。没有新增前端输入、私有授权、其他语言执行、队列、工作副本或MemorySaver持久化。

文档同步检查：已更新README、详细技术设计、公开架构、开发日志、面试笔记、原执行记录和最小方案后续指引，并新增本统一报告。保留第二阶段旧验收与中途失败，不将旧“未部署”历史擦除。服务继续运行，原数据保留；当前剩余问题和未验证范围已逐项列出。
