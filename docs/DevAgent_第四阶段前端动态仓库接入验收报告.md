# DevAgent 第四阶段前端动态仓库接入验收报告

日期：2026-12-04。依据：AGENTS、修订产品基线、第二/三阶段实际实现和用户本轮补充决定。范围：前端动态GitHub接入、审核展示、任务/仓库会话衔接；平台公共目录只提交待确认后端方案。

## 1. 完成状态

**已实现并真实验证**：TaskView公开GitHub输入和获取、真实审核与固定Commit、低分/缺证阻止提交、中高分提示与继续任务；原专业表单、Report/SSE、报告追问/刷新、仓库切换与会话关联、双用户权限及退出保护。

**未实施**：真正跨用户的平台公共代码仓库目录。现有GET /repositories仅当前owner，用户明确选择先提交最小后端方案，本轮不得改权限。方案已可审阅：[平台公共仓库目录最小后端方案（待确认）]。不是把自有列表改名充数，也没有将用户动态仓库发布到公共目录。因此第四阶段不能判为含公共目录的所有要求全量完成。

最终前端 **21通过、0失败、0跳过**，含原14项和新增7项；vue-tsc及生产构建通过，有既有第三方注释/大包警告。正常网页真实产生 **6份任务/追问Report，全部done**，其中TestGen Docker **9通过/0失败/0错误/0跳过**。这些不是回答准确率或所有模型任务保证。

## 2. 服务与部署

本轮开始和结束均为127.0.0.1:8010 PID26724、127.0.0.1:3001 PID28836；未重启后端、前端或基础设施。前端原Vite自动加载本轮代码，生产构建用于验证，不代替正常服务。

[health.json]：/livez=200/alive，/readyz=200/ready、database/schema=true，前端HTML200。readyz中模型连通仍是not_checked；真实业务执行另外证明本轮模型及工具可用，不以健康200代替Agent成功。

## 3. 实际修改文件

任务开始记录源码/hash及17项Python缓存；相对本轮基线有7个已有前端源/测试文件变化，新增4个，共11个（不是累计Git diff）。[范围/缓存核对]。

| 文件 | 具体变化与原因 |
| --- | --- |
| frontend/src/api/tasks.ts | 原tasksApi增加GithubIntake及审核/模块类型，POST source_url/可选alias、GET自有intake；获取超时150秒；不发送owner、审核分数或元数据 |
| frontend/src/components/RepositoryAssessment.vue（新增） | 复用Element Plus/原页面样式，显示来源/Commit/方向/栈、四维/权重/依据、整体分数、充分性、缺失、模块四Agent支持、原task_scope和证据；文件明细折叠，未改评分 |
| frontend/src/utils/repository.mjs、repository.d.mts（新增） | UI准入状态及从实际Report取唯一repo；public metadata缺失/矛盾时待补证，旧空metadata保留流程，不猜测仓库或重算分数 |
| frontend/src/views/TaskView.vue | 增量地址/别名/获取入口，保留已有自有仓库下拉框和所有任务材料；显示加载/失败/重试，读取原详情；成功选定实际repo和fetched_commit；切换清材料并关联新session；防止过期或卸载后响应恢复另一账号会话 |
| frontend/src/utils/session.mjs、session.d.mts、frontend/src/stores/session.ts | 原账号UUID键不变，旁存session→repo关联；同仓库复用，切换/解除绑定或主动新建换UUID；已鉴权报告restore其原关联 |
| frontend/src/views/ReportView.vue | 保留原恢复控制器/SSE/结果组件；onReport恢复实际repo，追问显式repo_id+原session_id，报告新建会话保留仓库选择；不从当前下拉框猜报告对象 |
| frontend/tests/session.test.mjs | 新增切仓库/刷新/旧会话安全绑定/报告恢复和新建关联验证，原断言保留 |
| frontend/tests/repository.test.mjs（新增） | 后端等级/准入、null/部分证据、旧记录、异常元数据、实际报告唯一仓库/冲突验证 |

README、frontend/README、10_technical_design、architecture、development_journal、interview_notes按职责增量同步；新增本报告、待确认方案及独立验收资料。没有修改四Agent、主控、MemorySaver、Report后端、评分、MCP、DB模型/迁移、真实配置或依赖。末尾范围指纹进一步核对。

## 4. 页面及API调用链

```text
TaskView / 当前登录账号
 → 已有授权仓库：GET /api/v1/repositories（原owner语义）
 → 选择已有记录：GET /api/v1/repositories/{id}/intake
 → 新地址：POST /api/v1/repositories/github {source_url, alias?}
   → 既有JWT/active → 后端Git HTTPS → 固定Commit/事实/评分 → 当前owner登记
 → RepositoryAssessment展示返回原值
 → 允许时沿原payload + repo_id + 关联session_id
 → POST /api/v1/unified/chat
 → 原Report页面 GET + Bearer SSE → 原结果组件
 → 已鉴权Report继续提问：原session_id + 实际repo_id
```

