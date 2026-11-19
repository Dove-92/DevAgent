"""Trusted node adapters; model output never selects tool, identity or snapshot."""
import hashlib

from backend.agents.contracts import SourceRef
from backend.core.repo_access import failure
from backend.mcp.client import call_mcp_tool


async def verify_sources(sources, *, context, agent_type):
    for value in sources:
        source = SourceRef.model_validate(value)
        result = await call_mcp_tool('read_file', {'repo_id': str(source.repository), 'commit': source.commit,
            'path': source.file_path, 'start_line': source.start_line, 'end_line': source.end_line},
            context=context, agent_type=agent_type)
        actual = result.source
        if (result.truncated or (actual.repository, actual.commit, actual.file_path, actual.start_line, actual.end_line)
                != (source.repository, source.commit, source.file_path, source.start_line, source.end_line)
                or hashlib.sha256(result.content.encode()).hexdigest() != source.content_hash
                or actual.content_hash != source.content_hash):
            raise failure('INVALID_SOURCE', 'MCP source differs from the selected committed evidence.')
