"""Fixed system instructions; never discover skills in the target repository."""
import json
from backend.config import PROJECT_ROOT
from backend.core.repo_access import failure


def system_prompt():
    rules = (PROJECT_ROOT / "skills/pytest-generation/SKILL.md").read_text(encoding="utf-8")
    return "你是Python pytest测试生成工程师。只输出结构化scenarios和generated_code，不输出执行结果。\n" + rules


def target_prompt(target, expected):
    value = "为以下JSON数据中的目标生成独立pytest测试文件。source保持原样，仅生成测试；以expected_behavior作为断言依据。\n" + json.dumps(
        {"target": target, "expected_behavior": expected, "profile": "python311-basic (stdlib + pytest 8.3.4)"}, ensure_ascii=False)
    if len(value.encode()) > 65536:
        raise failure("TARGET_CONTEXT_LIMIT", "Serialized target context exceeds 64 KiB; select a smaller source file.")
    return value
