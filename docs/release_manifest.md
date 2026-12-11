# 原项目首次上传清单与本次同步计划

本文保留原首次上传的 205 项基线清单，并记录本次计划变更。**本次同步计划规模为 256 项：基线 205 项 + 新增 51 项；另有 76 项既有文件计划更新。** 256 是本地同步计划数量，不是 GitHub 当前文件数或已推送结果。此前本地 206 项辅助清单中的 `docs/upload_files.txt` 不公开。验证见 [release_validation.md](release_validation.md)。

## 本次计划新增的 51 项

```text
backend/agents/code_review/context.py
backend/core/dynamic_source.py
backend/core/github_repository.py
backend/core/public_knowledge.py
backend/core/repository_assessment.py
backend/core/repository_scoring.py
backend/core/workcopies.py
frontend/src/components/RepositoryAssessment.vue
frontend/src/components/WorkcopyEditor.vue
frontend/src/stores/session.ts
frontend/src/utils/report-recovery.d.mts
frontend/src/utils/report-recovery.mjs
frontend/src/utils/repository.d.mts
frontend/src/utils/repository.mjs
frontend/src/utils/session.d.mts
frontend/src/utils/session.mjs
frontend/tests/report-recovery.test.mjs
frontend/tests/repository.test.mjs
frontend/tests/session.test.mjs
scripts/migrations/002_knowledge_sources.sql
scripts/migrations/003_repository_sources.sql
tests/conftest.py
tests/test_agent_public_knowledge.py
tests/test_dynamic_source.py
tests/test_github_repository.py
tests/test_public_knowledge_storage.py
tests/test_public_repository_catalog.py
tests/test_report_context.py
tests/test_repository_scoring.py
tests/test_review_context.py
tests/test_v1_quality.py
tests/test_workcopies.py
tests/test_workcopy_editing.py
tests/integration/test_github_intake_integration.py
tests/integration/test_multiuser_permissions_integration.py
tests/integration/test_report_context_integration.py
tests/integration/test_repository_scoring_integration.py
tests/integration/test_session_memory_integration.py
tests/integration/test_workflow_handoff_integration.py
docs/DevAgent_四Agent公共知识接入验收报告.md
docs/workflow_handoff_acceptance.md
docs/DevAgent_多用户仓库权限基础验收报告.md
docs/DevAgent_第二阶段部署与动态仓库Agent执行验收报告.md
docs/DevAgent_第四阶段前端动态仓库接入验收报告.md
docs/DevAgent_动态仓库技术范围自动评分验收报告.md
docs/pr296_review_fix.md
docs/v1_0_closeout.md
docs/DevAgent_平台公共仓库目录与只读权限验收报告.md
docs/DevAgent_第五阶段第四批前端成果管理实施与验收报告.md
docs/public_knowledge_batch1_20261203/public_knowledge_admin.py
docs/public_knowledge_batch1_20261203/prepare_corpus.py
```

## 本次计划更新的 76 项既有文件

以下是当前工作区拟更新的已跟踪路径（包含本文件自身）。本次同步前仍需按最终 Git 差异复核；这里只列计划范围，不代表已暂存或已推送。

