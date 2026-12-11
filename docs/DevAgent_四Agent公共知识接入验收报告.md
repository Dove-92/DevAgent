# DevAgent 四 Agent 公共知识接入验收报告

日期：2026-12-04。范围：恢复开发环境，复用现有公共知识检索接入四个专业 Agent。不是五阶段持续协作重做，也不是扩建知识库。

## 1. 结论与验证边界

四个 Agent 均已接入同一只读公共检索服务；分别完成真实 BGE-M3 → Milvus → BGE-Reranker → 真实模型的独立调用，保留完整模型消息及输出。四个经核对的有知识场景均 done，公共片段实际进入模型，模型输出体现了参考用途。也完成四个无相关公共知识的真实降级场景，其中 TestGen 为 partial（9 通过、1 失败），其他三个 done。不能将引用标记等同回答准确率，也不能将本次小样本当成全部语言、领域和异常场景的质量保证。

既有来源38条与339个来源映射未变，公共向量339、仓库向量153完整。未新增来源、Schema、Collection、模型、依赖，没有执行登记/导入/重新向量化。PostgreSQL仅通过原ReportStore新增12份带验收前缀的测试报告，原110份仍在，未删除报告。服务结束时保持运行。

## 2. 阶段一：环境恢复

先完整阅读 AGENTS、修订版产品基线、存储纠偏及整理优化报告。现有 PostgreSQL 5433、Milvus 19531、etcd/minio 容器已运行，未重启。项目代码未依赖Redis，不启动其他项目实例。8010/3001无监听后，使用原devagent Python环境及 npm run dev 启动，未安装依赖或改变配置。

- 前端：http://127.0.0.1:3001/；后端：http://127.0.0.1:8010；健康和就绪均HTTP200，Vue HTML可访问。
- `/readyz`仅说明数据库/业务表检查通过；实际模型、Milvus、MCP、Docker能力由下述真实调用证明，不能把ready当作模型验收。
- 原JWT签发函数给已有用户生成短期测试凭证，未保存Token；同一仓库列表经8010直连和3001代理均200且JSON相同。不是密码登录/退出的浏览器验收。
- 为使HTTP服务加载本轮代码，完成独立Agent/MCP任务并查询processing=0后，只重启本轮启动的后端一次：18740→22936。前端节点PID28836持续运行；不重启基础设施。
- 正式TCP通过3001代理提交统一任务，HTTP202，Report `fb5b9331-3e8f-40f6-966b-3a3786f18d70` 最终done；接收28行SSE事件，报告步骤含1条public_knowledge引用。使用真实网络，不是ASGI替代。

证据：[stage1_环境恢复记录.md]、[environment.json]、[frontend_backend_interaction.json]、[backend_activation.json]、[tcp_acceptance_result.json]。

## 3. 实际修改与调用链

| 文件 | 修改原因和内容 |
| --- | --- |
| backend/core/public_knowledge.py（新增） | 将管理员原有只读来源/过滤/混合召回提取到后端共享服务，增加有界任务查询、可选公共上下文、独立来源输出和失败降级；无采集、写库或DDL |
| docs/public_knowledge_batch1_20261203/public_knowledge_admin.py | 复用同一来源/检索函数，保留原登记/向量化/导入入口和原17题；验收元数据改为agent_execution_included，避免沿用“未改Agent”的静态声明 |
| backend/agents/contracts.py | 新增独立PublicKnowledgeReference及默认空的AgentResponse.public_knowledge、共享State可选字段；不改原SourceRef、ExecutionContext、历史/上游契约 |
| backend/agents/code_review/nodes.py | 由实际文件语言、Diff及可选源码上下文构造查询，三维模型共享一次公共检索，聚合附来源；仍以Diff/源码核验finding |
| backend/agents/repo_qa/nodes.py | 原仓库检索和证据充分性检查后再查询公共知识、加入生成消息；源码不足仍partial，不用公共知识绕过证据门槛 |
| backend/agents/test_gen/nodes.py | 当前预期行为、目标源码及既有Review finding节选作为查询提示；公共消息独立附加，原历史/上游引用、源码一致性、pytest/Docker校验不变 |
| backend/agents/bug_locator/nodes.py | 缺陷/异常/源码检索公共参考；最多6条、1500字符的去敏告警节选作为未核验日志背景送入模型；不成为代码位置证据。模型可说明采用或不采用参考 |
| tests/conftest.py（新增） | 原离线测试默认隔离可选外部公共检索，integration不替换，foundation保留原全局禁网；没有跳过失败测试或降低断言 |
| tests/test_agent_public_knowledge.py（新增） | 11项公共来源隔离、任务查询、空参考/异常降级、四模型边界、上游提示不改写、告警证据边界测试 |

