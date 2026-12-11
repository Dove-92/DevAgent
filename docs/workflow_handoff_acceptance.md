# review_then_test本轮结果传递验收

实施日期：2026-12-01。范围仅阶段五，沿用阶段一至四，不新增表、字段、依赖、Agent、MCP工具或组合流程。

## 原问题与修复

原固定计划虽然依次调用Review和TestGen，但分别读取用户预先填写的两份payload，下游没有读取上游findings。路由前还要求测试path/expected_behavior，无法等待Review补目标。

现在先执行并按原专业Schema校验本轮ReviewResponse。失败停止，canonical findings为空则跳过TestGen，报告明确未生成/执行测试，不伪造第二步成功。存在finding时，主控保留原编号、kind/category/severity、完整location（含patch_hash、LEFT/RIGHT和行号）、condition/evidence/suggestion，整理为下游实际使用的参考。

仅RIGHT finding进入当前新侧测试。用户未指定path且只有一个新侧路径时可补齐；多文件需明确选择，不取最新报告或第一条finding凑目标。其他finding完整留在Review结果，报告说明没有覆盖。context_commit可补测试commit，显式版本冲突在执行前澄清；没有固定版本不猜HEAD。用户显式expected_behavior完整保留，缺失时才补回归任务说明。

auto路由补充组合语义说明；其缺失字段判断只是建议，固定组合按真实Schema检查已提供材料，仅延后依赖上游的path/expected_behavior。不会因路由模型看不到嵌套材料而错误要求重复提供实际已有的Commit。

## 实际修改文件

| 文件 | 必要改动 |
| --- | --- |
| backend/core/orchestrator.py | 当前Review结果校验/目标映射；下游参数推导；空发现跳过；auto组合校验；真实输入和finding关联；保留原汇总状态规则 |
| backend/agents/contracts.py | ExecutionContext增加不序列化的upstream_review，复用既有有界参考类型；增加单独上游数据消息 |
| backend/agents/test_gen/nodes.py | 模型实际接收上游消息；生成前核对固定源码证据和显式symbol，复用既有AST聚焦 |
| backend/core/reports.py | 原输入登记允许当前组合的TestGen，保留Review嵌套输入和submitted，owner/session/processing/仓库校验继续生效 |
| tests/test_orchestrator.py | 完整专业Schema替身及结果传递、成功/partial/失败/空发现、格式错误、多路径、LEFT、Commit冲突、超限、auto用例 |
| tests/test_report_context.py | 本轮与历史参考隔离、输入登记、生成模型消息和源码不匹配停止；替换阶段四当时“组合不传递”的边界断言 |
| tests/integration/test_workflow_handoff_integration.py（新增） | 真实模型输入与结果逐项核验，PG/JWT、MCP/Docker、空发现/上游失败/下游失败、auto及TCP产物/追问 |
| README.md、docs/roadmap.md、docs/architecture.md、docs/10_technical_design.md | 同步当前能力与契约，保留标有日期的早期边界 |
| docs/development_journal.md、docs/interview_notes.md、docs/release_manifest.md、本文件（新增） | 记录过程、原理、证据及公开清单，不自动上传 |

Code Review源码、四图拓扑/Input/Response Schema、MemorySaver、历史报告选择/窗口、前端及MCP/runner实现没有重建。工作区有前几阶段未提交差异，以本任务起始文件哈希核对，不把全部git diff算作本阶段修改。

## 实际调用链与模型输入

`JWT → ReportService → Orchestrator.route → Code Review真实执行 → ReviewResponse校验 → _review_handoff → TestGenInput校验 → 当前processing报告输入登记 → TestGen读固定源码 → 模型生成 → 原静态检查/artifact → TCP MCP run_pytest → Docker → finish → 原Report保存`。

主控只读取当前step_results中的Review结果，不通过read_report找旧finding。ExecutionContext.upstream_review复用HistoricalTaskContext/ReportReference的结构与24000字符上限，但字段和模型消息独立；当前组合调用清空historical_context，上游引用指向当前request_id和code_review步骤，单项还保留finding_index。整组节选超限会失败，不能静默截掉关键证据或修改原结果。

