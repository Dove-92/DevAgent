# DevAgent 平台公共仓库目录与只读权限验收报告

日期：2026-12-04。按已批准最小后端方案及后续受控重启授权实施。**已实现并部署公共只读目录；正常白名单保持空，等待管理员明确提供发布UUID。没有自动公开任何已有仓库。**

## 1. 实际完成与边界

- GET /repositories继续当前owner查询，原返回语义不变；新增独立GET /repositories/public及/public/{repo_id}，要求真实登录、active。
- Settings新增默认空public_repository_ids，.env.example示例[]，不新增数据库/字段/Collection。真实.env未写入发布配置；不能通过客户端请求发布。
- Catalog明确保留owner管理locked与公共只读read_locked；只读会话没有连接/状态写入口。Report两个仓库校验点及源码调用统一读取可信当前白名单，不改变Report结构/Session/身份。
- 公共仅共享原始源码及必要索引的读取，生成结果仍属于实际执行用户。源码、报告、Session与产物的权限边界分别校验，不切换成仓库owner身份。
- 实际双用户TCP、PostgreSQL、浏览器及撤销验证通过；新公共合成源码经真实TestGen/MCP/Docker **7通过**，原自有多用户权限集成含两次真实Docker **各3通过**。
- 最终离线Python **680通过、0失败/跳过、51 integration取消选择**；另原权限真实integration **1通过**。前端 **21通过**，vue-tsc/构建通过，既有警告保留。

未新增发布管理网页、在线热更新、管理员账户体系、工作副本、源码修改/成果保存、私库授权或调度系统；不改变四Agent职责/模型/任务策略、评分、MemorySaver和协作机制。

## 2. 正常部署与隔离验收区分

用户明确接受本次MemorySaver进程内Checkpoint丢失后，重启前再次查询processing=0、8010 Established连接=0；子进程只有conhost，无执行任务。[restart_guard]、[restart]。

正常后端26724→**14488**，使用原uvicorn backend.main:app/127.0.0.1:8010/单worker命令加载；3001 **PID28836未重启**，基础设施未重启。健康、就绪及前端200。正常真实双用户GET公共目录都为items=[]，各自源码200、他人和未发布测试公共源码404，证据见[closeout]。readyz只验数据库/Schema，不代替模型验证。

发布/撤销正向验收专用8011，加载同一真实应用并挂载当前构建前端，真实数据库/密码JWT/工具/模型；仅子进程配置含**本轮新建合成仓库UUID**。不是ASGI进程内替身，也不把8011正向成绩说成正常8010已发布业务仓库。测试进程19904发布→任务终态且无连接后35320空白名单重载→验收结束仅停止35320。正常14488/28836持续运行。

最初含父进程环境赋值的隔离启动命令被自动审批以“blocked by policy”拒绝，未执行，返回没有说明更具体的原因；随后改为start_isolated.py仅传验收子进程env，父环境/真实.env不变。重启与服务回执都保留，没有取消权限或安全校验。

## 3. 白名单与撤销语义

PUBLIC_REPOSITORY_IDS为UUID JSON数组，默认[]。只有部署侧可信配置可发布现有repositories行；不按来源URL、同Commit或public=true客户端字段认定公共。管理员应先核对许可证、实际版本、目录安全和可用能力，再提供明确UUID；本轮未替管理员选业务仓库。

配置来自进程Settings，**需要重新加载才能生效，不是热更新**。撤销时移除UUID并受控重新加载；生效后每次列表、详情、Report准入与Catalog读取重新构建授权，没有已授权ID结果缓存。对同一Catalog对象实际SQL测试也证明：Settings从含测试UUID变为空后，下次read_locked拒绝，[live_catalog_recheck]。配置文件未被服务加载前不能宣称已撤销；已经读取到的在途上下文不承诺瞬间销毁。

撤销公共关系不会取消原owner权限，也不会删除消费者自己的报告/产物；消费者后续绑定撤销仓库的新任务仍拒绝。没有提供普通用户写原目录、登记为他人、更新索引或删除向量的入口。

## 4. 权限调用链

```text
JWT → 原report_user/get_current_user → 当前用户存在且active
 ├─ GET /repositories：原owner SQL（保持）
 ├─ GET /repositories/public[/{id}]：可信白名单 ∩ 实际行 ∩ active，只读摘要/详情
 └─ 任务入口 → ReportStore.create（当前用户owner或公共可读；原低分检查）
     → 原主控/Session/ExecutionContext
     → prepare_agent_input同一可读条件（原报告user/session/processing约束保持）
     → Agent/MCP原身份、Report/session/repo验证
     → Catalog.read_locked：active+(owner或当前白名单)，锁前/锁后重查，原评分校验
     → 原Git路径/Commit/干净快照/源码与索引读取
     → 当前用户Report结果与私有产物

索引管理/状态写/向量delete/upsert：Catalog.locked → active+owner，公共可读不授予管理
```

