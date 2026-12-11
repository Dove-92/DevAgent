# PR296 漏检专项记录

日期：2026-11-19。承接 [V1.0 批量收尾](v1_0_closeout.md)，保留其历史失败结果。本轮只修本地工作区，不暂存、提交或推送；此前未提交修改继续保留。

## 1. 已核实的链路和原因

冻结样本为 pallets/itsdangerous PR296，patch SHA-256 为 `5b58db2921d48a5b67bb221ce0e3abb7c1725d5b881c5b197296e68a4cf2be43`，对应新侧 Commit `177196d3a5c7ad37b8ccbd0f88445aced07f1ca0`。没有改题、补答案或使用后续修复版本代替。

`parse_diff_node → load_context_node → run_three_dimensions_node → validate_findings_node → aggregate_node` 原来只产生带 L/R 行号的三个文件Diff。`repo_id` 仅给警告，不读源码。三个维度共用这份上下文和结构化Schema，区别是各自检查重点/category；模型工厂按原Settings调用deepseek-v4-flash，temperature=0、max_tokens=2048、thinking disabled。

变更在 `src/itsdangerous/timed.py:127–133` 包装 `self.timestamp_to_datetime(ts_int)`，只捕获 ValueError/OSError。真正调用 `datetime.fromtimestamp(ts, tz=timezone.utc)` 的实现位于同一Commit的39–47行，两个stdlib导入在4、5行，均不在Diff中。缺陷跨越了Diff边界：需要理解被调方法和平台相关异常行为。已有PR299修复Diff独立加入OverflowError和32位说明，支持已知缺陷判断；本轮没有在32位环境重新复现。

历史两个任务只保留了三维解析后的空Finding和done；当时没有完整provider原始消息，不能事后补造。本轮重新调用并捕获完整System/Human消息、实际工具Schema、原始tool_calls、解析结果和校验前后结果。

没有发现解析器遗漏代码、48KiB静默截断或后处理吞掉目标Finding。本轮三个对照的原始响应均以tool_calls正常结束，未到输出长度上限、无解析错误；Diff-only原始参数就是空findings。校验仍会拒绝非本维度、错误hash、越界/非变更行及不匹配证据。

## 2. 相同Prompt/参数的真实对照

以下三组保持原Prompt和模型设置相同，仅追加同Commit源码；没有把OverflowError答案、Issue正文或后续修复放进输入。引用位置仍受原Diff校验。耗时有API/缓存影响，不能当作算法加速。

| 输入 | defects | security | style | 总结果/墙钟 |
| --- | --- | --- | --- | --- |
| 原Diff-only | 原始及校验后均0 | 0 | 0 | done，12.253秒，复现漏检 |
| Diff + 被调方法39–47行及stdlib导入 | 1项OverflowError遗漏，保留 | 0 | 1项注释建议 | done，2.328秒 |
| 再加所在unsign函数78–163行 | 2项：OverflowError与一项诊断信息偏好 | 原始1项异常处理，分类越界被拒绝 | 1项注释建议 | partial，3.561秒；额外上下文没有带来更干净结果 |

对应三维input_tokens为A：1807/1796/1818，B：2086/2075/2097，C：2955/2944/2966；最大单维输出638 tokens，均远低于2048输出预算。

反证也保留：额外手工塞入不相关get_timestamp源码时，旧Prompt生成了一项诊断信息偏好误判和注释建议；最终Prompt下再做这类**绕过生产选择器的诊断注入**，模型又自行猜到OverflowError并给出低价值注释建议。因此不能把“缺少源码”证明成唯一原因，也不能把temperature=0当作推理结果稳定保证。真实的信息缺口与模型推理/分类不稳定同时存在。生产实现不会接收任意补充片段，也不会选择该无关方法。

采用的最小方案是只补同文件一层被调方法，不加完整caller，不递归查仓库。通用Prompt另明确：诊断消息偏好不是功能缺陷，注释省略细节不等于与源码事实矛盾；没有PR号、异常名称或样本专用规则。

## 3. 经用户确认的契约与实现

用户明确批准新增**显式可选** `context_commit`。默认不传时，旧Diff-only路径、警告和不读取仓库的行为保留；仅提供repo_id也不会自动启用。base/head审查仍未实现。

```json
{
  "repo_id": "<已登记仓库UUID>",
  "patch": "<原始Git Diff>",
  "context_commit": "<与当前干净HEAD一致的完整SHA>"
}
```

