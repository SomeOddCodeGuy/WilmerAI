### A Technical Guide to WilmerAI Workflow Variables

This guide describes dynamic variables available within the WilmerAI workflow system and how to use them in
workflow configuration.

#### Core Principle: Dynamic Substitution

The **`WorkflowVariableManager`** service is responsible for replacing placeholders in your workflow's string properties
with real-time data. This happens automatically before a node is executed.

-----

### Part 1: How to Use Variables

#### Standard Formatting (`{...}`)

By default, simply place the variable name in curly braces within any valid string property. The system uses Python's
`str.format()` method for substitution.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "title": "Greet User with Time",
  "type": "Standard",
  "systemPrompt": "Today is {todays_date_pretty}. The current time is {current_time_12h}.",
  "prompt": "Please respond to the user's message: {chat_user_prompt_last_one}"
}
```

#### Jinja2 Templating (Advanced)

For advanced logic like loops or conditionals, add **`"jinja2": true`** to the node's configuration. This allows you to
use the full Jinja2 syntax.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "title": "Render Conversation History",
  "type": "Standard",
  "jinja2": true,
  "prompt": "Here is the conversation so far:\n\n{% for message in messages %}{{ message.role | capitalize }}: {{ message.content }}\n{% endfor %}\n\nHow can I help you now?"
}
```

#### **Important:** Critical Limitation: Configuration vs. Content

Variable substitution is performed by node handlers on specific fields, not by the core workflow engine. This creates a
critical distinction between what can and cannot be a variable.

**The principle is: Configuration keys are static, content keys can be dynamic.**

##### Fields that SUPPORT variables (Content)

You **CAN** use variables in fields that are treated as content for the node to process.

* `prompt`
* `systemPrompt`
* `title`
* `promptToSearch` (and similar input fields on specialized nodes)
* `filepath` (in `GetCustomFile` and `SaveCustomFile`, the handlers process variables for this field)

##### **Important:** Fields with SPECIAL variable support (Early Substitution)

**`endpointName`** and **`preset`** now support a LIMITED form of variable substitution. These fields use **early variable substitution**, which means they are processed BEFORE nodes execute. This creates important limitations:

**ONLY these variables work in `endpointName` and `preset`:**
* `{agent#Input}`: Values passed from parent workflows via `scoped_variables`
* `{custom_variable}`: Static variables defined at the top level of your workflow JSON

**These variables DO NOT work in `endpointName` and `preset`:**
* No: `{agent#Output}`. These don't exist yet since nodes haven't executed!
* No: Any variable that depends on the output of another node

**Example of CORRECT usage:**

With the `_example_users` endpoint collection selected, pass `Worker-Endpoint` as the first scoped input
to use its embedded sampler settings.

```json
{
  "coding_endpoint": "Worker-Endpoint",
  "nodes": [{
    "type": "Standard",
    "endpointName": "{coding_endpoint}",
    "preset": "{agent1Input}"
  }]
}
```

**Example of INCORRECT usage:**
Annotated JSON example. Remove comments before saving it as a configuration file.

```jsonc
{
  "nodes": [{
    "type": "Standard",
    "endpointName": "{agent1Output}",  // WILL FAIL: agent1Output doesn't exist yet!
    "prompt": "..."
  }]
}
```

##### Fields that DO NOT SUPPORT variables (Configuration)

You **CANNOT** use variables in fields that define a node's configuration. These fields are read by the workflow engine
*before* any processing occurs. **Always use hardcoded, static string values for them.**

* `type`
* `returnToUser` (This is a boolean `true`/`false`, not a string).
* `workflowName`
* Keys within a `conditionalWorkflows` object.
* `jinja2` (This is a boolean `true`/`false`).

#### Adding Custom Variables (The Correct Way)

You can add your own reusable variables by adding a new key-value pair to the top level of your workflow JSON file. Any
key that is not `"nodes"` will automatically become an available variable for use in **content fields**.

**Correct Example `my_workflow.json`:**