readable_repository_condition仅扩大仓库可读判断，不改变Report.user_id和历史查询过滤。ReadOnlyRepositorySession只暴露冻结record；没有connection/set_status。RepositorySession仍用于原owner管理。index_repository和staged索引脚本继续locked；真实SQL负向试验在进入向量删除前拒绝消费者，未实际删除测试或业务向量。

TestGen的save_artifact写的是报告产物，不是仓库写管理：只读获取Git blobs，导出原隔离快照，原Docker只读挂载/禁网及manifest验证不变。实际7通过后，三个新Git工作树仍clean且HEAD相同。平台共享仓库owner只是来源管理归属，MCP始终使用真实执行用户，不伪装publisher。

## 5. 实际修改文件与原因

相对本轮开始源码hash：**22个既有源/测试文件变化，新增1个单测文件**；.env.example及文档另列，不把累计Git diff当本轮差异。[scope_check]。

| 文件 | 本次改动 |
| --- | --- |
| backend/config.py、.env.example | 类型化UUID白名单，默认空；仅模板增加示例 |
| backend/core/repo_access.py | active只读授权表达式、read_locked、无写能力的只读会话；管理locked维持owner边界 |
| backend/api/v1/repositories.py | 两个独立公共GET及安全投影，限定发布行、去除root_path/owner_id；自有列表/详情和GitHub登记语义不改 |
| backend/core/reports.py、backend/api/v1/reports.py | 传入当前app Settings，只在create、prepare_agent_input的两组仓库SQL使用可读条件，原评分/字段/保存/历史机制不变 |
| backend/mcp/dev_tools_server.py | read_local/search_local由locked换read_locked；MCP身份、工具定义、权限上下文不改 |
| backend/core/dynamic_source.py | 原动态快照预检改只读Catalog调用，审核及Commit规则不变 |
| backend/agents/code_review/context.py、backend/agents/repo_qa/nodes.py、backend/agents/bug_locator/nodes.py | **仅原源码访问调用名由locked换read_locked**，没有改变职责、图、Prompt、检索/定位/执行策略 |
| backend/core/test_context.py、backend/core/test_runner.py | 目标读取、只读快照导出及执行前原源码校验使用read_locked；原产物/执行安全不变 |
| frontend/src/api/tasks.ts、TaskView.vue、RepositoryAssessment.vue | 独立公共API、真实公共/自有分组、只读标签/空目录/恢复与撤销错误提示；异步详情不覆盖期间手填Commit |
| tests/test_public_repository_catalog.py（新增） | 4项：默认空/UUID校验、active/owner/发布及撤销表达式、只读会话无写入口、公开投影无内部字段 |
| tests/conftest.py、test_agent_mcp.py、test_bug_locator.py、test_dynamic_source.py、test_mcp.py、test_repo_qa_lifetime.py、test_review_context.py | 原读取替身方法名对齐read_locked，原权限/结果断言保留；索引替身仍locked |

未改Agent执行图/测试生成节点、评分文件、知识库向量写逻辑、主控、MemorySaver、Session/Report结构、数据库模型/迁移或依赖；会话前端存储工具未变。未提交或推送Git。

## 6. 双用户及数据库真实验收

新建三名标记用户publisher、A、B，原账号不变。新建3份合成demo Git目录，分别归publisher/A/B；只有publisher的新repo `0595f987-bf50-4be5-9463-4de54690e229` 在隔离配置暂时公开。没有给合成仓库补造GitHub来源或审核分数。

| 检查 | 实际结果及证据 |
| --- | --- |
| 发布时A/B公共列表/详情/源码 | 同一公共UUID，列表/详情/源码200，read_only=true，响应无host路径和内部owner；[tcp_published] |
| 自有列表、未发布他库 | 两人GET /repositories各只有自己的UUID；自有源码200、互读404；A自有与公共仓库同Commit也按ID分别授权 |
| 只读会话及索引写 | 真实SQL只读成功，无connection/set_status；index_repository消费者在管理锁处REPOSITORY_NOT_FOUND，未到向量删除 |
| 登录/active | 匿名公共列表401，临时禁用本轮B后401，随后仅恢复本轮B；旧账号未触碰 |
| Report.create | 已发布公共仓库能通过正常POST提交并创建A的真实TestGen；撤销后A/B新POST均404，旧网页POST亦404 |
| prepare_agent_input | 真PostgreSQL调用：发布允许并记实际输入；撤销404。两个独立Report明确标Authorization-only fixture、failed/ACCEPTANCE_FIXTURE，无伪造Agent结果；[prepare_published]、[prepare_revoked] |
| 撤销后 | A/B公共列表空，详情/原公共源码404，自有源码仍200；[tcp_revoked] |
| Report/测试产物私有 | 正常8010上A GET自己的报告/产物200、B404，即使原来源曾公共；撤销后A仍能读取已保存结果；[closeout] |
| 同Catalog不缓存授权结果 | 同一实例先允许，改变其生效Settings为空后下一次实际SQL拒绝；未修改正常白名单 |

