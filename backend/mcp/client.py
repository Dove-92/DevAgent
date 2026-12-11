"""Official SDK client for this application's local tools; no arbitrary server URLs."""
import asyncio
import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from backend.agents.test_gen.state import ExecutionResult
from backend.config import get_settings
from backend.core.exceptions import DevAgentBaseError
from backend.mcp.dev_tools_server import TOOLS, FileResult, SearchResult


async def call_mcp_tool(tool_name, arguments, *, settings=None, httpx_client_factory=None, context=None, agent_type=None):
    if tool_name not in TOOLS:
        raise ValueError('Unknown local tool.')
    arguments = TOOLS[tool_name].model_validate(arguments).model_dump(mode='json')
    if context is None:
        raise ValueError('Trusted execution context is required.')
    settings = settings or get_settings()
    headers = {'Authorization': 'Bearer ' + settings.mcp_api_key.get_secret_value()}
    if context is not None:
        allowed = {'code_review': {'read_file', 'search_code'}, 'repo_qa': {'read_file', 'search_code'},
                   'bug_locator': {'read_file', 'search_code'}, 'test_gen': {'read_file', 'run_pytest'}}
        if tool_name not in allowed.get(agent_type, set()):
            raise ValueError('Tool is not allowed for this Agent.')
        if tool_name == 'run_pytest' and arguments['report_id'] != str(context.request_id):
            raise ValueError('Execution requires the trusted current report.')
        headers.update({'X-DevAgent-User': str(context.user_id), 'X-DevAgent-Request': str(context.request_id),
                        'X-DevAgent-Session': str(context.session_id), 'X-DevAgent-Agent': agent_type})
    try:
        async with asyncio.timeout(120 if tool_name == 'run_pytest' else 30):
            options = {'headers': headers,
                       'timeout': httpx.Timeout(110, connect=15)}
            client = httpx_client_factory(**options) if httpx_client_factory else httpx.AsyncClient(**options, trust_env=False)
            async with client:
                async with streamable_http_client(settings.dev_tools_mcp_url, http_client=client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(tool_name, arguments)
                        if result.isError or result.structuredContent is None:
                            raise ValueError('Local tool returned an error or no structured result.')
                        schema = {'read_file': FileResult, 'search_code': SearchResult, 'run_pytest': ExecutionResult}[tool_name]
                        return schema.model_validate(result.structuredContent)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise DevAgentBaseError('Local MCP call failed; execution outcome may require inspection.',
                                retryable=False) from None
