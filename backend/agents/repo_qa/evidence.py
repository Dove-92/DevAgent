"""Repo QA-specific source evidence rules; no model-score fabrication or global tuning."""
import ast
import builtins
import re
import textwrap


def plain_symbols(question):
    values = re.findall(r"(?<![\w/])(?:[A-Za-z_][A-Za-z0-9_]*\.)*[A-Za-z_][A-Za-z0-9_]*(?![\w/])", question)
    return list(dict.fromkeys(value for value in values if ("_" in value or "." in value)
        and not value.endswith((".py", ".md")) and all(p.isidentifier() for p in value.split("."))
        and not hasattr(builtins, value)))[:4]


def asks_for_definition(question):
    return bool(re.search(r"源码|实现|函数|方法|定义|\b(?:source|implement(?:ation)?|function|method|class|definition)\b", question, re.I))


def definition_matches(chunk, symbol):
    if chunk.source.symbol != symbol or not chunk.source.file_path.lower().endswith(".py"):
        return False
    try:
        tree = ast.parse(textwrap.dedent(chunk.content))
    except SyntaxError:
        return False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol.rsplit(".",1)[-1]:
            meaningful = [item for item in node.body if not isinstance(item, ast.Pass)
                and not (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant)
                         and (isinstance(item.value.value, str) or item.value.value is Ellipsis))]
            return bool(meaningful)
    return False


def direct_definitions(candidates, symbols, paths=()):
    result = []
    for symbol in symbols:
        matches = {c.id:c for c in candidates if definition_matches(c,symbol)
                   and (not paths or c.source.file_path in paths)}
        if len(matches) != 1:
            return []  # Missing or ambiguous definitions do not establish the requested fact.
        result.append(next(iter(matches.values())))
    return result


def local_helpers(chunk):
    try:
        tree = ast.parse(textwrap.dedent(chunk.content))
    except SyntaxError:
        return []
    return list(dict.fromkeys(node.func.id for node in ast.walk(tree)
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name)
        and not hasattr(builtins,node.func.id)))[:3]


def evidence_decision(ranked, score, threshold, symbols, definitions):
    if symbols:
        ranked_ids = {item.chunk.id for item in ranked}
        if len(definitions) == len(symbols) and all(c.id in ranked_ids for c in definitions):
            return True, "verified_definition"
        return False, "missing_or_ambiguous_definition"
    return bool(ranked and score is not None and score >= threshold), "semantic_threshold"
