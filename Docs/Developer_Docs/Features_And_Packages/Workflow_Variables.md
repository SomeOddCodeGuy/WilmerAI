### **Developer Guide: Workflow Variables**

This document provides a comprehensive guide to using dynamic variables within the WilmerAI workflow system. It details
the available built-in variables, the Jinja2 templating engine, and the process for adding custom
variables directly from a workflow's JSON configuration.

The system is implemented by the **`$WorkflowVariableManager$`**, a service that uses the central *
*`$ExecutionContext$`** to make a wide range of data available for substitution in prompts and tool arguments.

-----

## 1\. Available Variables (Reference Guide)

The following variables are automatically available within any prompt in a workflow.

#### **Custom Workflow Variables**

Any top-level key (except for `"nodes"`) in your workflow JSON file is automatically available as a variable.

- `{my_custom_variable}`: The value of the `"my_custom_variable"` key in the JSON file.

#### **Inter-Node Variables**

These variables allow you to pass data between nodes and between parent and child workflows.

- `{agent<N>Output}`: The string result from the Nth node (1-indexed) in the **current** workflow. For example,
  `{agent1Output}` is the result of the first node.
- `{agent<N>Input}`: A value passed into a sub-workflow from a parent workflow via `scoped_variables`. For example,
  `{agent1Input}` is the first value passed from the parent.

#### **Conversation History Variables**

##### Serialized conversation