This example uses the `_example_users` endpoint collection. Configure `Responder-Endpoint` or substitute your
own endpoint and preset.

```json
{
  "shared_instructions": "Summarize the request in one sentence.",
  "nodes": [
    {
      "title": "Respond to User",
      "type": "Standard",
      "endpointName": "Responder-Endpoint",
      "preset": "Responder-Endpoint",
      "systemPrompt": "{shared_instructions}",
      "prompt": "{chat_user_prompt_last_one}",
      "returnToUser": true
    }
  ]
}
```

-----

### Part 2: Complete Variable & Placeholder Reference

The following reference covers workflow variables and placeholders. Variable generation is implemented in
`workflow_variable_manager.py`.

#### Custom Workflow Variables

* **`{custom_variable}`**: The value of any top-level key in the workflow's JSON file (except for `"nodes"`).

#### Data Flow Variables

* **`{agent#Output}`**: The string result from a previous node in the **same** workflow. The `#` corresponds to the
  node's position (1-indexed). For example, `{agent1Output}` is the result of the first node.
* **`{agent#Input}`**: A value passed from a parent workflow into a child workflow via the `scoped_variables` property
  of a `CustomWorkflow` node. The `#` corresponds to the value's position in the `scoped_variables` list (1-indexed).

#### Conversation History Variables

##### Conversation XML and tool results

Use this fragment in a Standard node to label speakers and distinguish tool outputs from dialogue.
Keep the node's endpoint and preset. The shared General and Task examples use this layout.

```json
{
  "toolHistoryMode": "variables",
  "serializeConversation": true,
  "toolHistoryWindow": {"mode": "last_n_user_messages", "count": 2},
  "maxEstimatedToolHistoryTokens": 16000,
  "systemPrompt": "Follow the frontend instructions.\n<front_end_system_prompt>\n{chat_system_prompt}\n</front_end_system_prompt>",
  "prompt": "<tool_results>\n{tool_call_results}\n</tool_results>\n\n{chat_user_prompt_conversation}"
}
```

With `jinja2` enabled, use `{{ chat_system_prompt }}` in `systemPrompt` and
`{{ tool_call_results }}` and `{{ chat_user_prompt_conversation }}` in `prompt`.
Wilmer supplies the conversation tags. For example, the end of the prompt might read

```text
<conversation>
  <message role="assistant" speaker="Guide">Ready.</message>
  <message role="user" speaker="User">Compare A &amp; B.</message>
</conversation>

<next_speaker>Guide</next_speaker>
```

The speaker comes from the message name or its role. When `chatCompleteAddUserAssistant` is
enabled in the user configuration, the chat adapter can also add literal `User:` and
`Assistant:` prefixes to the message text. The next speaker is the last named assistant,
even if that turn was trimmed, or `Assistant` when none was named. A final assistant cue such as
`Guide:` can appear on a separate line after the hint. It does not override the name in the hint.
Leading system instructions belong in the system prompt. Injected image descriptions appear as
`<attached_image_description>`. They follow their source without taking another message slot.
Descriptions of images in tool results travel with the result and are omitted with it.

A marker such as `result: tool_1` refers to a record in `{tool_call_results}`. The record carries
the tool name, call ID, arguments and available outputs. Check for missing, unmatched or failed
results before relying on them. A request to call a tool does not establish that it succeeded.
The frontend controls execution. This format does not also append the native tool exchange.

OpenAI and Ollama chat accept `is_error` (boolean) and `tool_name` (nonblank string) on
`role: "tool"` messages. A matching ID can carry a different `reported_tool`. Without an ID,
the name must identify a single call in the immediately preceding call group. Hiding a system
message or trimming a duplicate call does not establish a match.

Keep both history variables together and unconditional. For Jinja, Wilmer checks references
in the template before rendering. A conditional that skips `tool_call_results` can reserve
space for records and leave links to missing results.

