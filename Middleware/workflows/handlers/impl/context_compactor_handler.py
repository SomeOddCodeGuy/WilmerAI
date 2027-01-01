# Middleware/workflows/handlers/impl/context_compactor_handler.py
"""Compact older conversation sections while retaining their boundaries."""

import threading
from typing import Any, Dict, List, Optional, Tuple
from weakref import WeakValueDictionary

from Middleware.exceptions.invalid_llm_response_error import InvalidLlmResponseError
from Middleware.models.conversation_message import bookmark_content
from Middleware.services.llm_service import LlmHandlerService
from Middleware.utilities.config_utils import (
    discussion_path_is_missing,
    get_context_compactor_settings_path,
    get_discussion_context_compactor_old_file_path,
    get_discussion_context_compactor_oldest_file_path,
    load_config,
    get_estimation_level_multiplier
)
from Middleware.utilities.file_utils import read_chunks_with_hashes, update_chunks_with_hashes
from Middleware.utilities.hashing_utils import hash_content
from Middleware.utilities.memory_lock_utils import get_memory_lock
from Middleware.utilities.memory_source_utils import has_usable_memory, retains_memory_source
from Middleware.utilities.recovery_utils import report_degradation
from Middleware.utilities.text_utils import rough_estimate_token_length
from Middleware.workflows.handlers.base.base_workflow_node_handler import BaseHandler
from Middleware.workflows.models.execution_context import ExecutionContext

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)

_live_compactor_locks = WeakValueDictionary()
_compactor_locks = {}
_compactor_locks_guard = threading.Lock()
_MAX_COMPACTOR_LOCKS = 500


def _get_compactor_lock(discussion_id: str, api_key_hash: Optional[str] = None) -> threading.Lock:
    """Look up the lock for both context summaries.

    Args:
        discussion_id (str): Discussion owning the summaries.
        api_key_hash (str | None): Optional per-user storage namespace.

    Returns:
        threading.Lock: Shared compaction lock for the caller to acquire.
    """
    with _compactor_locks_guard:
        return get_memory_lock(discussion_id, api_key_hash, _live_compactor_locks,
                               _compactor_locks, _MAX_COMPACTOR_LOCKS)


_BOUNDARY_SENTINEL = "__boundary__"


