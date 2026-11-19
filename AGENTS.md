# DevAgent 开发约定

- 以 `docs/05_implementation_plan_lite.md` 为功能范围，以 `docs/10_technical_design.md` 为当前设计基线。算法和执行策略可以调整，用实际代码、测试和资源数据说明原因。
- 上述详细基线在本地保留；首次上传的公开范围和设计分别见 `docs/roadmap.md`、`docs/architecture.md`。新克隆目录没有本地详细记录时，以这两份公开说明和实际代码、测试为依据。公开文件清单见 `docs/release_manifest.md`；`docs/upload_files.txt` 仅为本地辅助清单，不随项目上传。
- 这是个人求职项目，先把基础链路跑通，考虑开发时间，不随意扩大范围。优先复用现有实现，不改原 EduAgent、共享服务或环境。
- GitHub MCP仅供Codex获取离线评测资料；DevAgent不接入GitHub/GitLab API、Token或远程Git平台。本项目MCP仅为本地read_file、search_code、run_pytest，不增加其他工具。
- 开始代码任务前检查可用 Skills、MCP，按需使用相关能力，不为调用而调用。
- 遇到问题同时考虑算法、执行策略、数据规模、模型资源和硬件，不默认要求用户释放内存。先找最小有效改动；不能靠取消安全限制证明成功。
- 真实验收使用真实模型和工具，替身只用于离线测试；区分已完成、失败和待验证，保留可复现证据。
- 每阶段主动检查并增量维护 `docs/interview_notes.md` 和 `docs/development_journal.md`，有值得记录的内容就更新，不等用户提醒、不凑篇幅。
- 两份笔记都用大白话，简洁易懂，供个人复习。面试笔记写原理、实现思路和可讲的工程亮点；开发日志写问题、尝试、失败原因、最终调整和未解决项。
