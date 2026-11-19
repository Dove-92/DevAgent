# oss_python_v1

一个真实仓库、固定Commit、9条评测任务：2 Review、2 QA、2 Test Gen、3 Bug Locator输入视图。当前修订为 public_facts_20261119。Bug296 事实摘要和真实容器复现视图属于同一个缺陷，不算两个独立缺陷。

源码、PR Diff 和历史缺陷事实来自上游；问答题、任务说明、报告事实摘要和参考评分依据由助手整理并注明来源，尚未经过人工审核。生成的测试和回答是评测输出，不是原始真实数据。没有人工注入缺陷。

完整元数据见 dataset.json。sources 中保留有明确来源和 BSD-3-Clause 许可的 ItsDangerous 源码 / Diff、许可记录和真实容器日志；github_mcp_raw.json 已精简为来源清单，没有原正文或个人资料。bug296_original_traceback.txt、bug300_original_report.txt 保留旧文件名，但内容是项目编写的事实摘要，没有原始栈帧或 Freezegun 源码转载，原文权利状态仍未确认。

原始本地资料与旧冻结清单在忽略目录中归档保留。公开 freeze.json 和 scoring_protocol.json 已切换新数据 hash；旧输入成绩不能算作当前修订成绩。case ID 保持兼容，输入种类由 input_kind 明示。源码许可只适用于仓库代码，不自动适用于报告文字、摘要、模型或依赖。

完整仓库快照在项目 data/repositories 中，不提交 Git 历史或模型。Bug300 依赖32位环境，本机不伪造复现。Bug296 真实捕获日志保持原字节；缺失时不能填充模拟日志。路径安全检查使用这份真实捕获的原始容器路径，不使用报告摘要。

这只是开发诊断小样本，不是随机基准，不得宣传为通用准确率。参考位置、真实源码及上游PR用于复核，不用另一个LLM给自己打分。