class ContextCompactorHandler(BaseHandler):
    """
    Handles the ContextCompactor node type.

    This handler compacts conversation history into two rolling summaries:
    - An 'Old' section with topic-aware detail, covering a configurable window
      of messages at medium distance from the end of the conversation.
    - An 'Oldest' section with a neutral rolling summary, covering all messages
      beyond the Old window.

    The handler uses token-based windowing to determine which messages fall into
    each section, and persists summaries to files keyed by discussion ID.
    """

    def __init__(self, workflow_manager: Any, workflow_variable_service: Any, **kwargs):
        """Set up the compactor and its model loader.

        Args:
            workflow_manager (Any): Parent workflow manager.
            workflow_variable_service (Any): Node variable resolver.
            **kwargs: Additional base handler options.
        """
        super().__init__(workflow_manager, workflow_variable_service, **kwargs)
        self.llm_handler_service = LlmHandlerService()

    def handle(self, context: ExecutionContext) -> Any:
        """
        Main entry point for the ContextCompactor node.

        Loads settings, calculates message boundaries, determines whether
        compaction is needed, and if so, runs up to three LLM calls to
        generate or update the Old and Oldest summaries.

        Return any readable summaries and defer compaction when a cache
        is inaccessible.

        Args:
            context (ExecutionContext): The runtime context for this node.

        Returns:
            str: Formatted output with XML-style tags containing the summaries,
                 or an empty string if no summaries exist yet.
        """
        settings = self._load_settings()
        if settings is None:
            logger.warning("ContextCompactor: No settings file configured. Returning empty string.")
            return ""

        discussion_id = context.discussion_id
        if discussion_id is None:
            logger.warning("ContextCompactor: No discussion_id available. Returning empty string.")
            return ""

        messages = context.messages

        lookback_start_turn = settings.get("lookbackStartTurn", 5)
        recent_context_tokens = settings.get("recentContextTokens", 20000)
        old_context_tokens = settings.get("oldContextTokens", 20000)
        # Calibrate the recent/old section budgets for this compactor config's model.
        # The boundaries are measured with Wilmer's deliberately conservative estimator,
        # which over-counts on efficient large-vocab tokenizers and so under-fills each
        # section; the config-local wilmerContextEstimationLevel scales the budgets up to
        # reclaim that headroom (conservative = 1.0 = unchanged). The compactor bypasses
        # dispatch, so this is NOT gated on the clamp; the level value is the opt-in.
        compactor_multiplier = get_estimation_level_multiplier(settings)
        recent_context_tokens = int(recent_context_tokens * compactor_multiplier)
        old_context_tokens = int(old_context_tokens * compactor_multiplier)
        if lookback_start_turn > 0 and len(messages) > lookback_start_turn:
            working_messages = messages[:-lookback_start_turn]
        else:
            working_messages = messages

        lock = _get_compactor_lock(discussion_id, context.api_key_hash)
        if not lock.acquire(blocking=False):
            logger.info("Compaction already in progress for %s. Returning cached.", discussion_id)
            return self._return_cached_output(discussion_id, context=context, existing_only=True)

        try:
            old_state = self._load_state(discussion_id, "old", context=context)
            oldest_state = self._load_state(discussion_id, "oldest", context=context)
            if len(working_messages) < 2 or old_state is None or oldest_state is None:
                return self._format_cached_output(old_state, oldest_state)

            boundaries = self._calculate_boundaries(working_messages, recent_context_tokens, old_context_tokens)
            should_compact, has_boundary_shifted = self._should_compact(working_messages, boundaries, old_state)
            if not should_compact:
                return self._format_cached_output(old_state, oldest_state)

            try:
                self._run_compaction(context, settings, working_messages, boundaries,
                                     old_state, oldest_state, has_boundary_shifted, discussion_id)
            except (OSError, InvalidLlmResponseError):
                report_degradation("Context compaction", "Update deferred. Check the compaction endpoint.")
            return self._return_cached_output(discussion_id, context=context)
        finally:
            lock.release()

    def _load_settings(self) -> Optional[Dict[str, Any]]:
        """
        Loads the context compactor settings from the configured settings file.

        Returns:
            dict or None: The settings dictionary, or None if the settings file
                          is not configured or cannot be loaded.
        """
        try:
            settings_path = get_context_compactor_settings_path()
            return load_config(settings_path)
        except Exception:
            report_degradation("Context compaction", "Cannot load settings. Check the configured settings file.")
            return None

    def _calculate_boundaries(self, messages: List[Dict[str, str]],
                              recent_context_tokens: int,
                              old_context_tokens: int) -> Dict[str, int]:
        """
        Calculates the message index boundaries for Recent, Old, and Oldest sections.

        Iterates from the end of the message list backwards, accumulating token
        counts to find where the Recent section ends and the Old section ends.

        Args:
            messages: The working messages (after lookback skip).
            recent_context_tokens: Token budget for the Recent (untouched) section.
            old_context_tokens: Token budget for the Old section.

        Returns:
            dict with keys:
                - 'recent_start_idx': Index where the Recent section begins
                                      (messages[recent_start_idx:] are recent)
                - 'old_start_idx': Index where the Old section begins
                                   (messages[old_start_idx:recent_start_idx] are old)
                - Everything before old_start_idx is in the Oldest territory.
        """
        total_messages = len(messages)

        # Use the same text for sizing and matching saved boundaries. A shorter
        # display note alone must not move a turn into a different section.
        token_count = 0
        recent_start_idx = total_messages
        for i in range(total_messages - 1, -1, -1):
            msg_tokens = rough_estimate_token_length(bookmark_content(messages[i]))
            if token_count + msg_tokens > recent_context_tokens:
                recent_start_idx = i + 1
                break
            token_count += msg_tokens
        else:
            recent_start_idx = 0

        token_count = 0
        old_start_idx = recent_start_idx
        for i in range(recent_start_idx - 1, -1, -1):
            msg_tokens = rough_estimate_token_length(bookmark_content(messages[i]))
            if token_count + msg_tokens > old_context_tokens:
                old_start_idx = i + 1
                break
            token_count += msg_tokens
        else:
            if recent_start_idx > 0:
                old_start_idx = 0

        return {
            "recent_start_idx": recent_start_idx,
            "old_start_idx": old_start_idx,
        }

    def _should_compact(self, messages: List[Dict[str, str]],
                        boundaries: Dict[str, int],
                        old_state: List[Tuple[str, str]]) -> Tuple[bool, bool]:
        """
        Determines whether a compaction cycle should run.

        Args:
            messages: The working messages.
            boundaries: The calculated boundaries dict.
            old_state: The existing Old section state from file.

        Returns:
            Tuple of (should_compact: bool, has_boundary_shifted: bool)
        """
        old_start_idx = boundaries["old_start_idx"]
        recent_start_idx = boundaries["recent_start_idx"]

        if old_start_idx >= recent_start_idx:
            return False, False

        if not old_state:
            return True, False

        raw_stored = old_state[-1][1]
        # Parse index:hash format; fall back to raw value for legacy entries
        stored_hash = raw_stored.split(':', 1)[1] if raw_stored and ':' in raw_stored else raw_stored
        current_boundary_hash = self._hash_message_content(
            bookmark_content(messages[old_start_idx])
        ) if old_start_idx < len(messages) else None

        has_boundary_shifted = (stored_hash != current_boundary_hash)

        if has_boundary_shifted:
            return True, True

        stored_recent_hash = old_state[0][1]
        current_recent_hash = self._hash_message_content(
            bookmark_content(messages[recent_start_idx - 1])
        ) if recent_start_idx > 0 and recent_start_idx <= len(messages) else None

        if stored_recent_hash != current_recent_hash:
            return True, False

        return False, False

    def _run_compaction(self, context: ExecutionContext, settings: Dict[str, Any],
                        messages: List[Dict[str, str]], boundaries: Dict[str, int],
                        old_state: List[Tuple[str, str]],
                        oldest_state: List[Tuple[str, str]],
                        has_boundary_shifted: bool, discussion_id: str) -> None:
        """
        Runs the compaction cycle: up to 3 LLM calls.

        Generate the Old summary and any required Oldest update before
        saving either. An empty generation leaves the previous boundaries
        eligible for another attempt.

        Args:
            context: The execution context.
            settings: The compactor settings.
            messages: The working messages.
            boundaries: The calculated boundaries.
            old_state: Existing Old section state.
            oldest_state: Existing Oldest section state.
            has_boundary_shifted: Whether messages shifted from Old to Oldest.
            discussion_id: The discussion ID for file persistence.
        """
        old_start_idx = boundaries["old_start_idx"]
        recent_start_idx = boundaries["recent_start_idx"]

        old_messages = messages[old_start_idx:recent_start_idx]
        recent_messages = messages[recent_start_idx:]

        old_summary = self._generate_old_section(old_messages, recent_messages, settings, context)
        if not old_summary:
            return

        old_boundary_hash = self._hash_message_content(
            bookmark_content(messages[old_start_idx])
        ) if old_start_idx < len(messages) else ""
        recent_boundary_hash = self._hash_message_content(
            bookmark_content(messages[recent_start_idx - 1])
        ) if recent_start_idx > 0 else ""

        old_chunks = [(old_summary, recent_boundary_hash), (_BOUNDARY_SENTINEL, f"{old_start_idx}:{old_boundary_hash}")]
        oldest_chunks = None

        if old_start_idx > 0:
            # Fold everything before the current Old window into the rolling Oldest
            # summary. This runs whenever an Oldest region exists (old_start_idx > 0),
            # not only on a boundary shift: on the FIRST compaction of an
            # already-large conversation there is no prior boundary (old_state is
            # empty) yet messages[0:old_start_idx] still predate the Old window, and
            # without this they would never be summarized into any section. The
            # empty-slice guard below makes a genuine no-shift cycle (prev boundary ==
            # current) a no-op, so no redundant summary is generated.
            #
            # Find where the previous Old boundary was. The stored value now
            # includes the message index for precise lookup, falling back to
            # a linear scan if the index no longer matches (conversation mutation).
            prev_old_start_idx = 0
            stored_value = old_state[-1][1] if old_state else ""
            # An indexed Oldest bookmark can be ahead after a failed Old save.
            # Earlier Oldest files only identified the first message.
            if oldest_state and ':' in oldest_state[0][1]:
                stored_value = oldest_state[0][1]
            if stored_value:
                if ':' in stored_value:
                    idx_str, stored_boundary_hash = stored_value.split(':', 1)
                    try:
                        idx = int(idx_str)
                    except ValueError:
                        prev_old_start_idx = self._find_message_index_by_hash(messages, stored_value)
                    else:
                        if 0 <= idx < len(messages) and self._hash_message_content(
                                bookmark_content(messages[idx])) == stored_boundary_hash:
                            prev_old_start_idx = idx
                        else:
                            prev_old_start_idx = self._find_message_index_by_hash(messages, stored_boundary_hash)
                else:
                    # Legacy format without index
                    prev_old_start_idx = self._find_message_index_by_hash(messages, stored_value)

            shifted_messages = messages[prev_old_start_idx:old_start_idx]

            if shifted_messages:
                neutral_summary = self._generate_neutral_summary(shifted_messages, settings, context)
                if not neutral_summary:
                    return

                existing_oldest = ""
                if oldest_state:
                    existing_oldest = oldest_state[0][0]

                updated_oldest = self._update_oldest_section(existing_oldest, neutral_summary, settings, context)
                if not updated_oldest or retains_memory_source(updated_oldest, shifted_messages):
                    report_degradation("Context compaction", "Unusable Oldest update. Keeping cached summaries.")
                    return

                oldest_chunks = [(updated_oldest, old_chunks[-1][1])]

        # Old controls the next compaction. Save it only after the rolling summary.
        try:
            if oldest_chunks:
                self._save_state(discussion_id, "oldest", oldest_chunks, context=context)
            self._save_state(discussion_id, "old", old_chunks, context=context)
        except OSError:
            report_degradation("Context compaction", "Cannot save the update. Check storage access.")

    def _generate_old_section(self, old_messages: List[Dict[str, str]],
                              recent_messages: List[Dict[str, str]],
                              settings: Dict[str, Any],
                              context: ExecutionContext) -> str:
        """
        LLM Call 1: Generate a topic-focused summary of the Old window.

        Uses the recent messages as topic context so the summary focuses on
        details relevant to the current conversation direction.

        Args:
            old_messages: Messages in the Old window.
            recent_messages: Messages in the Recent window (for topic context).
            settings: The compactor settings.
            context: The execution context.

        Returns:
            str: The topic-focused summary, or an empty string to defer the update.
        """
        system_prompt = settings.get("oldSectionSystemPrompt", "You are a summarization AI.")
        prompt_template = settings.get("oldSectionPrompt", "[MESSAGES_TO_SUMMARIZE]")

        messages_text = self._messages_to_text(old_messages)
        recent_text = self._messages_to_text(recent_messages)

        prompt = prompt_template.replace("[MESSAGES_TO_SUMMARIZE]", messages_text)
        prompt = prompt.replace("[RECENT_MESSAGES]", recent_text)

        result = self._call_llm(system_prompt, prompt, settings, context)
        if (not has_usable_memory(result, old_messages + recent_messages, messages_text)
                or retains_memory_source(result, recent_messages)):
            report_degradation("Context compaction", "Unusable Old update. Keeping cached summaries.")
            return ""
        return result

    def _generate_neutral_summary(self, shifted_messages: List[Dict[str, str]],
                                  settings: Dict[str, Any],
                                  context: ExecutionContext) -> str:
        """
        LLM Call 2: Generate a neutral (non-topic-biased) summary of messages
        that shifted from the Old window into Oldest territory.

        Args:
            shifted_messages: Messages that moved past the Old boundary.
            settings: The compactor settings.
            context: The execution context.

        Returns:
            str: The neutral summary, or an empty string to defer the update.
        """
        system_prompt = settings.get("neutralSummarySystemPrompt", "You are a summarization AI.")
        prompt_template = settings.get("neutralSummaryPrompt", "[MESSAGES_TO_SUMMARIZE]")

        messages_text = self._messages_to_text(shifted_messages)
        prompt = prompt_template.replace("[MESSAGES_TO_SUMMARIZE]", messages_text)

        result = self._call_llm(system_prompt, prompt, settings, context)
        if not has_usable_memory(result, shifted_messages, messages_text):
            report_degradation("Context compaction", "Unusable neutral summary. Keeping cached summaries.")
            return ""
        return result

    def _update_oldest_section(self, existing_summary: str, new_content: str,
                               settings: Dict[str, Any],
                               context: ExecutionContext) -> str:
        """
        LLM Call 3: Incorporate a neutral summary into the existing rolling
        Oldest summary.

        Args:
            existing_summary: The current Oldest rolling summary.
            new_content: The neutral summary of newly shifted messages.
            settings: The compactor settings.
            context: The execution context.

        Returns:
            str: The updated rolling summary, or an empty string to defer the update.
        """
        system_prompt = settings.get("oldestUpdateSystemPrompt", "You are a summarization AI.")
        prompt_template = settings.get("oldestUpdatePrompt", "[EXISTING_SUMMARY]\n\n[NEW_CONTENT]")

        prompt = prompt_template.replace("[EXISTING_SUMMARY]", existing_summary)
        prompt = prompt.replace("[NEW_CONTENT]", new_content)

        result = self._call_llm(system_prompt, prompt, settings, context)
        if not has_usable_memory(result, context.messages):
            return ""
        return result

    def _call_llm(self, system_prompt: str, prompt: str,
                  settings: Dict[str, Any],
                  context: ExecutionContext) -> str:
        """
        Makes an LLM call using the endpoint and preset from settings.

        Creates a temporary LLM handler from the settings configuration
        and dispatches the prompt.

        Args:
            system_prompt: The system prompt to send.
            prompt: The user prompt to send.
            settings: The compactor settings (contains endpointName, preset, etc).
            context: The execution context.

        Returns:
            str: The LLM response text.
        """
        endpoint_name = settings.get("endpointName")
        preset_name = settings.get("preset")
        max_tokens = settings.get("maxResponseSizeInTokens", 750)

        llm_handler = self.llm_handler_service.load_model_from_config(
            config_name=endpoint_name,
            preset=preset_name,
            stream=False,
            max_tokens=max_tokens
        )

        if not llm_handler.takes_message_collection:
            return llm_handler.llm.get_response_from_llm(
                system_prompt=system_prompt,
                prompt=prompt,
                llm_takes_images=False,
                request_id=context.request_id
            )
        else:
            collection = []
            if system_prompt:
                collection.append({"role": "system", "content": system_prompt})
            if prompt:
                collection.append({"role": "user", "content": prompt})
            return llm_handler.llm.get_response_from_llm(
                collection,
                llm_takes_images=False,
                request_id=context.request_id
            )

    def _find_message_index_by_hash(self, messages: List[Dict[str, str]], target_hash: str) -> int:
        """
        Finds the index of the first message whose content hashes to target_hash.

        Args:
            messages: The messages to scan.
            target_hash: The stored hash to match.

        Returns:
            int: The matching index, or 0 when no message matches.
        """
        for i, msg in enumerate(messages):
            if self._hash_message_content(bookmark_content(msg)) == target_hash:
                return i
        return 0

    @staticmethod
    def _state_filepath(discussion_id: str, section: str, api_key_hash: Optional[str]) -> str:
        """
        Resolves the persistence file path for a section (old or oldest).

        Args:
            discussion_id: The discussion ID.
            section: Either "old" or "oldest".
            api_key_hash: The API key hash for per-user isolation, or None.

        Returns:
            str: The section's file path.
        """
        if section == "old":
            return get_discussion_context_compactor_old_file_path(discussion_id, api_key_hash=api_key_hash)
        return get_discussion_context_compactor_oldest_file_path(discussion_id, api_key_hash=api_key_hash)

    def _load_state(self, discussion_id: str, section: str, context: 'ExecutionContext' = None,
                    *, existing_only: bool = False) -> Optional[List[Tuple[str, str]]]:
        """
        Loads the persisted state for a section (old or oldest) from its file.

        Args:
            discussion_id: The discussion ID.
            section: Either "old" or "oldest".
            context: Optional ExecutionContext providing pre-computed encryption_key and api_key_hash.
            existing_only (bool): Skip missing files when another request holds the lock.

        Returns:
            List of (text_block, hash) tuples, an empty list for a new file,
            or None if the section cannot be read.
        """
        try:
            filepath = self._state_filepath(discussion_id, section, context.api_key_hash if context else None)
            # The chunk reader initializes absent files, which could race a first save.
            if existing_only and discussion_path_is_missing(filepath):
                return []
            return read_chunks_with_hashes(filepath, encryption_key=context.encryption_key if context else None)
        except OSError:
            report_degradation("Context compaction", "Cannot read a saved summary. Check storage access.")
            return None

    def _save_state(self, discussion_id: str, section: str,
                    chunks: List[Tuple[str, str]], context: 'ExecutionContext' = None) -> None:
        """
        Saves the state for a section (old or oldest) to its file.

        Args:
            discussion_id: The discussion ID.
            section: Either "old" or "oldest".
            chunks: List of (text_block, hash) tuples to save.
            context: Optional ExecutionContext providing pre-computed encryption_key and api_key_hash.
        """
        filepath = self._state_filepath(discussion_id, section, context.api_key_hash if context else None)
        update_chunks_with_hashes(chunks, filepath, mode="overwrite",
                                  encryption_key=context.encryption_key if context else None)

    def _return_cached_output(self, discussion_id: str, context: 'ExecutionContext' = None,
                              *, existing_only: bool = False) -> str:
        """Format any available cached summaries.

        Args:
            discussion_id (str): Discussion owning the summaries.
            context (ExecutionContext | None): Optional credentials for the selected files.
            existing_only (bool): Skip missing files when another request holds the lock.

        Returns:
            str: Tagged summaries, or empty text when neither is available.
        """
        old_state = self._load_state(discussion_id, "old", context=context, existing_only=existing_only)
        oldest_state = self._load_state(discussion_id, "oldest", context=context, existing_only=existing_only)
        return self._format_cached_output(old_state, oldest_state)

    def _format_cached_output(self, old_state, oldest_state) -> str:
        """Format the available summaries without exposing boundary markers.

        Args:
            old_state (list | None): Recent summary and its stored boundary, if readable.
            oldest_state (list | None): Rolling summary, if readable.

        Returns:
            str: Tagged summaries, or empty text when neither is available.
        """
        old_summary = ""
        if old_state:
            for text_block, _ in old_state:
                if text_block != _BOUNDARY_SENTINEL:
                    old_summary = text_block
                    break

        oldest_summary = ""
        if oldest_state:
            oldest_summary = oldest_state[0][0]

        if not old_summary and not oldest_summary:
            return ""

        return self._format_output(old_summary, oldest_summary)

    @staticmethod
    def _format_output(old_summary: str, oldest_summary: str) -> str:
        """
        Wraps the summaries in XML-style tags for downstream extraction
        via TagTextExtractor.

        Args:
            old_summary: The Old section summary.
            oldest_summary: The Oldest section summary.

        Returns:
            str: The formatted output string.
        """
        parts = []
        if old_summary:
            parts.append(f"<context_compactor_old>{old_summary}</context_compactor_old>")
        if oldest_summary:
            parts.append(f"<context_compactor_oldest>{oldest_summary}</context_compactor_oldest>")
        return "\n".join(parts)

    @staticmethod
    def _messages_to_text(messages: List[Dict[str, str]]) -> str:
        """
        Converts a list of message dicts to a readable text block.

        Args:
            messages: List of message dicts with 'role' and 'content' keys.

        Returns:
            str: Formatted text block of the messages.
        """
        lines = []
        for msg in messages:
            role = msg.get("role", "unknown")
            content = msg.get("content", "")
            lines.append(f"{role}: {content}")
        return "\n".join(lines)

    @staticmethod
    def _hash_message_content(content: str) -> str:
        """
        Generates a SHA-256 hash of message content.

        Args:
            content: The message content string.

        Returns:
            str: The hex digest of the SHA-256 hash.
        """
        return hash_content(content)