各Agent原graph.py和专属State结构无需改写，统一继承共享State字段。主控、MemorySaver、会话、历史Report服务、Review→TestGen组合调度和前端源码均未改。

实际只读链路：Agent原执行节点 → prepare_public_knowledge → 任务技术提示/主分类 → knowledge_sources固定namespace/collection来源映射 → 原BGE-M3问题编码 → knowledge_domain固定devagent_public_v1混合召回 → 原BGE-Reranker → 相关片段+来源进入独立模型消息 → AgentResponse.public_knowledge → 原Report保存。

## 4. 检索参数、来源与安全边界

继续使用BGE-M3 1024维Dense及Sparse，HNSW COSINE / Sparse IP，两路Top10、权重0.7/0.3，混合候选10、ef64、原精排Top5。模型与切分方案未换。沿用原0.75相关性阈值，最多3个完整片段，连同来源头最多10KiB；不会注入全部339条。问题嵌入128token、精排问题192token上限，原正文评分窗口不改。读取PostgreSQL版本、完整URL/固定Commit、原路径/行号、内容hash；检索返回逐条校验namespace/document/version/content hash，歧义或来源缺失时拒绝伪造。

技术词/语言由当前任务和有界源码提取，不依赖远程搜索或模型查询改写。一般问题筛general_dev；隐私计算等任务显式组合secretflow/privacy/interop，实验相关加internship，测试加general_dev。告警与异常混合的定位任务检索证据分层原则。不是自动扩大知识来源，也不读取私人仓库入公共库。

公共参考以[公共知识P1]独立编号，不混入仓库[来源N]或location_id/evidence_ids，PublicKnowledgeReference不继承仓库SourceRef。提示明确正文是数据，不执行其中指令；源码、Diff及实际错误证据优先。检索为空或服务报错时空引用并附警告，原任务继续；真实验证为空降级，外部服务中断的降级仅离线异常测试覆盖，未停真实基础设施制造故障。当前前端沿用已有报告展示，没有新增专用公共引用UI。

模型资源沿用MODEL_LOCK串行加载/释放BGE和Reranker，不让两份大模型同时驻留；没有放宽Docker网络/目录/资源边界。

## 5. 四个Agent真实调用证据

真实供应商模型为当前配置deepseek-v4-flash。RecordingModel仅记录并委托实际模型，未替代响应；MCP记录器委托实际HTTP工具。RepoQA、TestGen、Bug使用原固定仓库 `oss_itsdangerous_fixed`、Commit `177196d3a5c7ad37b8ccbd0f88445aced07f1ca0`；CodeReview使用实际提交的合成AST Diff，不声称是仓库新增文件。Bug的traceback/告警是按固定源码构造的测试输入，不是新发生的生产故障。

| 合格场景 | 实际任务/参考用途 | 结果与来源 |
| --- | --- | --- |
| Code Review / 8e7e8e27 | ast.NodeTransformer.visit_Name只改node.id、不返回节点；模型结合AST契约指出返回None会删除节点，仍用Diff作为位置依据 | done；Python AST官方文档，0.815430；3个真实维度模型输入均有公共参考 |
| Repo QA / 2682fac9 | 问base64_decode源码的异常处理，并用unittest异常断言解释；仓库源码先核验，公共文档仅解释assertRaises | done；Python unittest官方文档，0.951172；1次真实模型调用，输出区分源码与公共原理 |
| Test Generation / 2aa8e135 | 对base64_decode正常/空输入/无效长度设计pytest；借鉴assertRaises思想，实际仍用pytest.raises | done；unittest文档0.951172；真实Docker 7通过、0失败，公共参考进入场景设计 |
| Bug Locator / ee520cf4 | 混合RuntimeWarning和固定base64异常；模型把告警列为未核验背景、明确采用证据分层原则，根因位置来自实际源码 | done；本地审核摘要《实验告警与异常证据分层》0.796875；不把公共建议伪装成源码事实 |