The window counts user turns, including the latest one. It defaults to one. To omit tool records,
set `"count": 0` inside `toolHistoryWindow` or set `maxEstimatedToolHistoryTokens` to zero.
Use literal integers for these settings. The optional `maxMessagesInConversation` limit on source
positions takes a positive integer. Selection also uses the node's message minimum and estimated
token budget. Wilmer keeps the latest user request even when it alone exceeds the estimate.
Allow space for instructions, attachments and model-specific formatting. A model can still
reject a long prompt.

##### Shared workflow budgets

The six `chat-ui` profiles assume a 65,536-token context window. Each General and Task prompt allows
up to 16,000 estimated tokens for tool records from the latest two user turns. The dialogue
minimum is zero. Wilmer keeps the latest user request and adds older messages that fit.

| Route | Dialogue estimate | Prior reasoning passed to the responder | Maximum output |
|---|---:|---:|---:|
| General, Fast or Task | 28,000 | 0 | 8,000 |
| Native reasoning | 24,000 | 0 | 12,000 |
| Manual reasoning | 16,000 | 12,000 | 8,000 |
| Manual reasoning V2 | 20,000 | 8,096 | 8,000 |

For native reasoning, the 8,000-token thinking allowance is part of the output limit when the
model template honors it. For manual reasoning, the first call uses the same dialogue and tool
limits as the responder. Its output becomes the responder's reasoning input. A separate vision
call can produce up to 6,000 tokens per image. Captions count toward the dialogue allowance for
ordinary messages and the tool allowance for tool results.

For example, a V2 responder can use 20,000 dialogue tokens, 16,000 tool tokens, 8,096 reasoning
tokens and 8,000 output tokens. That leaves 13,440 tokens for system instructions, tool definitions,
formatting, images and estimation error. Large requests can still exceed the model's window.

To adjust these amounts, edit the route's `_DefaultWorkflow.json` under `Public/Configs/Workflows/_shared*`.
The tool limit is set on each receiving node in `_common`.

##### Plain and templated history

* **`{chat_user_prompt_last_one}`**: The raw text of the last message in the conversation.
* **`{chat_user_prompt_last_two}`**: Raw text of the last 2 turns.
* **`{chat_user_prompt_last_three}`**: Raw text of the last 3 turns.
* **`{chat_user_prompt_last_four}`**: Raw text of the last 4 turns.
* **`{chat_user_prompt_last_five}`**: Raw text of the last 5 turns.
* **`{chat_user_prompt_last_ten}`**: Raw text of the last 10 turns.
* **`{chat_user_prompt_last_twenty}`**: Raw text of the last 20 turns.

**Formatting options for plain history variables:** By default, messages in these variables are joined with a
single newline. Two optional settings alter this behavior:

* **Node-level `addUserAssistantTags`** (boolean, default `false`): When `true`, each message is prefixed with its
  role (e.g., `User: `, `Assistant: `). This is set per-node, so different nodes can have different behavior. See the
  [Standard Node](Nodes/Standard_Conversational.md) documentation for details. All shipped workflows leave this
  setting disabled, including the General CoT workflows.
* **User-level `separateConversationInVariables`** (boolean, default `false`) and
  **`conversationSeparationDelimiter`** (string, default `"\n"`): When `separateConversationInVariables` is `true`,
  the delimiter specified in `conversationSeparationDelimiter` is used between messages instead of the default newline.
  These user settings apply to plain history across nodes. See the
  [User Config](../Configuration_Files/User.md) documentation for details.

Both options can be combined. For example, with `addUserAssistantTags` set to `true` and a delimiter of
`"\n\n"`, the result would be:

    User: First message

    Assistant: Second message

    User: Third message

**Tool call visibility:** When the conversation contains assistant messages with `tool_calls` but empty `content`
(common with agentic frontends), these messages appear as blank turns in the conversation variables by default.
Setting the node-level property **`includeToolCallsInConversation`** to `true` injects a text summary of each tool
call into the message content, formatted as `[Tool Call: {name}] {summary}`. Tool result messages (`role: "tool"`)
are likewise labeled `[Tool Result: {name}] {content}`, with the name resolved from the matching tool call's id.
The label supplements the tool output. See the
[Standard Node](Nodes/Standard_Conversational.md) documentation for details.