浏览器不clone、下载源码或访问GitHub API；没有新增获取任务队列/进度接口。界面只显示真实“正在获取并审核”，没有虚构百分比。校验422说明根地址格式/别名；其他拒绝保留服务端原因，409提醒核对已有条目。超时/断网提醒先核对列表，不能把未收到响应当后台未登记。旧列表300条上限等后端能力未改变。

## 5. 审核展示与真实样本

[原始来源及审核响应收据]保留实际metadata及完整证据。前端只显示后端scope-v1结果，固定权重作为标签，不重新算S或决定级别。

| 来源完整URL | 实际Commit | 后端结果 | 实际页面行为 |
| --- | --- | --- | --- |
| https://github.com/pallets/itsdangerous | 672971d66a2ef9f85151e53283113f33d642dabd | D80/T55/P100/A50，70.25/high/sufficient | 允许；显示高分及工具边界；A、B独立接入 |
| https://github.com/RobertHardyRss/Cheesey-Poems | 68d362064086b3c7a8efa535ec0fd906247262bb | D/T/P/A均0，0/low/sufficient | 友好拒绝，任务按钮禁用，审核记录仍可看；真实POST403 |
| https://github.com/octocat/Hello-World | 7fd1a60b01f91b314f59955a4e4d4e80d8edf11d | null/null/insufficient | 显示未取得实际实现源码的缺失项，不显示虚构分数/四维，任务禁用 |
| https://github.com/microsoft/SEAL | 61cc4c779e4fac2ef13f8d3daab716298d345e2e | D100/T40/P75/A12.5，58.125/medium/sufficient | 显示相关模块、部分专业/通用模型能力准确性限制；README问答真实done，不整体阻断 |

高分实际展开两个模块，Python源码方向和Shell模块不同Agent能力单列，证据有实际path/hash。原task_scope及模块限制中仍有采集时“QA需ready”旧文字：本轮不改后端历史审核，页面注明是采集时记录、当前动态源码可直读，执行结果以Report为准。未逐一验证所有模块、证据摘录或所有语言的执行能力。

非法地址https://example.com/owner/repo实际422；合法格式但无法获取的https://github.com/DevAgentAcceptance/nonexistent-phase4-20261204实际502，明确匿名获取失败及可能原因，允许重试。不能仅凭该错误确定它到底不存在、私有还是网络原因，没有补造原因。

## 6. 会话与仓库关联

保留原session工具、按账号隔离键和服务器thread映射；增量存每个会话对应repo。主动切仓库（包含解除绑定）意味着新会话，避免服务端历史混用；同仓库/刷新/同报告追问保持原UUID。原浏览器旧session没有repo关联时首次绑定新仓库会新开，打开已鉴权旧Report可按实际输入恢复其原UUID，不删除旧Checkpoint/报告。

实际保存数据：

| Report | 仓库 | session_id与结果 |
| --- | --- | --- |
| c6fcd8f9-1fb6-4628-bcac-53717935cfcd，首次QA | A high | 8b9172c9-fe11-4eaa-9065-e76adadf2f20，done |
| 23e24133-b63c-43d2-94d0-4fd0958bf200，刷新报告后追问 | A high | 同上，done |
| 718922db-be43-40d5-bf79-b1ffee99b70f，中分README问答 | A SEAL | 590145c2-ed04-4a6d-b402-8fd4c5ec1a8d，done，未混入Python对话 |
| c3efd599-90fc-4ba9-896f-67f4c45f0082，切回high刷新后提问 | A high | 3c5a7464-3f72-4c56-b3aa-2716cd1b5c96，done；切换时旧材料实际清空 |
| 68afcb0d-6627-47e5-970a-27abf11992eb，主动新建后TestGen | A high | 9b654f47-9b6e-4b99-920e-9528abcadaf8，done，9通过 |
| 4dbe105e-d114-4e18-8789-075e4d0baf25，追问测试执行结果 | A high | 同上，done；明确引用原报告9/0且未重跑 |

所有任务均由网页按钮提交，repo_id与实际报告input一致。TestGen使用fetched_commit，未挪用indexed_commit；全部新增仓库仍not_indexed/indexed_commit=NULL。线程映射源码未改，本轮不从接口枚举内存Checkpoint，不宣称重新恢复重启前消息。

迟到响应边界也真实验证：A发起获取accept_phase4_late后退出，B登录仍只见自己条目；日志显示A请求在B登录后才201，注册归属仍A。前端卸载检查防止旧回调按新的auth.username恢复A仓库，详情序号防止快速切换的旧返回覆盖新选择。后端权限仍是最终边界。

