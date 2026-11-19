"""Numbered, byte-bounded source context shared without Agent dependencies."""


def assemble_context(ranked, *, pinned=()):
    parts, sources, warnings, size = [], [], [], 0
    items = [(chunk, False) for chunk in pinned] + [(item.chunk, item.prefix_windowed) for item in ranked[:3]]
    seen = set()
    for chunk, prefix_windowed in items:
        if pinned and chunk.id in seen:
            continue
        seen.add(chunk.id)
        if len(sources) == 3:
            break
        source = chunk.source
        block = f"[来源{len(sources) + 1}] {source.file_path} / {source.symbol or ''} / commit={source.commit} / L{source.start_line}-L{source.end_line}\n{chunk.content}"
        if size + len(block.encode()) > 24000:
            warnings.append("CONTEXT_BUDGET: some complete chunks were not included.")
            continue
        parts.append(block)
        sources.append(source)
        size += len(block.encode())
        if prefix_windowed:
            warnings.append("RERANK_PREFIX_WINDOW: reranker scored a token-budgeted prefix; context retains the full chunk.")
    return "\n\n".join(parts), sources, list(dict.fromkeys(warnings))
