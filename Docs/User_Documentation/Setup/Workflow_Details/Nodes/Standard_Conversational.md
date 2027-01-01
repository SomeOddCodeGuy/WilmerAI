### **Core LLM Interaction: The `Standard` Node**

The **`Standard` Node** is the fundamental building block for all direct interactions with a Large Language Model (LLM)
in a WilmerAI workflow. Its primary purpose is to assemble a prompt from various sources of context (conversation
history, previous node outputs, static text), send it to a specified LLM backend, and process the response.

-----

### **How It Works**

A `Standard` node's execution follows a clear, logical sequence:

1. **Configuration Loading:** The processor loads the node's JSON configuration, including the target `endpointName`,
   `preset`, and prompt templates.
2. **Variable Substitution:** The `systemPrompt` and `prompt` fields are processed by the `WorkflowVariableManager`. All
   placeholders (e.g., `{agent1Output}`, `{todays_date_pretty}`, `{chat_user_prompt_last_twenty}`) are replaced with
   their current values from the `ExecutionContext`. This step can optionally use Jinja2 templating if `jinja2` is set
   to `true`.
3. **Prompt Construction:** The system determines the final prompt to be sent.
    * If the `prompt` field is defined and contains text after variable substitution, that text is used as the primary
      user input.
    * If the `prompt` field is empty, the system falls back to using the conversation history, formatting the last N
      turns as specified by `lastMessagesToSendInsteadOfPrompt`.
4. **LLM Dispatch:** The fully formed prompt (or message list, for chat-based models) is sent to the specified LLM
   endpoint via the `LLMDispatchService`.
5. **Output Handling:** The raw response from the LLM is received.
    * If `returnToUser` is `true`, the node is a **responder**. Its output is cleaned, formatted (streaming or
      non-streaming), and sent back to the end-user client.
    * If `returnToUser` is `false`, the node is a **non-responder**. Its complete output is captured internally as a
      variable (e.g., `{agent1Output}`, `{agent2Output}`, etc.), making it available for use by subsequent nodes in the
      workflow.

-----

### **Properties**