* **`{chat_user_prompt_n_messages}`**: Raw text of the last N messages, where N is set by the node property
  `nMessagesToIncludeInVariable` (defaults to 5 if not specified). This is the preferred approach for custom message
  counts, as it allows any value of N without requiring a new hardcoded variable.
* **`{templated_user_prompt_n_messages}`**: Same as `{chat_user_prompt_n_messages}`, but formatted with the LLM's
  chat template. Controlled by the same `nMessagesToIncludeInVariable` property.
* **`{chat_user_prompt_estimated_token_limit}`**: Recent messages as a raw string, selected by estimated token budget
  instead of message count. The budget is set by the node property `estimatedTokensToIncludeInVariable` (defaults to
  2048). Starting from the most recent message and working backwards, messages are accumulated until the estimated token
  count would exceed the budget. At least one message is always included, even if it alone exceeds the limit. This is
  useful when you want to fill a prompt with as much conversation context as will fit, without knowing how many messages
  that corresponds to. Note: token counts are estimated (not exact) using a heuristic that intentionally overestimates.
* **`{templated_user_prompt_estimated_token_limit}`**: Same as `{chat_user_prompt_estimated_token_limit}`, but formatted
  with the LLM's chat template. Controlled by the same `estimatedTokensToIncludeInVariable` property.
* **`{chat_user_prompt_min_n_max_tokens}`**: A combination of the N-messages and token-limit approaches. This variable
  pulls a minimum number of messages (set by the node property `minMessagesInVariable`, defaults to 5), then
  continues adding older messages as long as the accumulated estimated token count stays within the budget (set by the
  node property `maxEstimatedTokensInVariable`, defaults to 2048). The minimum message count always takes precedence:
  even if the minimum messages exceed the token budget, they are all included. Beyond the minimum, expansion stops when
  the next message would push the total past the token limit. This is useful when you want at least N messages of
  context but are willing to include more if the messages are short enough to fit within a token budget. For example,
  with `"minMessagesInVariable": 5` and `"maxEstimatedTokensInVariable": 5000`, you always get at least 5 messages. If
  those 5 messages only total 2000 estimated tokens, additional older messages are included until the 5000-token budget
  is reached (without exceeding it).
* **`{templated_user_prompt_min_n_max_tokens}`**: Same as `{chat_user_prompt_min_n_max_tokens}`, but formatted with
  the LLM's chat template. Controlled by the same `minMessagesInVariable` and `maxEstimatedTokensInVariable` properties.
* **`{templated_user_prompt_last_one}`**: The last message, formatted with the LLM's chat template (e.g.,
  `[INST]...[/INST]`).
* **`{templated_user_prompt_last_two}`**: Last 2 turns, templated.
* **`{templated_user_prompt_last_three}`**: Last 3 turns, templated.
* **`{templated_user_prompt_last_four}`**: Last 4 turns, templated.
* **`{templated_user_prompt_last_five}`**: Last 5 turns, templated.
* **`{templated_user_prompt_last_ten}`**: Last 10 turns, templated.
* **`{templated_user_prompt_last_twenty}`**: Last 20 turns, templated.
* **`{chat_system_prompt}`**: The system prompt sent from the front-end client.
* **`{templated_system_prompt}`**: The system prompt formatted with the LLM's specific chat template.
* **`{templated_user_prompt_without_system}`**: The full conversation (excluding system messages) formatted with the
  LLM's chat template.
* **`{chat_user_prompt_without_system}`**: The full conversation (excluding system messages) as a raw string.
* **`{messages}`**: The entire conversation history as a raw list of dictionaries (e.g.,
  `[{'role': 'user', 'content': '...'}]`). **Note**: This is available for both standard formatting and Jinja2, but it
  is most useful with Jinja2 for iterating over the conversation history.

