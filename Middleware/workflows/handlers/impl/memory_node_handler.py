# Middleware/workflows/handlers/impl/memory_node_handler.py
"""Route memory nodes and update rolling summaries from saved memory chunks."""

from dataclasses import replace as dc_replace
from typing import Any, Callable

from Middleware.exceptions.invalid_llm_response_error import InvalidLlmResponseError
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.services.memory_service import MemoryService, get_summary_lock
from Middleware.utilities.config_utils import get_discussion_chat_summary_file_path, get_discussion_memory_file_path
from Middleware.utilities.file_utils import read_chunks_with_hashes, update_chunks_with_hashes
from Middleware.utilities.hashing_utils import extract_text_blocks_from_hashed_chunks
from Middleware.utilities.memory_source_utils import has_usable_memory
from Middleware.utilities.recovery_utils import report_degradation
from Middleware.utilities.streaming_utils import stream_static_content
from Middleware.workflows.handlers.base.base_workflow_node_handler import BaseHandler
from Middleware.workflows.models.execution_context import ExecutionContext, defer_chunk_memory
from Middleware.workflows.tools.slow_but_quality_rag_tool import SlowButQualityRAGTool, fill_memory_prompt

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


class MemoryNodeHandler(BaseHandler):
    """
    Handles workflow nodes related to conversational memory.

    This class centralizes the logic for various memory operations, acting as a
    router that dispatches tasks to specific methods based on the node's 'type'
    from the workflow configuration. It is initialized with bound methods from
    the WorkflowManager to allow it to trigger memory-parsing sub-workflows.
    """

    def __init__(self, workflow_manager: Any, workflow_variable_service: Any,
                 process_file_memories_func: Callable, handle_recent_memory_parser_func: Callable,
                 handle_full_chat_summary_parser_func: Callable, handle_conversation_memory_parser_func: Callable,
                 **kwargs):
        """
        Initializes the MemoryNodeHandler and its dependencies.

        Args:
            workflow_manager (Any): The central workflow manager instance.
            workflow_variable_service (Any): The service for variable substitution.
            process_file_memories_func (Callable): Function to process file-based memories.
            handle_recent_memory_parser_func (Callable): Function to parse recent memories.
            handle_full_chat_summary_parser_func (Callable): Function to parse the full chat summary.
            handle_conversation_memory_parser_func (Callable): Function to parse conversation memory.
            **kwargs: Additional keyword arguments for the base handler.
        """
        super().__init__(workflow_manager, workflow_variable_service, **kwargs)
        self._process_file_memories = process_file_memories_func
        self._handle_recent_memory_parser = handle_recent_memory_parser_func
        self._handle_full_chat_summary_parser = handle_full_chat_summary_parser_func
        self._handle_conversation_memory_parser = handle_conversation_memory_parser_func

        self.memory_service = MemoryService()
        self.slow_but_quality_rag_service = SlowButQualityRAGTool()

    def handle(self, context: ExecutionContext) -> Any:
        """
        Routes a memory-related node to the appropriate internal handler method.

        Args:
            context (ExecutionContext): The runtime context for the current node.

        Returns:
            Any: The result of the memory operation. File readers and rolling summaries
                return token generators when responding to a streaming request.
        """
        node_type = context.config.get("type")
        logger.debug(f"MemoryNodeHandler handling node of type: {node_type}")

        if node_type == "VectorMemorySearch":
            if not context.discussion_id:
                return "Cannot perform VectorMemorySearch without a discussionId."
            keywords_input = context.config.get("input", "")
            keywords = self.workflow_variable_service.apply_variables(keywords_input, context)
            limit = context.config.get("limit", 5)
            semantic_query_input = context.config.get("semanticQuery", "")
            semantic_query = (self.workflow_variable_service.apply_variables(semantic_query_input, context)
                              if semantic_query_input else None)
            return self.memory_service.search_vector_memories(
                context.discussion_id, keywords, limit, api_key_hash=context.api_key_hash,
                bm25_weights=context.config.get("bm25Weights"),
                use_recency=context.config.get("useRecencyScoring", False),
                include_dates=context.config.get("includeDates", False),
                search_mode=context.config.get("searchMode", "keyword"),
                semantic_query=semantic_query,
                embedding_endpoint_name=context.config.get("embeddingEndpointName"),
                use_entity_expansion=context.config.get("useEntityExpansion", False),
                request_id=context.request_id
            )

        elif node_type == "ConversationMemory":
            if not context.discussion_id:
                return "There are not yet any memories"
            return self._handle_conversation_memory_parser(context.request_id, context.discussion_id, context.messages,
                                                                api_key=context.api_key)

        elif node_type == "FullChatSummary":
            return self._handle_full_chat_summary(context)

        elif node_type == "RecentMemory":
            if context.discussion_id is not None:
                self._handle_memory_file(context, force_file_memory=True)
            return self._handle_recent_memory_parser(context.request_id, context.discussion_id, context.messages,
                                                        api_key=context.api_key)

        elif node_type == "RecentMemorySummarizerTool":
            memories = self.memory_service.get_recent_memories(
                context.messages, context.discussion_id, context.config["maxTurnsToPull"],
                context.config["maxSummaryChunksFromFile"],
                context.config.get("lookbackStart", 0),
                encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
            custom_delimiter = context.config.get("customDelimiter")
            # Memory chunks are stored and returned joined by the internal '--ChunkBreak--'
            # sentinel.  If the workflow node specifies a custom delimiter, replace the
            # sentinel with it before returning so the LLM sees the intended separator.
            if custom_delimiter is not None and memories is not None:
                return memories.replace("--ChunkBreak--", custom_delimiter)
            elif memories is not None:
                return memories
            else:
                return "There are not yet any memories"

        elif node_type == "ChatSummaryMemoryGatheringTool":
            return self.memory_service.get_chat_summary_memories(context.messages, context.discussion_id,
                                                                 context.config["maxTurnsToPull"],
                                                                 encryption_key=context.encryption_key,
                                                                 api_key_hash=context.api_key_hash)

        elif node_type in ("GetCurrentSummaryFromFile", "GetCurrentMemoryFromFile", "GetCurrentStateDocument"):
            result = self._read_current_file(context)
            return stream_static_content(result) if context.stream else result

        elif node_type == "chatSummarySummarizer":
            result = (self._handle_process_chat_summary(context) if context.discussion_id
                      else "There is not yet a summary file")
            return stream_static_content(result) if context.stream else result

        elif node_type == "WriteCurrentSummaryToFileAndReturnIt":
            return self._save_summary_to_file(context)

        elif node_type == "QualityMemory":
            return self._handle_quality_memory_workflow(context)

        else:
            raise ValueError(f"MemoryNodeHandler received unhandled node type: {node_type}")

    def _read_current_file(self, context: ExecutionContext) -> str:
        """Read optional discussion context without treating access failure as absence.

        Args:
            context (ExecutionContext): Reader configuration and discussion credentials.

        Returns:
            str: Saved text, the node's usual missing-data value or empty text on access failure.
        """
        node_type = context.config["type"]
        try:
            if node_type == "GetCurrentSummaryFromFile":
                if not context.discussion_id:
                    return "There is not yet a summary file"
                return self.memory_service.get_current_summary(
                    context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
            if node_type == "GetCurrentMemoryFromFile":
                if not context.discussion_id:
                    return "There are not yet any memories"
                memories = self.memory_service.get_current_memories(
                    context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
                return context.config.get("customDelimiter", "--ChunkBreak--").join(memories)
            if not context.discussion_id:
                return "No state document has been created yet"
            return self.memory_service.get_current_state_document(
                context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
        except OSError:
            report_degradation("Discussion memory",
                               "Cannot read the requested file. Continuing without it. Check storage access.")
            return ""

    def _handle_memory_file(self, context: ExecutionContext, force_file_memory: bool = False) -> Any:
        """
        Delegates to the RAG tool to handle the full memory creation workflow.

        Args:
            context (ExecutionContext): The runtime context for the current node.
            force_file_memory (bool): Use file storage even for a vector discussion.

        Returns:
            Any: The result from the memory creation process.
        """
        try:
            return self.slow_but_quality_rag_service.handle_discussion_id_flow(context, force_file_memory)
        except (OSError, InvalidLlmResponseError):
            report_degradation("Discussion memory", "Update deferred. Check storage and the memory endpoint.")
            defer_chunk_memory()
            return None

    def _save_summary_to_file(self, context: ExecutionContext, summary_override: str = None,
                              last_hash_override: str = None, *,
                              expected_summary: list[tuple[str, str]] | None = None) -> str | None:
        """
        Saves a generated chat summary to its dedicated file.

        Args:
            context (ExecutionContext): The runtime context for the current node.
            summary_override (str, optional): A summary string to use instead of one
                from the context. Defaults to None.
            last_hash_override (str, optional): A hash to associate with the summary
                instead of the latest one from the memory file. Defaults to None.
            expected_summary (list | None): Required predecessor for an automatic update.
                Explicit saves omit this check.

        Returns:
            str | None: The saved text, the input in stateless mode or None if another update won.
        """
        if summary_override is None:
            if "input" not in context.config:
                raise ValueError("No 'input' found in config for saving summary.")
            summary_input = context.config["input"]
            summary = self.workflow_variable_service.apply_variables(summary_input, context)
        else:
            summary = summary_override

        if context.discussion_id is None:
            return summary

        with get_summary_lock(context.discussion_id, context.api_key_hash):
            if last_hash_override is None:
                memory_filepath = get_discussion_memory_file_path(context.discussion_id, api_key_hash=context.api_key_hash)
                hashed_chunks = read_chunks_with_hashes(memory_filepath, encryption_key=context.encryption_key)
                if not hashed_chunks:
                    raise ValueError("Cannot save summary without a last hash and no memory chunks exist.")
                last_hash_override = hashed_chunks[-1][1]

            filepath = get_discussion_chat_summary_file_path(context.discussion_id, api_key_hash=context.api_key_hash)
            if expected_summary is not None:
                current = read_chunks_with_hashes(filepath, encryption_key=context.encryption_key)
                if current != expected_summary:
                    return None

            logger.debug(f"Saving summary to file:\n{summary}")
            update_chunks_with_hashes([(summary, last_hash_override)], filepath, "overwrite",
                                      encryption_key=context.encryption_key)
        return summary

    @staticmethod
    def _dispatch_summary(context: ExecutionContext) -> str | None:
        """Generate a recap without discarding an accepted summary on provider failure.

        Args:
            context (ExecutionContext): Node and prompts for this update.

        Returns:
            str | None: Complete text, or None to keep the current bookmark.
        """
        try:
            summary = LLMDispatchService.dispatch(context=context)
        except (OSError, InvalidLlmResponseError):
            summary = None
        if has_usable_memory(summary, context.messages):
            return summary
        report_degradation("Chat summary", "No usable update. Keeping saved progress. Check the memory endpoint.")
        return None

    def _handle_process_chat_summary(self, context: ExecutionContext) -> str:
        """Use the same saved summary for the prompt, batch selection and publication check.

        Args:
            context (ExecutionContext): Node configuration and discussion credentials.

        Returns:
            str: Latest accepted text, the missing-summary value for a new discussion,
                or empty text when the summary cannot be read.
        """
        current = ""
        try:
            snapshot = self.memory_service.get_summary_chunks(
                context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
            current = snapshot[0][0] if snapshot else "There is not yet a summary file"
            pending = self.memory_service.get_latest_memory_chunks_with_hashes_since_last_summary(
                context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash,
                summary_chunks=snapshot)
        except OSError:
            report_degradation("Chat summary", "Cannot read summary inputs. Update deferred. Check storage access.")
            return current

        if not pending:
            return current

        system_prompt = context.config.get("systemPrompt", "")
        prompt = context.config.get("prompt", "")
        rolling = any(token in system_prompt or token in prompt for token in ("[CHAT_SUMMARY]", "[LATEST_MEMORIES]"))
        batch_size = max(1, context.config.get("loopIfMemoriesExceed", 3)) if rolling else len(pending)
        minimum = context.config.get("minMemoriesPerSummary", 3) if rolling else 1

        for start in range(0, len(pending), batch_size):
            remaining = len(pending) - start
            if remaining <= batch_size and remaining < minimum:
                break
            batch = pending[start:start + batch_size]
            request = context
            if rolling:
                values = {"[CHAT_SUMMARY]": current,
                          "[LATEST_MEMORIES]": '\n------------\n'.join(text for text, _ in batch)}
                request = dc_replace(context, config={
                    **context.config, "systemPrompt": fill_memory_prompt(system_prompt, values),
                    "prompt": fill_memory_prompt(prompt, values),
                })
            summary = self._dispatch_summary(request)
            if summary is None:
                break

            last_hash = batch[-1][1]
            try:
                saved = self._save_summary_to_file(context, summary_override=summary, last_hash_override=last_hash,
                                                   expected_summary=snapshot)
                if saved is None:
                    # A competing save invalidates the rest of this batch plan.
                    return self.memory_service.get_current_summary(
                        context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
            except OSError:
                report_degradation("Chat summary",
                                   "Cannot publish the update. Keeping saved progress. Check storage access.")
                break
            current = summary
            snapshot = [(summary, last_hash)]
        return current

    def _handle_full_chat_summary(self, context: ExecutionContext):
        """
        Determines if a full chat summary needs updating before returning it.

        Args:
            context (ExecutionContext): The runtime context for the current node.

        Returns:
            The updated chat summary string, a list of summary text blocks (when
            the existing summary is still current), "No summary found" if no
            summary file exists, or None if no discussionId is present.
        """
        if context.discussion_id is not None:
            if context.config.get("isManualConfig"):
                summary_chunk = self.memory_service.get_summary_chunks(
                    context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
                return extract_text_blocks_from_hashed_chunks(summary_chunk) if summary_chunk else "No summary found"

            self._handle_memory_file(context, force_file_memory=True)

            mem_filepath = get_discussion_memory_file_path(context.discussion_id, api_key_hash=context.api_key_hash)
            hashed_memory_chunks = read_chunks_with_hashes(mem_filepath, encryption_key=context.encryption_key)

            hashed_summary_chunk = self.memory_service.get_summary_chunks(
                context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)

            index = self.memory_service.find_how_many_new_memories_since_last_summary(hashed_summary_chunk,
                                                                                      hashed_memory_chunks)

            if index > 1 or index < 0:
                return self._handle_full_chat_summary_parser(context.request_id, context.discussion_id,
                                                             context.messages, api_key=context.api_key)
            else:
                return extract_text_blocks_from_hashed_chunks(hashed_summary_chunk)
        return None

    def _handle_quality_memory_workflow(self, context: ExecutionContext):
        """
        Handles the QualityMemory node by invoking the correct memory creation process.

        Persistent memory needs a discussion ID. Without one, use the stateless
        parser only when the user configured 'recentMemoryToolWorkflow'.

        Args:
            context (ExecutionContext): The runtime context for the current node.

        Returns:
            Any: The result from the invoked memory creation or parsing function, or a
                benign message when there is no discussion id and no fallback workflow.
        """
        if context.discussion_id is None:
            from Middleware.utilities.config_utils import get_active_recent_memory_tool_name
            fallback_workflow = get_active_recent_memory_tool_name()
            if not fallback_workflow:
                logger.info("QualityMemory: no discussionId on this request and no "
                            "recentMemoryToolWorkflow configured; skipping memory generation.")
                return "No discussionId on this request; memories were not generated."
            return self._handle_recent_memory_parser(context.request_id, None, context.messages,
                                                        api_key=context.api_key)
        else:
            return self._handle_memory_file(context)
