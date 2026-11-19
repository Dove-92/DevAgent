# 原项目首次上传清单

正式维护目录为原项目。本次公开文件为 205 项，以本文完整列表为准；此前本地 206 项辅助清单中的 docs/upload_files.txt 不公开，文件本身仍保留在本地。没有新增业务源码或扩大范围。验证见 [release_validation.md](release_validation.md)。

## 清单仅有两项路径替换

| 原清单路径 | 原项目上传路径 | 原因 |
| --- | --- | --- |
| docs/05_implementation_plan_lite.md | docs/roadmap.md | 保留本地完整基线，公开精简范围摘要 |
| docs/10_technical_design.md | docs/architecture.md | 保留本地完整设计，公开当前架构摘要 |

其余 203 项公开路径保持不变，另将本地辅助清单排除。清单内的检查报告和文件树针对本次原项目验证重新生成，没有照搬副本成绩。

## 实际修改的原有文件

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

## 新增公开文件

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

## 未迁移或未覆盖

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

## 上传范围目录树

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

本轮未执行 git add，也未改变索引；当前 205 个暂存 blob 仍是修正前版本，包含此前指出的原始资料。应先检查工作区差异，再由维护者自行更新暂存，不能直接提交旧暂存内容。
