# 来源、第三方材料与许可状态

## 项目源码

DevAgent 是独立研发的研发协作平台，核心业务代码、Agent 工作流及前端实现由维护者面向本项目编写。根目录尚未添加统一许可证，也未对整个仓库声明单一许可证。本说明不改变第三方代码、依赖、模型和评测资料各自适用的条款。

## 随附的第三方代码与资料

| 范围 | 来源与条款 | 处理 |
| --- | --- | --- |
| security/seccomp-pytest.json | Moby v27.5.1 固定提交；Apache-2.0 | 原样保留配置、[许可证副本](security/LICENSE.moby)和[来源说明](security/README.md) |
| evaluation/datasets/oss_python_v1/sources/reference_fixed、PR Diff 中的上游代码 | Pallets ItsDangerous；BSD-3-Clause | 保留固定提交 / 来源与[许可证副本](evaluation/datasets/oss_python_v1/sources/LICENSE.itsdangerous.rst) |
| 评测问题、参考依据、评分规则及两份报告事实摘要 | 按公开来源由助手整理，明确区分任务、摘要与源码 | 未经人工标注审核，不称官方评测集；没有把项目摘要另外声明为 MIT |
| github_mcp_raw.json | 保留旧文件名的精简来源清单，包含 PR / Issue 链接、编号、提交和事实 | 不再包含原始正文、邮箱、头像或个人资料；它不是完整 MCP 原始返回 |
| 原 PR / Issue 文字及其中的 Freezegun 片段 | 原文授权范围未确认 | 仅在忽略的本地归档保留；公开报告文件改为事实摘要，不再转载正文或该代码片段，未推定这些原文适用 ItsDangerous 的 BSD 许可 |

本轮为公开边界和隐私修订了两份报告输入，数据修订号为 `public_facts_20261119`，不是为了提高模型成绩。原始输入、旧冻结清单和原文 hash 留在本地归档；公开 freeze.json 使用新的内容 hash。两份摘要不再作为原始 Traceback 计分，历史成绩不能混入新修订。保留的源码、Diff、真实容器捕获日志和许可文本没有改写，也不能改挂本项目许可。

## 外部依赖与模型

首次上传只包含 Python 和前端依赖声明 / 锁文件，不包含本地 site-packages、node_modules、预构建前端或数据库服务镜像。各依赖仍受各自许可证约束；[直接依赖元数据检查](docs/dependency_licenses.md)不构成完整传递依赖授权审计。打包分发镜像或二进制前需重新检查随附许可和通知要求。

FlagEmbedding 1.4.2 已依据安装包随附的完整 MIT LICENSE 和版本元数据核实；文件 hash 与版权信息见依赖说明。这不构成本项目整体授权，也不改变模型、资料和复用源码各自的权利状态。

模型权重、tokenizer 和训练语料均未分发。官方模型卡分别标注 [BGE-M3](https://huggingface.co/BAAI/bge-m3) 为 MIT、[bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3) 为 Apache-2.0；使用者需核对自己下载 revision 的完整条款，不将其纳入项目根许可。DeepSeek 是外部服务，使用者自行配置账号并遵守供应商条款。

## 首次公开前仍需确认

1. 由维护者确定是否为本项目自研源码添加根许可证，以及具体许可范围。
2. 原 PR / Issue 文字及内嵌第三方片段若要重新公开，仍需确认授权范围；当前公开评测资料已去除未确认的原文内容。
3. 保留各项第三方代码、依赖、模型和资料各自的许可证与来源说明。