```text
.env.example
.gitignore
AGENTS.md
README.md
THIRD_PARTY_NOTICES.md
requirements.txt
backend/agents/bug_locator/graph.py
backend/agents/bug_locator/nodes.py
backend/agents/bug_locator/prompts.py
backend/agents/code_review/graph.py
backend/agents/code_review/nodes.py
backend/agents/code_review/prompts.py
backend/agents/code_review/state.py
backend/agents/contracts.py
backend/agents/repo_qa/graph.py
backend/agents/repo_qa/nodes.py
backend/agents/repo_qa/prompts.py
backend/agents/repo_qa/state.py
backend/agents/test_gen/graph.py
backend/agents/test_gen/nodes.py
backend/api/v1/auth.py
backend/api/v1/reports.py
backend/api/v1/repositories.py
backend/config.py
backend/core/bge_runtime.py
backend/core/exceptions.py
backend/core/knowledge_base.py
backend/core/llm_factory.py
backend/core/logger.py
backend/core/memory.py
backend/core/orchestrator.py
backend/core/repo_access.py
backend/core/repo_errors.py
backend/core/reports.py
backend/core/reranker.py
backend/core/resources.py
backend/core/test_context.py
backend/core/test_runner.py
backend/db/models.py
backend/db/session.py
backend/dependencies.py
backend/main.py
backend/mcp/client.py
backend/mcp/dev_tools_server.py
docs/architecture.md
docs/deployment.md
docs/release_manifest.md
docs/roadmap.md
frontend/README.md
frontend/src/api/client.ts
frontend/src/api/tasks.ts
frontend/src/components/ReportResult.vue
frontend/src/composables/useSSEChat.ts
frontend/src/main.ts
frontend/src/stores/auth.ts
frontend/src/views/HistoryView.vue
frontend/src/views/ReportView.vue
frontend/src/views/TaskView.vue
frontend/vite.config.ts
scripts/init_milvus.py
scripts/migrations/001_initial.sql
scripts/repo_qa.py
scripts/review_diff.py
skills/pytest-generation/SKILL.md
tests/integration/test_auth_integration.py
tests/test_agent_error_logging.py
tests/test_agent_mcp.py
tests/test_bug_locator.py
tests/test_code_review.py
tests/test_mcp.py
tests/test_orchestrator.py
tests/test_repo_qa.py
tests/test_repo_qa_evidence.py
tests/test_repo_qa_lifetime.py
tests/test_reports.py
tests/test_test_gen.py
```

## 历史首次上传基线

下方 205 项路径表保留为此前首次上传清单基线；本次计划在其上增加前列 51 项并更新前列 76 项。清单中的 205 项历史验证结论不代表本次同步已完成。

## 历史基线：清单仅有两项路径替换

| 原清单路径 | 原项目上传路径 | 原因 |
| --- | --- | --- |
| docs/05_implementation_plan_lite.md | docs/roadmap.md | 保留本地完整基线，公开精简范围摘要 |
| docs/10_technical_design.md | docs/architecture.md | 保留本地完整设计，公开当前架构摘要 |

其余 203 项公开路径保持不变，另将本地辅助清单排除。清单内的检查报告和文件树针对本次原项目验证重新生成，没有照搬副本成绩。

## 历史基线：实际修改的原有文件

```text
.env.example
.gitignore
AGENTS.md
README.md
constraints.txt
docs/development_journal.md
docs/interview_notes.md
evaluation/README.md
frontend/README.md
requirements.txt
tests/integration/test_agent_mcp_integration.py
tests/integration/test_reports_integration.py
tests/test_agent_contracts.py
tests/test_oss_evaluation.py
tests/test_staged_index.py
```

tests/test_staged_index.py 和两份个人笔记只在本地保留，不在上传清单中。业务后端、前端源码、脚本、沙箱与原真实配置未改。

## 历史基线：新增公开文件

```text
.gitattributes
THIRD_PARTY_NOTICES.md
docs/architecture.md
docs/dependency_licenses.md
docs/deployment.md
docs/engineering_notes.md
docs/release_checks.json
docs/release_manifest.md
docs/release_validation.md
docs/roadmap.md
```

## 历史基线：未迁移或未覆盖

- 183 个 SHA-256 相同的文件：没有重写。
- 原 AGENTS.md：保留原开发约定，只补充公开文档和上传清单的关系。
- 原完整实施计划、技术设计：没有覆盖或删除，精简稿使用上述新路径。
- 原个人记录、真实配置、日志、模型、数据库和运行数据：原位保留，不从副本迁移，不上传。
- 副本旧检查 JSON、验证成绩、目录树：没有作为当前证据迁移，改为重生成。
- 绑定本机数据库 UUID 的一次性分阶段辅助文件：继续留在原项目，但维持既有排除决定。
- 根 LICENSE：授权范围未确认，没有新增；见[来源说明](../THIRD_PARTY_NOTICES.md)。

