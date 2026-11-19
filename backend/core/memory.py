"""Small in-process LangGraph memory helpers adapted from EduAgent."""

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage
from langgraph.checkpoint.memory import MemorySaver

from backend.core.logger import get_logger

logger = get_logger(__name__)
_memory_savers: dict[str, MemorySaver] = {}


def get_memory_saver(graph_name: str = "orchestrator") -> MemorySaver:
    """Return one saver per graph schema; memory is lost on process restart."""
    if graph_name not in _memory_savers:
        _memory_savers[graph_name] = MemorySaver()
        logger.info("memory.saver_initialized", graph=graph_name)
    return _memory_savers[graph_name]


def build_thread_id(user_id: str, session_id: str, repo_id: str | None = None) -> str:
    return f"user:{user_id}:repo:{repo_id or 'none'}:session:{session_id}"


def messages_to_remove(messages: list[BaseMessage], window_rounds: int = 10) -> list[RemoveMessage]:
    """Delete old dialogue from an add_messages reducer, rather than returning a slice."""
    dialogue = [message for message in messages if isinstance(message, (HumanMessage, AIMessage))]
    overflow = dialogue[:max(0, len(dialogue) - window_rounds * 2)]
    return [RemoveMessage(id=message.id) for message in overflow if message.id]
