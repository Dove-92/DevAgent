# DevAgent 动态仓库技术范围自动评分验收报告

日期：2026-12-04。范围：第二阶段剩余的静态技术范围评分、分级及用户额外批准的三个最小准入校验点。以实际代码、固定 Git 对象、TCP/SQL 测试和数据指纹为依据。

## 1. 实际交付结论

已实现：后端生成 D/T/P/A 四维分数、固定权重与 30/70 分界、证据充分性、模块级四 Agent 潜在支持、固定 Commit 的 source_metadata 保存；当前 owner 的正式低分结果在 ReportStore.create、prepare_agent_input、RepositoryCatalog.locked 拒绝专业任务相关仓库访问，专用 HTTP 403 返回友好原因。

证据不足、空分数、旧仓库不作为低分；30 分及以上不受该条规则拦截。原有身份、源码路径、索引和任务输入要求继续生效。低分审核记录及只读获取快照保留，owner 可以查看拒绝原因；不是删除接入记录或回写历史数据。绑定低分仓库的请求在建 Report 前拒绝，一般对话可以不绑定该仓库继续。

最终非 integration 测试 **659 通过、0 失败、0 跳过，51 项 integration 被取消选择**。另行验证五类真实公开仓库及双用户准入共六个场景，并复测原公开 GitHub 双用户接入、原 MCP/Git/Docker 权限场景，有效覆盖 **8 个不同的真实集成场景**。中途失败和重复执行不计入成功数量，详见第7节。

没有第三阶段 Agent 动态仓库执行/首次无索引能力、前端审核页、私有仓库、工作副本、任务队列、新依赖或 Schema 变更。正常 8010/3001 未重启；新增逻辑通过独立空闲端口服务验证，**未加载到正常后端进程**，不能将本报告当作已部署证明。

## 2. 评分规则与证据口径

### 2.1 固定规则

`S = 0.30D + 0.25T + 0.20P + 0.25A`。维度 0～100；Decimal 加权，不将临界小数四舍五入跨级：S<30 为 low，30≤S<70 为 medium，70≤S≤100 为 high。离线验证包含 0、29、29.99、30、69、69.999、70、100，另验证不完整维度、越界和 NaN 拒绝。

这是透明的初版静态工程规则，**不是百分比源码覆盖率、模型正确率或执行成功概率**，也没有声称经过大样本统计校准。用户已确定顶层权重和分界；下面是本次实际实现的可复核赋值口径：

| 维度 | 实际计算 | 依据及限制 |
| --- | --- | --- |
| D | 核心实现模块等权：采样源码有隐私计算/SecretFlow/互通信号为100，否则已识别通用研发实现为80；确认完整非技术文本为0 | 使用源码导入或源码技术信号，排除普通注释及纯文档提及；不按金融、医疗、电商行业名称扣分。技术词仍是静态信号，不证明安全属性或算法正确 |
| T | 每模块内语言等权：Python源码分析70，其他已识别语言Diff参考40；纯Python采样无未知外部导入加30，再按模块等权 | 对照既有read_file仅.py/.md、Python traceback、python311-basic/pytest限制；不安装依赖、不承诺间接依赖全部可用 |
| P | 可核对的构建/依赖声明、实现模块、源码符号、测试/协议结构各25 | 完整目录与采样正文联合；Python AST提取符号，没有虚构完整接口/调用图 |
| A | 各模块、各Agent等权，潜在专业100、部分50、暂不支持0 | Review要有Diff，QA仍要ready索引，定位需异常/源码，TestGen仍受Python目标/48KiB/固定沙箱限制；不是四Agent全任务保证 |

模块维度平均保留4位小数后按固定权重计算；没有按整个仓库的Python文件比例或README名称评分。辅助Shell模块也单列，可能降低整体适配分；这属于当前模块等权口径，不代表业务核心占比已经统计校准。

### 2.2 证据充分性独立于低分

- `sufficient`：每个识别到的核心模块有非空可解析代表源码，并取得构建/依赖声明，没有已知链接/子模块/LFS/编码/语法缺失；或本有界快照至少两份普通文件全部读到、均为非技术文本，没有源码/技术文档信号。前者是模块代表性采样充分，不是逐行完整审计。
- `partial`：已取得一部分可用源码/技术事实，但有未采样模块、缺声明、语法/链接/子模块/LFS等缺失。返回缺失项，分数/级别/准入建议为空。
- `insufficient`：只有说明、无可用实现，或陌生文件未取得可判断材料。返回补充要求，分数/级别为空。