## 全部 205 项公开路径

```text
.env.example
.gitattributes
.gitignore
AGENTS.md
README.md
THIRD_PARTY_NOTICES.md
backend/__init__.py
backend/agents/__init__.py
backend/agents/bug_locator/__init__.py
backend/agents/bug_locator/graph.py
backend/agents/bug_locator/nodes.py
backend/agents/bug_locator/prompts.py
backend/agents/bug_locator/state.py
backend/agents/code_review/__init__.py
backend/agents/code_review/graph.py
backend/agents/code_review/nodes.py
backend/agents/code_review/prompts.py
backend/agents/code_review/state.py
backend/agents/contracts.py
backend/agents/repo_qa/__init__.py
backend/agents/repo_qa/evidence.py
backend/agents/repo_qa/graph.py
backend/agents/repo_qa/nodes.py
backend/agents/repo_qa/prompts.py
backend/agents/repo_qa/state.py
backend/agents/test_gen/__init__.py
backend/agents/test_gen/graph.py
backend/agents/test_gen/nodes.py
backend/agents/test_gen/prompts.py
backend/agents/test_gen/state.py
backend/api/__init__.py
backend/api/health.py
backend/api/router.py
backend/api/v1/__init__.py
backend/api/v1/auth.py
backend/api/v1/reports.py
backend/api/v1/repositories.py
backend/config.py
backend/core/__init__.py
backend/core/auth.py
backend/core/bge_runtime.py
backend/core/code_loader.py
backend/core/diff_parser.py
backend/core/exceptions.py
backend/core/knowledge_base.py
backend/core/llm_factory.py
backend/core/logger.py
backend/core/memory.py
backend/core/orchestrator.py
backend/core/repo_access.py
backend/core/repo_errors.py
backend/core/reports.py
backend/core/reranker.py
backend/core/resources.py
backend/core/retry.py
backend/core/source_context.py
backend/core/test_context.py
backend/core/test_runner.py
backend/core/traceback_parser.py
backend/db/__init__.py
backend/db/migrations.py
backend/db/models.py
backend/db/session.py
backend/dependencies.py
backend/main.py
backend/mcp/__init__.py
backend/mcp/agent_tools.py
backend/mcp/client.py
backend/mcp/dev_tools_server.py
constraints.txt
docker/pytest/Dockerfile
docker/pytest/entrypoint.py
docker/pytest/image.lock.json
docker/pytest/pytest.ini
docker/pytest/requirements.txt
docs/roadmap.md
docs/architecture.md
docs/dependency_licenses.md
docs/deployment.md
docs/engineering_notes.md
docs/release_checks.json
docs/release_manifest.md
docs/release_validation.md
evaluation/README.md
evaluation/__init__.py
evaluation/datasets/oss_python_v1/README.md
evaluation/datasets/oss_python_v1/corpus_profile.json
evaluation/datasets/oss_python_v1/dataset.json
evaluation/datasets/oss_python_v1/freeze.json
evaluation/datasets/oss_python_v1/scoring_protocol.json
evaluation/datasets/oss_python_v1/source_verification.json
evaluation/datasets/oss_python_v1/sources/LICENSE.itsdangerous.rst
evaluation/datasets/oss_python_v1/sources/bug296_original_traceback.txt
evaluation/datasets/oss_python_v1/sources/bug296_reproduced_normalized.txt
evaluation/datasets/oss_python_v1/sources/bug296_reproduced_raw.txt
evaluation/datasets/oss_python_v1/sources/bug300_original_report.txt
evaluation/datasets/oss_python_v1/sources/github_mcp_license_pr299.json
evaluation/datasets/oss_python_v1/sources/github_mcp_raw.json
evaluation/datasets/oss_python_v1/sources/github_mcp_source_files.json
evaluation/datasets/oss_python_v1/sources/pr296.diff
evaluation/datasets/oss_python_v1/sources/pr299.diff
evaluation/datasets/oss_python_v1/sources/reference_fixed/encoding.py
evaluation/datasets/oss_python_v1/sources/reference_fixed/signer.py
evaluation/datasets/oss_python_v1/sources/reference_fixed/timed.py
evaluation/fetch_snapshots.py
evaluation/metrics.py
evaluation/runner.py
evaluation/summarize.py
examples/bug_repo/README.md
examples/bug_repo/faults.py
examples/demo_repo/README.md
examples/demo_repo/accounts.py
examples/demo_repo/retry_policy.py
examples/diffs/sql_injection.diff
examples/tracebacks/index_error.txt
examples/tracebacks/key_error.txt
examples/tracebacks/missing_file.txt
examples/tracebacks/none_value.txt
examples/tracebacks/type_error.txt
frontend/README.md
frontend/index.html
frontend/package-lock.json
frontend/package.json
frontend/src/App.vue
frontend/src/api/client.ts
frontend/src/api/tasks.ts
frontend/src/components/ReportResult.vue
frontend/src/components/chat/MarkdownRenderer.vue
frontend/src/components/layout/AppLayout.vue
frontend/src/composables/useSSEChat.ts
frontend/src/main.ts
frontend/src/router/index.ts
frontend/src/stores/auth.ts
frontend/src/style.css
frontend/src/utils/sse.d.mts
frontend/src/utils/sse.mjs
frontend/src/views/HistoryView.vue
frontend/src/views/LoginView.vue
frontend/src/views/ReportView.vue
frontend/src/views/TaskView.vue
frontend/src/vite-env.d.ts
frontend/src/workspace.css
frontend/tests/sse.test.mjs
frontend/tsconfig.json
frontend/tsconfig.node.json
frontend/vite.config.ts
pytest.ini
requirements.txt
scripts/__init__.py
scripts/bug_locator.py
scripts/build_pytest_image.py
scripts/init_db.py
scripts/init_milvus.py
scripts/migrations/001_initial.sql
scripts/prepare_bug_demo.py
scripts/prepare_demo_repository.py
scripts/repo_qa.py
scripts/repo_qa_smoke.py
scripts/resource_guard.py
scripts/review_diff.py
scripts/seed_demo.py
scripts/test_gen.py
scripts/validate_bug_locator.py
scripts/validate_rag_gpu.py
security/LICENSE.moby
security/README.md
security/seccomp-pytest.json
skills/pytest-generation/SKILL.md
tests/integration/test_agent_mcp_integration.py
tests/integration/test_auth_integration.py
tests/integration/test_bug_locator_integration.py
tests/integration/test_database_integration.py
tests/integration/test_repo_qa_integration.py
tests/integration/test_reports_integration.py
tests/integration/test_review_model_integration.py
tests/integration/test_service_integration.py
tests/integration/test_test_gen_integration.py
tests/test_agent_contracts.py
tests/test_agent_error_logging.py
tests/test_agent_mcp.py
tests/test_auth.py
tests/test_bug_locator.py
tests/test_code_loader.py
tests/test_code_review.py
tests/test_config.py
tests/test_database.py
tests/test_diff_parser.py
tests/test_foundation.py
tests/test_frontend_api.py
tests/test_mcp.py
tests/test_orchestrator.py
tests/test_original_model_loading.py
tests/test_oss_evaluation.py
tests/test_oss_resume.py
tests/test_rag_components.py
tests/test_repo_access.py
tests/test_repo_indexing.py
tests/test_repo_qa.py
tests/test_repo_qa_evidence.py
tests/test_repo_qa_lifetime.py
tests/test_repo_qa_smoke.py
tests/test_reports.py
tests/test_resource_guard.py
tests/test_service.py
tests/test_test_gen.py
```

