# Middleware/workflows/tools/slow_but_quality_rag_tool.py
"""Generate and retrieve file and vector memories for configured workflows."""

import json
import logging
import math
import os
import re
import threading
from copy import deepcopy
from dataclasses import replace as dc_replace
from typing import List, Dict, Any, Optional
from weakref import WeakValueDictionary

from Middleware.exceptions.early_termination_exception import EarlyTerminationException
from Middleware.models.generated_text import CappedText, has_complete_text
from Middleware.services.embedding_service import EmbeddingService
from Middleware.services.llm_service import LlmHandlerService
from Middleware.services.memory_service import MemoryService
from Middleware.utilities import vector_db_utils, vector_math_utils
from Middleware.utilities.config_utils import get_current_username, get_discussion_memory_file_path, get_endpoint_config, load_config, \
    get_discussion_id_workflow_path, get_discussion_condensation_tracker_file_path, get_estimation_level_multiplier, \
    get_discussion_state_document_file_path
from Middleware.utilities.file_utils import read_chunks_with_hashes, \
    update_chunks_with_hashes, read_condensation_tracker, write_condensation_tracker, \
    read_plain_text_file, write_plain_text_file
from Middleware.utilities.hashing_utils import extract_text_blocks_from_hashed_chunks, find_last_matching_hash_message, \
    chunk_messages_with_hashes, hash_content, hash_single_message, message_bookmarks
from Middleware.utilities.memory_lock_utils import get_memory_lock
from Middleware.utilities.memory_source_utils import has_usable_memory, retains_memory_source
from Middleware.utilities.prompt_extraction_utils import extract_last_n_turns
from Middleware.utilities.recovery_utils import report_degradation
from Middleware.utilities.search_utils import filter_keywords_by_speakers, advanced_search_in_chunks, search_in_chunks
from Middleware.utilities.text_utils import get_message_chunks, clear_out_user_assistant_from_chunks, \
    rough_estimate_token_length, escape_brackets_in_string
from Middleware.workflows.models.execution_context import ExecutionContext, active_chunk, defer_chunk_memory

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)

_live_condensation_locks = WeakValueDictionary()
_condensation_locks = {}
_condensation_locks_guard = threading.Lock()
_MAX_CONDENSATION_LOCKS = 500
# A concurrent request may spend several minutes condensing a large memory file.
_DEFAULT_CONDENSATION_LOCK_TIMEOUT_SECONDS = 600


def fill_memory_prompt(template: str, values: Dict[str, str]) -> str:
    """Insert literal memory data once, protecting braces during workflow formatting.

    Args:
        template (str): Authored prompt before workflow variable expansion.
        values (Dict[str, str]): Bracketed placeholders and their literal values.

    Returns:
        str: Prompt ready for the workflow variable manager.
    """
    pattern = "|".join(re.escape(key) for key in values)
    return re.sub(pattern, lambda match: escape_brackets_in_string(values[match[0]]), template)


def _get_condensation_lock(discussion_id: str, api_key_hash: Optional[str] = None) -> threading.Lock:
    """Look up the lock for automatic file generation and condensation.

    Args:
        discussion_id (str): Discussion owning the memory file.
        api_key_hash (str | None): Optional per-user storage namespace.

    Returns:
        threading.Lock: Shared file lock for the caller to acquire.
    """
    with _condensation_locks_guard:
        return get_memory_lock(discussion_id, api_key_hash, _live_condensation_locks,
                               _condensation_locks, _MAX_CONDENSATION_LOCKS)