## 7. 真实浏览器与权限验收

逐步操作、页面实际文本及定位器失败记录见[浏览器记录]。

| 原验收项 | 结果 |
| --- | --- |
| 1 已有平台公共仓库展示 | **未完成**，缺独立公共目录/只读共享授权，已交方案待确认；已有自有仓库选择通过 |
| 2 输入GitHub地址；3 接入及Commit；4 非法/获取失败提示 | **通过真实网页** |
| 5 低分拒绝；6 中分部分支持；7 高分任务；8 缺证待补充 | **通过真实网页**，pending未产生任务Report；另低分真实TCP403 |
| 9 四维、依据及模块能力 | **通过所列样本的摘要/模块展开**，不承诺全仓库/所有证据逐条审计 |
| 10 切仓库上下文隔离；11 连续/Report追问/刷新 | **通过真实网页+保存UUID核对** |
| 12 原有公共仓库任务流程 | **未验证/公共功能未实施**；旧自有/空metadata分支离线覆盖，未在原用户本地仓库另跑网页任务 |
| 13 SSE及报告 | **通过真实执行进度、终态、暂停/手动刷新、不重提**；未人为断网验自动重连 |
| 14 退出后的数据访问 | **通过真实网页及双用户TCP** |

双用户正常TCP补充：[live_permissions.json]，11个实际请求检查（不计登录）。同Commit两个不同repo_id：各自源码GET200，互读404；A报告/测试产物A200、B404；B提交A仓库任务404，低分任务403，匿名列表401。使用正常密码登录/JWT，没有在客户端伪造user_id或替换可信上下文。

浏览器控制台error/warn分轮抽查为空；错误HTTP按实际预期保留。跨用户Report的两个并发恢复入口存在旧提示竞争：SSE404先返回时只显示“实时连接失败（404）”，下方仍是“任务已提交…”占位；没有内容泄露，但提示不够友好，本轮未扩改恢复控制器。

## 8. 前端检查与后端数据保护

- `npm test`：[日志]，21通过，0失败/跳过；含原会话/恢复/SSE14项、新仓库/关联7项，未删除测试或降低断言。
- `npm run build`：[日志]，先vue-tsc类型检查再Vite构建均通过。保留@vueuse纯注释提示与Element Plus等主包约1.04MB的>500KB警告，没有为了消警告扩改打包配置。
- 未单独配置ESLint；没有新增依赖。没有重跑完整Python676项、全部integration、四Agent/组合后端全验收；后端源码无变化，本轮真实QA/TestGen/对话链路另验，不拿上一阶段统计冒充本轮。
- [data_after.json]：本轮前3用户、6仓库、151报告完整行hash均不变，38 knowledge_sources不变，Schema校验和不变。新增2验收用户、6仓库、6报告，现为5用户/12仓库/157报告；没有覆盖旧记录。
- [vector_protection.json]：knowledge_domain仍38公共文档/339向量，devagent_code153，含dense/sparse的完整行hash与原已核验基线相同。没有公共导入、用户源码向量化、Collection或数据重建。

## 9. 未完成、限制与副作用

1. 真正平台公共目录及公共只读任务授权需按待确认方案另获批准，当前没有实施；GET /repositories不变，无隐式公开条目。
2. 自动网络断开/重连、150秒超时、快速连续详情返回顺序没有逐种真实故障注入；现有恢复单测与序号/卸载保护不冒充全部真实故障通过。实际暂停/刷新与跨用户迟到获取已验。
3. 本轮没有原用户旧本地仓库、全部四Agent及review_then_test网页重跑，没有私有授权、公共工作副本、编辑/保存/导出或队列。
4. scope-v1权重标签是确认规则，评分由后端返回；不代表能力正确率。原历史task_scope文字存在旧限制，上文已如实保留说明。
5. 新增管理员/验收辅助脚本live_support.py只建本轮账号及读取/核验记录，不是产品接口；随机临时密码不落台账，未改旧密码/权限。六条接入均是当前验收用户自有只读快照（含迟到请求一条），非平台公开条目。
6. 新增1组本轮TestGen产物/执行证据，保留在新Report UUID目录，不覆盖旧产物。`frontend/dist`由原构建命令更新，是构建产物；运行的是原Vite。新增docs本阶段基线、原始业务JSON、保护/权限回执、日志摘录及测试日志，没有清理业务数据或提交/推送Git。
7. Python以-B运行；起始17缓存，终态仍17且hash一致，本轮无新增/重写，无缓存删除。源代码、依赖及正在运行服务均保留。

文档同步检查：README、frontend/README、详细技术设计、公开架构、开发日志和面试笔记已增量更新；新增本验收报告、真实浏览器记录和公共目录待确认方案。历史评分/部署报告及失败保留，没有把阶段方案写成已实现后端能力。