## 历史首次上传基线目录树

这里只列白名单文件，不是整个本地开发目录；缓存、私有资料和运行数据不在树内。

```text
DevAgent/
├── backend/
│   ├── agents/
│   │   ├── bug_locator/
│   │   │   ├── __init__.py
│   │   │   ├── graph.py
│   │   │   ├── nodes.py
│   │   │   ├── prompts.py
│   │   │   └── state.py
│   │   ├── code_review/
│   │   │   ├── __init__.py
│   │   │   ├── graph.py
│   │   │   ├── nodes.py
│   │   │   ├── prompts.py
│   │   │   └── state.py
│   │   ├── repo_qa/
│   │   │   ├── __init__.py
│   │   │   ├── evidence.py
│   │   │   ├── graph.py
│   │   │   ├── nodes.py
│   │   │   ├── prompts.py
│   │   │   └── state.py
│   │   ├── test_gen/
│   │   │   ├── __init__.py
│   │   │   ├── graph.py
│   │   │   ├── nodes.py
│   │   │   ├── prompts.py
│   │   │   └── state.py
│   │   ├── __init__.py
│   │   └── contracts.py
│   ├── api/
│   │   ├── v1/
│   │   │   ├── __init__.py
│   │   │   ├── auth.py
│   │   │   ├── reports.py
│   │   │   └── repositories.py
│   │   ├── __init__.py
│   │   ├── health.py
│   │   └── router.py
│   ├── core/
│   │   ├── __init__.py
│   │   ├── auth.py
│   │   ├── bge_runtime.py
│   │   ├── code_loader.py
│   │   ├── diff_parser.py
│   │   ├── exceptions.py
│   │   ├── knowledge_base.py
│   │   ├── llm_factory.py
│   │   ├── logger.py
│   │   ├── memory.py
│   │   ├── orchestrator.py
│   │   ├── repo_access.py
│   │   ├── repo_errors.py
│   │   ├── reports.py
│   │   ├── reranker.py
│   │   ├── resources.py
│   │   ├── retry.py
│   │   ├── source_context.py
│   │   ├── test_context.py
│   │   ├── test_runner.py
│   │   └── traceback_parser.py
│   ├── db/
│   │   ├── __init__.py
│   │   ├── migrations.py
│   │   ├── models.py
│   │   └── session.py
│   ├── mcp/
│   │   ├── __init__.py
│   │   ├── agent_tools.py
│   │   ├── client.py
│   │   └── dev_tools_server.py
│   ├── __init__.py
│   ├── config.py
│   ├── dependencies.py
│   └── main.py
├── docker/
│   └── pytest/
│       ├── Dockerfile
│       ├── entrypoint.py
│       ├── image.lock.json
│       ├── pytest.ini
│       └── requirements.txt
├── docs/
│   ├── architecture.md
│   ├── dependency_licenses.md
│   ├── deployment.md
│   ├── engineering_notes.md
│   ├── release_checks.json
│   ├── release_manifest.md
│   ├── release_validation.md
│   ├── roadmap.md
├── evaluation/
│   ├── datasets/
│   │   └── oss_python_v1/
│   │       ├── sources/
│   │       │   ├── reference_fixed/
│   │       │   │   ├── encoding.py
│   │       │   │   ├── signer.py
│   │       │   │   └── timed.py
│   │       │   ├── bug296_original_traceback.txt
│   │       │   ├── bug296_reproduced_normalized.txt
│   │       │   ├── bug296_reproduced_raw.txt
│   │       │   ├── bug300_original_report.txt
│   │       │   ├── github_mcp_license_pr299.json
│   │       │   ├── github_mcp_raw.json
│   │       │   ├── github_mcp_source_files.json
│   │       │   ├── LICENSE.itsdangerous.rst
│   │       │   ├── pr296.diff
│   │       │   └── pr299.diff
│   │       ├── corpus_profile.json
│   │       ├── dataset.json
│   │       ├── freeze.json
│   │       ├── README.md
│   │       ├── scoring_protocol.json
│   │       └── source_verification.json
│   ├── __init__.py
│   ├── fetch_snapshots.py
│   ├── metrics.py
│   ├── README.md
│   ├── runner.py
│   └── summarize.py
├── examples/
│   ├── bug_repo/
│   │   ├── faults.py
│   │   └── README.md
│   ├── demo_repo/
│   │   ├── accounts.py
│   │   ├── README.md
│   │   └── retry_policy.py
│   ├── diffs/
│   │   └── sql_injection.diff
│   └── tracebacks/
│       ├── index_error.txt
│       ├── key_error.txt
│       ├── missing_file.txt
│       ├── none_value.txt
│       └── type_error.txt
├── frontend/
│   ├── src/
│   │   ├── api/
│   │   │   ├── client.ts
│   │   │   └── tasks.ts
│   │   ├── components/
│   │   │   ├── chat/
│   │   │   │   └── MarkdownRenderer.vue
│   │   │   ├── layout/
│   │   │   │   └── AppLayout.vue
│   │   │   └── ReportResult.vue
│   │   ├── composables/
│   │   │   └── useSSEChat.ts
│   │   ├── router/
│   │   │   └── index.ts
│   │   ├── stores/
│   │   │   └── auth.ts
│   │   ├── utils/
│   │   │   ├── sse.d.mts
│   │   │   └── sse.mjs
│   │   ├── views/
│   │   │   ├── HistoryView.vue
│   │   │   ├── LoginView.vue
│   │   │   ├── ReportView.vue
│   │   │   └── TaskView.vue
│   │   ├── App.vue
│   │   ├── main.ts
│   │   ├── style.css
│   │   ├── vite-env.d.ts
│   │   └── workspace.css
│   ├── tests/
│   │   └── sse.test.mjs
│   ├── index.html
│   ├── package-lock.json
│   ├── package.json
│   ├── README.md
│   ├── tsconfig.json
│   ├── tsconfig.node.json
│   └── vite.config.ts
├── scripts/
│   ├── migrations/
│   │   └── 001_initial.sql
│   ├── __init__.py
│   ├── bug_locator.py
│   ├── build_pytest_image.py
│   ├── init_db.py
│   ├── init_milvus.py
│   ├── prepare_bug_demo.py
│   ├── prepare_demo_repository.py
│   ├── repo_qa.py
│   ├── repo_qa_smoke.py
│   ├── resource_guard.py
│   ├── review_diff.py
│   ├── seed_demo.py
│   ├── test_gen.py
│   ├── validate_bug_locator.py
│   └── validate_rag_gpu.py
├── security/
│   ├── LICENSE.moby
│   ├── README.md
│   └── seccomp-pytest.json
├── skills/
│   └── pytest-generation/
│       └── SKILL.md
├── tests/
│   ├── integration/
│   │   ├── test_agent_mcp_integration.py
│   │   ├── test_auth_integration.py
│   │   ├── test_bug_locator_integration.py
│   │   ├── test_database_integration.py
│   │   ├── test_repo_qa_integration.py
│   │   ├── test_reports_integration.py
│   │   ├── test_review_model_integration.py
│   │   ├── test_service_integration.py
│   │   └── test_test_gen_integration.py
│   ├── test_agent_contracts.py
│   ├── test_agent_error_logging.py
│   ├── test_agent_mcp.py
│   ├── test_auth.py
│   ├── test_bug_locator.py
│   ├── test_code_loader.py
│   ├── test_code_review.py
│   ├── test_config.py
│   ├── test_database.py
│   ├── test_diff_parser.py
│   ├── test_foundation.py
│   ├── test_frontend_api.py
│   ├── test_mcp.py
│   ├── test_orchestrator.py
│   ├── test_original_model_loading.py
│   ├── test_oss_evaluation.py
│   ├── test_oss_resume.py
│   ├── test_rag_components.py
│   ├── test_repo_access.py
│   ├── test_repo_indexing.py
│   ├── test_repo_qa.py
│   ├── test_repo_qa_evidence.py
│   ├── test_repo_qa_lifetime.py
│   ├── test_repo_qa_smoke.py
│   ├── test_reports.py
│   ├── test_resource_guard.py
│   ├── test_service.py
│   └── test_test_gen.py
├── .env.example
├── .gitattributes
├── .gitignore
├── AGENTS.md
├── constraints.txt
├── pytest.ini
├── README.md
├── requirements.txt
└── THIRD_PARTY_NOTICES.md
```