class SlowButQualityRAGTool:
    """
    Handles the creation and storage of long-term conversational memories.

    This tool uses Large Language Models (LLMs) to perform Retrieval-Augmented
    Generation (RAG) on text chunks, generating summarized memories. It supports
    both file-based and vector-based memory storage and can be triggered via
    workflows to automatically process conversation history.
    """

    def __init__(self):
        """Use the memory service for saved summaries and retrieval."""
        self.memory_service = MemoryService()

    @staticmethod
    def _parse_llm_json_output(llm_output: str) -> Any:
        """
        Parses JSON from an LLM's output, accommodating markdown code blocks.

        Args:
            llm_output (str): The raw string output from the LLM.

        Returns:
            Any: The parsed Python dictionary or list, or None if parsing fails.
        """
        if not has_complete_text(llm_output):
            logger.warning("No complete text response to parse for vector memory.")
            return None
        # Keep mismatched outer delimiters so an unfinished array cannot pass as its first object.
        match = re.search(r'```json\s*([\s\S]*?)\s*```|([\[{][\s\S]*[\]}])', llm_output)
        if match:
            # Prioritize the content of the markdown block if present
            json_str = match.group(1) if match.group(1) is not None else match.group(2)
            try:
                return json.loads(json_str)
            except json.JSONDecodeError as e:
                logger.warning("Failed to decode extracted JSON at line %d, column %d.", e.lineno, e.colno)
                return None
            except (ValueError, RecursionError):
                logger.warning("Vector memory exceeded the JSON parser limits.")
                return None
        else:
            logger.warning("Could not find a JSON block or object in the LLM output.")
            return None

    @staticmethod
    def _vector_search_fields(record: object, index_topics: bool) -> dict | None:
        """Select text used for automatic vector memory storage and retrieval.

        Args:
            record (object): One decoded extraction result.
            index_topics (bool): Whether topics contribute to keyword search.

        Returns:
            dict | None: Search fields without nested data, or None for an unusable fact.
        """
        if not isinstance(record, dict) or not {'title', 'summary', 'entities', 'key_phrases'} <= record.keys():
            return None
        if not isinstance(record['title'], str) or not has_complete_text(record['summary']):
            return None
        fields = {'title': record['title'], 'summary': record['summary']}
        for key in ('entities', 'key_phrases', 'topics'):
            if key == 'topics' and (not index_topics or key not in record):
                continue
            value = record[key]
            if isinstance(value, list):
                fields[key] = [item for item in value if isinstance(item, str)]
            else:
                fields[key] = value if isinstance(value, str) else []
        return fields

    def generate_and_store_vector_memories(self, hashed_chunks: List[tuple], config: Dict,
                                            context: ExecutionContext) -> int:
        """
        Generates and stores structured vector memories from text chunks.

        This method processes text chunks, generates structured JSON metadata using
        an LLM or a sub-workflow, and stores the resulting memory and metadata
        in the discussion-specific vector database. An explicit empty array
        allows the next chunk to run without recording a bookmark of its own.
        Stop at an incomplete review so later bookmarks cannot skip it.

        Args:
            hashed_chunks (List[tuple]): A list of tuples, each containing (text_chunk, hash).
            config (Dict): The configuration dictionary for this memory operation.
            context (ExecutionContext): The current workflow execution context.

        Returns:
            int: The total number of memories successfully stored in the vector database.

        Raises:
            EarlyTerminationException: Extraction, embedding or state merging was cancelled.
        """
        rag_system_prompt = (
            "Extract durable facts from the provided text. Return only a JSON array of objects "
            "with title and summary as strings and entities and key_phrases as arrays of strings. "
            "Use a concise factual summary for each record. If there are no facts, return []."
        )
        rag_prompt = "Memory text:\n[TextChunk]"

        vector_workflow_name = config.get('vectorMemoryWorkflowName')
        llm_handler = None
        if not vector_workflow_name:
            endpoint_name = config.get('vectorMemoryEndpointName', config.get('endpointName'))
            preset_name = config.get('vectorMemoryPreset', config.get('preset'))
            max_tokens = config.get("vectorMemoryMaxResponseSizeInTokens", 1024)
            endpoint_data = get_endpoint_config(endpoint_name)
            llm_handler_service = LlmHandlerService()
            llm_handler = llm_handler_service.initialize_llm_handler(
                endpoint_data, preset_name, endpoint_name, False,
                endpoint_data.get("maxContextTokenSize", 4096), max_tokens
            )

        temp_llm_context = dc_replace(context, llm_handler=llm_handler, config=config)

        total_memories_stored = 0

        for chunk, chunk_hash in hashed_chunks:
            if not chunk.strip():
                continue

            json_string_output = None
            if vector_workflow_name:
                logger.info(f"Using workflow '{vector_workflow_name}' to generate vector memory.")
                scoped_inputs = [chunk]
                json_string_output = context.workflow_manager.run_custom_workflow(
                    workflow_name=vector_workflow_name,
                    request_id=context.request_id,
                    discussion_id=context.discussion_id,
                    messages=context.messages,
                    non_responder=True,
                    scoped_inputs=scoped_inputs,
                    api_key=context.api_key
                )
            else:
                json_string_output = self.process_single_chunk(
                    chunk, rag_prompt, rag_system_prompt, temp_llm_context
                )

            parsed = self._parse_llm_json_output(json_string_output)
            if not isinstance(parsed, (dict, list)):
                report_degradation("Vector memory",
                                   "Incomplete extraction. Keeping prior progress. Check the memory endpoint.")
                defer_chunk_memory()
                break
            memories = [parsed] if isinstance(parsed, dict) else parsed
            if not memories:
                if re.fullmatch(r'\s*(?:\[\s*\]|```json\s*\[\s*\]\s*```)\s*', json_string_output):
                    continue
                # A fragment embedded in an incomplete reply is not a no-change decision.
                report_degradation("Vector memory", "Review deferred. Return an explicit empty array for no new facts.")
                defer_chunk_memory()
                break

            index_topics = bool(config.get('vectorMemoryIndexTopics', False))
            accepted = [fields for record in memories if (fields := self._vector_search_fields(record, index_topics))]
            columns = {}
            search_text = []
            for fields in accepted:
                for name, value in fields.items():
                    items = value if isinstance(value, list) else [value]
                    columns.setdefault(name, []).extend(items)
                    search_text.extend(items)
            # A generated summary between verbatim titles can hide a complete transcript.
            if any(retains_memory_source(values, context.messages, chunk)
                   for values in (search_text, *columns.values())):
                report_degradation("Vector memory", "Extraction repeated the source. Check the extraction prompt.")
                defer_chunk_memory()
                break

            stored = vector_db_utils.store_vector_chunk(
                context.discussion_id, accepted, chunk_hash, api_key_hash=context.api_key_hash,
                index_topics=index_topics,
            ) if accepted else []
            if not stored:
                report_degradation("Vector memory", "No facts saved. Check the extraction format and database access.")
                defer_chunk_memory()
                break
            total_memories_stored += len(stored)
            # Optional updates must not prevent recording completed extraction.
            self._merge_stored_facts(config, context, stored, chunk)

        return total_memories_stored

    def _store_embeddings_for_new_memories(self, config: Dict, context: ExecutionContext,
                                           id_text_pairs: List[tuple]) -> None:
        """
        Embeds newly stored vector memories, plus a lazy backfill batch.

        Runs only when 'embeddingEndpointName' is set in the discussion ID
        workflow settings. In addition to the just-stored memories, up to
        'embeddingBackfillBatchSize' (default 20) older memories that lack an
        embedding for the endpoint's model are embedded in the same call, so a
        pre-embedding database heals gradually with no bulk migration.

        Embedding failures leave the stored summaries available for keyword search.

        Args:
            config (Dict): The discussion ID workflow settings dictionary.
            context (ExecutionContext): The current workflow execution context.
            id_text_pairs (List[tuple]): (memory_id, memory_text) pairs for the
                memories just stored in this chunk.

        Raises:
            EarlyTerminationException: The embedding request was cancelled.
        """
        endpoint_name = config.get('embeddingEndpointName')
        if not endpoint_name:
            return

        service = None
        try:
            service = EmbeddingService(endpoint_name)
            pairs = list(id_text_pairs)

            backfill_limit = config.get('embeddingBackfillBatchSize', 20)
            if not isinstance(backfill_limit, int) or isinstance(backfill_limit, bool):
                logger.warning(
                    "embeddingBackfillBatchSize must be an integer (0 disables backfill). "
                    "Ignoring: %r", backfill_limit)
                backfill_limit = 0
            if backfill_limit > 0:
                known_ids = {memory_id for memory_id, _ in pairs}
                backlog = vector_db_utils.get_memories_without_embeddings(
                    context.discussion_id, service.model_name, limit=backfill_limit,
                    api_key_hash=context.api_key_hash)
                pairs.extend((row['id'], row['memory_text']) for row in backlog
                             if row['id'] not in known_ids)

            if not pairs:
                return

            vectors = service.get_embeddings([text for _, text in pairs],
                                             request_id=context.request_id)
            if not vectors:
                report_degradation("Memory embeddings", "No vectors returned. Keyword search remains available.")
                return

            blobs = [(memory_id, vector_math_utils.vector_to_blob(vector))
                     for (memory_id, _), vector in zip(pairs, vectors)]
            stored = vector_db_utils.add_embeddings_to_db(
                context.discussion_id, blobs, service.model_name,
                api_key_hash=context.api_key_hash)
            logger.info("Stored %d embedding(s) for discussion %s (model '%s').",
                        stored, context.discussion_id, service.model_name)
        except EarlyTerminationException:
            raise
        except Exception:
            report_degradation("Memory embeddings",
                               "Cannot store embeddings. Check the endpoint and database. Keyword search remains available.")
        finally:
            if service:
                service.close()

    # Only guard against a shrink when the existing document has meaningful size;
    # small documents legitimately fluctuate while the early conversation settles.
    STATE_DOCUMENT_SHRINK_GUARD_FLOOR_CHARS = 500

    @staticmethod
    def _state_document_workflow(config: Dict) -> Optional[str]:
        """Report an enabled state update with no configured merge workflow.

        Args:
            config (Dict): Discussion memory settings.

        Returns:
            str | None: Workflow name, or None for disabled or incomplete settings.
        """
        if not config.get('useStateDocument'):
            return None
        name = config.get('stateDocumentWorkflowName')
        if not name:
            logger.error("useStateDocument is true but no stateDocumentWorkflowName is configured. "
                         "Skipping state document update.")
            return None
        return name

    def _merge_stored_facts(self, config, context, stored, chunk):
        """Embed committed facts and carry missed state updates into the next authored merge.

        Args:
            config (Dict): Discussion memory settings.
            context (ExecutionContext): Current workflow execution context.
            stored (List[tuple[int, str]]): Committed memory ID and summary pairs, oldest first.
            chunk (str): Original input for the source comparison.

        Raises:
            EarlyTerminationException: Embedding or merging was cancelled.
        """
        scope = None
        saved = False
        pending = []
        try:
            workflow_name = self._state_document_workflow(config)
            if workflow_name:
                scope = hash_content(json.dumps([context.discussion_id, get_current_username(), workflow_name]))
            self._store_embeddings_for_new_memories(config, context, stored)
            if scope:
                pending = vector_db_utils.pending_state_facts(
                    context.discussion_id, scope, stored[0][0], api_key_hash=context.api_key_hash)
                facts = [text for _, text in pending + stored]
                saved = self._update_state_document(config, context, facts, source_chunk=chunk)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            report_degradation("State document", "Cannot prepare an update. Check the profile and vector database.")
        finally:
            # Cancellation must propagate even if tracking these committed IDs fails.
            if scope and (pending or not saved):
                ids = [memory_id for memory_id, _ in (pending if saved else stored)]
                try:
                    vector_db_utils.record_state_result(
                        context.discussion_id, scope, ids, saved, api_key_hash=context.api_key_hash)
                except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                    report_degradation("State document", "Cannot track missed facts. Check the vector database.")

    def _update_state_document(self, config: Dict, context: ExecutionContext,
                               new_memory_texts: List[str], *, source_chunk: str = '') -> bool:
        """
        Merge pending and newly committed summaries into the discussion's state document.

        The configured workflow receives the summaries in agent1Input and the current
        document in agent2Input. Blank or capped output, recognized source copies and
        excessive shrinkage leave the prior document in place. Replacement uses one
        backup and runs separately from the committed vector transaction.

        Args:
            config (Dict): The discussion ID workflow settings dictionary.
            context (ExecutionContext): The current workflow execution context.
            new_memory_texts (List[str]): Earlier missed summaries followed by the new facts.
            source_chunk (str): Optional current chunk for the echo comparison. Defaults to empty.

        Returns:
            bool: True after saving, False for skipped, rejected or failed updates.

        Raises:
            EarlyTerminationException: The merge workflow was cancelled.
        """
        workflow_name = self._state_document_workflow(config)
        if not workflow_name or not new_memory_texts:
            return False

        try:
            filepath = get_discussion_state_document_file_path(
                context.discussion_id, api_key_hash=context.api_key_hash)
            current_document = read_plain_text_file(filepath, encryption_key=context.encryption_key)

            new_facts = '\n'.join(f'- {text}' for text in new_memory_texts)
            scoped_inputs = [new_facts, current_document]

            updated_document = context.workflow_manager.run_custom_workflow(
                workflow_name=workflow_name,
                request_id=context.request_id,
                discussion_id=context.discussion_id,
                messages=context.messages,
                non_responder=True,
                scoped_inputs=scoped_inputs,
                api_key=context.api_key
            )

            if not has_usable_memory(updated_document, context.messages, source_chunk):
                report_degradation("State document",
                                   "No usable update. Keeping existing document. Check the merge workflow.")
                return False

            updated_document = updated_document.strip()

            retention_ratio = config.get('stateDocumentMinRetentionRatio', 0.5)
            if (retention_ratio and len(current_document) > self.STATE_DOCUMENT_SHRINK_GUARD_FLOOR_CHARS
                    and len(updated_document) < retention_ratio * len(current_document)):
                report_degradation("State document",
                                   "Update too short. Keeping existing document. Check the merge workflow "
                                   "and stateDocumentMinRetentionRatio.")
                return False

            write_plain_text_file(filepath, updated_document,
                                  encryption_key=context.encryption_key,
                                  backup_suffix='.bak')
            logger.info("State document updated for discussion %s (%d -> %d characters).",
                        context.discussion_id, len(current_document), len(updated_document))
            return True
        except EarlyTerminationException:
            raise
        except Exception:
            report_degradation("State document", "Cannot update the document. Check the merge workflow and storage.")
            return False

    def perform_keyword_search(self, keywords: str, target: str, context: ExecutionContext):
        """
        Routes a keyword search to the appropriate target data source.

        Args:
            keywords (str): The keywords to search for.
            target (str): The target location to search ("CurrentConversation" or "RecentMemories").
            context (ExecutionContext): The current workflow execution context.

        Returns:
            str: The search results, formatted as a string.
        """
        lookback_start_turn = context.config.get("lookbackStartTurn", 0)
        if target == "CurrentConversation":
            if not context.messages:
                logger.error("Fatal Workflow Error: cannot perform keyword search; no user prompt")
                return ""
            return self.perform_conversation_search(keywords, context, lookback_start_turn)
        elif target == "RecentMemories":
            return self.perform_memory_file_keyword_search(keywords, context)
        return ""

    def perform_conversation_search(self, keywords: str, context: ExecutionContext, lookbackStartTurn=0):
        """
        Performs a keyword search within the current conversation history.

        Args:
            keywords (str): The keywords to search for.
            context (ExecutionContext): The current workflow execution context.
            lookbackStartTurn (int): The turn number to start the search from.

        Returns:
            str: The search results, formatted as a string with "--ChunkBreak--" delimiters.
        """
        if len(context.messages) <= lookbackStartTurn:
            return 'There are no memories. This conversation has not gone long enough for there to be memories.'
        message_copy = deepcopy(context.messages)
        pair_chunks = get_message_chunks(message_copy, lookbackStartTurn, 400)
        last_n_turns = extract_last_n_turns(message_copy, 10, context.llm_handler.takes_message_collection)
        keywords = filter_keywords_by_speakers(last_n_turns, keywords)
        search_result_chunks = advanced_search_in_chunks(pair_chunks, keywords, 10)
        search_result_chunks = clear_out_user_assistant_from_chunks(search_result_chunks)
        filtered_chunks = [s for s in search_result_chunks if s]
        return '--ChunkBreak--'.join(filtered_chunks)

    def perform_memory_file_keyword_search(self, keywords: str, context: ExecutionContext):
        """
        Performs a keyword search within the persisted file-based memories.

        Args:
            keywords (str): The keywords to search for.
            context (ExecutionContext): The current workflow execution context.

        Returns:
            str: The search results, formatted as a string with newline delimiters.
        """
        if not context.discussion_id:
            logger.debug("No discussion_id available, cannot search memory files.")
            return ""
        api_key_hash = context.api_key_hash
        encryption_key = context.encryption_key
        filepath = get_discussion_memory_file_path(context.discussion_id, api_key_hash=api_key_hash)
        hash_chunks = read_chunks_with_hashes(filepath, encryption_key=encryption_key)
        pair_chunks = extract_text_blocks_from_hashed_chunks(hash_chunks)
        if len(pair_chunks) > 3:
            pair_chunks = pair_chunks[:-3]
        last_n_turns = extract_last_n_turns(deepcopy(context.messages), 10,
                                            context.llm_handler.takes_message_collection)
        keywords = filter_keywords_by_speakers(last_n_turns, keywords)
        search_result_chunks = search_in_chunks(pair_chunks, keywords, 10)
        search_result_chunks = clear_out_user_assistant_from_chunks(search_result_chunks)
        filtered_chunks = [s for s in search_result_chunks if s]
        return '\n\n'.join(filtered_chunks)

    @staticmethod
    def _resolve_condensation_lock_timeout(workflow_config: Dict) -> float:
        """Resolve the file memory lock wait, defaulting invalid or unsupported timeouts.

        Args:
            workflow_config (Dict): Memory settings with optional 'condensationLockTimeoutSeconds'.

        Returns:
            float: The lock wait in seconds (0 or negative means wait indefinitely).
        """
        raw = workflow_config.get('condensationLockTimeoutSeconds', _DEFAULT_CONDENSATION_LOCK_TIMEOUT_SECONDS)
        try:
            timeout = float(raw)
        except (TypeError, ValueError, OverflowError):
            return float(_DEFAULT_CONDENSATION_LOCK_TIMEOUT_SECONDS)
        if not math.isfinite(timeout) or timeout > threading.TIMEOUT_MAX:
            return float(_DEFAULT_CONDENSATION_LOCK_TIMEOUT_SECONDS)
        return timeout

    def handle_discussion_id_flow(self, context: ExecutionContext, force_file_memory: bool = False) -> None:
        """
        Handles the automatic generation of long-term memories for a conversation.

        This is the main entry point for automatic memory creation. It checks if
        new messages have been added since the last run and, if certain thresholds
        are met, triggers the generation of either vector or file-based memories.

        Args:
            context (ExecutionContext): The current workflow execution context.
            force_file_memory (bool): Use file storage even for a vector discussion. Defaults to False.

        Raises:
            OSError: Required vector progress or other storage could not be accessed.
            EarlyTerminationException: The request was cancelled.
        """
        if not context.discussion_id:
            logger.debug("No discussion_id, skipping memory generation.")
            return

        if len(context.messages) < 3:
            logger.debug("Less than 3 messages, no memory will be generated.")
            return

        # Empty anonymous tool results belong in the prompt but all share the same memory hash.
        messages_copy = [
            m for m in deepcopy(context.messages)
            if m.get('role') != 'system' and not (
                m.get('role') == 'tool' and not m.get('tool_call_id') and not m.get('images')
                and not (m.get('content') or '').strip()
            )
        ]
        # This method uses a specific, separate config file to govern its behavior.
        discussion_id_workflow_config = load_config(get_discussion_id_workflow_path())
        use_vector_memory_from_config = discussion_id_workflow_config.get('useVectorForQualityMemory', False)
        progress = active_chunk.get()
        earlier_hashes = progress.earlier_hashes if progress else None

        if use_vector_memory_from_config and not force_file_memory:
            vector_db_utils.initialize_vector_db(context.discussion_id, api_key_hash=context.api_key_hash)
            logger.debug("Running vector memory check.")

            lookback_turns = discussion_id_workflow_config.get('lookbackStartTurn', 3)
            if len(messages_copy) <= lookback_turns:
                return

            # Define the boundary for eligible messages (we won't process the last few turns)
            end_index = len(messages_copy) - lookback_turns

            # 1. Get the history of the last N hashes, not just one.
            hash_history = vector_db_utils.get_vector_check_hash_history(
                context.discussion_id, limit=10, api_key_hash=context.api_key_hash, require_read=True
            )

            eligible_messages = messages_copy[:end_index]
            max_messages = discussion_id_workflow_config.get('vectorMemoryMaxMessagesBetweenChunks', 5)
            bookmarks = message_bookmarks(
                eligible_messages, [hash_single_message(m) for m in eligible_messages], hash_history,
                group_size=max_messages, group_number=progress.group_number if progress else None,
                earlier_hashes=earlier_hashes)
            num_new = find_last_matching_hash_message(
                eligible_messages, [("", h) for h in reversed(hash_history)],
                turns_to_skip_looking_back=0, bookmarks=bookmarks, earlier_hashes=earlier_hashes)
            start_index = end_index - num_new
            new_message_content_to_process = eligible_messages[start_index:]

            if new_message_content_to_process:
                chunk_size = discussion_id_workflow_config.get('vectorMemoryChunkEstimatedTokenSize', 1000)
                # Calibrate the token threshold for this memory config's model. Wilmer's
                # estimator over-counts on efficient large-vocab tokenizers, which would
                # trigger and size chunks on too little real content; the config-local
                # wilmerContextEstimationLevel scales the estimate-space threshold up so a
                # chunk holds the intended amount of real text (conservative = 1.0 =
                # unchanged). Memory bypasses dispatch, so this is NOT gated on the clamp;
                # the level value in this config is the opt-in.
                chunk_size = int(chunk_size * get_estimation_level_multiplier(discussion_id_workflow_config))

                # A child receives a fixed group. Its unfinished suffix cannot grow on the next turn.
                eligible = (messages_copy[:end_index] if start_index and progress is not None
                            else new_message_content_to_process)
                token_count = rough_estimate_token_length(
                    '\n'.join(m['content'] for m in eligible if 'content' in m)
                )

                logger.info(
                    f"Vector memory trigger check: {len(eligible)} eligible messages, "
                    f"~{token_count} estimated tokens. "
                    f"Thresholds: {max_messages} messages / {chunk_size} tokens.")

                trigger_by_tokens = token_count >= chunk_size
                trigger_by_messages = len(eligible) >= max_messages

                if not trigger_by_tokens and not trigger_by_messages:
                    logger.info("Neither threshold met. No vector memories generated.")
                    return

                if trigger_by_tokens and trigger_by_messages:
                    logger.info("Both thresholds met (tokens and messages). Generating vector memories.")
                elif trigger_by_tokens:
                    logger.info("Token threshold met. Generating vector memories.")
                else:
                    logger.info("Message count threshold met. Generating vector memories.")

                hashed_chunks = chunk_messages_with_hashes(
                    new_message_content_to_process, chunk_size, bookmarks=bookmarks[start_index:end_index])
                text_chunks = extract_text_blocks_from_hashed_chunks(hashed_chunks)

                if not text_chunks:
                    logger.info("No text chunks produced. No memories generated.")
                else:
                    # Pass hashed_chunks so that hashes are written after each successful chunk,
                    # making the process resumable if interrupted
                    memories_stored = self.generate_and_store_vector_memories(hashed_chunks, discussion_id_workflow_config, context)
                    if memories_stored > 0:
                        logger.info("Stored %d vector memories.", memories_stored)
            return

        # A previous holder may have advanced the bookmark while this request waited.
        lock = _get_condensation_lock(context.discussion_id, context.api_key_hash)
        lock_timeout = self._resolve_condensation_lock_timeout(discussion_id_workflow_config)
        acquired = lock.acquire() if lock_timeout <= 0 else lock.acquire(timeout=lock_timeout)
        if not acquired:
            defer_chunk_memory()
            logger.warning("Condensation lock unavailable, skipping memory generation this turn.")
            report_degradation("File memory", "Timed out waiting for the lock. Memory update deferred.")
            return
        try:
            logger.debug("Running file-based memory check.")
            api_key_hash = context.api_key_hash
            encryption_key = context.encryption_key
            try:
                filepath = get_discussion_memory_file_path(context.discussion_id, api_key_hash=api_key_hash)
                # A missing file triggers consolidation mode. Reading can create it.
                file_exists = os.path.exists(filepath)
                discussion_chunks = read_chunks_with_hashes(filepath, encryption_key=encryption_key)
            except OSError:
                report_degradation("File memory", "Cannot read the selected memory file. Check storage access.")
                defer_chunk_memory()
                return
            lookback_turns = discussion_id_workflow_config.get('lookbackStartTurn', 3)
            end_index = max(0, len(messages_copy) - lookback_turns)
            max_messages = discussion_id_workflow_config.get('maxMessagesBetweenChunks', 5)
            bookmarks = message_bookmarks(
                messages_copy, [hash_single_message(m) for m in messages_copy],
                [h for _, h in discussion_chunks],
                group_size=max_messages, group_number=progress.group_number if progress else None,
                earlier_hashes=earlier_hashes)
            num_new = find_last_matching_hash_message(
                messages_copy, discussion_chunks, turns_to_skip_looking_back=lookback_turns,
                bookmarks=bookmarks, earlier_hashes=earlier_hashes)
            start_index = max(0, end_index - num_new)
            new_message_content_to_process = messages_copy[start_index:end_index]

            if not new_message_content_to_process:
                logger.debug("No new messages to process for memories.")
                return

            logger.info(f"Found {len(new_message_content_to_process)} new messages to consider for memory generation.")
            chunk_size = discussion_id_workflow_config.get('chunkEstimatedTokenSize', 1000)
            # Calibrate the token threshold for this memory config's model (see the
            # vector-memory path above): the config-local wilmerContextEstimationLevel
            # scales the estimate-space threshold up for efficient tokenizers so a chunk
            # holds the intended real content. Conservative (default) = 1.0 = unchanged;
            # not gated on the dispatch clamp (the level value is the opt-in).
            chunk_size = int(chunk_size * get_estimation_level_multiplier(discussion_id_workflow_config))
            token_count = rough_estimate_token_length(
                '\n'.join(m['content'] for m in new_message_content_to_process if 'content' in m)
            )

            logger.info(f"Memory trigger check: {len(new_message_content_to_process)} new messages, "
                        f"~{token_count} estimated tokens. "
                        f"Thresholds: {max_messages} messages / {chunk_size} tokens. "
                        f"Memory file exists: {file_exists}")

            trigger_by_tokens = token_count >= chunk_size
            trigger_by_messages = file_exists and len(new_message_content_to_process) >= max_messages

            if trigger_by_tokens or trigger_by_messages:
                if trigger_by_tokens and trigger_by_messages:
                    logger.info("Both thresholds met (tokens and messages). Generating new memories.")
                elif trigger_by_tokens:
                    logger.info("Token threshold met. Generating new memories.")
                else:
                    logger.info("Message count threshold met. Generating new memories.")
                hashed_chunks = chunk_messages_with_hashes(
                    new_message_content_to_process, chunk_size, bookmarks=bookmarks[start_index:end_index])
                text_chunks = extract_text_blocks_from_hashed_chunks(hashed_chunks)
                if len(hashed_chunks) >= 1:
                    logger.info("Using original file-based memory creation flow.")
                    rag_system_prompt = discussion_id_workflow_config.get('systemPrompt', '')
                    rag_prompt = discussion_id_workflow_config.get('prompt', '')
                    if not self.process_new_memory_chunks(text_chunks, hashed_chunks, rag_system_prompt,
                                                          rag_prompt, discussion_id_workflow_config, context):
                        defer_chunk_memory()
                        return
                    # Regenerated files start condensation at the new bookmark.
                    if not file_exists and discussion_id_workflow_config.get('condenseMemories', False):
                        tracker_path = get_discussion_condensation_tracker_file_path(
                            context.discussion_id, api_key_hash=api_key_hash
                        )
                        write_condensation_tracker(tracker_path, {'lastCondensationHash': hashed_chunks[-1][1]},
                                                   encryption_key=encryption_key)
                        logger.info("Seeded condensation tracker with latest hash for %s.", context.discussion_id)
                    self._condense_memories_already_locked(context.discussion_id, discussion_id_workflow_config, context)
            else:
                if not file_exists:
                    logger.info("Thresholds not met. Memory file does not exist; message threshold is disabled "
                                "(consolidation mode). Only token threshold applies.")
                else:
                    logger.info("Thresholds not met. No new memories will be generated this time.")
        finally:
            lock.release()

    def process_new_memory_chunks(self, chunks, hash_chunks, rag_system_prompt, rag_prompt, workflow_config,
                                  context: ExecutionContext, chunks_per_memory=3) -> bool:
        """
        Processes new text chunks to generate and store file-based memories.

        Args:
            chunks (List[str]): The new text chunks to summarize into memories.
            hash_chunks (List[Tuple[str, str]]): Tuples of (text_chunk, hash) for the new chunks.
            rag_system_prompt (str): The system prompt for the summarization LLM call.
            rag_prompt (str): The user prompt for the summarization LLM call.
            workflow_config (Dict): The configuration for this memory operation.
            context (ExecutionContext): The current workflow execution context.
            chunks_per_memory (int): Retained for compatibility. Each source chunk gets one summary.

        Returns:
            bool: True if the entire batch was saved. Incomplete batches and
                failed file updates remain eligible for the next memory check.
        """
        results = self._summarize_memory_chunks(rag_system_prompt, rag_prompt, chunks, context, workflow_config)
        count_matches = len(results) == len(hash_chunks)
        if not count_matches:
            logger.warning("Summary count (%d) does not match the input (%d).", len(results), len(hash_chunks))
        if not count_matches or not all(
                has_usable_memory(summary, context.messages, chunk)
                for summary, (chunk, _) in zip(results, hash_chunks)):
            report_degradation("File memory", "No usable summary. Keeping prior progress. Check the memory endpoint.")
            return False
        replaced = [(summary, hash_code) for summary, (_, hash_code) in zip(results, hash_chunks)]
        api_key_hash = context.api_key_hash
        encryption_key = context.encryption_key
        try:
            filepath = get_discussion_memory_file_path(context.discussion_id, api_key_hash=api_key_hash)
            existing_chunks = read_chunks_with_hashes(filepath, encryption_key=encryption_key)
            updated_chunks = existing_chunks + replaced
            update_chunks_with_hashes(updated_chunks, filepath, mode="overwrite", encryption_key=encryption_key)
        except OSError:
            report_degradation("File memory", "Cannot update the selected memory file. Check storage access.")
            return False
        return True

    def perform_rag_on_conversation_chunk(self, rag_system_prompt: str, rag_prompt: str, text_chunk: str,
                                          context: ExecutionContext) -> str:
        """
        Performs RAG on a single chunk from the current conversation.

        Args:
            rag_system_prompt (str): The system prompt for the summarization LLM call.
            rag_prompt (str): The user prompt for the summarization LLM call.
            text_chunk (str): The raw text chunk from the conversation to process.
            context (ExecutionContext): The current workflow execution context.

        Returns:
            str: The generated summary string.
        """
        if not context.discussion_id:
            logger.debug("SlowButQualityRAGTool: No discussion_id, skipping file-based RAG.")
            return ""
        return self.perform_rag_on_memory_chunk(
            rag_system_prompt, rag_prompt, text_chunk, context, context.config,
            custom_delimiter="", chunks_per_memory=context.config.get('chunksPerMemory', 3)
        )

    def perform_rag_on_memory_chunk(self, rag_system_prompt: str, rag_prompt: str, text_chunk: str,
                                    context: ExecutionContext, workflow_config: Dict, custom_delimiter: str = "",
                                    chunks_per_memory: int = 3) -> str:
        """
        Performs RAG on text chunks to generate file-based memory summaries.

        This can operate using a direct LLM call or by executing a specified
        sub-workflow for more complex summarization logic.

        Args:
            rag_system_prompt (str): The system prompt for the summarization LLM call.
            rag_prompt (str): The user prompt for the summarization LLM call.
            text_chunk (str): A string containing one or more text chunks, delimited by '--ChunkBreak--'.
            context (ExecutionContext): The current workflow execution context.
            workflow_config (Dict): The specific configuration for this memory generation task.
            custom_delimiter (str): The delimiter to join the resulting summaries.
            chunks_per_memory (int): Retained for compatibility. Each source chunk gets one summary.

        Returns:
            str: Joined summaries, marked as capped if any part reached its output limit.
        """
        results = self._summarize_memory_chunks(rag_system_prompt, rag_prompt, text_chunk.split('--ChunkBreak--'),
                                                context, workflow_config)
        joined = custom_delimiter.join(results)
        return CappedText(joined) if any(isinstance(part, CappedText) for part in results) else joined

    def _summarize_memory_chunks(self, rag_system_prompt: str, rag_prompt: str, chunks: List[str],
                                 context: ExecutionContext, workflow_config: Dict) -> List[str]:
        """Keep chunk boundaries independent of literal separators in messages and summaries.

        Args:
            rag_system_prompt (str): System prompt template for direct generation.
            rag_prompt (str): User prompt template for direct generation.
            chunks (List[str]): Source chunks in conversation order.
            context (ExecutionContext): Current discussion and workflow context.
            workflow_config (Dict): Endpoint and optional memory workflow settings.

        Returns:
            List[str]: One summary per chunk in source order, with empty text for missing output.
                An unreadable memory or summary file returns an empty list.
        """
        api_key_hash = context.api_key_hash
        encryption_key = context.encryption_key
        try:
            discussion_chunks = read_chunks_with_hashes(
                get_discussion_memory_file_path(context.discussion_id, api_key_hash=api_key_hash),
                encryption_key=encryption_key
            )
            chat_summary = self.memory_service.get_current_summary(
                context.discussion_id, encryption_key=encryption_key, api_key_hash=api_key_hash)
        except OSError:
            report_degradation("File memory", "Cannot read memory or summary context. Check storage access.")
            return []
        memory_chunks = extract_text_blocks_from_hashed_chunks(discussion_chunks)

        endpoint_name = workflow_config.get('endpointName')
        preset_name = workflow_config.get('preset')
        max_tokens = workflow_config.get("maxResponseSizeInTokens", 400)
        endpoint_data = get_endpoint_config(endpoint_name)
        llm_handler_service = LlmHandlerService()
        llm_handler = llm_handler_service.initialize_llm_handler(
            endpoint_data, preset_name, endpoint_name, False,
            endpoint_data.get("maxContextTokenSize", 4096), max_tokens
        )

        temp_llm_context = dc_replace(context, llm_handler=llm_handler, config=workflow_config)

        # Note: The 'fileMemoryWorkflowName' should be in 'workflow_config', not 'context.config'
        file_workflow_name = workflow_config.get('fileMemoryWorkflowName')
        result_chunks = []
        for chunk in chunks:
            current_memories = '\n--------------\n'.join(memory_chunks[-3:]) or "No preceding memories to show"
            full_memories = '\n--------------\n'.join(memory_chunks) or "No preceding memories to show"
            result_chunk = ""
            if file_workflow_name:
                logger.info(f"Using workflow '{file_workflow_name}' to generate file-based memory.")
                scoped_inputs = [chunk, current_memories.strip(), full_memories.strip(), chat_summary.strip()]
                result_chunk = context.workflow_manager.run_custom_workflow(
                    workflow_name=file_workflow_name, request_id=context.request_id,
                    discussion_id=context.discussion_id, messages=context.messages,
                    non_responder=True, scoped_inputs=scoped_inputs,
                    api_key=context.api_key
                )
            else:
                values = {'[Memory_file]': current_memories.strip(), '[Full_Memory_file]': full_memories.strip(),
                          '[Chat_Summary]': chat_summary.strip(), '[TextChunk]': chunk}
                result_chunk = self.process_single_chunk(
                    chunk, fill_memory_prompt(rag_prompt, values), fill_memory_prompt(rag_system_prompt, values),
                    temp_llm_context, chunk_included=True)

            if not isinstance(result_chunk, str):
                result_chunk = ""
            result_chunks.append(result_chunk)
            memory_chunks.append(result_chunk)
        return result_chunks

    @staticmethod
    def process_single_chunk(chunk: str, workflow_prompt: str, workflow_system_prompt: str,
                             context: ExecutionContext, *, chunk_included: bool = False) -> str:
        """
        Processes a single text chunk using a direct LLM call.

        Args:
            chunk (str): The raw text chunk to send to the LLM.
            workflow_prompt (str): The user prompt template.
            workflow_system_prompt (str): The system prompt template.
            context (ExecutionContext): The execution context containing the LLM handler and variables.
            chunk_included (bool): Whether the authored chunk placeholder was already filled.

        Returns:
            str: The raw string response from the LLM.
        """
        llm_handler = context.llm_handler
        if not llm_handler or not llm_handler.llm:
            logger.error("LLM handler or its internal llm is not available in the context for process_single_chunk.")
            return ""

        # After direct substitution only authored variables may still contain a chunk template.
        variables = context.workflow_variable_service
        memory_args = {"text_chunk": chunk} if chunk_included else {}
        formatted_prompt = variables.apply_variables(workflow_prompt, context, remove_all_system_override=True,
                                                     **memory_args)
        formatted_system_prompt = variables.apply_variables(workflow_system_prompt, context,
                                                            remove_all_system_override=True, **memory_args)

        if not chunk_included:
            formatted_prompt = formatted_prompt.replace('[TextChunk]', chunk)
            formatted_system_prompt = formatted_system_prompt.replace('[TextChunk]', chunk)

        if not llm_handler.takes_message_collection:
            return llm_handler.llm.get_response_from_llm(
                system_prompt=formatted_system_prompt,
                prompt=formatted_prompt,
                llm_takes_images=False,
                request_id=context.request_id
            )
        else:
            collection = []
            if formatted_system_prompt:
                collection.append({"role": "system", "content": formatted_system_prompt})
            if formatted_prompt:
                collection.append({"role": "user", "content": formatted_prompt})
            return llm_handler.llm.get_response_from_llm(
                collection,
                llm_takes_images=False,
                request_id=context.request_id
            )

    @staticmethod
    def _get_condensation_threshold(workflow_config: Dict) -> Optional[int]:
        """Returns memoriesBeforeCondensation when condensation is enabled and configured.

        Args:
            workflow_config (Dict): The memory workflow configuration.

        Returns:
            Optional[int]: The threshold, or None when condensation is disabled or
                misconfigured (the misconfiguration is logged).
        """
        if not workflow_config.get('condenseMemories', False):
            return None
        memories_before_condensation = workflow_config.get('memoriesBeforeCondensation')
        if memories_before_condensation is None:
            logger.error("condenseMemories is enabled but memoriesBeforeCondensation is not set. Skipping.")
            return None
        return memories_before_condensation

    def _condense_memories_already_locked(self, discussion_id: str, workflow_config: Dict,
                                          context: ExecutionContext) -> None:
        """Runs condensation assuming the caller already holds the per-discussion lock."""
        memories_before_condensation = self._get_condensation_threshold(workflow_config)
        if memories_before_condensation is None:
            return

        self._condense_memories_locked(discussion_id, workflow_config, context,
                                       memories_before_condensation)

    def condense_memories(self, discussion_id: str, workflow_config: Dict,
                          context: ExecutionContext) -> None:
        """
        Condenses older file-based memories into a single summary memory.

        When enabled via `condenseMemories: true` in the workflow config, this method
        checks whether enough new memories have accumulated since the last condensation.
        If the threshold is met, it takes the oldest N memories (excluding a configurable
        buffer of the most recent ones) and replaces them with a single LLM-generated
        condensed summary.

        The condensation state is tracked in a separate file
        (`{discussion_id}_condensation_tracker.json`) to avoid modifying the memory
        file's schema.

        Args:
            discussion_id (str): The ID of the discussion.
            workflow_config (Dict): The discussion ID workflow configuration dictionary.
            context (ExecutionContext): The current workflow execution context.
        """
        memories_before_condensation = self._get_condensation_threshold(workflow_config)
        if memories_before_condensation is None:
            return

        lock = _get_condensation_lock(discussion_id, context.api_key_hash)
        if not lock.acquire(blocking=False):
            logger.info(f"Condensation already in progress for {discussion_id}. Skipping.")
            return

        try:
            self._condense_memories_locked(discussion_id, workflow_config, context,
                                           memories_before_condensation)
        finally:
            lock.release()

    def _condense_memories_locked(self, discussion_id: str, workflow_config: Dict,
                                  context: ExecutionContext,
                                  memories_before_condensation: int) -> None:
        """Inner condensation logic, called while holding the per-discussion lock."""
        buffer_size = workflow_config.get('memoryCondensationBuffer', 0)
        required_new = memories_before_condensation + buffer_size

        api_key_hash = context.api_key_hash
        encryption_key = context.encryption_key
        filepath = get_discussion_memory_file_path(discussion_id, api_key_hash=api_key_hash)
        all_memories = read_chunks_with_hashes(filepath, encryption_key=encryption_key)

        if not all_memories:
            logger.debug("No memories to condense.")
            return

        tracker_path = get_discussion_condensation_tracker_file_path(discussion_id, api_key_hash=api_key_hash)
        tracker = read_condensation_tracker(tracker_path, encryption_key=encryption_key)
        last_hash = tracker.get('lastCondensationHash')

        new_start_index = 0
        if last_hash:
            found = False
            for i, (text, h) in enumerate(all_memories):
                if h == last_hash:
                    new_start_index = i + 1
                    found = True
                    break
            if not found:
                logger.warning(
                    f"Condensation tracker hash not found in memory file for {discussion_id}. "
                    f"Treating all memories as new."
                )
                new_start_index = 0

        new_memories = all_memories[new_start_index:]
        new_count = len(new_memories)

        if new_count < required_new:
            logger.debug(
                f"Not enough new memories for condensation ({new_count} < {required_new}). Skipping."
            )
            return

        memories_to_condense = new_memories[:memories_before_condensation]

        separator = '\n--------------\n'
        combined_text = separator.join(text for text, _ in memories_to_condense)

        condense_start_index = new_start_index
        preceding_start = max(0, condense_start_index - 3)
        preceding_memories = all_memories[preceding_start:condense_start_index]
        preceding_text = separator.join(text for text, _ in preceding_memories) if preceding_memories else "No preceding memories to show"

        default_system_prompt = (
            "You are an expert summarizer. You take a collection of conversation memories "
            "and condense them into a single, cohesive summary that preserves all important "
            "details, context, and narrative flow."
        )
        default_prompt = (
            "A user is currently in an online conversation via a chat program. Over the course "
            "of the conversation, memories have been generated summarizing what has transpired.\n\n"
            "The most recent memories leading up to the ones being condensed, if any exist, can "
            "be found here:\n\n"
            "<preceding_memories>\n"
            "[Memories_Before_Memories_to_Condense]\n"
            "</preceding_memories>\n\n"
            "The following are the memories to be condensed into a single cohesive summary:\n\n"
            "<memories_to_condense>\n"
            "[MemoriesToCondense]\n"
            "</memories_to_condense>\n\n"
            "Please condense the memories within <memories_to_condense> into a single cohesive "
            "summary that captures all key details, events, and context. Preserve names, important "
            "facts, and the narrative flow. If preceding memories exist, write the condensed summary "
            "as a continuation of those events. Please respond with text only."
        )

        system_prompt = workflow_config.get('condenseMemoriesSystemPrompt', default_system_prompt)
        prompt = workflow_config.get('condenseMemoriesPrompt', default_prompt)
        values = {'[MemoriesToCondense]': combined_text, '[Memories_Before_Memories_to_Condense]': preceding_text,
                  '[TextChunk]': combined_text}

        endpoint_name = workflow_config.get(
            'condenseMemoriesEndpointName',
            workflow_config.get('endpointName')
        )
        preset_name = workflow_config.get(
            'condenseMemoriesPreset',
            workflow_config.get('preset')
        )
        max_tokens = workflow_config.get(
            'condenseMemoriesMaxResponseSizeInTokens',
            workflow_config.get('maxResponseSizeInTokens', 500)
        )

        endpoint_data = get_endpoint_config(endpoint_name)
        llm_handler_service = LlmHandlerService()
        llm_handler = llm_handler_service.initialize_llm_handler(
            endpoint_data, preset_name, endpoint_name, False,
            endpoint_data.get("maxContextTokenSize", 4096), max_tokens
        )

        temp_context = dc_replace(context, llm_handler=llm_handler, config=workflow_config)

        condensed_text = self.process_single_chunk(
            combined_text, fill_memory_prompt(prompt, values), fill_memory_prompt(system_prompt, values),
            temp_context, chunk_included=True
        )

        if not has_usable_memory(condensed_text, context.messages):
            report_degradation("Memory condensation", "No usable update. Keeping the original memories.")
            return

        # Assign the final hash of the batch so the tracker can locate this condensed entry
        # next run and avoid re-condensing the same memories.
        condensed_hash = memories_to_condense[-1][1]

        prefix = all_memories[:new_start_index]
        suffix = new_memories[memories_before_condensation:]
        updated_memories = prefix + [(condensed_text, condensed_hash)] + suffix

        update_chunks_with_hashes(updated_memories, filepath, mode="overwrite", encryption_key=encryption_key)
        write_condensation_tracker(tracker_path, {'lastCondensationHash': condensed_hash}, encryption_key=encryption_key)

        logger.info(
            f"Condensed {memories_before_condensation} memories into 1 for {discussion_id}. "
            f"New total: {len(updated_memories)} memories."
        )
