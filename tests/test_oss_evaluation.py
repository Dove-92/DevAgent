"""Dataset and evaluator checks only; no model/API/DB/target-source execution."""
import hashlib
import json
from pathlib import Path
import re
import pytest

from evaluation import runner


@pytest.fixture
def oss_snapshots():
    snapshots = runner.dataset()["repositories"][0]["snapshots"].values()
    missing = [entry["local_path"] for entry in snapshots if not (runner.ROOT / entry["local_path"]).is_dir()]
    if missing:
        pytest.skip("Optional fixed Git snapshots are absent; see evaluation/README.md. No network fetch is automatic.")


def test_dataset_is_small_pinned_and_authorship_is_explicit():
    data = runner.dataset()
    assert 1 <= len(data["repositories"]) <= 2
    assert len(data["cases"]) == 9 and len({c["id"] for c in data["cases"]}) == 9
    for case in data["cases"]:
        assert re.fullmatch("[0-9a-f]{40}", case["commit"])
        assert case["source_url"].startswith("https://github.com/pallets/itsdangerous/")
        assert case["repository_code_license"] == "BSD-3-Clause" and not case["injected_bug"] and not case["human_reviewed"]
        assert (runner.DATA / case["repository_code_license_copy"]).is_file()
        assert case["data_origin"]
    assert data["protocol"]["bug296_views_are_not_independent_defects"]
    assert data["protocol"]["independent_bug_groups"] == 2


def test_code_patches_match_public_provenance_and_report_inputs_are_summaries():
    manifest = runner.read(runner.DATA / "sources/github_mcp_raw.json")
    assert manifest["format"] == "curated_public_provenance_v1"
    license_hash = hashlib.sha256((runner.DATA / "sources/LICENSE.itsdangerous.rst").read_bytes()).hexdigest()
    assert len(manifest["license_records"]) == 2
    assert all(r["content_sha256"] == license_hash and r["license"] == "BSD-3-Clause"
               for r in manifest["license_records"])
    for number in (296, 299):
        record = next(r for r in manifest["records"] if r["kind"] == "pull_request" and r["number"] == number)
        assert hashlib.sha256((runner.DATA / record["patch_file"]).read_bytes()).hexdigest() == record["patch_file_sha256"]
        assert re.fullmatch("[0-9a-f]{40}", record["base_commit"])
        assert re.fullmatch("[0-9a-f]{40}", record["head_commit"])
    from backend.core.traceback_parser import parse_traceback
    for case_id, exception in [("bug296_original", "ValueError"), ("bug300_original", "OverflowError")]:
        case = next(c for c in runner.dataset()["cases"] if c["id"] == case_id)
        text = (runner.DATA / case["input_file"]).read_text(encoding="utf-8")
        parsed = parse_traceback(text)
        assert case["input_kind"] == "report_facts_summary" and case["input_license"] is None
        assert parsed["exception"]["type"] == exception and parsed["supported"] and not parsed["frames"]
        assert case["source_url"] in text
        assert "not an original" in text and "unconfirmed" in text
        assert "FakeDatetime" not in text and "freezegun.api" not in text and '@' not in text
        assert hashlib.sha256(text.encode()).hexdigest() == case["input_sha256"]


def test_public_provenance_has_no_original_bodies_or_personal_profiles():
    manifest = runner.read(runner.DATA / "sources/github_mcp_raw.json")
    def check(value):
        if isinstance(value, dict):
            assert not set(value) & {"body", "user", "avatar_url", "email", "profile_url", "discovery0", "node_id"}
            for item in value.values(): check(item)
        elif isinstance(value, list):
            for item in value: check(item)
    check(manifest)
    assert len(manifest["records"]) == 3