上传前按这份清单逐项操作，不强制加入被忽略的本地资料。本轮没有执行任何 Git 初始化、暂存、提交或推送，也没有连接 GitHub。

## 本次第三方资料修正

工作区已精简原始 GitHub 讨论资料，报告改为事实摘要，公开数据修订号为 public_facts_20261119。原文与旧冻结清单在忽略的本地归档保留。保留的源码、Diff、参考实现、许可文本及真实容器捕获日志未改。

上述第三方资料检查发生在首次提交之前：当时没有执行git add，205个暂存blob尚未更新，必须由维护者检查后处理。本轮V1基线已经是f70b353，暂存区为空；旧阶段描述不代表当前还有205项待提交。

## V1.0 本地待审修复范围（2026-11-19）

上面的205项是首次上传的历史范围。本轮在其基础上新增以下5项，拟公开源码/测试/说明合计210项；没有执行暂存、提交或推送，是否纳入提交由维护者检查后决定：

```text
frontend/src/utils/report-recovery.mjs
frontend/src/utils/report-recovery.d.mts
frontend/tests/report-recovery.test.mjs
tests/test_v1_quality.py
docs/v1_0_closeout.md
```

原有文件的修改、实际测试与剩余限制见 [V1.0 收尾报告](v1_0_closeout.md)。运行报告、日志、向量指纹和原本地三份详细记录继续被忽略，不新增公开范围外的环境资料。首次上传的旧成绩和资料修正记录没有覆盖。