它可以作为现有统一任务接口的payload字段；身份继续来自JWT/可信ExecutionContext，不能由LLM决定。CLI示意：

```text
python -s -m scripts.review_diff --patch <patch路径> --repo-id <仓库UUID> --user-id <本地可信Owner UUID> --context-commit <SHA>
```

这里的Owner是业务仓库所有者UUID，不是数据库管理员；CLI是可信本机入口，HTTP仍从JWT取得身份，不接收user_id覆盖。

| 文件/函数 | 具体改动 |
| --- | --- |
| code_review/state.py:ReviewInput、ReviewResult | 增加可选context_commit及context_sources；后者是参考源码集合，Finding.location继续为DiffSourceRef，不伪装成逐条模型引用或运行证据 |
| code_review/context.py:direct_callee_ranges | 标准库AST解析，不执行源码；只选新增行直接调用、无歧义的模块函数或同类self/cls方法及所用导入；未知接收者、递归、参数遮蔽、重名定义不猜测解析 |
| context.py:prepare_source_context | 复用RepositoryCatalog.locked的用户归属、GitRepository路径白名单/干净HEAD/blob读取；新侧所有可见行须匹配被处理文件的固定Commit，否则模型调用前失败 |
| nodes.py:load_review_context_node | 原有Diff构造器不重写；显式模式追加选中的真实块，HTTP复用verify_sources→MCP read_file核对路径、Commit、行号和hash |
| graph.py:build_review_graph/run_review | 原load_context节点接入可选读取，原三维gather、重试、校验、去重和汇总不变 |
| prompts.py | 明确参考源码不扩大独立审查范围，最终Finding仍从Diff摘录；进一步区分诊断偏好和真实错误 |
| scripts/review_diff.py | 原CLI增加显式参数，缺仓库/用户即拒绝，不推断账号 |
| TaskView.vue、ReportResult.vue | 默认关闭的复选框、Commit输入与校验；参考源码通过现有受保护source接口查看，单独展示而不混用Diff行号 |

限制：最多处理4个变更Python文件，4个直接被调函数、8个源码块、12KiB源码内容；每函数最多80行，整体仍48KiB。省略的是完整可选块并给warning，Diff仍不截断。选择器可读取这些变更文件的固定blob用于AST，最多沿用每文件1MiB的既有限制；发往模型的不是完整文件。删除侧、跨文件导入、动态派发、完整调用图和任意源码补充不在范围内。无需建立向量索引，不更改仓库index_status。

## 4. 最终真实验收

使用**最终生产Graph**、真实DeepSeek、真实应用账号连接PostgreSQL、真实Git blob、原官方MCP Client/Server与鉴权。MCP使用进程内ASGI传输，没有替换工具结果；不是TCP部署或浏览器点击验收。记录包装器只捕获provider输出，再把原解析结果交还节点，没有补写答案。

| 样本 | 三维结果（缺陷/安全/规范） | 核验 |
| --- | --- | --- |
| 原PR296 + 显式context_commit | 1 / 0 / 0，done，15.500秒 | 唯一Finding为medium/error_handling，真实指出OverflowError未被ValueError/OSError捕获；RIGHT127–133、逐字证据和原patch_hash通过校验；3处参考源码经MCP核对 |
| 原人工SQL注入Diff，默认模式 | 0 / 1 / 0，done，1.660秒 | critical/sql_injection，app/users.py RIGHT2，证据/hash正确；没有执行危险SQL |
| 冻结PR299修复Diff，默认模式 | 0 / 0 / 0，done，0.923秒 | 本轮没有明显误报；没有把此控制当成完整precision数据 |
| 人工构造的正常sign时间戳Diff，新侧严格匹配同固定Commit | 0 / 0 / 0，done，13.460秒 | 真实上下文模式仅选择get_timestamp和time导入，不包含无关timestamp_to_datetime；两处源码经MCP核验。该Diff是人工负例，不是上游PR |

PR296最终三维input_tokens为2454/2443/2480，结束原因均tool_calls，输出为360/34/34 tokens；额外token来自有界源码、来源元数据和通用Prompt。仍是每任务3个并发模型请求，没有额外“判官”模型。最终单条条件对平台异常方向正确，但year范围与具体异常类型的举例仍应人工复核，不能由检出一项推出每句解释完全精确。

