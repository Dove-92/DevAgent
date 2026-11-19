# DevAgent 前端

Vue 3 + TypeScript + Vite + Pinia + Element Plus。本机单用户界面，后端统一任务入口为 `/api/v1/unified/chat`。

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

包含登录、统一任务、四类专业表单、报告、历史分页、源码和生成 pytest 查看。仓库登记 / 索引仍由可信 CLI 完成；选择仓库不会让 Diff-only 审查自动获得仓库上下文。

SSE 使用 Bearer fetch、TextDecoder 和统一事件解析器。最终结果替换草稿；断流后查询保存的报告，不重复提交任务。离开页面只停止订阅，不取消后端任务。JWT 失效清理 Pinia 和 localStorage。

## 已知限制

- 首次报告 GET 超过 30 秒时可能停在错误提示，需要手动刷新；本次只做发布整理，没有修改接口或交互逻辑。
- 生成测试通过不等于断言完整；诊断建议需要人工确认。
- JWT 存 localStorage，服务定位本机演示，不是公网团队权限系统。
- 构建可能出现 Element Plus 主包体积与第三方注释警告，不应将警告隐去后宣称没有限制。

本次构建 / 测试结果和是否安装验证依赖见[发布验证报告](../docs/release_validation.md)。源码复用来源与授权待确认项见[第三方说明](../THIRD_PARTY_NOTICES.md)。