TestGen模型实际收到三个部分：原系统规则、带当前报告ID及带index的完整finding的“本轮组合任务的上游Code Review实际结果”数据消息、本轮固定版本源码/AST/模块与expected_behavior。场景description要求注明finding编号。旧报告的引用编号不作为当前执行证据。

本轮源码必须包含该位置的实际evidence，显式symbol必须覆盖finding范围，否则在模型生成前失败。没有指定symbol、且单条证据精确一致时，复用原AST最小包含方法聚焦。未放宽源码读取、目标调用/异常静态校验、依赖、镜像、manifest、MCP所有者/Commit核验或Docker限制。

真实显式组合新Review返回1项error_handling finding：`src/itsdangerous/timed.py:127–133`，关于时间转换异常处理。录制器仅观察原模型/Agent/MCP调用，不替换输出。验收逐字段比较新Review返回项、upstream_review和TestGen模型消息中的JSON，保留完整输入输出。

生成代码实际导入本轮`src.itsdangerous.timed.TimestampSigner`，调用`TimestampSigner.unsign`，构造篡改签名和超范围时间戳，与该finding对应；场景带finding#1。它是本轮模型生成的pytest，没有手工修改以取得通过。

## Report怎样保存结果

- steps[0].response保存完整Review结果，steps[0].input保存真实审查输入。
- steps[1].input保存实际测试参数；upstream_reference关联同一Report的Review，finding_indices保留原数组编号，避免筛选后重新编号。
- steps[1].response.data保留生成场景、artifact、execution状态、退出码、JUnit计数和有界日志；产物接口继续核对owner和hash。
- 显式组合仅登记本轮input.payload.test_gen，保留code_review；auto沿用既有解析输入登记形式，payload为实际测试输入，原嵌套请求完整保留在submitted，Review实际输入另在step.input。原MCP两条分支继续适用。
- Review失败停止。无finding只保留实际Review步骤，明确跳过。测试实际执行时，两个步骤都done才是done；一个完成、另一个失败或partial则是partial。没有将测试失败直接认定为产品缺陷。

## 五个验收场景与真实结果

| 场景 | 真实结果 | 证据说明 |
| --- | --- | --- |
| 正常组合 | 通过链路验收，任务partial | 新Review找到1项，真实TestGen/MCP/Docker，7过1失败 |
| 真实结果传递 | 通过 | 对比Review原项、转换后的Input/Context和模型实际消息；检查生成的时间戳回归代码与场景编号 |
| Review无finding | 通过 | 实际提交仅删除注释的Diff，三维模型返回0项；报告done，仅Review步骤，明确跳过且无run_pytest |
| Review失败 | 通过 | 实际提交非法Diff，保留FILE_PARSE_FAILED，只有Review步骤，下游未调用 |
| TestGen部分失败 | 通过状态与保留验证 | 7过1失败仍保留Review、场景、artifact和日志，组合partial；另以真实不存在symbol验证下游失败保留已完成Review |

自然语言auto组合另有真实验收通过：路由选择review_then_test、needs_report=false，实际材料含固定context_commit，虽模型建议缺少commit/module_path，主控按真实Schema继续；新Review找到1项，Docker为6过2失败，报告partial。该次运行前78份既有Report哈希不变；显式主流程之前73份不变。没有拿旧Report内容代替新执行结果。

失败必须逐项解释：7过1失败在生成测试辅助函数中对负数调用int_to_bytes，抛struct.error，尚未进入unsign。6过2失败同样在构造过大/负数无符号整数时失败。最终TCP为7过2失败，两项均对bytes类型的signer.sep再调用encode，抛AttributeError，尚未进入目标调用。这些证明本轮结果传递及实际执行，不证明业务缺陷被复现，也不能宣称测试生成质量全部合格。

## 测试、证据与历史失败