真实权限负例：外部用户返回REPOSITORY_NOT_FOUND，错误HEAD返回REPOSITORY_CHANGED；两者都在模型前拒绝。应用数据库users/repositories/reports计数前后均1/1/31，本轮不创建业务报告，只把独立审查结果保存为本机证据。没有修改153条向量、Schema、权限、配置、模型或其他三个Agent。

## 5. 测试和证据

```text
python -X utf8 -B -s logs/v1_regression.py -q tests/test_review_context.py tests/test_code_review.py tests/test_diff_parser.py tests/test_v1_quality.py tests/test_agent_contracts.py tests/test_orchestrator.py tests/test_agent_error_logging.py --junitxml=logs/pr296_targeted_final_20261119.xml
node --test tests/*.test.mjs
node node_modules/vue-tsc/bin/vue-tsc.js --noEmit
node node_modules/vite/bin/vite.js build --outDir ../logs/pr296_frontend_dist_20261119
```

离线172 passed、0失败/跳过，7.29秒：新增上下文20项，原Code Review20项、Diff23项、V1质量21项、公共契约54项、主控12项、异常日志22项。含模型替身的离线测试不当成真实模型成功。此前一项新增测试把调用行93写成94，已修测试数据，原失败XML保留，没有放宽校验。

前端11项通过，类型检查通过，生产构建1792模块/8.28秒；VueUse注释和既有包体积警告保留。7个相关Python文件compile通过，git diff --check通过。没有重复全套历史测试、重索引或真实模型评测集。

原始证据仅本机忽略目录：`logs/pr296_context_experiment_20261119/`、`pr296_irrelevant_control_20261119/`及`pr296_irrelevant_control_final_20261119/`保存对照原始输入输出；`pr296_fixed_acceptance_20261119/`和`pr296_benign_acceptance_20261119/`保存生产Graph结果及MCP回执；另有权限负例、测试XML、构建产物和受保护文件哈希。39份冻结/配置/其他Agent文件前后哈希一致。本次没有加载BGE/Reranker。

## 6. 验收建议

**PR296在经确认的显式上下文模式下真实检出，建议通过本项专项验收，进入V1.0发布复核。** 默认Diff-only仍有信息边界，不能宣称同一原输入已保证检出，更不能承诺普遍无漏检、无误报。源码外发范围增加但需显式开启，权限、Commit、字节及读取范围均受控；不增加GPU占用、基础设施或依赖。

新增复选框与参考源码展示已做类型/构建验证，尚未做本轮真实网页点击。没有重新做32位缺陷执行、全库压力或全部模型效果评测。最终是否提交/发布由维护者检查工作区后决定。

## 7. 文档同步验收（2026-11-20）

- [x] `AGENTS.md` 已增量固化阶段文档同步职责和结束前检查，不覆盖原开发约定。
- [x] `development_journal.md` 第52节保留排查、三组对照、反证、修复及遗留问题；没有重复追加命令流水。
- [x] `10_technical_design.md` 的PR296增量节及公开 `architecture.md` 已反映可选 `context_commit`、范围限制、来源核验及默认Diff-only边界。
- [x] `interview_notes.md` 已沉淀真实对照、最小上下文和两类引用的区别，没有将小样本命中写成通用准确率。
- [x] `README.md` 已说明新选项和实际能力边界；发布清单已记录待审文件。
- [x] 本报告保留原始测试成绩、证据位置与未验收项；批量收尾报告中的历史漏检没有改写为成功。

本次按现有代码和记录完成同步复核；已一致的文档不重复改写，没有重新执行模型或业务验收，也不产生新的测试成绩。未执行Git暂存、提交或推送。

## 8. 正式收尾补齐与新对照（2026-11-20）

本节发生在上面的文档规范核对之后，另执行了代码补齐、测试及真实验收，不沿用旧成绩冒充新执行。

### 本次增量

已有双模式、context_commit、前端开关和MCP来源校验全部复用。仅补充 `context.py:direct_callee_ranges` 的 `SOURCE_CONTEXT_UNRESOLVED` 提示，以及 `nodes.py:load_review_context_node` 的空上下文处理：没有真实块时保持“仅Diff”范围文字并返回 `SOURCE_CONTEXT_EMPTY`。查不到定义不编造实现；权限、Commit、文件读取、MCP来源核验失败仍在模型前失败。增加8项离线覆盖，补齐本次要求中的缺参、无效SHA、不可读/不存在文件、语法、路径越权和MCP失败边界。