| Property                                    | Type    | Required | Default    | Description                                                                                                                                                                                                                                                                 |
|:--------------------------------------------|:--------|:---------|:-----------|:----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **`type`**                                  | String  | Yes      | `Standard` | The node type. While technically optional (it defaults to `Standard`), it is best practice to always include it for clarity.                                                                                                                                                |
| **`title`**                                 | String  | No       | ""         | A descriptive name for the node, used for logging and debugging purposes.                                                                                                                                                                                                   |
| **`endpointName`**                          | String  | Yes      | N/A        | The name of the LLM endpoint configuration to use for this node, as defined in `Public/Configs/Endpoints/`. **Supports LIMITED variables: only `{agent#Input}` from parent workflows and static workflow variables, NOT `{agent#Output}` which doesn't exist yet.**    |
| **`preset`**                                | String  | Yes      | N/A        | The name of the generation preset (e.g., temperature, top\_p) to use from `Public/Configs/Presets/`. Supply either an endpoint name with embedded `presetSamplers` or a legacy preset filename. There is no implicit preset default. **Supports LIMITED variables like endpointName.**                                                                |
| **`returnToUser`**                          | Boolean | No       | `false`    | If `true`, this node's output is sent to the user. Only one node per workflow can be a responder. If no node is marked, the last node in the sequence becomes the responder by default.                                                                                     |
| **`systemPrompt`**                          | String  | Yes      | N/A        | The system prompt or initial instruction set for the LLM. Supports variable substitution.                                                                                                                                                                                   |
| **`prompt`**                                | String  | Yes      | N/A        | The main user-facing prompt. If this is empty, the node will use `lastMessagesToSendInsteadOfPrompt` instead. Supports variable substitution.                                                                                                                               |
| **`lastMessagesToSendInsteadOfPrompt`**     | Integer | No       | 5          | If `prompt` is empty, this specifies how many of the most recent conversational turns to use as the prompt.                                                                                                                                                                 |
| **`lastMessagesToSendInsteadOfPromptMaxTokenSize`** | Integer | No | N/A | Optional estimated-token ceiling layered on top of `lastMessagesToSendInsteadOfPrompt` (only used when `prompt` is empty). After the recent turns are selected by count, they are trimmed newest-first to fit this token budget, which protects against turns that are individually large (e.g. agentic tool results) overflowing the window. When `clampPromptToContextWindow` is enabled for the node, the value is scaled by the endpoint's `wilmerContextEstimationLevel`. Omit it to bound the window by message count alone. |
| **`maxResponseSizeInTokens`**               | Integer/String | No       | 400        | Overrides the maximum number of tokens the LLM can generate for this specific node. Supports LIMITED variable substitution (e.g., `"{agent#Input}"`); the variable must resolve to a valid integer string. Note: Only `{agent#Input}` style variables work here, NOT `{agent#Output}`. |
| **`maxContextTokenSize`**                   | Integer | No       | 4096       | Overrides the maximum context window size (in tokens) for this specific node.                                                                                                                                                                                               |
| **`nMessagesToIncludeInVariable`**           | Integer | No       | `5`        | Controls how many messages are included in the `{chat_user_prompt_n_messages}` and `{templated_user_prompt_n_messages}` variables. Set this to any integer to pull a custom number of conversation turns into these variables. The existing hardcoded variables (e.g., `{chat_user_prompt_last_twenty}`) remain available for backwards compatibility. |
| **`estimatedTokensToIncludeInVariable`**    | Integer | No       | `2048`     | Controls the estimated token budget for the `{chat_user_prompt_estimated_token_limit}` and `{templated_user_prompt_estimated_token_limit}` variables. Starting from the most recent message and working backwards, messages are included as long as the accumulated estimated token count stays within this budget. At least one message is always included, even if it alone exceeds the limit. Token estimation uses a heuristic that intentionally overestimates. |
| **`minMessagesInVariable`**                 | Integer | No       | `5`        | Used together with `maxEstimatedTokensInVariable`. Sets the minimum number of messages that are always included in the `{chat_user_prompt_min_n_max_tokens}` and `{templated_user_prompt_min_n_max_tokens}` variables, regardless of their token count. After this minimum is met, older messages continue to be added up to the token budget. |
| **`maxEstimatedTokensInVariable`**          | Integer | No       | `2048`     | Used together with `minMessagesInVariable`. Sets the estimated token budget for expansion beyond the minimum message count. After the minimum messages are included, older messages are added as long as the accumulated estimated token count stays within this budget. The minimum message count always takes precedence: if the minimum messages alone exceed this budget, they are all still included. |
| **`addUserAssistantTags`**                  | Boolean | No       | `false`    | If `true`, the raw `chat_user_prompt_*` conversation variables (e.g., `{chat_user_prompt_last_ten}`) will have each message prefixed with its role: `User: `, `Assistant: `, or `System: `. This is a per-node setting, so different nodes in the same workflow can have different behavior. Does not affect the `templated_user_prompt_*` variables, which already have their own template-driven formatting. |
| **`jinja2`**                                | Boolean | No       | `false`    | If `true`, enables Jinja2 templating for the `systemPrompt` and `prompt` fields, theoretically allowing for more complex logic like loops and conditionals.                                                                                                                 |
| **`addDiscussionIdTimestampsForLLM`**       | Boolean | No       | `false`    | If `true`, automatically injects timestamps into the `messages` payload sent to the LLM. Requires a `discussionId` to be active.                                                                                                                                            |
| **`useRelativeTimestamps`**                 | Boolean | No       | `false`    | If `addDiscussionIdTimestampsForLLM` is `true`, this setting will use relative timestamps (e.g., "5 minutes ago") instead of absolute ones.                                                                                                                                 |
| **`useGroupChatTimestampLogic`**            | Boolean | No       | `false`    | If `true` and timestamping is enabled, activates a special mode to handle generation prompts (e.g., `Character:`). It attempts to reconstruct the full assistant message and commits its timestamp immediately after generation, instead of waiting for the next user turn. |
| **`addUserTurnTemplate`**                   | Boolean | No       | `false`    | Manually wraps the final prompt content in the user turn template defined by the endpoint's prompt format. Useful for forcing a specific structure.                                                                                                                         |
| **`addOpenEndedAssistantTurnTemplate`**     | Boolean | No       | `false`    | Appends the start of an assistant turn template to the end of the final prompt, effectively "prompting" the model to begin its response.                                                                                                                                    |
| **`forceGenerationPromptIfEndpointAllows`** | Boolean | No       | `false`    | Forces the addition of a generation prompt (like an assistant turn template) even if other settings would normally suppress it.                                                                                                                                             |
| **`blockGenerationPrompt`**                 | Boolean | No       | `false`    | Explicitly blocks the addition of any automatic generation prompt, regardless of other settings.                                                                                                                                                                            |
| **`acceptImages`**                          | Boolean | No       | `false`    | If `true`, images attached to conversation messages are preserved and sent to the LLM backend. The target endpoint must support vision/multimodal input (e.g., an OpenAI-compatible endpoint with a vision model, or a Claude endpoint). An endpoint with `backendSupportsImages: false` overrides this setting and receives a text-only request. When `false` (the default), images are stripped before dispatch. If set to `true` but no images are present in the conversation, the node behaves identically to a normal text-only request.  |
| **`maxImagesToSend`**                       | Integer | No       | `0`        | Only relevant when `acceptImages` is `true`. Limits the number of images sent to the backend LLM, keeping the most recent ones. For example, if the conversation contains 5 images and `maxImagesToSend` is 2, only the 2 most recent images are included. A value of `0` means no limit (all images are sent). Supports variable substitution (e.g., `"{agent1Input}"`). |
| **`allowTools`**                            | Boolean | No       | `false`    | If `true`, tool definitions from the frontend request are forwarded to the LLM when this node executes. The LLM may then respond with tool calls, which WilmerAI passes back to the frontend in the correct format. This should generally only be set to `true` on the responding node (the node whose output is returned to the user). Default is `false`, meaning tool definitions are not forwarded and the LLM receives a standard text-only request. See the [Tool Call Passthrough](../Workflow_Features.md#tool-call-passthrough) section for details. |
| `toolHistoryMode` | String | No | `legacy` | Set to `variables` with a nonempty authored prompt to use XML history. Suppresses native tool appending. |
| `serializeConversation` | Boolean | No | `false` | Required as `true` in variables mode. |
| `maxMessagesInConversation` | Integer | No | Unset | Optional positive source-position limit for XML history. The latest user request has priority. |
| `toolHistoryWindow` | Object | No | Last user turn | Use `{"mode":"last_n_user_messages","count":2}` for the latest two user turns. Set `"count": 0` inside this object to omit tool records. |
| `maxEstimatedToolHistoryTokens` | Integer | No | `16000` | Estimated cap on linked tool records. Zero omits them. |
| **`appendNativeToolExchange`**              | Boolean | No       | `false`    | In legacy mode, moves the trailing assistant tool call and its results out of the text transcript and appends them as native messages after the authored prompt. Works independently of `allowTools`. Ignored in variables mode, on collection-mode nodes, on text completions backends and on endpoints with `backendSupportsToolTurns: false`. |
| **`mergeConsecutiveAssistantMessages`**     | Boolean | No       | `false`    | If `true`, consecutive assistant messages in the conversation are merged into a single assistant message before being sent to the LLM. This is useful when agentic frontends (e.g., coding assistants with tool calling) produce multiple assistant turns in a row without a user message between them, which many LLM APIs reject. Only applies when `prompt` is empty (i.e., the raw conversation is sent). The standard tool-call sequence (assistant with tool\_calls -> tool result -> assistant) is NOT affected because the `tool` role message separates them. If both this and `insertUserTurnBetweenAssistantMessages` are `true`, merging takes precedence. |
| **`mergeConsecutiveAssistantMessagesDelimiter`** | String | No   | `"\n"`     | The delimiter used to join the content of merged assistant messages. Only relevant when `mergeConsecutiveAssistantMessages` is `true`. For example, `"\n---\n"` would insert a horizontal rule between the original messages. |
| **`insertUserTurnBetweenAssistantMessages`** | Boolean | No      | `false`    | If `true`, a synthetic user message is injected between consecutive assistant messages before sending to the LLM. This is an alternative to merging that preserves the original message boundaries. Like merging, this only applies when `prompt` is empty and does not affect valid tool-call sequences (assistant -> tool -> assistant). |
| **`insertedUserTurnText`**                  | String  | No       | `"Continue."` | The text content of the synthetic user message injected between consecutive assistant messages. Only relevant when `insertUserTurnBetweenAssistantMessages` is `true`. |
| **`includeToolCallsInConversation`**        | Boolean | No       | `false`    | If `true`, assistant messages that contain `tool_calls` (but empty or null `content`) will have a text representation of the tool calls injected into their content within the `chat_user_prompt_*` and `templated_user_prompt_*` conversation variables. Each tool call is rendered as `[Tool Call: {name}] {summary}`, where the summary is the first string-valued argument truncated to 200 characters. Tool result messages (`role: "tool"`) additionally have their content prefixed with a `[Tool Result: {name}]` label, where the name (and argument summary) is recovered from the originating assistant call via its `tool_call_id` (falling back to the message's own `name` field, then `unknown_tool`). This allows downstream nodes to see what tools were invoked and which result belongs to which call. When `false` (the default), these assistant messages remain empty in the conversation variables, preserving backwards compatibility. |
| **`lowercaseToolCallFunctionNames`**        | Boolean | No       | `false`    | If `true`, tool names are lowercased unless the client pins a function with `tool_choice`. This fixes compatibility with local models (e.g., Gemma, Qwen) that produce capitalized function names like `Glob` or `Grep` instead of the expected lowercase `glob` or `grep`, which breaks agentic harnesses that require exact lowercase matches. Works for both streaming and non-streaming responses. Only enable this when using local models that produce incorrectly cased tool names; frontends like Claude Code expect the original casing. Requires `allowTools` to be `true` for tool calls to flow through. |

-----

### **Available Variables for Prompts**

The `systemPrompt` and `prompt` fields can be made dynamic by using the following placeholders.

* **Node Outputs:** `{agent1Output}`, `{agent2Output}`, ...
    * The complete text output from a previous, non-responder node in the *same* workflow.
* **Sub-Workflow Inputs:** `{agent1Input}`, `{agent2Input}`, ...
    * Values passed into this workflow from a parent `CustomWorkflow` node via its `scoped_variables` property.
* **Date & Time:**
    * `{todays_date_pretty}`: e.g., "January 01, 2026"
    * `{todays_date_iso}`: e.g., "2026-01-01"
    * `{current_time_12h}`: e.g., "10:18 PM"
    * `{current_time_24h}`: e.g., "22:18"
    * `{current_day_of_week}`: e.g., "Thursday"
* **Conversation History:**
    * `{chat_user_prompt_conversation}` and `{tool_call_results}` supply the dialogue and linked tool records
      in variables mode. See [Conversation XML and tool results](../Workflow_Variables.md#conversation-xml-and-tool-results).
    * `{chat_user_prompt_last_one}`: The last single turn as a raw string.
    * `{chat_user_prompt_last_five}`: The last five turns as a raw string.
    * `{chat_user_prompt_last_ten}`: The last ten turns as a raw string.
    * `{chat_user_prompt_last_twenty}`: The last twenty turns as a raw string.
    * `{chat_user_prompt_n_messages}`: The last N turns as a raw string, where N is set by the node property
      `nMessagesToIncludeInVariable` (defaults to 5).
    * `{chat_user_prompt_estimated_token_limit}`: Recent messages as a raw string, selected by estimated token budget
      set via the node property `estimatedTokensToIncludeInVariable` (defaults to 2048).
    * `{chat_user_prompt_min_n_max_tokens}`: A combination of the N-messages and token-limit approaches. Pulls at
      least N messages (set by `minMessagesInVariable`, defaults to 5), then continues adding older messages up to the
      token budget (set by `maxEstimatedTokensInVariable`, defaults to 2048). The minimum message count always takes
      precedence over the token budget.
    * `{templated_user_prompt_last_...}`: Templated versions of the hardcoded counts above, formatted according to the
      endpoint's prompt style (e.g., Alpaca, ChatML).
    * `{templated_user_prompt_n_messages}`: Templated version of the configurable N-messages variable.
    * `{templated_user_prompt_estimated_token_limit}`: Templated version of the token-budget variable.
    * `{templated_user_prompt_min_n_max_tokens}`: Templated version of the min-messages + max-tokens combo variable.
* **Memory & Context:**
    * `{time_context_summary}`: A summary of the time passed since the last interaction (e.g., "It has been about 5
      minutes since your last message.").
* **Custom Workflow Variables:**
    * Any key-value pair defined at the top level of a workflow's JSON file (outside the `nodes` array) becomes a
      globally available variable.

-----

### **Full Syntax Example**

This fourth node drafts an internal status report. A later responder can use the draft to answer the user.

```json
{
  "title": "Check project milestones",
  "type": "Standard",
  "systemPrompt": "Today is {current_day_of_week}, {todays_date_pretty}. The time is {current_time_12h}. {time_context_summary}\nProject plan:\n{agent2Output}\nProgress report:\n{agent3Output}",
  "prompt": "Read the recent updates below.\n{chat_user_prompt_last_twenty}\nA) How much time passed between the last two updates, if timestamps are available?\nB) Which milestones changed?\nC) Draft a status report and flag any missing information.",
  "endpointName": "Thinker-Endpoint",
  "preset": "Thinker-Endpoint",
  "maxResponseSizeInTokens": 12000,
  "addUserTurnTemplate": true,
  "returnToUser": false,
  "addDiscussionIdTimestampsForLLM": true,
  "useRelativeTimestamps": true,
  "jinja2": false
}
```

* **`type`: `Standard`**: Explicitly defines the node type.
* The system prompt includes the project plan from `{agent2Output}`, the progress report from `{agent3Output}`
  and the current date and time. The prompt adds the most recent twenty messages.
* **`endpointName` and `preset`**: With the `_example_users` endpoint collection selected, the two fields
  use `Thinker-Endpoint` and its embedded sampler settings.
* With `returnToUser` set to `false`, the draft is available as `{agent4Output}` for the next node.
* `addDiscussionIdTimestampsForLLM` and `useRelativeTimestamps` enable relative timestamps on the conversation
  history. When timestamps are available, the model can use them to estimate the interval in question A.
* **`addUserTurnTemplate`: `true`**: Ensures the complex prompt is correctly formatted as a single user turn for the
  target LLM.
