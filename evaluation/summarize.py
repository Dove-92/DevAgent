"""Combine observed outcomes without scoring unexecuted tasks as passes or errors."""
import hashlib
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from evaluation.metrics import diff_citation_checks, ranked_reference_metrics, review_reference_signal
from evaluation.runner import DATA, ROOT, dataset, read, verify_dataset_assets, write


def response_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    verify_dataset_assets()
    results = ROOT / "evaluation/results"
    current_hash = hashlib.sha256((DATA / "dataset.json").read_bytes()).hexdigest()
    excluded_records, compatible_runs = [], set()
    observed, guards, captures = {}, {}, []
    for path in sorted(results.glob("oss_*/*_results.json"), key=lambda p: p.stat().st_mtime_ns):
        record = read(path)
        if record.get("dataset_sha256") != current_hash or record.get("phase") == "bug_path_guard":
            excluded_records.append(path.relative_to(ROOT).as_posix())
            continue
        compatible_runs.add(path.parent)
        for item in record.get("cases", []):
            if "response" in item:
                observed[item["id"]] = {**item, "record": path.relative_to(ROOT).as_posix()}
        if record.get("captures"):
            captures.append({"record": path.relative_to(ROOT).as_posix(), "verified": record.get("reproduction_verified"),
                             "test_hash": record.get("unchanged_test_hash"), "captures": record["captures"]})
    for path in sorted(results.glob("oss_*/*_guard.json"), key=lambda p: p.stat().st_mtime_ns):
        if path.parent not in compatible_runs:
            continue
        guards[path.name.removesuffix("_guard.json")] = {"record": path.relative_to(ROOT).as_posix(), **read(path)}
    assessments = {}
    for notes in sorted(results.glob("source_review_notes_*.json")):
        assessment_record = read(notes)
        if assessment_record.get("dataset_sha256") == current_hash:
            assessments.update(assessment_record["cases"])
    rows = []
    for case in dataset()["cases"]:
        item = observed.get(case["id"])
        if item is None:
            phase = {"code_review": "review"}.get(case["agent"], case["agent"])
            rows.append({"id": case["id"], "agent": case["agent"], "status": "not_executed",
                         "reason": guards.get(phase, {}).get("status", "not_requested"), "metrics": None})
            continue
        response = item["response"]
        row = {"id": case["id"], "agent": case["agent"], "input_kind": case["input_kind"], "status": response["status"],
               "seconds": item["seconds"], "record": item["record"], "response_sha256": response_hash(response)}
        if case["agent"] == "code_review":
            findings = (response.get("data") or {}).get("findings", [])
            row["review_signal"] = review_reference_signal(case, findings)
            row["citation_checks"] = diff_citation_checks((DATA / case["input_file"]).read_text(encoding="utf-8"), findings)
        if case["agent"] == "repo_qa":
            trace = item.get("retrieval_trace")
            row["reranked_metrics"] = ranked_reference_metrics(case, trace["ranked_chunks"]) if trace else None
            row["citation_checks"] = item.get("citation_checks")
        if case["agent"] == "test_gen":
            row["execution"] = (response.get("data") or {}).get("execution")
            artifact = (response.get("data") or {}).get("artifact")
            if artifact:
                manifest = read(ROOT / item["preserved_artifact"] / "manifest.json")
                row["target_source_hash_matches"] = manifest["files"][case["path"]] == case["reference"]["locations"][0]["file_sha256"]
        if case["agent"] == "bug_locator":
            row["evaluation_scope"] = item.get("evaluation_scope", "full_agent")
            row["citation_checks"] = item.get("citation_checks")
            row["candidate_count"] = len((response.get("data") or {}).get("candidates", []))
        assessment = assessments.get(case["id"])
        if assessment and assessment["response_sha256"] == row["response_sha256"]:
            row["source_review"] = assessment
        rows.append(row)
    counts = {status: sum(r["status"] == status for r in rows) for status in ("done", "partial", "failed", "not_executed")}
    measured = [r["reranked_metrics"] for r in rows if r.get("reranked_metrics") is not None]
    rag_metrics = {"measured_queries": len(measured),
        "reference_symbol_recall_at_5_macro": sum(m["reference_symbol_recall"] for m in measured)/len(measured) if measured else None,
        "mrr_at_5_macro": sum(m["reciprocal_rank"] for m in measured)/len(measured) if measured else None,
        "note": "Only real reranked lists; unexecuted tasks remain null, not zero and not borrowed synthetic results."}
    summary = {"date": datetime.now(timezone(timedelta(hours=8))).date().isoformat(), "last_updated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(), "dataset_id": dataset()["dataset_id"], "dataset_revision": dataset().get("revision"), "status": "partial_evaluation_pending_real_rag" if counts["not_executed"] else "execution_completed_needs_source_review",
        "cases": rows, "case_status_counts": counts, "latest_phase_supervision": guards,
        "reproductions": captures, "dataset_sha256": current_hash, "excluded_incompatible_or_guard_records": excluded_records,
        "rag_metrics": rag_metrics,
        "agent_code_modified": False, "source_review_is_human_label": False,
        "limitations": ["9 purposive tasks/views from one project, only2 independent defect groups", "Questions/rubrics are assistant-authored and source-verified, not upstream official or human-annotated questions", "Public historical code may occur in model training data", "Partial review gold is not exhaustive; no overall precision claim", "Regression capture is independently authored, not a Test Gen output", "Bug300 32-bit failure was reported upstream, not reproduced on this64-bit runner", "A correct source location does not prove the model's reasoning", "Unexecuted resource-blocked tasks are neither wrong answers nor successful evaluations"]}
    if not counts["not_executed"] and all("source_review" in row for row in rows):
        summary["status"] = "execution_completed_assistant_source_reviewed"
    target = args.output.resolve() if args.output else results / "oss_python_v1_summary.json"
    if args.output and (not target.is_relative_to(results) or target.exists()):
        raise ValueError("Choose a new summary file within evaluation/results")
    write(target, summary)
    print(json.dumps({"status": summary["status"], "counts": counts}))


if __name__ == "__main__":
    main()
