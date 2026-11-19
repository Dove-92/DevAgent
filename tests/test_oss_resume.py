"""Resume selection checks; no repeated model, database or completed acceptance tests."""
import pytest
import hashlib
import json
from evaluation import runner


def test_resume_selects_only_pending_bug_views(monkeypatch):
    monkeypatch.setenv("DEVAGENT_EVAL_CASES", "bug296_reproduced,bug300_original")
    assert [c["id"] for c in runner.phase_cases("bug_locator")] == ["bug296_reproduced", "bug300_original"]


def test_resume_rejects_wrong_agent_and_duplicate_ids(monkeypatch):
    for selection in ("review_296", "qa_base64,qa_base64"):
        monkeypatch.setenv("DEVAGENT_EVAL_CASES", selection)
        with pytest.raises(ValueError): runner.phase_cases("repo_qa")


def test_summary_does_not_reuse_old_dataset_results_or_guard_responses(tmp_path, monkeypatch):
    from evaluation import summarize
    results = tmp_path / "evaluation/results"
    folder = results / "oss_fixture"
    folder.mkdir(parents=True)
    digest = hashlib.sha256((runner.DATA / "dataset.json").read_bytes()).hexdigest()
    def save(name, value):
        (folder / name).write_text(json.dumps(value), encoding="utf-8")
    save("old_results.json", {"dataset_sha256": "old", "cases": [{"id": "qa_base64", "response": {"status": "done"}}]})
    save("guard_results.json", {"dataset_sha256": digest, "phase": "bug_path_guard",
        "cases": [{"id": "bug296_reproduced", "response": {"status": "partial"}}]})
    save("review_results.json", {"dataset_sha256": digest, "phase": "review",
        "cases": [{"id": "review_296", "seconds": 0, "response": {"status": "done", "data": {"findings": []}}}]})
    target = results / "summary.json"
    monkeypatch.setattr(summarize, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["summarize", "--output", str(target)])
    summarize.main()
    value = json.loads(target.read_text(encoding="utf-8"))
    assert value["case_status_counts"] == {"done": 1, "partial": 0, "failed": 0, "not_executed": 8}
    assert value["dataset_sha256"] == digest
    assert len(value["excluded_incompatible_or_guard_records"]) == 2


@pytest.mark.asyncio
async def test_path_guard_uses_real_capture_instead_of_report_summary(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from uuid import uuid4
    import backend.config
    from backend.core import knowledge_base, logger
    from scripts import bug_locator
    settings = SimpleNamespace(deepseek_model_chat="offline-fixture", llm_temperature=0,
        llm_max_tokens=16, llm_timeout_seconds=1, rag_relevance_threshold=.75)
    monkeypatch.setattr(backend.config, "get_settings", lambda: settings)
    monkeypatch.setattr(logger, "configure_logging", lambda _: None)
    monkeypatch.setattr(knowledge_base, "release_models", lambda: None)
    @contextmanager
    def repository(commit, record):
        yield uuid4(), uuid4(), None
    monkeypatch.setattr(runner, "repository", repository)
    case = next(c for c in runner.dataset()["cases"] if c["id"] == "bug296_reproduced")
    async def diagnose(request, context):
        assert request.traceback == (runner.DATA / case["raw_input_file"]).read_text(encoding="utf-8")
        assert 'File "/workspace/' in request.traceback
        return SimpleNamespace(status="partial", data=SimpleNamespace(candidates=[]),
            model_dump=lambda **_: {"status": "partial", "data": {"candidates": []}})
    monkeypatch.setattr(bug_locator, "diagnose", diagnose)
    output = tmp_path / "guard.json"
    assert await runner.worker("bug_path_guard", output) == 0
    value = json.loads(output.read_text(encoding="utf-8"))
    assert value["cases"][0]["evaluation_scope"] == "captured_container_path_guard_only"
    assert value["cases"][0]["input_sha256"] == case["raw_input_sha256"]
