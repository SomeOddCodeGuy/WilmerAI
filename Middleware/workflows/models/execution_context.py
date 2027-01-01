# Middleware/workflows/models/execution_context.py
"""Execution data for individual nodes and synchronous conversation chunks."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, TYPE_CHECKING

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

# Forward reference to avoid circular imports
if TYPE_CHECKING:
    from Middleware.models.llm_handler import LlmHandler
    from Middleware.workflows.managers.workflow_variable_manager import WorkflowVariableManager


@dataclass
class ChunkProgress:
    """Track whether a chunk child can stop for a safe memory retry.

    Attributes:
        retry_safe (bool): False once a node with independent effects starts.
        pending (bool): Stop this child and withhold its cursor update.
        group_number (int): Count of committed groups before this child.
        earlier_hashes (set[str]): Content hashes already seen before this group.
    """
    retry_safe: bool = True
    pending: bool = False
    group_number: int = 0
    earlier_hashes: set[str] = field(default_factory=set)


# A chunk can run several nested workflows, each with its own ExecutionContext.
active_chunk: ContextVar[ChunkProgress | None] = ContextVar("active_chunk", default=None)


def defer_chunk_memory() -> None:
    """Leave a failed memory group pending unless repeating it risks duplicating effects."""
    progress = active_chunk.get()
    if progress is None:
        return
    if progress.retry_safe:
        progress.pending = True
    else:
        get_sensitive_logger(__name__).warning(
            "Chunk memory failed after another action. Continuing without a group retry. "
            "Run memory before other actions to allow retries.")


@dataclass
class NodeExecutionInfo:
    """
    Tracks execution details for a single node in a workflow.

    Attributes:
        node_index (int): The 1-based index of the node in the workflow.
        node_type (str): The type of the node (e.g., "Standard", "GetCustomFile").
        node_name (str): The title or agentName of the node, or "N/A" if not available.
        endpoint_name (str): The name of the endpoint used, or "N/A" if not applicable.
        endpoint_url (str): The URL of the endpoint (host:port), or "N/A" if not applicable.
        execution_time_seconds (float): The time taken to execute the node in seconds.
    """
    node_index: int
    node_type: str
    node_name: str
    endpoint_name: str
    endpoint_url: str
    execution_time_seconds: float

    def format_time(self) -> str:
        """Returns a formatted time string with appropriate units."""
        if self.execution_time_seconds == 1.0:
            return "1 second"
        elif self.execution_time_seconds < 1.0:
            return f"{self.execution_time_seconds:.2f} seconds"
        else:
            return f"{self.execution_time_seconds:.1f} seconds"

    def __str__(self) -> str:
        return (f"Node {self.node_index}: {self.node_type} || "
                f"'{self.node_name}' || {self.endpoint_name} || "
                f"{self.endpoint_url} || {self.format_time()}")


@dataclass(repr=False)
class ExecutionContext:
    """
    A unified context object holding all state for a single node's execution.

    Attributes:
        request_id (str): The unique identifier for the incoming request.
        workflow_id (str): The identifier for the current workflow being executed.
        discussion_id (Optional[str]): The identifier for the conversation or discussion thread.
        config (Dict[str, Any]): The configuration specific to the current node being executed.
        messages (List[Dict[str, Any]]): The complete history of the conversation.
            Each message has 'role' and 'content' (str) keys, and may optionally
            include an 'images' key containing a list of image data strings.
        stream (bool): A flag indicating whether the final response should be streamed.
        workflow_config (Dict[str, Any]): The top-level configuration for the entire workflow.
        agent_inputs (Dict[str, Any]): Inputs passed from a parent workflow to a sub-workflow.
        agent_outputs (Dict[str, Any]): Outputs from previously executed nodes in the current workflow.
        llm_handler (Optional['LlmHandler']): The language model handler instance for the current node.
        workflow_variable_service (Optional['WorkflowVariableManager']): The service for resolving dynamic variables.
        workflow_manager (Optional[Any]): A reference to the main workflow manager, used for invoking sub-workflows.
        node_handlers (Dict[str, Any]): A registry of all available node handlers.
    """
    # --- Fields WITHOUT default values ---
    request_id: str
    workflow_id: str
    discussion_id: Optional[str]
    config: Dict[str, Any]
    messages: List[Dict[str, Any]]
    stream: bool

    # --- Fields WITH default values ---
    workflow_config: Dict[str, Any] = field(default_factory=dict)
    agent_inputs: Dict[str, Any] = field(default_factory=dict)
    agent_outputs: Dict[str, Any] = field(default_factory=dict)
    llm_handler: Optional['LlmHandler'] = None
    workflow_variable_service: Optional['WorkflowVariableManager'] = None
    workflow_manager: Optional[Any] = None
    node_handlers: Dict[str, Any] = field(default_factory=dict)
    # WARNING: Contains the raw API key. This object must never be serialized,
    # logged, or persisted. It exists only as an in-memory carrier during
    # request processing.
    api_key: Optional[str] = None
    # Pre-computed from api_key to avoid repeated PBKDF2 derivation per request.
    encryption_key: Optional[bytes] = None
    api_key_hash: Optional[str] = None
    # Tool definitions and selection policy from the incoming request.
    # Stored in OpenAI format (the common denominator for OpenAI and Ollama);
    # backend handlers convert to their native format as needed.
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None