只传repo_id、没有context_commit合法地保持旧Diff-only；传context_commit但缺repo_id则拒绝。指定SHA必须等于该登记仓库的干净HEAD，因此全零不存在SHA及其他非HEAD提交均被拦截；本实现不解析任意历史版本、不联网获取Commit。

### 本次真实结果

| 输入 | 缺陷/安全/规范 | 总耗时 | 结论 |
| --- | --- | --- | --- |
| 原PR296 Diff-only | 0/0/0 | 13.633秒 | 本轮仍漏检，兼容原模式，不偷读源码 |
| 相同PR296 + context_commit | 1/0/0 | 6.867秒 | 唯一medium/error_handling指出OverflowError未捕获，RIGHT127–133；三处来源39–47、4、5行及hash核对通过 |
| 原人工SQL注入Diff | 0/1/0 | 1.848秒 | critical/sql_injection，RIGHT2证据正确，没有执行SQL |
| 原人工正常sign变更 + context_commit | 0/0/0 | 135.034秒 | 最终无明显误报；defects首次120秒超时，原单维策略重试后完成，另外两维保留 |

后一个案例首次未得到provider原始响应，只有客户端/节点TimeoutError和重试日志；不伪造一份原始错误响应，也未进一步查明延迟发生在远端还是传输/本地调度。成功结果的attempts为defects=2，其余为1，慢请求是实际限制而非隐藏重跑。

人工核对了模型实际得到的完整消息、选中源码和官方MCP回执；没有加入缺陷标准答案。两个模式均使用当前相同Prompt及Settings。PR296三维input_tokens从1882/1871/1908变为2454/2443/2480，即各增加572，合计1716；输出分别34/34/34与371/34/34，均正常tool_calls结束且无解析错误/length截断。字节预算不变，没有额外判官模型或本地模型加载。耗时有缓存/网络影响，不能用两次墙钟宣称加速。

所有调用仍为真实DeepSeek和生产Graph。源码模式使用真实应用账号PG、Git及原MCP鉴权/协议，传输为ASGI，不是网页点击或真实TCP部署测试。PG计数核对为users=1/repositories=1/reports=31，登记状态ready、固定Commit正确；本轮没有新增业务报告或任何Milvus访问/写入。

### 本次自动化与保护检查

```text
python -X utf8 -B -s logs/v1_regression.py -q tests/test_review_context.py tests/test_code_review.py tests/test_diff_parser.py tests/test_v1_quality.py tests/test_agent_contracts.py tests/test_orchestrator.py tests/test_agent_error_logging.py --junitxml=logs/pr296_20261120_final/targeted_final.xml
node --test tests/*.test.mjs
node node_modules/vue-tsc/bin/vue-tsc.js --noEmit
node node_modules/vite/bin/vite.js build --outDir ../logs/pr296_20261120_final/frontend_dist
```

- 最终180 passed、0失败/跳过，14.58秒；上下文28项、原Code Review20项，其余为Diff、公共契约、主控、V1质量与日志回归。离线替身不计为模型成功。
- 前端11 passed，类型检查通过；1792模块生产构建成功，31.34秒；原VueUse注释及大包警告保留。
- 相关Python语法、差异空白和文档链接检查通过；39份配置/其他Agent/冻结文件哈希未变，原源码快照干净。
- 新证据独立放在 `logs/pr296_20261120_final/`：两个模式的消息/原始输出/结构化结果、MCP回执、超时堆栈、最终核验JSON、测试XML和构建产物。首次验收辅助脚本因放入子目录后根路径计算错误而未启动，修复辅助路径并另存重试日志，没有覆盖失败记录；那次尚未调用模型。

### 文档与验收结论

AGENTS已固化规则，检查后未重复添加；README补使用步骤及失败提示，10设计/开发日志/面试笔记/v1收尾报告和本节按职责增量更新。公开架构与发布清单已核对，不新增公开文件或基础设施；既有历史结论保留。

建议通过**显式源码上下文模式**的PR296专项，进入V1受控演示/发布复核；不能宣称默认Diff-only已不再漏检。尚未进行本次真实网页点击、32位复现或大规模准确率/压力验收；模型推理和建议仍需人工复核，真实API超时风险已如实记录。未暂存、提交或推送，任务开始前的本地修改保留。