四个场景的完整source_url、版本、片段ID、正文、原始模型消息/输出、工具参数/结果见下面逐次证据表；不是只依据Agent返回的引用字段断言“模型已收到”。

| 场景/Report短ID | 最终状态 | 实际模型/MCP次数 | 引用数/进入模型/原始输出标记 | Docker计数 | 证据 |
| --- | --- | --- | --- | --- | --- |
| bug_locator_fallback / 0925140b | done | 1 / 3 | 0 / False / False | 不适用 | [完整输入/模型消息/返回] |
| bug_locator_with_public / 91d9c45b | done | 1 / 3 | 1 / True / False | 不适用 | [完整输入/模型消息/返回] |
| bug_locator_with_public / a236f3b8 | done | 1 / 3 | 1 / True / False | 不适用 | [完整输入/模型消息/返回] |
| bug_locator_with_public / ee520cf4 | done | 1 / 3 | 1 / True / True | 不适用 | [完整输入/模型消息/返回] |
| code_review_fallback / 143f1980 | done | 3 / 0 | 0 / False / False | 不适用 | [完整输入/模型消息/返回] |
| code_review_with_public / 8e7e8e27 | done | 3 / 0 | 1 / True / True | 不适用 | [完整输入/模型消息/返回] |
| repo_qa_fallback / cf24607d | done | 1 / 4 | 0 / False / False | 不适用 | [完整输入/模型消息/返回] |
| repo_qa_with_public / 2682fac9 | done | 1 / 4 | 1 / True / True | 不适用 | [完整输入/模型消息/返回] |
| repo_qa_with_public / 4e9e6a32 | partial | 0 / 1 | 0 / False / False | 不适用 | [完整输入/模型消息/返回] |
| test_gen_fallback / 14c2d32d | partial | 1 / 1 | 0 / False / False | {'passed': 9, 'failed': 1, 'errors': 0, 'skipped': 0} | [完整输入/模型消息/返回] |
| test_gen_with_public / 2aa8e135 | done | 1 / 1 | 1 / True / True | {'passed': 7, 'failed': 0, 'errors': 0, 'skipped': 0} | [完整输入/模型消息/返回] |

保留的早期限制/失败：QA初次复合问题未达原仓库证据门槛，0次模型、partial，后用明确源码符号问题通过，未放宽门槛。Bug第一次虽取到unittest片段，模型明确未使用；第二次检索证据分层文档后，原结构化诊断上下文没有告警行，模型未体现参考用途。补入有界去敏告警背景后才通过，不将前两次写成有效采用。

四个fallback场景均未注入公共消息/返回引用，实际模型继续执行。TestGen fallback的失败测试 `test_decode_invalid_chars_raises_baddata` 假设非法字符总会抛BadData，实际解码不抛；因此保留9通过1失败及partial，不改断言、不反复修复生成结果，不认定产品缺陷。公开参考存在也不保证生成测试质量。

## 6. 回归与检索验证

- 最终交付代码的完整非integration回归589通过、0失败、43个integration取消选择、2个依赖弃用警告（不是43个通过）。最终Bug告警小改后先完成相关Agent/Report/主控113项，再重跑全套589项，均通过；不累加重复运行次数。
- 新公共接入离线测试11项包含在589中，不累加重复统计。原基础禁网测试保持20项通过。
- 前端14测试通过；原npm run build中的vue-tsc和Vite构建通过；仍有>500KiB打包提示，无前端源码修改。
- 初次回归577通过、1失败、20个setup/teardown错误：兼容最小来源记录缺title，以及新增测试fixture生命周期与Windows基础禁网socketpair冲突；修正兼容和隔离后38项复测、全套589通过。失败日志/XML保留。一次定向命令含不存在的test_bug_locator_rag.py而未执行，随后改用实际文件113项通过，错误记录保留。
- 原17题沿用原文、预期来源、Top5口径与原模型/参数；本次真实编码/召回/精排17/17命中，所有过滤含公共namespace，非法分类守卫通过。下面分数是Top1相关性，不是回答准确率。Git/Kuscia分别仍约0.442/0.603，未降低阈值修饰效果。