PR296专项另新增3项待维护者审核：`backend/agents/code_review/context.py`、`tests/test_review_context.py`、`docs/pr296_review_fix.md`；拟公开范围在上面210项基础上为213项。CLI、页面和已有说明只做增量修改，没有自动暂存/上传。本轮对照的原始输入输出仍只保存在忽略的本机logs，公开结论见[专项记录](pr296_review_fix.md)。

## 会话改造阶段一、二（2026-11-30）

本阶段新增以下6项，供后续提交审查；原始模型输出、实际报告ID和清理检查记录仍只放忽略的logs，未暂存、提交或上传。原213项为历史范围，本次不重写首次上传结论。

```text
frontend/src/stores/session.ts
frontend/src/utils/session.mjs
frontend/src/utils/session.d.mts
frontend/tests/session.test.mjs
tests/integration/test_session_memory_integration.py
docs/session_memory_acceptance.md
```

已有源码、测试和文档的具体增量见[本阶段验收]。本地详细技术设计、个人笔记和开发日志保持本地记录的职责，不纳入公开清单。

## Report关联与专业上下文阶段三、四（2026-11-30—2026-12-01）

新增以下3项待维护者审查，未自动暂存、提交或上传；历史公开清单保留原阶段含义。真实报告ID、模型完整输入输出、失败尝试、容器日志和本机检查仍放忽略的logs/data。

```text
tests/test_report_context.py
tests/integration/test_report_context_integration.py
docs/report_context_acceptance.md
```

源码和既有测试的增量、实际验收与边界见[本次验收]。没有新数据库表/字段、专业Agent、MCP工具或组合流程。

## 组合结果传递阶段五（2026-12-01）

新增以下2项待审查，未自动暂存、提交或上传。真实模型输入、账号、报告ID、Docker日志、失败尝试和本机检查继续只保存在忽略目录。

```text
tests/integration/test_workflow_handoff_integration.py
docs/workflow_handoff_acceptance.md
```

已有主控/契约/TestGen节点/报告输入登记、两个测试及相关说明的最小增量见[阶段五验收](workflow_handoff_acceptance.md)。只有原review_then_test的本轮结果传递，无新组合、表、字段或依赖。阶段三、四“暂缓组合传递”是当时边界，由本阶段补齐，不改写历史成绩。