只有新合成目录被隔离配置发布；正常8010公共列表始终为空。临时脚本只为验收配置与证据，不新增业务发布接口。

## 7. 浏览器和真实执行

完整操作归纳：[browser_acceptance]。A/B真实登录、公共/自有分组、公共只读详情、B拒绝A Report、撤销后旧选择提交404/刷新为空、A查看自己保存结果及pytest、正常3001空目录/自有仓库均有实际页面观察。

公共TestGen报告 **f1550687-16ca-48e1-9e72-04c5287144b3**，来源Commit **ffcec74b419bd95d0868611d74e420fdc563758d**，accounts.py/normalize_username。经真实模型生成7场景与7项pytest，原MCP执行真实Docker：passed7/failed0/errors0/skipped0，退出0。manifest/保存artifact hash相同。原始报告：[actual_testgen_report]。没有改公共原文件，也不将测试通过说成所有函数无缺陷。

MCP可信上下文未替换为Mock。另运行原真实多用户权限integration，两个用户同Commit分别执行实际Docker各3通过，并核对伪造身份/session/report、缺上下文、inactive、他用户SSE/产物/执行/历史均拒绝：[原集成回执]、[JUnit]。该场景SQL事务回滚，文件只在pytest临时目录，未永久增加它的用户/仓库。

## 8. 自动化统计与失败记录

- 最终离线：[regression_final.xml]，**680通过、0失败、0跳过、51 integration取消选择**，2项既有依赖弃用警告。原测试无删除或降断言。
- 前端：[frontend_tests.log]，**21通过、0失败/跳过**；[frontend_build.log]中vue-tsc与Vite通过，第三方注释/主包>500KB警告仍在。
- 原真实权限integration最终**1通过**，含2个用户实际工具链。新公共发布/撤销属于独立真实TCP/SQL/浏览器验收脚本，不并入680单测数，也不称回答准确率。
- 首次原集成因项目默认-m not integration而1 deselected，不算通过；显式选择后因旧默认回执文件已存在而保护性失败1次，未执行业务测试、更未覆盖旧证据；提供新回执路径后通过。失败XML/日志均保留。
- 浏览器首次快速填Commit被详情默认值覆盖，页面校验拒绝，未产生无效Report；重填后成功，并最小修正不覆盖期间手填值。最终类型/构建通过，未单独做慢网络故障注入。
- 原SSE先404时仍可能只显示“实时连接失败（404）”而非更友好权限说明；确实没有他人内容，未为此扩大改动。

## 9. 数据保护、副作用与未验证

[closeout]验证本轮前**5用户、12仓库、157报告、38知识来源**全部完整行hash不变，Schema校验和相同；新增**3个标记用户、3个合成仓库、3份报告**，现8/15/160。三报告为真实TestGen done1及授权夹具failed2；不把夹具当专业任务失败或成功。新增1组正式Report测试产物及原权限集成临时文件，均不覆盖旧数据。

Milvus knowledge_domain **339向量（38公共文档）**、devagent_code **153向量**完整行（含dense/sparse）hash与原基线一致，无新索引/删除/导入/新Collection。没有新Schema、迁移、权限授予、依赖或服务重建。原Git数据未操作，三个新Git工作树clean且HEAD匹配。

本轮正常后端一次受控重启，原进程内Checkpoint按用户授权丢失；数据库的Report/session_id/用户/仓库均保留。隔离服务只发布新测试UUID并已关闭；正常14488与前端28836保持运行。正常配置为空，**真实业务公共仓库发布尚待管理员UUID**。

缓存起始17项、测试后23项；识别7项本轮新建/重写（含1项原缓存重写），核对路径、hash、无链接及独占打开后仅删除这7项；保留其余16项未变缓存和非空目录，[cache_cleanup]。不删除依赖、源码、模型、旧审计或业务数据。

未逐个重跑四Agent/组合真实模型全流程、未建立/验证新的共享Milvus索引、未做高并发/配置热更新/在途撤销中断。已验证公共源码TestGen及原多用户MCP完整权限回归，不据此承诺所有公共仓库/任务可执行。管理员发布还需实际许可与版本核对，不由本轮代码自动完成。

文档同步检查：README、frontend/README、部署说明、详细设计、公开架构、开发日志、面试笔记及原方案后续状态已更新；保留此前“未实现”历史并指向本报告，不改已确定产品规则。