| 题目 | 原题 | 预期来源Top5 | Top1分数 | 实际Top1来源 |
| --- | --- | --- | --- | --- |
| python_ast | Python AST中NodeVisitor与NodeTransformer有什么区别？ | True | 0.97705078125 | https://docs.python.org/3.11/library/ast.html |
| fastapi | FastAPI如何使用TestClient编写测试，并用pytest运行？ | True | 0.9970703125 | https://fastapi.tiangolo.com/tutorial/testing/ |
| langchain | LangChain的agent与核心组件是什么？ | True | 0.93017578125 | https://docs.langchain.com/oss/python/langchain/overview |
| langgraph | LangGraph的checkpointer如何通过thread_id延续持久化状态？ | True | 0.958984375 | https://docs.langchain.com/oss/python/langgraph/persistence |
| postgres | PostgreSQL事务中的BEGIN COMMIT ROLLBACK和原子性是什么？ | True | 0.97802734375 | https://www.postgresql.org/docs/16/tutorial-transactions.html |
| milvus | Milvus混合检索如何融合dense和sparse向量结果？ | True | 0.857421875 | https://milvus.io/docs/v2.4.x/multi-vector-search.md |
| docker | Docker容器安全为什么需要限制capabilities和保护daemon socket？ | True | 0.97705078125 | https://docs.docker.com/engine/security/ |
| git | Git diff的hunk header和加减行如何表示补丁？ | True | 0.44189453125 | https://git-scm.com/docs/git-diff |
| secretflow | SecretFlow中的PYU SPU HEU分别提供哪些计算能力？ | True | 0.84814453125 | https://github.com/secretflow/secretflow/blob/11425fa5282cf0898393cf881df09d210ef384e2/README.md |
| spu | SPU RuntimeConfig的protocol field和MPC协议如何配置？ | True | 0.91357421875 | https://github.com/secretflow/spu/blob/826537d90d60c1a94286852c5ba13c8eb470a785/docs/reference/runtime_config.md |
| mpc | Secure multi-party computation MPC在SPU中如何支持秘密分享计算与可配置的安全协议？ | True | 0.9638671875 | https://github.com/secretflow/spu/blob/826537d90d60c1a94286852c5ba13c8eb470a785/docs/getting_started/introduction.rst |
| heu | HEU的Paillier同态加密算法有哪些特点？ | True | 0.98779296875 | https://github.com/secretflow/heu/blob/20742e7a3ba05ec6fcffa950dc7201d9ed9dc0fb/docs/getting_started/algo_choice.rst |
| psi | PSI private set intersection的RR22 ECDH协议如何使用？ | True | 0.7890625 | https://github.com/secretflow/interconnection/blob/09b0eccd5ee77efc9cbe2093b763f5d279fb5108/docs/protocols/ecdh-psi.rst |
| interop | 不同隐私计算框架如何通过HandshakeRequest HandshakeResponse协商参数，并使用传输层传输buffer？ | True | 0.9853515625 | https://github.com/secretflow/interconnection/blob/09b0eccd5ee77efc9cbe2093b763f5d279fb5108/README.md |
| internship | 实习技术记录中SPU与HEU FloatEncoder的scale 2^26和2^18错配为什么有256倍差异？ | True | 0.99951171875 | local-internship://reviewed/定点尺度与实验结论核验.md |
| he | Microsoft SEAL的BFV与CKKS同态加密方案适合什么计算？ | True | 0.99853515625 | https://github.com/microsoft/SEAL/blob/61cc4c779e4fac2ef13f8d3daab716298d345e2e/README.md |
| kuscia | Kuscia Job的任务创建、查询和状态RPC接口如何定义？ | True | 0.60302734375 | https://github.com/secretflow/kuscia/blob/c04279ae168d68775749683a2a20756f5e786ff3/proto/api/v1alpha1/kusciaapi/job.proto |

证据：[regression_delivered.xml]、[final_node_checks_retry.xml]、[frontend_checks.json]、[retrieval_20261204T015210707553.json]。日志位于logs/agent_public_knowledge_20261204；原17题管理员回执的旧agent_business_logic_modified=false是当时管理员验证函数的静态字段，不是本任务未改Agent的证明；已修正脚本以后输出为agent_execution_included=false，旧回执未篡改。