- 最终默认离线：560 passed、43 integration deselected，两条既有依赖弃用提示，88.61秒。覆盖全部通过时done、测试失败时partial、Review失败停止、无finding跳过、畸形finding、不明目标、LEFT、版本冲突、有界参考、源码不匹配、历史隔离等。替身只用于机制测试。
- 首次真实四项：4 passed，82.36秒；独立auto真实验收：1 passed，61.21秒。
- 首次真实TCP未达到两步执行：同一PR296输入这次被模型返回0 finding，系统正确跳过，测试因期望两步而失败。保留漏检及验收失败，不补答案、不放宽断言，也不能保证temperature=0每次检出一致。
- 最终真实TCP：1 passed，89.58秒。auto自然语言进入组合，新Review1项→测试7过2失败→partial，原artifact接口成功下载真实生成代码；同session追问该组合报告第一条问题，按权限读到原Review finding和逐字证据，没有重新执行Agent。没有做网页点击验收。

本机完整证据存放忽略目录，不将真实账号身份、报告ID和原始模型消息放进公开文档：

| 路径 | 内容 |
| --- | --- |
| logs/workflow_handoff_20261201/ | 起始源码/缓存基线、离线测试、真实测试输出、服务日志及最终检查 |
| logs/workflow_handoff_live_normal_3acd72aaf4aa41169ed6911a4768d29b/ | 本轮1 finding、实际模型输入与代码、MCP/Docker7过1失败、73旧报告不变 |
| logs/workflow_handoff_live_empty_2c103eba02b64525bc2fc50af3e2ad31/ | 真实三维零finding、跳过测试 |
| logs/workflow_handoff_live_review_failed_76c500601dfe418aad528f17df8a6e36/ | 非法Diff上游失败停止 |
| logs/workflow_handoff_live_test_target_missing_0323332b0c57428a8be3e2650e7d917c/ | 新Review保留，下游真实SYMBOL_NOT_FOUND |
| logs/workflow_handoff_live_normal_auto_71f1cad2b09a42909db5ee7de55b2ca1/ | 实际auto路由、新finding和6过2失败、78旧报告不变 |
| logs/workflow_handoff_tcp_2fed403207d54679b921003d3ab132f5/ | 首次TCP模型零发现，未达到正常两步执行，保留验收失败 |
| logs/workflow_handoff_tcp_6f4828ddf3c14f13812f9f93cdd0c973/ | 最终TCP自然语言组合、7过2失败、产物下载和同报告finding追问通过 |

## 复现、边界与收尾

使用现有项目Python环境：

```powershell
python -B -s -m pytest -q -rs -p no:cacheprovider
python -B -s -m pytest -q -s -p no:cacheprovider -m integration tests/integration/test_workflow_handoff_integration.py
```

真实集成需要现有有效账号、已登记itsdangerous固定Git源码、原PR296 Diff、PG、已配置模型、更新后的后端/TCP MCP和原固定Docker镜像。会保存本轮Report及artifact；不清库、不造历史结果、无依赖安装或迁移。

没有新增通用Planner、多目标测试循环、自动修复或保证检出/生成质量。不同文件需选一个测试目标，未选finding原样保留。真实全部测试通过分支有离线契约验证，本阶段尚未拿到一次全部通过的真实组合样本；不能把两次真实partial写成done。QA/Bug链路与网页功能未重跑；阶段一至四无无关修改。

最终范围检查：起始基线中只有本节列出的13个既有文件改变，其他148份源码/测试/前端/文档/配置文件哈希不变；另新增本节列出的集成测试和验收文档。原MemorySaver、前端会话、Code Review源码、其他三个专业Agent源码、MCP、runner、数据库模型与真实配置保持原状。后端/livez、/readyz与前端访问均200，最终81份报告、0份processing；本轮只为加载新代码在空闲时重启了DevAgent后端，不重建共享服务。

缓存检查：起始23个pyc，只有contracts.cpython-311.pyc被本任务重建。删除前核对项目绝对路径、非链接、哈希差异、运行中后端的-B参数和文件独占打开，只删除这一份重建字节码；最终其余22份原缓存未变，保留原缓存目录，未删除源码、依赖、模型或业务数据。记录在logs/workflow_handoff_20261201/closeout.json。

文档同步检查：README、roadmap、architecture、详细技术设计、开发日志、面试笔记、发布清单和本报告均已按职责更新；此前阶段验收结论保留。没有git add/commit/push或修改共享服务配置。范围与服务最终检查同见本机收尾记录。
