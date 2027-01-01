# Middleware/workflows/managers/workflow_variable_manager.py
"""Resolve workflow variables and preserve output limits on substituted text."""

import logging
import re
from datetime import datetime
from string import Formatter
from typing import Dict, Any, List

import jinja2
from jinja2 import meta

from Middleware.models.generated_text import CappedText
from Middleware.services.memory_service import MemoryService
from Middleware.services.prompt_history_service import history_variables
from Middleware.services.timestamp_service import TimestampService
from Middleware.utilities.config_utils import (
    get_chat_template_name, get_separate_conversation_in_variables,
    get_conversation_separation_delimiter, get_user_config,
    get_estimation_level_multiplier, is_context_clamp_enabled,
    compute_endpoint_window_budget, get_discussion_folder_path,
    CONTEXT_WINDOW_BUDGET_HEADROOM_TOKENS
)
from Middleware.utilities.prompt_extraction_utils import (
    extract_last_n_turns, extract_last_n_turns_as_string,
    extract_last_turns_by_estimated_token_limit, extract_last_turns_by_estimated_token_limit_as_string,
    extract_last_turns_with_min_messages_and_token_limit,
    extract_last_turns_with_min_messages_and_token_limit_as_string,
    enrich_messages_with_tool_calls
)
from Middleware.utilities.prompt_template_utils import (
    format_system_prompts, format_templated_prompt, get_formatted_last_n_turns_as_string,
    get_formatted_last_turns_by_estimated_token_limit_as_string,
    get_formatted_last_turns_with_min_messages_and_token_limit_as_string
)
from Middleware.utilities.text_utils import escape_brackets_in_string, return_brackets_in_string
from Middleware.workflows.models.execution_context import ExecutionContext

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


def _references_variable(prompt: str, names: set[str], jinja: bool = False) -> bool:
    """Parse references using the same template language as the caller.

    Args:
        prompt (str): Template being resolved.
        names (set[str]): Root variable names to check.
        jinja (bool): Whether the node uses Jinja rather than standard formatting.

    Returns:
        bool: Whether the template references any of these variables.
    """
    if not prompt:
        return False
    if jinja:
        try:
            return not names.isdisjoint(meta.find_undeclared_variables(jinja2.Environment().parse(prompt)))
        except jinja2.TemplateSyntaxError:
            # Malformed templates must not turn a reserved path into an empty root.
            return any(re.search(rf"\b{re.escape(name)}\b", prompt) for name in names)
    pending = [prompt]
    try:
        while pending:
            for _, field, specification, _ in Formatter().parse(pending.pop()):
                if field is not None:
                    if re.split(r"[.\[]", field, maxsplit=1)[0] in names:
                        return True
                    if specification:
                        pending.append(specification)
    except ValueError:
        # Leave rendering errors to the formatter without weakening directory scoping.
        return any(re.search(rf"\b{re.escape(name)}\b", prompt) for name in names)
    return False


def _references_tool_results(template: str | None, variables: dict, jinja: bool) -> bool:
    """Check an authored template and its single nested formatting pass for tool records.

    Args:
        template (str | None): Prompt or system prompt, if supplied.
        variables (dict): Values available before history and escaped agent data are inserted.
        jinja (bool): Whether the node uses single-pass Jinja rendering.

    Returns:
        bool: Whether the template references the tool evidence variable.
    """
    if not template or '{' not in template:
        return False
    names = {'tool_call_results'}
    if jinja:
        return _references_variable(template, names, jinja=True)

    # Either prompt can introduce the field through a configured value. Inspect
    # only referenced values, without rendering the history or evaluating attributes.
    formatter = Formatter()
    nested = []
    try:
        for literal, field, _, _ in formatter.parse(template):
            if field == 'tool_call_results':
                return True
            nested.append(literal)
            if field and re.fullmatch(r"[^.\[]+(?:\[[^\]]+\])*", field):
                try:
                    value, _ = formatter.get_field(field, (), variables)
                except (LookupError, TypeError):
                    continue
                if isinstance(value, str):
                    nested.append(value)
    except ValueError:
        return False
    return _references_variable(''.join(nested), names)


