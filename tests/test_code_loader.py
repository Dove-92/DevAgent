from uuid import uuid4

import pytest

from backend.core.code_loader import chunk_source, make_chunk, parse_python, chunk_markdown
from backend.core.knowledge_base import fit_token_budget

REPO, COMMIT = uuid4(), "a" * 40


def test_ast_symbols_decorators_async_nested_and_module_gaps():
    source = 'VALUE = 1\n\ndef deco(f):\n    return f\n\nclass Store:\n    """Store header."""\n    size = 0\n\n    @deco\n    async def read(self):\n        def nested():\n            return VALUE\n        return nested()\n\nTAIL = 2\n'
    chunks, fallback = chunk_source(REPO, COMMIT, "store.py", source)
    assert not fallback
    method = next(c for c in chunks if c.source.symbol == "Store.read")
    assert method.source.start_line == 10 and method.source.end_line == 14
    assert "def nested" in method.content
    assert any(c.source.symbol == "Store" and "size = 0" in c.content for c in chunks)
    assert any("TAIL = 2" in c.content and c.source.symbol == "<module>" for c in chunks)
    covered = set()
    for c in chunks:
        assert c.content in "\n".join(source.split("\n")[c.source.start_line - 1:c.source.end_line])
        covered.update(range(c.source.start_line, c.source.end_line + 1))
    assert all(i in covered for i, line in enumerate(source.split("\n"), 1) if line.strip())


def test_parser_does_not_import_or_execute_source():
    chunks, _ = chunk_source(REPO, COMMIT, "danger.py", 'raise RuntimeError("never execute")\n')
    assert "RuntimeError" in chunks[0].content


def test_syntax_error_has_explicit_line_window_fallback():
    chunks, fallback = chunk_source(REPO, COMMIT, "broken.py", "def incomplete(:\n    pass\n")
    assert fallback and chunks[0].source.start_line == 1


def test_markdown_fences_do_not_create_fake_sections():
    source = "# Real\ntext\n```python\n# not a heading\nprint(1)\n```\n## Next\nmore\n"
    ranges = chunk_markdown(source)
    assert [(s, e, title) for s, e, title in ranges] == [(1, 6, "Real"), (7, 9, "Next")]


def test_long_unicode_lines_keep_line_and_byte_limits():
    text = "# Title\n" + "界" * 6000
    chunks, _ = chunk_source(REPO, COMMIT, "doc.md", text)
    assert all(len(c.content.encode()) <= 7000 for c in chunks)
    fragments = [c for c in chunks if c.source.start_line == c.source.end_line == 2]
    assert len(fragments) >= 2 and all(c.content in text.split("\n")[1] for c in fragments)


def test_windows_have_overlap_and_full_content_hash():
    text = "\n".join(f"line {i}" for i in range(180))
    chunks, _ = chunk_source(REPO, COMMIT, "doc.md", text)
    assert [(c.source.start_line, c.source.end_line) for c in chunks] == [(1, 80), (71, 150), (141, 180)]
    one = make_chunk(REPO, COMMIT, "x.py", "f", 1, 1, "a" * 100 + "one")
    two = make_chunk(REPO, COMMIT, "x.py", "f", 1, 1, "a" * 100 + "two")
    assert one.id != two.id and one.source.content_hash != two.source.content_hash


def test_split_for_real_token_budget_happens_before_encoding():
    class Tokenizer:
        def encode(self, value, **kwargs): return list(value)
    chunk = make_chunk(REPO, COMMIT, "x.py", "f", 1, 3, "abcde\nfghij\nklmno")
    parts = fit_token_budget([chunk], Tokenizer(), max_tokens=8)
    assert len(parts) > 1 and all(len(p.content) <= 8 for p in parts)
    assert all(p.content in "\n".join(chunk.content.split("\n")[p.source.start_line - 1:p.source.end_line]) for p in parts)