partial/insufficient不生成正式四维分数，不自动拒绝，也不冒充通过实际执行能力验证。技术文档没有源码不直接填0。单README、Python解析失败、LFS、无法读取编码、未覆盖模块、混合语言均有专门回归。

仍复用原最多24文件、每文件≤64KiB、采样合计≤256KiB、角色/模块轮询；不执行setup、源码、依赖安装。FileObservation保留path/hash/角色/语言/行数、AST导入/符号和语法状态，TechnicalEvidence保留原路径、行号、技术方向及摘录。

## 3. 真实仓库验收与四维计算

通过既有匿名受控 Git HTTPS 获取真实默认分支及固定 HEAD，核对本地 clean HEAD、实际 blob 正文 SHA256，没有用自编仓库代替这些公开样本。完整元数据、树和证据在下列 JSON；GitHub MCP 只用于 Codex 离线筛选样本，运行时产品仍不接 GitHub API/Token。

| 类型及真实来源 | 实际Commit | D/T/P/A | S及结果 | 证据 |
| --- | --- | --- | --- | --- |
| 隐私计算：[Microsoft SEAL](https://github.com/microsoft/SEAL) | 61cc4c779e4fac2ef13f8d3daab716298d345e2e | 100/40/75/12.5 | 58.125，medium，sufficient | [privacy] |
| 通用Python：[itsdangerous](https://github.com/pallets/itsdangerous) | 672971d66a2ef9f85151e53283113f33d642dabd | 80/55/100/50 | 70.25，high，sufficient | [python] |
| 隐私计算+医疗示例：[python-paillier](https://github.com/data61/python-paillier) | 7d9911eb03c3c2d64399bc15405feb5e628379d1 | 100/70/100/87.5 | 89.375，high，sufficient | [mixed] |
| 非技术文本：[Cheesey-Poems](https://github.com/RobertHardyRss/Cheesey-Poems) | 68d362064086b3c7a8efa535ec0fd906247262bb | 0/0/0/0 | 0，low，sufficient | [nontechnical] |
| 仅README：[Hello-World](https://github.com/octocat/Hello-World) | 7fd1a60b01f91b314f59955a4e4d4e80d8edf11d | 不正式赋值 | score=null、grade=null，insufficient，不拒绝 | [incomplete] |

计算示例：SEAL=30+10+15+3.125=58.125；itsdangerous=24+13.75+20+12.5=70.25；python-paillier=30+17.5+20+21.875=89.375。实际Python样本的Shell辅助模块和typing_extensions外部导入降低T/A，未把有Python后缀当完全可执行。

混合行业依据是实际`examples/federated_learning_with_encryption.py`：正文说明多医院敏感医疗数据、糖尿病进展预测，源码有Paillier及数值库调用。回执保留该路径、摘录和hash；没有因为医院/医疗内容拒绝整个仓库，也没有声称已验证医疗业务正确性。

Cheesey-Poems完整读取`README.md`和`ode-to-cheese.txt`两份正文；是奶酪诗歌，没有研发源码或技术文档依据。Hello-World只有README，不能根据名称猜测未来源码或直接判不相关，所以保持待补充。

## 4. 模块级四Agent能力

`scoring.modules`保存path、languages、relationship、四Agent状态、实际引用和limitations，原technical_directions/stacks及task_scope仍保留。状态表示有条件的潜在支持，不表示本轮调用了Agent。

| 实际模块 | Code Review | Repo QA | Test Generation | Bug Locator | 原实现依据 |
| --- | --- | --- | --- | --- | --- |
| SEAL native / dotnet / tools | partial | unsupported | unsupported | unsupported | 可参考真实文本Diff；C++/C#/Shell不在现有源码read_file/pytest白名单，定位解析为Python格式 |
| itsdangerous src/itsdangerous | professional | professional | partial | professional | Python AST/源码可分析；QA必须另有ready索引；采样导入typing_extensions未验证沙箱可用 |
| itsdangerous .devcontainer | partial | unsupported | unsupported | unsupported | Shell辅助脚本，不能当Python模块执行 |
| python-paillier examples / phe | professional | professional | partial | professional | Python源码和加密/数据示例存在；外部依赖未安装验证，测试能力保留partial |
| 完整诗歌文档 | unsupported | unsupported | unsupported | unsupported | 不属于四类专业研发任务；可不绑定仓库继续一般对话 |

同一模块混合Python和其他语言时保留partial，不能因为有C++把Python部分支持全部抹掉，也不能把Python能力外推到其他语言。空/缺失模块继续unknown并列缺证。没有修改四个Agent的模型消息、执行逻辑、公共知识或Review→TestGen结果传递。

## 5. 调用链、固定结构与存储

原公开接入API → acquire_snapshot固定SHA/安全边界 → assess_repository事实与正文观察 → score_repository → TechnicalAssessment/GithubSourceMetadata一致性校验 → Catalog.register归属登记 → 原repositories.source_metadata JSONB → GET自有intake。

新结构位于`source_metadata.assessment.scoring`：

```text
policy_version=scope-v1
evidence_status=sufficient|partial|insufficient
missing_evidence[]
dimensions.D/T/P/A = {score,basis,evidence[]}
modules[] = {path,languages,relationship,agents,evidence[],limitations[]}
score, grade, professional_tasks_allowed, recommendation
```

顶层assessment.score/grade/status与scoring一致，assessment.commit与fetched_commit一致。Pydantic拒绝不匹配权重、分数/级别、充分性或权限摘要；不允许partial带正式分值。score/grade在旧记录仍可为null、scoring缺省None，不自动重新审核旧仓库，不挪用indexed_commit。

公开POST仍只接source_url/alias；客户端提交owner_id/user_id/root_path/Commit/source_metadata均422，不能直接覆盖评分。保存来源、默认分支和目录仍按原结构。新评分无需任何迁移、DDL或权限扩张；普通业务数据最终仍users=1、repositories=1、reports=122、knowledge_sources=38。临时测试来源和评分在真实PG事务内可回读，最终rollback，不给正常账号留下验收仓库或Report。

## 6. 最小准入与双用户验证

仅有下列三个执行准入调用点，都是先确认归属，再读取该仓库的source_metadata：

1. ReportStore.create：原repo_id+owner查询之后，插入Report之前。
2. ReportStore.prepare_agent_input：原当前processing Report、user/session/任务一致性及repo owner校验之后，修改输入/仓库关联之前。
3. RepositoryCatalog.locked：原owner查询及获得advisory lock后的重复owner校验处，源码/索引/工具继续沿原调用方式。

共用enforce_repository_scope只处理可验证的当前正式审核，sufficient且score<30抛RepositoryScopeRejected。旧或无法确认为正式审核的元数据不当低分；没有新增第四处准入或改变主控调度。main仅给这一专用错误格式化403及友好原因，不扩大其他错误的信息返回。

最终[真实准入回执]：

- 两个实际密码登录/JWT用户、两个不同repo_id、同一真实Commit。真实SQL查询以应用角色运行，来源是本轮真实获取的低分样本。
- 各自仓库审核查询200；绑定自有低分仓库提交403，明确REPOSITORY_SCOPE_REJECTED及低于30分；源访问403。
- 跨用户intake、专业任务仓库访问404；伪造X-DevAgent-User不能更换可信用户。
- B的审核改为受控70分变体后，A不能读取或借它绕过A仓库低分；同Commit不等于共享授权。
- 控制边界变体30、69、70及partial/null经过Catalog/create/prepare全部允许。它们是明确标识的阈值夹具，不是这些真实仓库的自然评分。
- 历史prepare遇到自有低分拒绝，外用户高分404；拒绝后Report.repo_id和input均未改变。低分提交在创建任何Report前就被拒绝。

这些测试使用临时Uvicorn真实TCP、真实密码/JWT、PostgreSQL实际SQL/savepoint和真实Git。连接适配器只让API和Catalog共享未提交的隔离事务，不替换授权结果；所有者只构造测试账号，应用角色不提权。最后四表全行hash与测试前完全相同。

## 7. 测试统计、失败与证据

| 检查 | 实际结果 | 证据 |
| --- | --- | --- |
| 最终全套非integration | 659通过；0失败/0跳过，51 integration取消选择，2条依赖弃用警告 | [JUnit]、logs/repository_scoring_20261204/offline_delivered.log |
| 五类真实获取、评分、Commit/blob核验 | 四类最终结果在delivered目录；非技术最终在accepted_low，五类有效通过 | [四类最终日志对应JUnit]与[最终低分JUnit]，不能把前者整体记为全通过 |
| 最终真实双用户准入 | 1通过；与低分样本合计该命令2通过、4取消选择 | accepted_low/admission_tcp.json、real_low_accepted.xml |
| 原GitHub双用户获取/登记回归 | 1通过；实际POST201、分数JSONB回读、Commit/证据核验、跨用户404、非法输入422、alias409 | [回执]、repository_scoring_20261204/github_regression.xml |
| 原多用户MCP/Git/Docker回归 | 1通过；两用户各自原Docker测试3通过及授权边界 | [回执]、repository_scoring_20261204/multiuser_regression.xml |
| 数据保护/正常健康 | 四表全行、Schema、Milvus逐行向量hash不变，livez/readyz/前端200 | [保护回执] |

最终按不同场景统计为六个新增真实场景+两个原真实回归=8，不将重复下载、固定快照重读、重复测试相加成更多成功样本。43个其余既有integration没有重跑；51取消选择不是51跳过或51失败。

保留的中途失败：

1. 初始针对性测试1失败/60通过：旧测试仍要求awaiting_scoring_policy。获批后缺构建材料应为awaiting_evidence，更新对应断言，并强化注释不能作为实现证据；最终全回归通过。
2. `real_scoring_delivered.xml`为4通过/2失败：git-poems-ada正文包含Programming等技术词，新保守规则返回空分；“应低分”假设失败，随后依赖它的准入场景也失败。之前scope初版曾通过，不覆盖这次新规则失败。
3. `real_low_final.xml`为2失败/4取消选择：Different-Poems含`.text`和无后缀正文，现有采样没有读全；不足以确认全库无技术内容，仍返回空分。没有添加忽略文件规则或把未知当0来迎合测试。
4. 为验证真正完整无技术样本，离线核实并真实获取Cheesey-Poems两份正文，原“完整低分”断言保持，最终2项通过。原两个候选是保守识别的实际局限，不伪称被自动正确归类为非技术。
5. 首次保护脚本读取schema_migrations被应用账号权限拒绝，日志data_protection.log保留；没有授予SELECT/DDL，最终改为既有Schema校验和与业务全行hash核对。成功日志data_protection_final.log另存。

没有用真实模型代替这些静态规则，也没有调用模型：本轮验证的是审核、准入和不回归。真实MCP/Docker来自原权限集成；没有宣称五个新仓库已经运行四Agent、测试或新网页端到端流程。第三方弃用警告及上游源码转义警告没有导致验收失败，也未为其升级依赖。

## 8. 实际修改文件及原因

| 文件 | 本次变化 |
| --- | --- |
| backend/core/repository_scoring.py（新增） | 固定评分契约、加权/分级、充分性、模块潜力及共用低分判断 |
| backend/core/repository_assessment.py | 原有界读取补正文观察/AST事实和scoring；保留旧元数据兼容，技术文档不因缺源码判0，注释不作为源码实现证据 |
| backend/core/repo_errors.py | 专用RepositoryScopeRejected错误，未改其他错误语义 |
| backend/core/repo_access.py | 原locked owner查询读取metadata、调用同一准入；不变更登记/源码白名单/锁策略 |
| backend/core/reports.py | 只在create和prepare_agent_input原owner校验后读取metadata并判断；不改Report字段、关联、保存/历史/会话流程 |
| backend/main.py | 仅专用低分错误返回403友好消息 |
| tests/test_repository_scoring.py（新增） | 固定公式/边界、混合模块、C++、缺证、技术文档、旧记录/契约和准入回归 |
| tests/test_github_repository.py | 将未获批策略断言更新为现缺证状态，增加普通注释不是实现证据的检查，原URL/安全断言保留 |
| tests/integration/test_repository_scoring_integration.py（新增） | 实际公开样本固定对象核验、双用户真实TCP/SQL准入；新文件名避免覆盖失败回执，可对已留快照只读复核 |
| tests/integration/test_github_intake_integration.py | 原真实获取测试核对新正式四维分数与数据库保存，其他安全/隔离断言未降低 |
| README、10_technical_design、architecture | 当前评分结构、准入、用户提示及未部署边界 |
| development_journal、interview_notes、前置评分方案 | 实际决策/失败、工程经验及历史方案获批后的状态指引 |
| 本报告、docs/repository_scoring_20261204及logs对应目录 | 独立原始回执、JUnit、基线、保护/范围核对、只读检查脚本与失败日志 |

与本任务起始156个源文件SHA256比较：7个已有源/测试文件改变，新增3个，最终159个，无缺失。完整清单见[范围检查]。Git工作区在任务前已有大量未提交内容，本报告只归属本次基线差异，不把累计git diff视为本次改动。

## 9. 数据保护、运行状态与副作用

无新表/字段/Collection/依赖，无迁移、权限授予、数据重建或公共知识导入。用户、仓库、Report、knowledge_sources完整行hash与测试前一致；Schema校验和仍`6d499739e3e72b9b309d96a5252521209706f17126c667c18347aa7405221a59`。应用角色public Schema CREATE=false，迁移历史表无SELECT，没有扩大权限。

Milvus knowledge_domain仍38公共文档/339条向量，devagent_code仍153条；正文、标量、dense/sparse向量完整行hash与前轮基线逐行相同。没有用户源码混入公共知识库。原repositories旧来源和未评分状态保留，未补造来源/历史审核。

原后端PID22936、前端PID28836未操作；`/livez`、`/readyz`及3001页面均200。readyz只验证数据库/Schema，不证明模型连通；正常8010 OpenAPI仍没有新GitHub路径，因此本轮评分并未部署进原服务。临时验收端口在各自测试结束后退出，只退出本次测试服务，不影响原服务或MemorySaver内存。

新增本报告/文档增量、源代码/测试、JSON/XML/日志、只读verify_protection.py。真实Git快照在C:/TEMP的pytest临时目录，由pytest正常保留/轮换，不放入业务库或公共知识；部分早轮目录已被pytest既有保留策略轮换，JSON仍保留完整Commit/树/采样hash/证据。没有清理用户原仓库、实习原件、必要快照或审计记录。测试夹具全部事务回滚，无永久测试账号/Report；没有提交或推送Git。

开始缓存基线22项；结束发现1项新建contracts字节码及1项改写repo_errors字节码，核对明确项目路径、无链接祖先、独占打开后仅删除这两项，源码及其他旧缓存保留。两个目录仍非空，未删除。初次计算路径清理命令被执行策略拦截，改为已核验的两个literal path安全完成，见[缓存记录]。

## 10. 未验证、局限与后续边界

- 正常服务未部署新代码；没有新前端或真实网页审核流程。本次没有用户授权重启，因此保持原服务。
- 本轮没有四Agent对新仓库真实执行、首次无索引处理、模型质量评估或所有任务成功保证；这些属于第三阶段或后续验收。
- 五类真实样本和受控边界证明规则可复核执行，不是对任意仓库的评分校准。模块等权、技术词信号、Python AST及有界采样存在已说明局限；包含“Programming”等文本或陌生后缀会保守返回null，不能说非技术仓库都能自动正确评分。
- C++/C#/其他非Python只保留Diff参考，不自动扩展源码白名单、索引器、编译器或测试环境；Python外部依赖和间接运行条件也没有安装或执行验证。
- 低分样本链路为真实获取→隔离SQL登记→实际TCP拒绝；原完整POST获取/登记另用Python样本通过。没有另外宣称所有五个仓库均走完POST→专业Agent→Report。
- 尚未检查独立多连接高并发、动态仓库更新/重新评分、私库、工作副本及新增官方知识来源；本次未实现这些功能。
- 已保存正式审核只针对fetched_commit；不自动更新旧记录，不代表变更后的仓库永远适用同一结论。

文档同步检查：已更新README、当前详细技术设计、公开架构摘要、开发日志、面试笔记、前置评分方案，并新增本验收报告；保留原获取阶段及中途失败事实。四Agent、主控、MemorySaver、会话、公共知识、Review→TestGen源码及数据库模型/迁移均与任务起始基线相同，没有第三阶段的无关修改。