def test_public_revision_hashes_and_source_records_are_consistent():
    runner.verify_dataset_assets()
    data_hash = hashlib.sha256((runner.DATA / "dataset.json").read_bytes()).hexdigest()
    freeze = runner.read(runner.DATA / "freeze.json")
    protocol = runner.read(runner.DATA / "scoring_protocol.json")
    assert freeze["dataset_json_sha256"] == protocol["frozen_reference_manifest_sha256"] == data_hash
    assert not freeze["historical_scores_comparable"]
    assert runner.dataset()["revision"] == freeze["revision"]
    records = runner.read(runner.DATA / "source_verification.json")
    summaries = [r for r in records if r.get("artifact_kind") == "public_report_facts_summary"]
    assert len(summaries) == 2
    for record in summaries:
        assert hashlib.sha256((runner.DATA / record["public_file"]).read_bytes()).hexdigest() == record["sha256"]
        assert record["not_a_captured_traceback"]
    reproduced = next(c for c in runner.dataset()["cases"] if c["id"] == "bug296_reproduced")
    raw = (runner.DATA / reproduced["raw_input_file"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == reproduced["raw_input_sha256"]
    assert raw.replace(b'/workspace/', b'') == (runner.DATA / reproduced["input_file"]).read_bytes()


def test_ground_truth_locations_refer_to_unchanged_real_snapshots(oss_snapshots):
    for case in runner.dataset()["cases"]:
        if "locations" not in case["reference"]: continue
        root = runner.snapshot(case["commit"])
        for ref in case["reference"]["locations"]:
            raw = (root / ref["file_path"]).read_bytes()
            assert hashlib.sha256(raw).hexdigest() == ref["file_sha256"]
            assert 1 <= ref["start_line"] <= ref["end_line"] <= len(raw.decode().splitlines())


def test_missing_reproduction_is_never_silently_filled_with_synthetic_trace():
    case = next(c for c in runner.dataset()["cases"] if c["id"] == "bug296_reproduced")
    assert case["capture_required"] and not case["injected_bug"]
    assert "regression" in case["data_origin"]["traceback"]
    platform = next(c for c in runner.dataset()["cases"] if c["id"] == "bug300_original")
    assert "32-bit" in platform["requires_platform"] and "Not claimed" in platform["reference"]["reproduction"]


def test_citation_checker_checks_real_bytes_and_rejects_wrong_commit(oss_snapshots):
    case = next(c for c in runner.dataset()["cases"] if c["id"] == "qa_base64")
    ref = case["reference"]["locations"][0]
    lines = (runner.snapshot(case["commit"]) / ref["file_path"]).read_text(encoding="utf-8").split("\n")
    source = {**ref, "commit": case["commit"], "content_hash": hashlib.sha256(
        "\n".join(lines[ref["start_line"]-1:ref["end_line"]]).encode()).hexdigest()}
    assert runner.source_checks({"data": {"sources": [source]}}, case["commit"])["exact_span_hash_matches"] == 1
    source["commit"] = "a" * 40
    assert runner.source_checks({"data": {"sources": [source]}}, case["commit"])["exact_span_hash_matches"] == 0


def test_rank_metrics_deduplicate_repeated_symbols_and_use_first_relevant_rank():
    from evaluation.metrics import ranked_reference_metrics
    case = {"reference": {"locations": [{"file_path": "a.py", "symbol": "a"}, {"file_path": "b.py", "symbol": "b"}]}}
    rows = [{"source": {"file_path": path, "symbol": symbol}} for path, symbol in [("x.py", "x"), ("a.py", "a"), ("a.py", "a")]]
    result = ranked_reference_metrics(case, rows)
    assert result["reference_symbol_recall"] == .5 and result["reciprocal_rank"] == .5


def test_model_lifetime_hook_releases_cache_then_returns_the_actual_factory_value(monkeypatch):
    from backend.core import knowledge_base as kb
    from backend.core.reranker import BGEReranker
    events = []
    model = object()
    monkeypatch.setattr(kb.BGEMEmbedder, "_instance", object())
    monkeypatch.setattr(kb, "release_models", lambda: events.append("release"))
    monkeypatch.setattr(BGEReranker, "get_instance", classmethod(lambda cls: events.append("real_factory") or model))
    original = BGEReranker.__dict__["get_instance"]
    with runner.sequential_model_lifetime():
        assert BGEReranker.get_instance() is model
    assert events == ["release", "real_factory"] and BGEReranker.__dict__["get_instance"] is original


def test_changed_frozen_inputs_stop_evaluation_before_any_model_call(tmp_path, monkeypatch):
    import pytest
    file = tmp_path / "input.txt"
    file.write_text("original")
    (tmp_path / "freeze.json").write_text(json.dumps({"files": {"input.txt": hashlib.sha256(file.read_bytes()).hexdigest()}}))
    monkeypatch.setattr(runner, "DATA", tmp_path)
    runner.verify_dataset_assets()
    file.write_text("changed")
    with pytest.raises(ValueError, match="Frozen evaluation input changed"):
        runner.verify_dataset_assets()


def test_diff_citation_metric_rejects_a_reference_to_another_patch():
    from evaluation.metrics import diff_citation_checks
    case = next(c for c in runner.dataset()["cases"] if c["id"] == "review_296")
    patch = (runner.DATA / case["input_file"]).read_text(encoding="utf-8")
    finding = {"location": {"file_path": "src/itsdangerous/timed.py", "side": "RIGHT",
                            "start_line": 128, "end_line": 129, "patch_hash": case["input_sha256"]}}
    assert diff_citation_checks(patch, [finding])["valid_diff_positions"] == 1
    finding["location"]["patch_hash"] = "a" * 64
    assert diff_citation_checks(patch, [finding])["valid_diff_positions"] == 0