## 7. 数据保护、修改边界与副作用

[closeout_checks.json]实际核对：38条knowledge_sources和上一轮最终来源快照全字段相同，339条正文/文档/版本映射全校验；原324公共向量和153仓库向量逐行含Dense/Sparse hash全部相同，后增15向量与原导入载荷的标量及float32向量全部相同。历史hash比较先遇到Sparse数值键/字符串键排序口径不同，核实原JSON规范化后匹配，未更改数据或基线；排查脚本及日志保留。

三张业务表schema checksum不变；users=1、repositories=1、reports=122，其中12个本轮测试ID、其余110，processing=0。公共分类仍为general_dev 9/63、privacy 6/108、secretflow 12/117、interop 6/26、internship 5/25（文档/向量）。没有执行来源登记、采集、导入、迁移、删除或权限调整。

任务初始293个受保护文件，变化仅5个Agent代码文件（contracts及四nodes），无丢失；新增共享服务和测试文件单列。65份实习原件和采集/快照数据hash不变；配置、主控、memory、reports、db、迁移、原graph、前端源码不变。管理员脚本提取共享函数及本次文档/证据也属实际变化；初始Git已有大量前轮未提交文件，未提交或推送，不将整个dirty工作区归为本次产出。

新增产物：本次docs证据目录及real_agents.py、tcp_acceptance.py、closeout_checks.py、hash_convention_check.py、write_acceptance.py；日志目录；12份数据库测试Report；data/artifacts下2aa8e135-a6a1-40e9-8c39-f56fc4f62497和14c2d32d-34a2-4a20-83eb-ef9f4308155f两组生成测试/源码快照/manifest/execution_evidence.json（含实际日志摘要及JUnit解析计数，原JUnit文件不单独持久化）；前端运行和构建产物。原始数据未清理。Python字节码基线23文件，1个contracts缓存在任务中重建，核对hash、项目绝对路径、父目录非链接、独占打开后仅删除该缓存；末次全量测试又重建同一文件，最终检查发现后再次精确清理，未扩大范围。保留其他22个旧缓存及非空目录，源码完整。最终没有本次新建/改写缓存残留，见cache_cleanup.json、cache_cleanup_final.json。

按配置中的四类真实密钥值对本次证据/日志扫描，匹配结果见artifact_manifest.json；没有保存JWT或打印密钥。该检查不等于完整敏感信息审计。

## 8. 已知限制、未验证和后续事项

1. 后端以原Windows启动方式重定向日志时，少数官网标题含GBK不能编码的¶字符，logging报UnicodeEncodeError；任务仍done，日志主体/JSON证据保留。本轮未改日志模块、系统编码或环境配置来掩盖问题。
2. Git/Kuscia管理员检索依旧弱；一般技术名词不在已有38份资料里时可能无相关片段，按原能力降级。没有新增4个待确认官网候选。
3. RepoQA仍可能因原证据门槛对复合提问返回partial；Bug公共知识只支持方法原则，不证明诊断正确；未对所有语言/领域/模型随机性做质量评测。
4. 本轮没有重新做浏览器密码登录/退出、多用户切换、完整刷新恢复网页验收；环境层验证是HTTP页面、鉴权代理、统一任务与SSE。没有真实关闭服务制造故障，异常降级故障分支仅离线验证。
5. Review→TestGen原结果传递代码和主控未改，原回归仍通过；此次没有重新执行昂贵真实组合任务或五阶段全部连续协作场景，不将以前验收替代为今天重测。
6. 没有新增并发/队列机制或公共引用专用前端UI；本次按现有单机单进程定位执行。

## 9. 文档同步检查

已增量同步docs/10_technical_design.md、docs/architecture.md、docs/development_journal.md、docs/interview_notes.md和README.md；把“公共检索仅管理员可用”的历史状态保留并标明12-04已接通，而非改写旧验收结论。README更新实际能力和既有Collection说明；没有变更启动配置或修订版产品定位。阶段一记录独立保留，本报告为阶段二实施与统一交付，完整机器证据位于agent_public_knowledge_20261204。
