"""Deterministic evidence metrics; semantic correctness still needs source review."""


def diff_citation_checks(patch, findings):
    from backend.core.diff_parser import parse_unified_diff
    parsed = parse_unified_diff(patch)
    checks = []
    for finding in findings:
        ref = finding["location"]
        lines = set()
        for file in parsed.files:
            if (file.new_path if ref["side"] == "RIGHT" else file.old_path) == ref["file_path"]:
                for hunk in file.hunks:
                    lines.update((line.new_line if ref["side"] == "RIGHT" else line.old_line) for line in hunk.lines)
        checks.append(ref["patch_hash"] == parsed.patch_hash and all(
            line in lines for line in range(ref["start_line"], ref["end_line"] + 1)))
    return {"references_checked": len(checks), "valid_diff_positions": sum(checks),
            "scope": "Position/hash only; does not establish that the reported defect is real"}


def ranked_reference_metrics(case, ranked, k=5):
    expected = {(r["file_path"], r["symbol"]) for r in case["reference"]["locations"]}
    keys = [(r["source"]["file_path"], r["source"]["symbol"]) for r in ranked[:k]]
    found = expected.intersection(keys)
    positions = [n for n, key in enumerate(keys, 1) if key in expected]
    return {"k": k, "reference_symbol_recall": len(found) / len(expected),
            "reciprocal_rank": 1 / min(positions) if positions else 0,
            "reference_symbols": len(expected), "matched_symbols": len(found),
            "scope": "Reranked top-K, source-verified but incomplete relevance labels; not Milvus pre-rerank recall"}


def review_reference_signal(case, findings):
    known = case["reference"]["known_findings"]
    signals = []
    for expected in known:
        signals.append(any(f["location"]["file_path"] == expected["file_path"]
            and f["location"]["side"] == "RIGHT"
            and f["location"]["start_line"] <= expected["new_lines"][1]
            and f["location"]["end_line"] >= expected["new_lines"][0]
            and expected["term"] in " ".join(str(f[key]) for key in ("condition", "evidence", "suggestion"))
            for f in findings))
    return {"known_issues": len(known), "known_issue_signals": sum(signals),
            "findings": len(findings), "scope": "Partial gold; unmatched findings are not automatically false positives"}
