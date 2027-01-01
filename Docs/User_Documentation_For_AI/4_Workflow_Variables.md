# WilmerAI Variables Reference

Variables use `{variable_name}` syntax in content fields. Enable `"jinja2": true` on a node for Jinja2 templating.

## Which Fields Support Variables

**Full variable support:** `prompt`, `systemPrompt`, `content`, `filepath`, `scoped_variables`, `promptToSearch`,
`strings` (in StringConcatenator), `expression`, `jsonToExtractFrom`, `fieldToExtract`, `tagToExtractFrom`, `input`
(VectorMemorySearch), `args`/`kwargs` (PythonModule).

**Limited variable support (only `{agent#Input}` and custom workflow vars, NOT `{agent#Output}`):**
`endpointName`, `preset`, `maxResponseSizeInTokens`.

**No variable support:** `type`, `workflowName`, `returnToUser`, `jinja2`, keys inside `conditionalWorkflows`.

## Custom Variables

Any top-level key in the workflow JSON (other than `nodes`) becomes a variable:

Illustrative fragment; replace omitted content before using it in a configuration.

```text
{
  "review_instructions": "Review the sample for coding errors.",
  "nodes": [{ "systemPrompt": "{review_instructions}", ... }]
}
```

## Data Flow Variables

| Variable | Description |
|---|---|
| `{agent#Output}` | Output of node # in the current workflow (1-indexed). |
| `{agent#Input}` | Value passed from parent via `scoped_variables` (1-indexed). |

## Conversation History Variables

| Variable | Description |
|---|---|
| `{chat_user_prompt_conversation}` | Escaped XML dialogue with roles, speakers, available captions and next speaker. |
| `{tool_call_results}` | Linked records with tool names, arguments, outputs, attached tool image descriptions and reported errors. Supply the enclosing tags yourself. |
| `{chat_user_prompt_last_one}` | Last message as raw text. Also: `_last_two`, `_last_three`, `_last_four`, `_last_five`, `_last_ten`, `_last_twenty`. |
| `{chat_user_prompt_n_messages}` | Last N messages (N set by node property `nMessagesToIncludeInVariable`, default 5). |
| `{chat_user_prompt_estimated_token_limit}` | Messages fitting within estimated token budget (set by `estimatedTokensToIncludeInVariable`, default 2048). |
| `{chat_user_prompt_min_n_max_tokens}` | At least N messages (set by `minMessagesInVariable`), expanding up to token budget (`maxEstimatedTokensInVariable`). |
| `{chat_system_prompt}` | The system prompt from the frontend. |
| `{chat_user_prompt_without_system}` | Full conversation (no system messages) as raw text. |
| `{messages}` | Full conversation as list of dicts. Most useful with Jinja2: `{% for m in messages %}`. |

The first two variables require `toolHistoryMode: "variables"` and `serializeConversation: true`.
Use both in an authored prompt to keep tool markers linked to the supplied results. This mode does
not append a native exchange. See [the XML example](../User_Documentation/Setup/Workflow_Details/Workflow_Variables.md#conversation-xml-and-tool-results).

The shared `chat-ui` General and Task routes assume 65,536 tokens per request and select up to 16,000 estimated
tool tokens from the latest two user turns. See [shared workflow budgets](../User_Documentation/Setup/Workflow_Details/Workflow_Variables.md#shared-workflow-budgets)
for the dialogue, reasoning and reply allowances.

The following formatting options and the corresponding `templated_user_prompt_*` variables apply to plain history.

**Formatting options for `chat_user_prompt_*`:**
- Node-level `addUserAssistantTags` (bool): Prefix messages with `User: ` / `Assistant: `.
- User-level `separateConversationInVariables` + `conversationSeparationDelimiter`: Custom delimiter between messages.
- Node-level `includeToolCallsInConversation` (bool): Show `[Tool Call: {name}]` in blank assistant turns.

## Date and Time Variables

| Variable | Example |
|---|---|
| `{todays_date_pretty}` | "January 01, 2026" |
| `{todays_date_iso}` | "2026-01-01" |
| `{YYYY_MM_DD}` | "2026_01_01" (underscore format, good for filenames) |
| `{current_time_12h}` | "4:30 PM" |
| `{current_time_24h}` | "16:30" |
| `{current_month_full}` | "January" |
| `{current_day_of_week}` | "Thursday" |
| `{current_day_of_month}` | "01" |

## Context and Memory Variables

| Variable | Description |
|---|---|
| `{Discussion_Id}` | Current conversation identifier. Empty string if none. |
| `{Discussion_Directory}` | Canonical directory for current discussion state. Includes the optional API-key storage scope and raises an error if referenced without a discussion ID. Use as the base for per-discussion workflow files. |
| `{time_context_summary}` | Natural language summary of conversation timeline. |

Do not construct a state path from only `{Discussion_Id}`. That value does not include the API-key scope used by
built-in memory. `{Discussion_Directory}` includes the hash for keyed requests. Neither the raw key nor the hash
has a dedicated workflow variable.

**Do NOT use `{current_chat_summary}`**; it is defined but never populated. Use `GetCurrentSummaryFromFile` node instead.

## Special Placeholders (no curly braces)

These are replaced within specific node types, not by the general variable system:

- `[TextChunk]`: text block in memory generation workflows
- `[IMAGE_BLOCK]`: image description in `ImageProcessor.message`
- `[Memory_file]`, `[Full_Memory_file]`, `[Chat_Summary]`: memory file content in memory workflows
- `[LATEST_MEMORIES]`, `[CHAT_SUMMARY]`: used by `chatSummarySummarizer`

## Important: User-Defined Variables Are Limited

You can only create constants (top-level keys in the workflow JSON). You cannot create dynamically-named variables.
A variable like `{my_custom_runtime_value}` will not work unless it is a key defined at the top of the workflow file
with a static value or a reference to another valid variable.
