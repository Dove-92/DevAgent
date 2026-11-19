# 固定小样本评测

本目录保留可复核的任务清单、来源、hash 和评分代码，不分发本地仓库快照、模型或未经筛选的原始运行结果。

数据位于 [oss_python_v1](datasets/oss_python_v1/README.md)：一个 ItsDangerous 仓库、三个固定提交、9 条任务（2 Review、2 QA、2 Test Gen、3 Bug Locator 输入视图）。Bug296 原始日志和容器复现视图属于同一缺陷，不是两个独立缺陷。

## 资料与许可

- 上游源码 / Diff：保留 BSD-3-Clause 许可证、提交和来源。
- 问题、任务说明、参考依据、评分规则：由助手按源码整理，标记 assistant_authored_source_verified，未经人工标注审核。
- 报告输入：原 PR296 / Issue300 正文改为项目编写的事实摘要，不含原始栈帧；真实容器采集的 Bug296 Traceback 单独保留。Bug300 的 32 位缺陷不冒充已在当前平台复现。
- 模型输出不混入参考输入。历史结果继续保留在本地，首次上传不包含原始执行记录，不将执行状态当作正确率。

当前数据修订号为 `public_facts_20261119`。原文和旧冻结清单在忽略的本地归档保留；公开资料使用新 hash，不能沿用历史成绩。`github_mcp_raw.json` 只是保留旧名称的精简来源清单，不再是完整 MCP 返回。`dataset.json` 分开记录仓库代码许可、输入种类和原始报告权利状态；没有把报告文字统一标为 BSD。见[第三方说明](../THIRD_PARTY_NOTICES.md)。

`bug296_original`、`bug300_original` 只保留兼容 case ID，当前输入是事实摘要，不是原始日志。故障定位仍使用原有文本入口处理这些输入，但没有伪造 Traceback；输出必须与真实捕获输入分别解释，不能比较旧原文输入的模型成绩。

## 默认离线检查

项目根目录运行：

```powershell
python -B -s -m pytest -q -rs -p no:cacheprovider tests/test_oss_evaluation.py tests/test_oss_resume.py
```

两个依赖完整 Git 快照的用例在快照缺失时明确 skip，原因会提示本说明；其余数据清单、Diff、指标和冻结资产检查可离线运行。不会自动联网。只要快照均存在，实际提交不符、工作区脏或内容不符仍失败，不降级为跳过。

## 可选准备固定快照

仅在明确允许访问上游 Git 仓库时执行，仍在项目根目录：

```powershell
python -B -s -m evaluation.fetch_snapshots
```

脚本只抓取数据清单的三个固定 SHA，写到忽略的 `data/repositories`，不运行目标代码。已有快照只校验，错误或脏目录停止，不覆盖 / 清理。该脚本是开发评测辅助工具，不代表 DevAgent 应用接入 GitHub API、Token 或远程平台。

本次成果合并没有执行快照抓取，也没有连接 GitHub。原项目已有快照时只执行读取校验；新克隆目录准备快照后再运行上面的测试，两项跳过会转为实际校验。

## 可选真实评测

先按[部署说明](../docs/deployment.md)准备真实模型、固定 Docker 镜像、服务与快照。使用隔离的测试数据库和集合，确认允许模型计费及测试夹具写入后才运行：

```powershell
python -X utf8 -s -m evaluation.runner --phase review
python -X utf8 -s -m evaluation.runner --phase test_gen
python -X utf8 -s -m evaluation.runner --phase reproduce
python -X utf8 -s -m evaluation.runner --phase repo_qa
python -X utf8 -s -m evaluation.runner --phase bug_locator
```

有数据库需求时交互读取兼容 Owner 的密码，只传给临时子进程，不存 `.env`。数据库夹具回滚，向量只清理本次 UUID；仍不要对有价值的现有数据直接执行。已完成项不要无目的重跑。

`DEVAGENT_EVAL_CASES` 可选择本阶段的冻结 case ID；`bug_path_guard` 使用已保留的真实容器捕获原始路径验证安全分支，不使用事实摘要冒充原始栈，也不计入根因诊断成绩。输出写入忽略的 `evaluation/results/oss_*`。监督器观察 RAM / RSS 并保留错误、超时和取消，不凭历史文档中的旧 RAM 门槛判断当前模型路径。

汇总新运行：

```powershell
python -s -m evaluation.summarize --output evaluation/results/my_summary.json
```

汇总器只接受 `dataset_sha256` 与当前修订匹配的结果和审核记录，排除路径安全检查的响应。旧结果原位保留但不会当作当前成绩；当前修订未执行的任务仍为 not_executed。

## 评分边界

协议见 [scoring_protocol.json](datasets/oss_python_v1/scoring_protocol.json)。Review 区分已知缺陷和额外建议；QA 的参考符号 Recall / MRR 是精排后位置指标；Test Gen 用例通过不证明断言全面；Bug Locator 引用核验不证明根因推断或建议正确。

这是少量人工选择的开发诊断样本，参考题由助手整理，可能受公开代码训练污染影响，不能宣传为通用准确率、官方基准或独立盲测。本轮实际检查见[发布验证](../docs/release_validation.md)。
