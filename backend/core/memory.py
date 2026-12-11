"""Small in-process LangGraph memory helpers."""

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
    # Repository remains task input; changing it must not fork the conversation.
    return f"user:{user_id}:session:{session_id}"


MAX_SESSION_MESSAGES = 200
MAX_SESSION_CHARS = 1_000_000


def history_window(messages: list[BaseMessage], window_rounds: int = 6,
                   max_chars: int = 18000, message_chars: int = 6000) -> list[BaseMessage]:
    """Copy recent complete rounds for a model, without mutating saved messages."""
    rounds: list[list[BaseMessage]] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            rounds.append([message])
        elif isinstance(message, AIMessage) and rounds and len(rounds[-1]) == 1:
            rounds[-1].append(message)
    selected: list[list[BaseMessage]] = []
    remaining = max_chars
    for pair in reversed([pair for pair in rounds if len(pair) == 2][-window_rounds:]):
        clipped = []
        for message in pair:
            content = str(message.content)
            if len(content) > message_chars:
                marker = '\n[历史消息节选，内容有省略]\n'
                head = (message_chars - len(marker)) // 2
                content = content[:head] + marker + content[-(message_chars - len(marker) - head):]
            clipped.append(message.model_copy(update={"content": content}))
        size = sum(len(message.content) for message in clipped)
        if size > remaining:
            break
        selected.append(clipped)
        remaining -= size
    return [message for pair in reversed(selected) for message in pair]


def messages_to_remove(messages: list[BaseMessage], window_rounds: int = 10) -> list[RemoveMessage]:
    """Delete old dialogue from an add_messages reducer, rather than returning a slice."""
    dialogue = [message for message in messages if isinstance(message, (HumanMessage, AIMessage))]
    overflow = dialogue[:max(0, len(dialogue) - window_rounds * 2)]
    return [RemoveMessage(id=message.id) for message in overflow if message.id]
