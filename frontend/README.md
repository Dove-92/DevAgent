# DevAgent 前端

Vue 3 + TypeScript + Vite + Pinia + Element Plus。本机多用户自有仓库界面，后端统一任务入口为 `/api/v1/unified/chat`。

## 安装、运行、检查

在本目录执行：

```powershell
npm ci
npm run dev
```

访问 `http://127.0.0.1:3001`。开发服务器固定回环地址、3001 端口，并将 `/api` 代理到 `http://127.0.0.1:8010`。后端需要先按[部署说明](../docs/deployment.md)配置并启动；没有默认密码，账号由交互脚本初始化。

```powershell
npm test
npm run build
```

`npm ci` 按 package-lock 还原，不复制别处 node_modules。构建产物在忽略的 dist；`npm run preview` 只提供静态预览，没有 dev server 的 `/api` 代理，需另外配置同源代理才能联通后端。

## 页面与数据

包含登录、统一任务、四类专业表单、报告、历史分页、源码和生成 pytest 查看。任务页保留已有授权仓库选择，并支持公开GitHub HTTPS地址获取与审核：调用既有POST /repositories/github，按GET /repositories/{id}/intake恢复来源、固定Commit、技术方向、四维分数/依据、证据充分性及模块四Agent边界。低分、待补证或详情读取失败时禁用任务提交；中分提示部分支持，高分仍提示工具边界。浏览器不克隆源码、不自行算分。独立平台公共目录已接GET /repositories/public与/public/{id}，与当前账号自有列表分组；公共详情标只读。正常服务白名单为空，显示管理员尚未发布，不自动把用户GitHub仓库放入公共列表。见[公共目录验收](../docs/DevAgent_平台公共仓库目录与只读权限验收报告.md)。索引管理仍为可信CLI；选择仓库不会让Diff-only审查自动获得仓库上下文。

会话ID仍复用原存储工具，并增量保存账号/session对应的仓库：同仓库保留ID，切换仓库或主动新建时生成新ID；切换清空旧材料。没有仓库关联的旧浏览器会话首次绑定仓库时会使用新ID，防止把未知范围的历史混入；打开已鉴权报告可恢复其原session_id和仓库，追问显式带该repo_id。SSE恢复只查询原报告，不重复提交。浏览器恢复ID不等于恢复服务进程：后端重启后MemorySaver历史丢失，历史不足会要求补充。

SSE 使用 Bearer fetch、TextDecoder 和统一事件解析器。最终结果替换草稿；断流后查询保存的报告，不重复提交任务。离开页面只停止订阅，不取消后端任务。JWT 失效清理 Pinia 和 localStorage。

## 已知限制

- 获取网络超时不证明未登记成功；先刷新已有列表核对后再重试。鉴权/404会停止报告恢复；当前SSE先返回404时可能只显示“实时连接失败（404）”，没有展示其他用户报告内容。
- 生成测试通过不等于断言完整；诊断建议需要人工确认。
- JWT 存 localStorage，服务定位本机演示，不是公网团队权限系统。
- 构建可能出现 Element Plus 主包体积与第三方注释警告，不应将警告隐去后宣称没有限制。

本次构建 / 测试结果和是否安装验证依赖见[发布验证报告](../docs/release_validation.md)。源码复用来源与授权待确认项见[第三方说明](../THIRD_PARTY_NOTICES.md)。