class WorkflowVariableManager:
    """
    Manages the substitution of dynamic placeholders in workflow prompts.

    This class is responsible for collecting all available variables from the
    ExecutionContext (e.g., date/time, conversation history, custom workflow
    values) and applying them to a given string, supporting both standard
    .format() and Jinja2 templating.
    """

    @staticmethod
    def process_conversation_turn_variables(prompt_configurations: Dict[str, str], llm_handler: Any) -> Dict[str, str]:
        """
        Applies LLM-specific chat templates to raw conversation strings.

        Args:
            prompt_configurations (Dict[str, str]): A dictionary of conversation turn variables
                                                    (e.g., {'chat_user_prompt_last_one': 'Hello'}).
            llm_handler (Any): The LLM handler instance, used to find the correct template.

        Returns:
            Dict[str, str]: A dictionary with the same keys but with formatted string values.
        """
        processed_prompts = {}
        for key, text in prompt_configurations.items():
            if llm_handler is not None:
                template_file = get_chat_template_name() if "chat" in key else llm_handler.prompt_template_file_name
            else:
                template_file = get_chat_template_name()
            processed_prompts[key] = format_templated_prompt(text, llm_handler, template_file)
        return processed_prompts

    def __init__(self, **kwargs):
        """
        Initializes the WorkflowVariableManager and its services.

        Args:
            **kwargs: Keyword arguments, potentially containing category information
                      to be set as instance attributes.
        """
        self.category_list = None
        self.categoriesSeparatedByOr = None
        self.category_colon_descriptions = None
        self.category_colon_descriptions_newline_bulletpoint = None
        self.categoryNameBulletpoints = None
        self.category_descriptions = None
        self.categories = None
        self.chatPromptTemplate = get_chat_template_name()
        self.set_categories_from_kwargs(**kwargs)
        self.memory_service = MemoryService()
        self.timestamp_service = TimestampService()

    def apply_early_variables(self, prompt: str, agent_inputs: Dict[str, Any] = None,
                              workflow_config: Dict[str, Any] = None) -> str:
        """
        Applies only early-available variables to a prompt string.

        This method is used for early substitution of endpointName and preset fields,
        where only agent inputs and static workflow variables are available.
        Does NOT require or use llm_handler, avoiding the need for conversation variables.

        Args:
            prompt (str): The prompt string containing placeholders.
            agent_inputs (Dict[str, Any]): Agent input variables from parent workflows.
            workflow_config (Dict[str, Any]): Static workflow configuration variables.

        Returns:
            str: The resolved prompt string with early variables substituted.
        """
        variables = {}

        # Add workflow config variables first (excluding nodes)
        if workflow_config:
            for key, value in workflow_config.items():
                if key != "nodes":
                    variables[key] = value

        # Add agent inputs after, so they override workflow config if there are duplicates.
        # Escape braces in agent input values to prevent str.format() from
        # misinterpreting literal JSON braces as placeholders (same pattern as
        # generate_variables).  Workflow config values are left unescaped so
        # nested variable references like "{Discussion_Id}" still resolve.
        if agent_inputs:
            for key, value in agent_inputs.items():
                variables[key] = escape_brackets_in_string(value) if isinstance(value, str) else value

        # Apply simple string formatting with partial substitution support.
        # str.format() raises KeyError if the prompt references a variable that
        # isn't available yet (e.g., {agent1Output} before any LLM node has run).
        # The fallback performs manual string replacement for only the variables that
        # are present, leaving unresolved placeholders intact for later substitution.
        try:
            return return_brackets_in_string(prompt.format(**variables))
        except KeyError:
            # Handle partial substitution: try to substitute what we can
            result = prompt
            for key, value in variables.items():
                result = result.replace('{' + key + '}', str(value))
            if result != prompt:
                # Some variables were substituted
                missing_vars = re.findall(r'\{([^}]+)\}', result)
                if missing_vars:
                    logger.warning(f"Variables not available for early substitution: {missing_vars}")
            else:
                logger.warning(f"No variables could be substituted. Available: {list(variables.keys())}")
            return return_brackets_in_string(result)
        except Exception as e:
            logger.warning(f"Error during early variable substitution: {e}")
            return prompt

    def apply_variables(self, prompt: str, context: ExecutionContext,
                        remove_all_system_override=None, *, text_chunk: str | None = None) -> str:
        """
        Applies all available variables to a prompt string.

        This method resolves all dynamic placeholders in the prompt using either
        Jinja2 templating (if enabled in the node config) or standard Python
        string formatting.

        Args:
            prompt (str): The prompt string containing placeholders.
            context (ExecutionContext): The central object with all runtime data.
            remove_all_system_override (Any): An override flag for system message removal logic.
            text_chunk (str | None): Literal source for [TextChunk] in authored variables.
                The default None leaves those markers unchanged.

        Returns:
            str: Resolved text, retaining the limit marker on substituted agent text.

        Raises:
            ValueError: Invalid XML history settings, a missing required discussion ID
                or an invalid format specification.
        """
        memory_args = {"text_chunk": text_chunk} if text_chunk is not None else {}
        variables = self.generate_variables(context, remove_all_system_override, prompt=prompt, **memory_args)
        limited = {key for source in (context.agent_outputs, context.agent_inputs) if source
                   for key, value in source.items() if isinstance(value, CappedText)}
        capped = isinstance(prompt, CappedText)

        if context.config is not None and context.config.get('jinja2', False):
            def track_output(value):
                """Track only values rendered by the selected Jinja branch.

                Args:
                    value (Any): Expression result before rendering.

                Returns:
                    Any: The original value.
                """
                nonlocal capped
                capped |= isinstance(value, CappedText)
                return value

            for key in limited:
                variables[key] = CappedText(variables[key])
            environment = jinja2.Environment(finalize=track_output if limited else None)
            if limited:
                trim = environment.filters["trim"]

                def trim_output(value, chars=None):
                    """Keep the limit marker through Jinja's trim filter.

                    Args:
                        value (Any): Value selected by the template.
                        chars (str | None): Optional characters to strip.

                    Returns:
                        str: Trimmed text with the same completion status.
                    """
                    text = trim(value, chars)
                    return CappedText(text) if isinstance(value, CappedText) else text

                environment.filters["trim"] = trim_output
            template = environment.from_string(prompt)
            variables['messages'] = context.messages
            result = template.render(**variables)
        else:
            variables['messages'] = context.messages
            # Using str.format() can error if the prompt contains unused jinja syntax
            # This is a simple safeguard.
            try:
                result = prompt.format(**variables)
                if limited and _references_variable(prompt, limited):
                    capped = True
            except KeyError as e:
                logger.warning(f"A key error occurred during prompt formatting. This can happen if a prompt "
                               f"contains curly braces not intended for variables. Error: {e}")
                return return_brackets_in_string(prompt)
            # Second pass: resolve nested variables (e.g., a workflow-level variable
            # whose value itself contains {Discussion_Id} or other placeholders).
            # A single extra pass is sufficient since variable values are not expected
            # to nest more than one level deep. The variables must be re-generated
            # against the partially resolved string: generate_variables gates its
            # expensive groups on substrings of the prompt it is given, and a
            # placeholder that arrived through a variable VALUE (workflow-config and
            # user-wide values are left unescaped for exactly this) was invisible to
            # the gates on the first pass.
            if '{' in result:
                try:
                    variables = self.generate_variables(context, remove_all_system_override, prompt=result,
                                                        **memory_args)
                    variables['messages'] = context.messages
                    nested = result.format(**variables)
                    if limited and _references_variable(result, limited):
                        capped = True
                    result = nested
                except KeyError:
                    pass
        restored = return_brackets_in_string(result)
        return CappedText(restored) if capped else restored

    def generate_variables(self, context: ExecutionContext, remove_all_system_override=None,
                           prompt: str = None, *, text_chunk: str | None = None) -> Dict[str, Any]:
        """
        Gathers all available dynamic variables into a single dictionary.

        This method aggregates variables from multiple sources: date/time, custom
        values from the workflow's JSON config, conversation history, inter-node
        inputs/outputs, and other contextual data.

        Args:
            context (ExecutionContext): The central object with all runtime data.
            remove_all_system_override (Any): An override flag for system message removal logic.
            prompt (str, optional): The prompt string being resolved. When provided,
                info-level logs for configurable variables are only emitted if the
                prompt actually references the variable. Defaults to None.
            text_chunk (str | None): Literal source for [TextChunk] in authored variables.
                The default None leaves those markers unchanged.

        Returns:
            Dict[str, Any]: A dictionary of all resolved key-value variables.

        Raises:
            ValueError: Invalid serialization, limits or window settings when building
                XML history, or a directory reference without a discussion ID.
        """
        def authored_value(value: Any) -> Any:
            """Expand [TextChunk] only in user and workflow configuration.

            Args:
                value (Any): Configured variable value.

            Returns:
                Any: Value with literal source braces protected for nested formatting.
            """
            if text_chunk is None:
                return value
            if isinstance(value, dict):
                return {key: authored_value(item) for key, item in value.items()}
            if isinstance(value, list):
                return [authored_value(item) for item in value]
            if isinstance(value, str) and '[TextChunk]' in value:
                return value.replace('[TextChunk]', escape_brackets_in_string(text_chunk))
            return value

        variables = {}
        now = datetime.now()
        discussion_directory_requested = (
            prompt is None or _references_variable(
                prompt, {"Discussion_Directory"}, bool(context.config and context.config.get('jinja2', False))))

        # User-wide values have the lowest precedence so they cannot shadow built-ins.
        # Leave placeholders unescaped for the second resolution pass.
        try:
            user_config = get_user_config()
            shared_variables = user_config.get('userWideWorkflowVariables') if isinstance(user_config, dict) else None
            if isinstance(shared_variables, dict):
                for key, value in shared_variables.items():
                    variables[str(key)] = authored_value(value)
        except Exception as e:
            logger.debug("Could not load 'userWideWorkflowVariables' from the user config: %s", e)

        # --- Date and time variables ---
        variables['todays_date_pretty'] = now.strftime('%B %d, %Y')
        variables['todays_date_iso'] = now.strftime('%Y-%m-%d')
        variables['YYYY_MM_DD'] = now.strftime('%Y_%m_%d')
        variables['current_time_12h'] = now.strftime('%I:%M %p').lstrip('0')
        variables['current_time_24h'] = now.strftime('%H:%M')
        variables['current_month_full'] = now.strftime('%B')
        variables['current_day_of_week'] = now.strftime('%A')
        variables['current_day_of_month'] = now.strftime('%d')

        # --- Custom top-level variables from workflow JSON ---
        if context.workflow_config:
            for key, value in context.workflow_config.items():
                if key != "nodes":
                    variables[key] = authored_value(value)

        # --- Context-specific variables ---
        if context.discussion_id:
            variables['Discussion_Id'] = context.discussion_id
            if discussion_directory_requested:
                variables['Discussion_Directory'] = get_discussion_folder_path(
                    context.discussion_id, api_key_hash=context.api_key_hash)
            else:
                variables['Discussion_Directory'] = ''
            if not prompt or 'time_context_summary' in prompt:
                variables['time_context_summary'] = self.timestamp_service.get_time_context_summary(
                    context.discussion_id, encryption_key=context.encryption_key,
                    api_key_hash=context.api_key_hash)
            else:
                variables['time_context_summary'] = ''
        else:
            variables['Discussion_Id'] = ''
            variables['Discussion_Directory'] = ''
            variables['time_context_summary'] = ''
            if prompt is not None and discussion_directory_requested:
                raise ValueError(
                    "Discussion_Directory requires a discussion ID on the current request")

        # --- Conversation formatting settings ---
        add_role_tags = False
        separator = '\n'
        if context.config and isinstance(context.config, dict):
            add_role_tags = context.config.get('addUserAssistantTags', False)
        if get_separate_conversation_in_variables():
            separator = get_conversation_separation_delimiter()

        # --- Conversation history variables ---
        xml_history = bool(context.config and context.config.get('toolHistoryMode') == 'variables')
        if context.messages or xml_history:
            # When includeToolCallsInConversation is enabled, inject text
            # representations of tool_calls into assistant message content so
            # downstream prompts can see what tools were invoked.
            include_tool_calls = False
            if context.config and isinstance(context.config, dict):
                include_tool_calls = context.config.get('includeToolCallsInConversation', False)

            display_messages = context.messages
            if include_tool_calls and not xml_history:
                assistant_with_tc = sum(
                    1 for m in context.messages
                    if m.get("role") == "assistant" and m.get("tool_calls")
                )
                tool_result_count = sum(
                    1 for m in context.messages if m.get("role") == "tool"
                )
                logger.info(
                    "includeToolCallsInConversation enabled. "
                    "Found %d assistant message(s) with tool_calls and %d tool-result message(s) "
                    "out of %d total messages.",
                    assistant_with_tc, tool_result_count, len(context.messages)
                )
                display_messages = enrich_messages_with_tool_calls(context.messages)

            # Resolve the context-window clamp once for every conversation variable this
            # node builds. clampPromptToContextWindow is the master switch: with it OFF
            # the variables use their raw budgets / select exactly N (the endpoint
            # estimation level is inert); with it ON the level scales the token budgets
            # AND a per-node window budget caps EVERY conversation variable (count and
            # token-based) so a long conversation cannot overflow the node's endpoint
            # (with the clamp on, every estimated thing is bound to the window). Only
            # the conversation is trimmed; the operator's authored prompt is never touched.
            endpoint_config = getattr(getattr(context.llm_handler, "llm", None), "endpoint_file", None)
            clamp_enabled = is_context_clamp_enabled(context.config, endpoint_config)
            variable_token_multiplier = (
                get_estimation_level_multiplier(endpoint_config) if clamp_enabled else 1.0)
            # Per-node window budget that caps every conversation variable: (window -
            # response) * level - headroom, shared with the dispatch clamp. None unless
            # the clamp is on, so by default the variables are byte-for-byte unchanged.
            variable_window_budget = (
                compute_endpoint_window_budget(
                    endpoint_config,
                    getattr(getattr(context.llm_handler, "llm", None), "max_tokens", 0),
                    CONTEXT_WINDOW_BUDGET_HEADROOM_TOKENS)
                if clamp_enabled else None)

            if xml_history and (not prompt or 'chat_user_prompt_conversation' in prompt or 'tool_call_results' in prompt):
                settings = context.config
                templates = (prompt, settings.get('prompt'), settings.get('systemPrompt'))
                if prompt and not any(_references_tool_results(template, variables, settings.get('jinja2', False))
                                      for template in templates):
                    settings = dict(settings, maxEstimatedToolHistoryTokens=0)
                history = history_variables(
                    context.messages or [], settings,
                    include_sysmes=context.llm_handler.takes_message_collection and not remove_all_system_override,
                    multiplier=variable_token_multiplier, window_budget=variable_window_budget)
                # The second format pass must never evaluate fields in names, arguments or results.
                variables.update({key: escape_brackets_in_string(value) for key, value in history.items()})

            # The last-N-turn variables (chat_/templated_user_prompt_last_*) each
            # re-load the prompt-template JSON from disk, and format_system_prompts
            # deep-copies the non-system conversation twice. Both were built on every
            # apply_variables call regardless of whether the prompt used them; gate
            # them on an actual reference (same approach as the slice variables below)
            # so a prompt that names none of them pays nothing. prompt is None only
            # when the caller wants the full set, so build everything in that case.
            if not prompt or 'user_prompt_last_' in prompt:
                prompt_configurations = self.generate_conversation_turn_variables(
                    originalMessages=display_messages,
                    llm_handler=context.llm_handler,
                    remove_all_system_override=remove_all_system_override,
                    add_role_tags=add_role_tags,
                    separator=separator,
                    token_limit=variable_window_budget
                )
                variables.update(prompt_configurations)

            # Outputs: chat_system_prompt, templated_system_prompt,
            # templated_user_prompt_without_system, chat_user_prompt_without_system
            # (all contain 'system_prompt' or 'without_system').
            if not prompt or 'system_prompt' in prompt or 'without_system' in prompt:
                variables.update(format_system_prompts(
                    messages=context.messages,
                    llm_handler=context.llm_handler,
                    chat_prompt_template_name=get_chat_template_name()
                ))
                if xml_history:
                    variables['chat_system_prompt'] = escape_brackets_in_string(variables['chat_system_prompt'])

            # --- Configurable conversation-slice variables ---
            # These are only computed when the prompt actually references them
            # (or when prompt is None, meaning we don't know what's needed).
            # The extraction helpers never mutate and the template formatter
            # deep-copies before mutating, so no defensive copy is needed here.
            include_sysmes = context.llm_handler.takes_message_collection
            messages_copy = display_messages

            # N-messages variables
            if not prompt or 'chat_user_prompt_n_messages' in prompt or 'templated_user_prompt_n_messages' in prompt:
                n_messages = 5
                if context.config and isinstance(context.config, dict):
                    n_messages = context.config.get('nMessagesToIncludeInVariable', 5)
                # When the clamp supplies a window budget, bound the source conversation
                # to it (dropping oldest whole messages) so this count variable cannot
                # overflow the node's endpoint. Selecting last N from the bounded list is
                # equivalent to selecting last N then trimming (both keep a newest
                # suffix). A disabled clamp or unknown window leaves N unchanged.
                n_messages_source = messages_copy
                if variable_window_budget is not None:
                    n_messages_source = extract_last_turns_by_estimated_token_limit(
                        messages_copy, variable_window_budget, include_sysmes, remove_all_system_override
                    )
                if prompt and ('chat_user_prompt_n_messages' in prompt
                               or 'templated_user_prompt_n_messages' in prompt):
                    n_messages_selected = extract_last_n_turns(
                        n_messages_source, n_messages, include_sysmes, remove_all_system_override
                    )
                    logger.info("Including %d messages for variable `chat_user_prompt_n_messages`; N == %d",
                                len(n_messages_selected), n_messages)
                variables['chat_user_prompt_n_messages'] = extract_last_n_turns_as_string(
                    n_messages_source, n_messages, include_sysmes, remove_all_system_override,
                    add_role_tags=add_role_tags, separator=separator
                )
                variables['templated_user_prompt_n_messages'] = get_formatted_last_n_turns_as_string(
                    n_messages_source, n_messages,
                    template_file_name=context.llm_handler.prompt_template_file_name,
                    isChatCompletion=context.llm_handler.takes_message_collection
                )

            # Estimated-token-limit variables
            if not prompt or 'chat_user_prompt_estimated_token_limit' in prompt or 'templated_user_prompt_estimated_token_limit' in prompt:
                estimated_tokens = 2048
                if context.config and isinstance(context.config, dict):
                    estimated_tokens = context.config.get('estimatedTokensToIncludeInVariable', 2048)
                # Scale the token budget by the endpoint level (1.0 unless the clamp
                # is on with a non-conservative level), then cap it at the node's window
                # budget so an operator ceiling larger than the endpoint can hold cannot
                # overflow it. Trims the conversation only; with the clamp off / window
                # unknown (budget None) the ceiling is used raw, unchanged.
                estimated_tokens = int(estimated_tokens * variable_token_multiplier)
                if variable_window_budget is not None:
                    estimated_tokens = min(estimated_tokens, variable_window_budget)
                if prompt and ('chat_user_prompt_estimated_token_limit' in prompt
                               or 'templated_user_prompt_estimated_token_limit' in prompt):
                    token_limit_selected = extract_last_turns_by_estimated_token_limit(
                        messages_copy, estimated_tokens, include_sysmes, remove_all_system_override
                    )
                    logger.info("Including messages up to token limit of %d. This came out to %d messages "
                                "for variable `chat_user_prompt_estimated_token_limit`",
                                estimated_tokens, len(token_limit_selected))
                variables['chat_user_prompt_estimated_token_limit'] = extract_last_turns_by_estimated_token_limit_as_string(
                    messages_copy, estimated_tokens, include_sysmes, remove_all_system_override,
                    add_role_tags=add_role_tags, separator=separator
                )
                variables['templated_user_prompt_estimated_token_limit'] = get_formatted_last_turns_by_estimated_token_limit_as_string(
                    messages_copy, estimated_tokens,
                    template_file_name=context.llm_handler.prompt_template_file_name,
                    isChatCompletion=context.llm_handler.takes_message_collection
                )

            # Min-messages + max-tokens combo variables
            if not prompt or 'chat_user_prompt_min_n_max_tokens' in prompt or 'templated_user_prompt_min_n_max_tokens' in prompt:
                min_messages = 5
                max_tokens = 2048
                if context.config and isinstance(context.config, dict):
                    min_messages = context.config.get('minMessagesInVariable', 5)
                    max_tokens = context.config.get('maxEstimatedTokensInVariable', 2048)
                # Scale the token budget by the endpoint level, then cap it at the
                # node's window budget (see the estimated-token variable). When the
                # clamp is on, ALSO let the window budget win over the
                # minMessagesInVariable count floor (budget_overrides_min): otherwise
                # a floor of N whole messages whose tokens exceed the window builds an
                # over-window variable that dispatch cannot truncate (authored prompts
                # are never truncated) -> a hard backend context-overflow on the
                # categorizer/planner. Yielding drops whole oldest messages below the
                # floor (never content), always keeping the most-recent message, so the
                # variable always fits. With the clamp off the floor is a hard minimum,
                # unchanged.
                max_tokens = int(max_tokens * variable_token_multiplier)
                budget_overrides_min = variable_window_budget is not None
                if variable_window_budget is not None:
                    max_tokens = min(max_tokens, variable_window_budget)
                if prompt and ('chat_user_prompt_min_n_max_tokens' in prompt
                               or 'templated_user_prompt_min_n_max_tokens' in prompt):
                    combo_selected = extract_last_turns_with_min_messages_and_token_limit(
                        messages_copy, min_messages, max_tokens, include_sysmes, remove_all_system_override,
                        budget_overrides_min=budget_overrides_min
                    )
                    logger.info("Including %d messages for variable `chat_user_prompt_min_n_max_tokens`; "
                                "min messages == %d, max estimated tokens == %d, floor yields to budget == %s",
                                len(combo_selected), min_messages, max_tokens, budget_overrides_min)
                variables['chat_user_prompt_min_n_max_tokens'] = extract_last_turns_with_min_messages_and_token_limit_as_string(
                    messages_copy, min_messages, max_tokens, include_sysmes, remove_all_system_override,
                    add_role_tags=add_role_tags, separator=separator,
                    budget_overrides_min=budget_overrides_min
                )
                variables['templated_user_prompt_min_n_max_tokens'] = get_formatted_last_turns_with_min_messages_and_token_limit_as_string(
                    messages_copy, min_messages, max_tokens,
                    template_file_name=context.llm_handler.prompt_template_file_name,
                    isChatCompletion=context.llm_handler.takes_message_collection,
                    budget_overrides_min=budget_overrides_min
                )

        # --- Inter-node variables ({agentXInput} and {agentXOutput}) ---
        # Agent outputs and inputs may contain raw curly braces (e.g., JSON
        # from tool calls or from files loaded by GetCustomFile).  These would
        # break str.format() in apply_variables(), so we escape them with the
        # same sentinel tokens used at the gateway for message content.
        # return_brackets_in_string() restores them after formatting.
        if context.agent_outputs:
            for key, value in context.agent_outputs.items():
                variables[key] = escape_brackets_in_string(value) if isinstance(value, str) else value

        # --- Inter-node input variables ({agentXInput}) ---
        if context.agent_inputs:
            for key, value in context.agent_inputs.items():
                variables[key] = escape_brackets_in_string(value) if isinstance(value, str) else value

        # --- Other dynamic attributes ---
        variables.update(self.extract_additional_attributes())

        return variables

    _CATEGORY_ATTRIBUTES = ("category_list", "category_descriptions", "category_colon_descriptions",
                            "categoriesSeparatedByOr", "category_colon_descriptions_newline_bulletpoint",
                            "categoryNameBulletpoints")

    def extract_additional_attributes(self) -> Dict[str, Any]:
        """
        Extracts a predefined list of category attributes from the instance.

        Returns:
            Dict[str, Any]: A dictionary of category-related attributes.
        """
        attributes = {}
        for attribute in self._CATEGORY_ATTRIBUTES:
            if getattr(self, attribute, None) is not None:
                attributes[attribute] = getattr(self, attribute)
        return attributes

    def set_categories_from_kwargs(self, **kwargs: Any):
        """
        Sets category-related instance attributes from keyword arguments.

        Args:
            **kwargs (Any): The keyword arguments passed to the constructor.
        """
        for attribute in self._CATEGORY_ATTRIBUTES:
            if attribute in kwargs:
                setattr(self, attribute, kwargs[attribute])

    @staticmethod
    def generate_conversation_turn_variables(originalMessages: List[Dict[str, str]], llm_handler: Any,
                                             remove_all_system_override, add_role_tags: bool = False,
                                             separator: str = '\n', token_limit=None) -> Dict[str, str]:
        """
        Generates variables for different slices of the conversation history.

        Creates both raw string versions and LLM-templated versions for the
        last 1, 2, 3, 4, 5, 10, and 20 turns of the conversation.

        Args:
            originalMessages (List[Dict[str, str]]): The conversation history.
            llm_handler (Any): The LLM handler instance for templating.
            remove_all_system_override (Any): Override flag for system message removal.
            add_role_tags (bool, optional): If ``True``, prepends "User: " / "Assistant: "
                to each message in the raw conversation variables. Defaults to ``False``.
            separator (str, optional): The string used to join messages in the raw
                conversation variables. Defaults to ``'\\n'``.
            token_limit (Optional[int], optional): When set (the context clamp is on),
                the whole conversation is first bounded to this estimated-token budget
                by dropping oldest whole messages, so even the last-twenty slice cannot
                overflow the node's endpoint window. Selecting last N from the bounded
                list is equivalent to selecting last N then trimming (both keep a newest
                suffix). ``None`` (clamp off or window unknown) leaves every slice at
                exactly the last N messages, unchanged. Defaults to ``None``.

        Returns:
            Dict[str, str]: A dictionary of all generated conversation turn variables.
        """
        include_sysmes = llm_handler.takes_message_collection
        # The extraction helpers never mutate and the template formatter deep-copies
        # before mutating, so no defensive copy is needed here.
        messages = originalMessages
        if token_limit is not None:
            messages = extract_last_turns_by_estimated_token_limit(
                messages, token_limit, include_sysmes, remove_all_system_override)

        turn_counts = {"twenty": 20, "ten": 10, "five": 5, "four": 4, "three": 3, "two": 2, "one": 1}
        variables = {}
        for count_word, n in turn_counts.items():
            variables[f"templated_user_prompt_last_{count_word}"] = get_formatted_last_n_turns_as_string(
                messages, n, template_file_name=llm_handler.prompt_template_file_name,
                isChatCompletion=llm_handler.takes_message_collection)
            variables[f"chat_user_prompt_last_{count_word}"] = extract_last_n_turns_as_string(
                messages, n, include_sysmes, remove_all_system_override,
                add_role_tags=add_role_tags, separator=separator)
        return variables