In variables mode, `WorkflowVariableManager.generate_variables` calls
`Middleware/services/prompt_history_service.py` to build `chat_user_prompt_conversation` and
`tool_call_results` together. The [authoring example](../../User_Documentation/Setup/Workflow_Details/Workflow_Variables.md#conversation-xml-and-tool-results)
shows both variables. Reference `tool_call_results` in the prompt or system prompt to include
records. Format templates can also introduce that field through a nested variable. A plain
mention of the name does not select records. Use literal JSON integers for `maxMessagesInConversation`,
`toolHistoryWindow.count` and `maxEstimatedToolHistoryTokens` settings.

The projection reads the normalized messages. Leading system text is handled separately.
Inserted captions consume no extra source positions or user turns. Dialogue captions follow their
source, while a tool image description travels with the corresponding output in `tool_call_results`
and counts against its budget. The renderer skips empty assistant turns without calls or images. A trailing
assistant speaker cue follows the next-speaker hint. The hint uses the last named assistant
before trimming, falling back to `Assistant`. The serializer escapes message data and protects
literal braces during template substitution. The surrounding prompt remains authored text.

Tool results match by call ID within a user turn, or by an unambiguous reported name in the
preceding call group when no ID is supplied. Hiding a system turn does not restore that
adjacency. Trimming a call does not resolve a duplicate ID. A matched ID can still have a
different `reported_tool`. Inspect unmatched, missing, error and `mixed_tool_names` markers.
The history window counts original user turns. It defaults to one. The shared General and Task
routes request two. The default tool limit is 16,000 estimated tokens. The project manager and
tabletop examples set their own limit of 8,000. Wilmer keeps whole records, prioritizing recent
calls. Result identifiers are local to the rendered prompt.

The renderer reserves the latest user request and counts XML overhead against the conversation
estimate. With a known endpoint allowance, the minimum can yield and the two sections share
that allowance. This estimate does not measure the entire prepared request. Authored text,
tool definitions and images can still push the request over the endpoint limit.
`lastMessagesToSendInsteadOfPrompt` can bound the image lookback independently of XML dialogue.

The [shared workflow budgets](../../User_Documentation/Setup/Workflow_Details/Workflow_Variables.md#shared-workflow-budgets)
come from the parent route's scoped inputs and the receiving node's tool limit. For manual reasoning,
include the reasoner's full output allowance in the responder's input estimate. The shared V2 routes
reuse the corresponding manual reasoning endpoint collections.

##### Plain and templated history

Multiple formats of the conversation history are provided.

- `{chat_user_prompt_last_<N>}`: The last N turns of the conversation, formatted as a raw string. Supported values for N
  are `1`, `2`, `3`, `4`, `5`, `10`, `20`. Example: `{chat_user_prompt_last_one}`.
- `{templated_user_prompt_last_<N>}`: The last N turns of the conversation, formatted with the LLM's specific chat
  template (e.g., adding `[INST]` tokens). Supported values for N are the same as above.
- `{chat_user_prompt_n_messages}`: The last N turns as a raw string, where N is configured by the node-level property
  `nMessagesToIncludeInVariable` (defaults to 5). This is the preferred approach when the hardcoded counts above do not
  meet your needs, since any integer value is supported.
- `{templated_user_prompt_n_messages}`: Same as above, but formatted with the LLM's chat template. Controlled by the
  same `nMessagesToIncludeInVariable` property.
- `{chat_user_prompt_estimated_token_limit}`: Recent turns as a raw string, selected by estimated token budget rather
  than message count. The budget is configured by the node-level property `estimatedTokensToIncludeInVariable` (defaults
  to 2048). Starting from the most recent message and working backwards, messages are included as long as the
  accumulated estimated token count stays within the budget. At least one message is always included, even if it alone
  exceeds the budget. Token estimation uses `rough_estimate_token_length`, which intentionally overestimates by using
  the higher of a word-based estimate (1.35 tokens/word) and a character-based estimate (3.5 chars/token), then
  applying a configurable `safety_margin` multiplier (default 1.10).
- `{templated_user_prompt_estimated_token_limit}`: Same as above, but formatted with the LLM's chat template.
  Controlled by the same `estimatedTokensToIncludeInVariable` property.
- `{chat_user_prompt_min_n_max_tokens}`: A combination of the N-messages and token-limit approaches. This variable
  pulls a minimum number of messages (set by `minMessagesInVariable`, defaults to 5), then continues adding older
  messages as long as the accumulated estimated token count stays within the budget (set by
  `maxEstimatedTokensInVariable`, defaults to 2048). The minimum message count takes precedence: if the minimum
  messages alone exceed the token budget, they are all still included. Beyond the minimum, expansion stops when the next
  message would push the total past the token limit. This is useful when you want at least N messages of context, but
  are willing to include more if the conversation messages are short enough to fit within a token budget.
- `{templated_user_prompt_min_n_max_tokens}`: Same as above, but formatted with the LLM's chat template. Controlled by
  the same `minMessagesInVariable` and `maxEstimatedTokensInVariable` properties.
- `{chat_system_prompt}`: The system prompt sent from the front-end client.
- `{templated_system_prompt}`: The system prompt formatted with the LLM's specific chat template.
- `{templated_user_prompt_without_system}`: The full conversation (excluding system messages) formatted with the LLM's
  chat template.
- `{chat_user_prompt_without_system}`: The full conversation (excluding system messages) as a raw string.
- `{messages}`: The entire conversation history as a list of dictionaries (`[{'role': 'user', 'content': '...'}]`). This
  is primarily for use with **Jinja2 templating**.

**Conversation Variable Formatting Options:**

The plain `chat_user_prompt_*` variables support two formatting controls that
alter how messages are joined into a string:

- **Node-level `addUserAssistantTags`** (boolean, default `false`): When `true`, each message is prefixed with its role
  (`User: `, `Assistant: `, `System: `). This is a per-node setting read from `context.config`, so different nodes in the
  same workflow can produce differently formatted conversation strings. Does not affect the `templated_user_prompt_*`
  variables, which already have their own template-driven formatting. All shipped workflows leave this setting
  disabled, including both LLM nodes in each `_common` General CoT workflow.
- **User-level `separateConversationInVariables`** (boolean, default `false`) and **`conversationSeparationDelimiter`**
  (string, default `"\n"`): When `separateConversationInVariables` is `true`, the delimiter from
  `conversationSeparationDelimiter` replaces the default `\n` between messages. Read via `get_separate_conversation_in_variables()`
  and `get_conversation_separation_delimiter()` in `config_utils.py`. These apply globally to all nodes.

Both options can be combined. Implementation: `generate_variables()` reads the node config and user config to determine
`add_role_tags` and `separator`, then passes them to `generate_conversation_turn_variables()` and to each of the
configurable variable builders (`extract_last_n_turns_as_string`, `extract_last_turns_by_estimated_token_limit_as_string`,
`extract_last_turns_with_min_messages_and_token_limit_as_string`). The underlying shared helper is
`_format_messages_to_string()` in `prompt_extraction_utils.py`.

**Tool Call Visibility (`includeToolCallsInConversation`):**

When the conversation history contains assistant messages with a `tool_calls` field but empty or null `content` (common
with agentic frontends), those messages appear as blank turns in the conversation variables by default. The node-level
boolean property `includeToolCallsInConversation` (default `false`) controls whether these tool calls are rendered as
text.

When enabled, `generate_variables()` preprocesses the messages through `enrich_messages_with_tool_calls()` (in
`prompt_extraction_utils.py`) before passing them to any conversation variable builder. This function returns a shallow
copy of the messages list and rewrites two kinds of messages; only messages that need enrichment are copied, everything
else passes through as-is, and the original `context.messages` are never mutated:

* For each **assistant message with `tool_calls`**, it creates a new dict with the tool call text injected into
  `content`.
* For each **`role: "tool"` result message**, it creates a new dict whose `content` is rewritten to
  `[Tool Result: {name}] {content}`. Because a result usually carries only a `tool_call_id` and not the tool name,
  the label is recovered from the originating assistant call via an id-based lookup: `_tool_call_label_map()` maps
  each assistant tool-call `id` to `"{name} {summary}"` (the same argument summary used for `[Tool Call: ...]`, e.g.
  the file a `read` returned). The fallback chain is: `tool_call_id` match -> the result message's explicit `name`
  field -> the constant `unknown_tool`. Both the recovered name and the result content are passed through
  `escape_brackets_in_string()` before injection.

Each tool call is formatted by `format_tool_calls_as_text()` as `[Tool Call: {name}] {summary}`, where the summary is
produced by `_summarize_tool_arguments()`: it parses the arguments JSON, returns the first string-valued field truncated
to 200 characters, or falls back to the raw arguments string truncated to 200 characters. Multiple tool calls in a
single message produce one line each, joined by newlines. If the assistant message already has non-empty `content`, the
tool call text is appended after a newline. The enriched tool call text is passed through `escape_brackets_in_string()`
before injection, replacing any literal `{`/`}` with `__WILMER_L_CURLY__`/`__WILMER_R_CURLY__` sentinel tokens. This
prevents `str.format()` in `apply_variables()` from misinterpreting JSON braces in tool arguments as format
placeholders.

The enriched messages are used for both the hardcoded conversation turn variables (`generate_conversation_turn_variables`)
and the configurable slice variables (`messages_copy`). The `format_system_prompts` call still receives the original
`context.messages` since system prompts are unaffected.

#### **Category Variables (Internal)**

These variables are generated by the categorization system (`extract_additional_attributes()`) and are primarily used
internally by `ConditionalCustomWorkflow` categorization prompts, but since they are regular variables in the dict,
they can be used in any prompt.

- `{category_list}`: Comma-separated list of category names.
- `{category_descriptions}`: Category names followed by their descriptions.
- `{category_colon_descriptions}`: Category names and descriptions separated by colons.
- `{categoriesSeparatedByOr}`: Category names joined with "or" (e.g., "Python or JavaScript or General").
- `{category_colon_descriptions_newline_bulletpoint}`: Category descriptions formatted as a bulleted list.
- `{categoryNameBulletpoints}`: Category names formatted as a bulleted list.

#### **Date & Time Variables**

A variety of pre-formatted date and time strings are available.

- `{todays_date_pretty}`: Example: `January 01, 2026`
- `{todays_date_iso}`: Example: `2026-01-01`
- `{YYYY_MM_DD}`: Example: `2026_01_01` (underscore-separated format, useful for filenames)
- `{current_time_12h}`: Example: `7:09 PM`
- `{current_time_24h}`: Example: `19:09`
- `{current_month_full}`: Example: `January`
- `{current_day_of_week}`: Example: `Thursday`
- `{current_day_of_month}`: Example: `01`

#### **Contextual Variables**

- `{Discussion_Id}`: The unique identifier for the current conversation/discussion. Useful for creating per-conversation
  files or organizing data by session. If no discussion ID is present, this will be an empty string.
- `{Discussion_Directory}`: The canonical directory for all state belonging to the current discussion. It is returned by
  `config_utils.get_discussion_folder_path()` and therefore follows the configured discussion root, path validation,
  legacy-folder stickiness, and the request's optional API-key hash scope. Use this variable as the base for workflow
  files that contain discussion state. Referencing it without a discussion ID raises `ValueError` so a missing ID cannot
  collapse a write into a shared directory.
- `{time_context_summary}`: A human-readable summary of when the conversation started (e.g., "The user started this
  conversation a few minutes ago").

#### **Dynamic File Path Variables**

Use `{Discussion_Directory}` with `GetCustomFile`, `SaveCustomFile`, and any other node that stores per-discussion
state. `{Discussion_Id}` identifies the discussion but does not include the API-key storage scope. Constructing a path
from only `{Discussion_Id}` can therefore bypass the isolation used by built-in memories.

**Implementation Details:**
- The `filepath` field in both nodes is processed through `WorkflowVariableManager.apply_variables()` before the file
  operation is performed.
- See `specialized_node_handler.py` (`handle_get_custom_file` and `handle_save_custom_file` methods) for the
  implementation.

**Experimental file write.** Repeated runs on the same day overwrite the plaintext file below. Use a
disposable target or make an independent backup.

```json
{
  "type": "SaveCustomFile",
  "filepath": "{Discussion_Directory}/daily_output_{YYYY_MM_DD}.txt",
  "content": "{agent1Output}"
}
```

With no Bearer key, the canonical layout is
`<discussion-root>/<Discussion_Id>/`. With a Bearer key, it is
`<discussion-root>/<api-key-hash>/<Discussion_Id>/`. The path exposes the hash component.
Neither the raw key nor the hash has a separate workflow variable.

-----

## 2\. How to Use Variables

There are two ways to use variables in your prompts: standard formatting and the more flexible Jinja2 templating.

### Standard Formatting

By default, you can insert any variable into a prompt using curly braces. The system uses Python's `str.format()` method
for substitution.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "type": "Standard",
  "prompt": "The current time is {current_time_12h}. Please respond to this message: {chat_user_prompt_last_one}"
}
```

### Jinja2 Templating (Advanced)

For more complex logic, like loops or conditionals, you can enable the Jinja2 templating engine by adding
`"jinja2": true` to your node's configuration. This gives you access to full Jinja2 syntax.

This is especially useful with the `{messages}` variable, which provides the entire conversation history as a list.

**Example: A node that summarizes a conversation using a Jinja2 loop.**

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "type": "Standard",
  "endpointName": "Ollama-Llama3",
  "jinja2": true,
  "prompt": "Please summarize the following conversation:\n{% for message in messages %}\n{{ message.role }}: {{ message.content }}\n{% endfor %}"
}
```

-----

## 3\. How to Add a Custom Variable

Adding a new, reusable variable to a workflow **requires no code changes**.

#### **Step 1: Add the Variable to the Workflow Config**

Add your new key-value pair to the top level of your workflow's JSON file (e.g., in
`Public/Configs/Workflows/my_workflow.json`).

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "persona_details": "You are a senior data analyst at a financial services firm.",
  "creative_guideline": "Your answers should be concise and data-driven.",
  "nodes": [
    {
      "type": "Standard",
      "returnToUser": true,
      "endpointName": "Ollama-Llama3",
      "systemPrompt": "{persona_details} You must follow this rule: {creative_guideline}",
      "prompt": "Help the user with their geography question: {chat_user_prompt_last_one}"
    }
  ]
}
```

#### **Step 2: Use the Variable in Your Prompts**

You can now immediately use `{persona_details}` and `{creative_guideline}` in any prompt within that workflow. The
system will automatically find and substitute them. **No further steps are needed.**

-----

## 4\. How It Works (Under the Hood)

The system isolates custom variable additions to the JSON configuration file; no code is involved.

1. **`$WorkflowManager$` Loads the Config:** The manager loads the entire workflow JSON file into a
   `workflow_file_config` dictionary.

2. **`$WorkflowProcessor$` Populates the Context:** This entire dictionary is passed to the processor, which then places
   it into the `workflow_config` field of the `$ExecutionContext$` for each node.

3. **`$WorkflowVariableManager$` Reads All Keys:** The variable manager receives the context and has a generic loop that
   iterates over the `workflow_config` dictionary, making each top-level key (except `"nodes"`) available for
   substitution.

### Early Variable Substitution for `endpointName` and `preset`

The `endpointName` and `preset` fields support **early variable substitution** in
`WorkflowProcessor._process_section()`, before the LLM handler is loaded and before nodes execute.

**Technical Implementation:**
- The processor creates a minimal `ExecutionContext` with only pre-execution variables
- This context includes `agent_inputs` (from parent workflows) and `workflow_config` (static variables)
- It explicitly excludes `agent_outputs` since no nodes have executed yet
- Variables are applied to `endpointName` and `preset` using this limited context
- The substituted values are then used to load the LLM handler

**Available Variables for Early Substitution:**
- `{agent#Input}`: Passed from parent workflows
- Custom static variables from workflow JSON top-level

**NOT Available:**
- `{agent#Output}`: These don't exist until nodes execute
- Date/time variables (only generated in the full `generate_variables()` method)
- Conversation history variables (require an LLM handler and full context)
- `{time_context_summary}` (requires timestamp service and discussion ID)
- Any variable dependent on node execution results

This design allows nested workflows to pass endpoint configurations while maintaining the architecture where the LLM handler is loaded before node execution.

### Conversation Variable Formatting Pipeline

The formatting of `chat_user_prompt_*` variables is controlled by two independent settings that are resolved in
`generate_variables()` before any conversation variable is built:

```python
# In WorkflowVariableManager.generate_variables(...)

# --- Conversation formatting settings ---
add_role_tags = False
separator = '\n'
if context.config and isinstance(context.config, dict):
    add_role_tags = context.config.get('addUserAssistantTags', False)
if get_separate_conversation_in_variables():
    separator = get_conversation_separation_delimiter()
```

These two values (`add_role_tags`, `separator`) are then passed as keyword arguments to:
- `generate_conversation_turn_variables(...)`, which builds the hardcoded-count variables (last_one through last_twenty)
- `extract_last_n_turns_as_string(...)` for the `{chat_user_prompt_n_messages}` variable
- `extract_last_turns_by_estimated_token_limit_as_string(...)` for the `{chat_user_prompt_estimated_token_limit}` variable
- `extract_last_turns_with_min_messages_and_token_limit_as_string(...)` for the `{chat_user_prompt_min_n_max_tokens}` variable

All of these ultimately call `_format_messages_to_string()` in `prompt_extraction_utils.py`, which applies role prefixes
and joins with the configured separator:

```python
_ROLE_TAG_MAP = {
    "user": "User: ",
    "assistant": "Assistant: ",
    "system": "System: ",
}

def _format_messages_to_string(messages, add_role_tags=False, separator='\n'):
    formatted_lines = []
    for message in messages:
        content = message.get("content", "")
        if add_role_tags:
            role = message.get("role", "").lower()
            prefix = _ROLE_TAG_MAP.get(role, "")
            content = prefix + content
        formatted_lines.append(content)
    return separator.join(formatted_lines)
```

**Key files:**
- `/Middleware/workflows/managers/workflow_variable_manager.py`: reads settings, passes to builders
- `/Middleware/utilities/prompt_extraction_utils.py`: `_format_messages_to_string()` and the three `_as_string` functions
- `/Middleware/utilities/config_utils.py`: `get_separate_conversation_in_variables()`, `get_conversation_separation_delimiter()`

**File:** `/Middleware/workflows/managers/workflow_variable_manager.py`

```python
# In WorkflowVariableManager.generate_variables(...)

# --- Custom top-level variables from workflow JSON ---
if context.workflow_config:
    for key, value in context.workflow_config.items():
        if key != "nodes":  # Exclude the nodes list itself
            variables[key] = value
```

### Sentinel Escaping for Agent Outputs and Inputs

Agent output and input values (`{agent#Output}`, `{agent#Input}`) may contain literal curly braces. This commonly
occurs when a node produces JSON-formatted output (e.g., tool call data), or when a `GetCustomFile` node loads a file
whose contents were previously saved with real braces restored by `return_brackets_in_string()`.

To prevent `str.format()` in `apply_variables()` from misinterpreting these braces as format placeholders (which would
raise a `ValueError: unmatched '{' in format spec`), `generate_variables()` escapes all string-valued agent outputs and
inputs using `escape_brackets_in_string()` before adding them to the variables dictionary. This replaces `{`/`}` with
the `__WILMER_L_CURLY__`/`__WILMER_R_CURLY__` sentinel tokens, the same mechanism used at the gateway for message
content. After `str.format()` completes, `return_brackets_in_string()` restores them to real braces in the final output.

Custom workflow config variables (top-level keys in the JSON file) are intentionally NOT escaped, because they support
nested variable resolution (e.g., `"my_path": "{Discussion_Directory}/output.txt"` must have its
`{Discussion_Directory}` resolved on the second format pass).

**Key files:**
- `/Middleware/utilities/text_utils.py`: `escape_brackets_in_string()` (forward), `return_brackets_in_string()` (reverse)
- `/Middleware/workflows/managers/workflow_variable_manager.py`: escaping in `generate_variables()`, restoration in `apply_variables()`
- `/Middleware/utilities/prompt_extraction_utils.py`: `enrich_messages_with_tool_calls()` also escapes tool call text

### Reserved directory references

Discussion_Directory is resolved lazily using the node's template language: Formatter.parse for standard fields,
including nested format specifications, and Jinja's parsed undeclared-variable set for Jinja expressions/statements.
Each standard substitution pass regenerates variables against that pass's template. A reference requires a discussion
ID and delegates to the canonical API-key-scoped path resolver. For example,
`{Discussion_Directory:>{width}}/notes.txt` with width zero retains the same scoped directory as an unformatted field.

If reference parsing fails, detection conservatively checks for the `Discussion_Directory` name so the
missing-discussion-ID guard still applies. Rendering handles errors independently: a first-pass `KeyError` returns
the original prompt with brace sentinels restored; a second-pass `KeyError` retains the partially resolved text.
Other formatting errors propagate. Reference scanning preserves these fallbacks for literal JSON and
brace-containing prompts.