#### Date & Time Variables

* **`{todays_date_pretty}`**: e.g., "January 01, 2026"
* **`{todays_date_iso}`**: e.g., "2026-01-01"
* **`{YYYY_MM_DD}`**: e.g., "2026_01_01" (underscore-separated format, useful for filenames)
* **`{current_time_12h}`**: e.g., "8:00 PM"
* **`{current_time_24h}`**: e.g., "20:00"
* **`{current_month_full}`**: e.g., "January"
* **`{current_day_of_week}`**: e.g., "Thursday"
* **`{current_day_of_month}`**: e.g., "01"

#### Context & Memory Variables

* **`{Discussion_Id}`**: The unique identifier for the current conversation/discussion. This is useful for creating
  per-conversation files or organizing data by session. If no discussion ID is present, this will be an empty string.
* **`{Discussion_Directory}`**: The canonical directory for the current discussion. It automatically follows the
  configured discussion storage root and, when the request supplies a Bearer key, that key's isolated storage scope.
  Use it as the base for files that contain discussion state. If a workflow references this variable without a
  discussion ID, the workflow stops instead of writing to a shared fallback directory.
* **`{time_context_summary}`**: A natural language summary of the conversation's timeline (e.g., "The user started this
  conversation a few minutes ago").

##### Using `{Discussion_Directory}` for Dynamic File Paths

Use `{Discussion_Directory}` with `GetCustomFile` and `SaveCustomFile` for per-discussion state. Do not build a state
path from only `{Discussion_Id}`: that identifies the discussion, but it does not include the API-key storage scope used
by WilmerAI's built-in memories.

**Example: Per-Conversation Notes**

```json
{
  "type": "GetCustomFile",
  "filepath": "{Discussion_Directory}/notes.txt"
}
```

**Experimental file writes.** The following examples overwrite the same plaintext files on each run that
day. Back up existing data first. For an ongoing log, see the [append mode](Nodes/SaveCustomFile.md).

**Example: Daily report**

```json
{
  "type": "SaveCustomFile",
  "filepath": "{Discussion_Directory}/report_{YYYY_MM_DD}.txt",
  "content": "{agent1Output}"
}
```

**Example: Combined Session and Date**

```json
{
  "type": "SaveCustomFile",
  "filepath": "{Discussion_Directory}/output_{YYYY_MM_DD}.txt",
  "content": "Generated at {current_time_12h}:\n\n{agent1Output}"
}
```

Without a Bearer key, the directory is `<discussion-root>/<Discussion_Id>/`. With a Bearer key, it is
`<discussion-root>/<api-key-hash>/<Discussion_Id>/`. A key supplies a storage namespace. It is not validated as a login
credential unless authentication is enforced by a separate trusted layer.

See the `GetCustomFile` and `SaveCustomFile` node documentation for more details.

* **`{current_chat_summary}`**: **Warning: UNAVAILABLE VARIABLE:** The helper function `generate_chat_summary_variables` that
  populates this is **not called** by the main variable generation logic. **Do not use `{current_chat_summary}`** as it
  will not be substituted. To get the summary, you must use a dedicated node like `GetCurrentSummaryFromFile`.

#### Special Placeholders (Context-Specific)

These are not standard variables but are special keywords replaced within specific node types or sub-workflows. They do
**not** use curly braces. Their processing logic is not present in the core `WorkflowVariableManager` and is handled by
specialized workflows (e.g., those called by the `QualityMemory` node).

* **`[TextChunk]`**: Represents a block of text to be processed into a memory.
* **`[IMAGE_BLOCK]`**: Represents the AI-generated description of an image within an `ImageProcessor` context.
* **`[Memory_file]`**, **`[Full_Memory_file]`**, **`[Chat_Summary]`**: Represent various memory files for file-based
  memory generation.
* **`[LATEST_MEMORIES]`**, **`[CHAT_SUMMARY]`**: Used specifically by the `chatSummarySummarizer` node type.
