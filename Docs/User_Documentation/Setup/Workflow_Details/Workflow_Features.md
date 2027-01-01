### **A Feature Guide to WilmerAI for Workflow Authors**

This document provides a high-level overview of the core features and capabilities available within the WilmerAI system.
It is intended to serve as a comprehensive guide for an LLM tasked with authoring workflows, bridging the gap between
the project overview and the detailed technical references for nodes and variables.

For each feature, this guide will explain its purpose, its primary use case, the key workflow nodes associated with it,
and reference any available in-depth documentation for further details.

---

## Core LLM Interaction and Advanced Templating

The most fundamental capability of WilmerAI is its ability to interact with Large Language Models. This is primarily
achieved through the **`Standard` node**, which assembles context, sends a request to a configured LLM endpoint, and
processes the response.

A key aspect of this feature is the templating engine that allows for the creation of dynamic, context-aware
prompts. While simple variable substitution (`{my_variable}`) is supported by default, you can enable a full **Jinja2
templating engine** on a per-node basis by adding `"jinja2": true`. This unlocks advanced logic like loops and
conditionals directly within your prompt strings, which is especially useful for formatting the `{messages}` variable (
the entire conversation history).

* **Key Node**: `Standard`
* **Detailed Documentation**:
    * `A Comprehensive Guide to WilmerAI Workflow Nodes`
    * `Developer Guide: Workflow Node Jinja2 Support`

---

## Modular and Reusable Workflows (Nesting)

WilmerAI allows you to build complex processes by breaking them down into smaller, reusable components. This is achieved
by "nesting" workflows: running one workflow file as a single step inside another. A **Parent** workflow uses a *
*`CustomWorkflow` node** to call a self-contained **Child** workflow.

This architecture promotes reusability (e.g., creating a single `summarize.json` workflow and calling it from anywhere),
simplifies complex logic by breaking it into manageable parts, and enables the creation of high-level "orchestrator"
workflows. Data is passed from the parent to the child explicitly via the `scoped_variables` property, which the child
receives as `{agent#Input}` variables.

* **Key Node**: `CustomWorkflow`
* **Detailed Documentation**: `Feature Guide: Custom Nested Workflows`

---

## Conditional Logic and In-Workflow Routing

A workflow author can define branches and choose which child workflow runs for each condition.
For example, a model can classify the request, and the workflow can route that category to a configured lookup.

This is primarily accomplished using the **`ConditionalCustomWorkflow` node**, which acts as an "if/then" switch. It
evaluates a variable (often the output of a previous step) and executes a specific child workflow based on that value.
For more complex evaluations, the **`Conditional` node** can be used first to evaluate a logical expression (with `AND`/
`OR` operators) and return a simple `"TRUE"` or `"FALSE"` to drive the routing decision.

* **Key Nodes**: `ConditionalCustomWorkflow`, `Conditional`
* **Detailed Documentation**:
    * `Feature Guide: WilmerAI's In-Workflow Routing`
    * `In-Workflow Routing: The ConditionalCustomWorkflow Node`

---

## Stateful Conversation Memory

WilmerAI features a four-part memory system to provide long-term, stateful context for conversations.
This system is designed for performance by separating the slow process of writing memories from the fast process of
reading them.

The four components are:

1. **Long-Term Memory File**: Chronological, summarized chunks of the conversation.
2. **Rolling Chat Summary**: A single, continuously updated high-level summary of the entire discussion.
3. **Searchable Vector Memory**: A database containing structured memory objects (title, summary, entities), searched
   by full-text keyword matching (SQLite FTS5 with BM25 ranking) by default, with optional embedding-based semantic
   or hybrid search via the `searchMode` setting on `VectorMemorySearch`.
4. **[State Document](Workflow_Nodes_Memories.md#the-state-document)**: A Markdown snapshot of decisions, milestones
   and open questions. **Experimental** automatic updates with `useStateDocument` can overwrite hand edits.
   Keep independent backups. If a merge fails, the document can lag behind the saved facts.

Memory nodes run in workflow order. Place **`QualityMemory`** before the responding node if the reply needs
freshly written memories. To generate the reply first, mark the responding node with `"is_responder": true`
and place **`QualityMemory`** after it. A non-streaming request still waits for the workflow to finish.
Reader nodes such as **`VectorMemorySearch`** and **`GetCurrentSummaryFromFile`** retrieve context for prompts.

* **Key Nodes**: `QualityMemory` (writer), `VectorMemorySearch` (reader), `GetCurrentSummaryFromFile` (reader),
  `RecentMemorySummarizerTool` (reader), `GetCurrentStateDocument` (reader)
* **Detailed Documentation**:
    * `Feature Guide: WilmerAI's Memory System`
    * `WilmerAI Workflow Memory Node Catalog`

---

## Automated Conversation Timestamps

To provide LLMs with temporal awareness, WilmerAI can automatically inject timestamps into the conversation history.
When enabled on a `Standard` node, this system prepends a timestamp to each message's content before sending it to the
LLM.

The feature can be configured to use **absolute** timestamps (e.g., `(Thursday, 2026-01-01 16:30:05)`) or **relative**
ones (e.g., `[Sent 5 minutes ago]`). Additionally, the system provides the **`{time_context_summary}`** variable, which
gives a high-level natural language summary of the conversation's timeline (e.g., "This conversation started 2 hours
ago...").

* **Key Node**: `Standard` (with `addDiscussionIdTimestampsForLLM` flag)
* **Detailed Documentation**: `A Technical Guide to Conversation Timestamps`

---

## External Tool Integration

The workflow engine can be extended with custom tools and integrations to external services. This allows you to add
capabilities that are not native to the WilmerAI system.

The primary methods for this are:

1. **Custom Python Scripts**: The **`PythonModule` node** allows you to execute an arbitrary local Python script and use
   its string output as the result of the node. This is the most flexible way to add custom logic or connect to other
   APIs.
2. **Offline Wikipedia Integration**: WilmerAI has a built-in integration with the `OfflineWikipediaTextApi` service. A
   family of **`OfflineWikiApi...` nodes** allows a workflow to perform a semantic search against a local Wikipedia
   database to retrieve factual articles for Retrieval-Augmented Generation (RAG).

* **Key Nodes**: `PythonModule`, `OfflineWikiApiBestFullArticle`, `OfflineWikiApiTopNFullArticles`, etc.
* **Detailed Documentation**:
    * `Feature Guide: WilmerAI's Offline Wikipedia Integration`
    * `A Comprehensive Guide to WilmerAI Workflow Nodes`

---

## Vision Capabilities

WilmerAI can process and understand images provided in a user's message through two approaches:

**Approach 1: Direct Image Passthrough (Standard Node)**

The simplest approach is to set `acceptImages` to `true` on a `Standard` node. This passes images directly to the
backend LLM along with the conversation. The endpoint must support vision/multimodal input. You can optionally limit
the number of images sent with `maxImagesToSend` (keeping the most recent; `0` means no limit). An endpoint with
`backendSupportsImages: false` overrides the node and receives a text-only request.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "type": "Standard",
  "acceptImages": true,
  "maxImagesToSend": 5,
  "endpointName": "Vision-Endpoint",
  "prompt": ""
}
```

**Approach 2: ImageProcessor Node (Text Description)**

By default, [`ImageProcessor`](Nodes/Image_Processor.md) processes every image in the supplied conversation,
including earlier turns and tool results. With a nonempty prompt, the configured vision endpoint can receive each
image in a separate call on every request. With [caching](Nodes/Image_Processor.md#vision-response-caching)
active, `visionScanMessageLimit` restricts new calls to recent messages. Text-only nodes can use the combined
descriptions via `{agent#Output}`. Setting `backendSupportsImages: false` strips images before the backend call.

* **Key Nodes**: `Standard` (with `acceptImages`), `ImageProcessor`
* **Detailed Documentation**: `A Comprehensive Guide to WilmerAI Workflow Nodes`

---

## In-Workflow Data and File Manipulation

For common data processing and file system tasks, WilmerAI includes several utility nodes. These nodes allow workflows
to read and write local files and perform basic data manipulation without needing an LLM call or an external Python
script.

* **File I/O**: The **`GetCustomFile`** node reads the contents of a text file, while the experimental [`SaveCustomFile`](Nodes/SaveCustomFile.md)
  writes plaintext and overwrites by default. Back up the target first. Both nodes support variable substitution in their `filepath` fields. Use
  `{Discussion_Directory}` for per-discussion state so custom files follow built-in memory's optional API-key scope,
  and `{YYYY_MM_DD}` for date-based names.
* **Data Processing**: The **`StringConcatenator`** node joins a list of strings with a specified delimiter, and the
  **`ArithmeticProcessor`** node evaluates a simple mathematical expression.
* **Data Extraction**: The **`JsonExtractor`** node extracts a specific field from a JSON string (automatically handling
  markdown code block wrappers), and the **`TagTextExtractor`** node extracts content from XML/HTML-style tags within
  text.
* **Text Chunking**: The **`DelimitedChunker`** node splits a string by a delimiter and returns a subset of the
  resulting chunks (first N via `"head"` mode or last N via `"tail"` mode), rejoined with the same delimiter.

* **Key Nodes**: `GetCustomFile`, `SaveCustomFile`, `StringConcatenator`, `ArithmeticProcessor`, `JsonExtractor`,
  `TagTextExtractor`, `DelimitedChunker`
* **Detailed Documentation**: `A Comprehensive Guide to WilmerAI Workflow Nodes`

---

## Concurrency Control

For long-running, asynchronous tasks that should not be run simultaneously (like regenerating a conversation summary),
WilmerAI provides a locking mechanism. The **`WorkflowLock` node** can be used to acquire a named lock. If another
workflow execution reaches a node with the same lock ID, it will terminate immediately, thus preventing race conditions
and redundant processing. The lock is automatically released after 10 minutes or when the workflow that acquired it
completes.

* **Key Node**: `WorkflowLock`
* **Detailed Documentation**: `A Comprehensive Guide to WilmerAI Workflow Nodes`

---

## Tool Call Passthrough

WilmerAI can pass through tool (function calling) definitions from a frontend application to the backend LLM, and relay tool call responses back to the frontend. This allows frontends that support tool use (such as Open WebUI, SillyTavern, or custom applications) to use tool calling through WilmerAI without WilmerAI needing to understand or interpret the tools itself.

### How It Works

When a frontend sends a request that includes tool definitions (the `tools` field in an OpenAI-compatible request), WilmerAI stores those definitions on the execution context. If a `Standard` node has `allowTools` set to `true`, the tool definitions are forwarded to the backend LLM along with the rest of the request. If the LLM responds with tool calls instead of regular text content, WilmerAI passes those tool calls back to the frontend in the correct format.

OpenAI chat streams can forward fragments before the final status. Discard these fragments if
generation reaches the output limit. Ollama chat streams combine fragments and send completed calls
in the final chunk. Both Ollama chat streams and non-streaming replies withhold buffered calls
when the provider reports an output limit.
Wilmer omits Ollama calls with malformed argument JSON and keeps any reply text.

### Supported Backend Types

Tool call passthrough is supported for the following backend API types:

- **OpenAI-compatible** endpoints
- **Claude** (Anthropic) endpoints
- **Ollama** endpoints

Format conversion is handled automatically in both directions. Tool definitions and tool calls travel through
WilmerAI in OpenAI's format internally; Claude and Ollama backends have their native formats converted on the way
out and back. Frontends connected through WilmerAI's Ollama-compatible endpoints (`/api/chat`) receive tool calls in
Ollama's native shape (complete calls with `arguments` as a JSON object), regardless of which backend produced them.

**Tool history depends on the delivery mode.** Direct Model sends chat turns as messages.
The General and Task examples link tool calls to their results in the
[authored XML prompt](Workflow_Variables.md#conversation-xml-and-tool-results).
For models that need native tool turns, a legacy authored prompt can instead use
`appendNativeToolExchange` on a compatible chat endpoint. In variables mode Wilmer skips that
native append to avoid duplicating results. Completions backends can receive tool history as
text but cannot receive native tool definitions.

### Configuration

Tool calling is controlled by the `allowTools` boolean property on workflow nodes. It defaults to `false`. When set to `true`, the node will include tool definitions in its LLM request if the frontend provided them.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "title": "Respond to User",
  "type": "Standard",
  "endpointName": "Main-Endpoint",
  "systemPrompt": "You are a helpful assistant.",
  "prompt": "",
  "allowTools": true,
  "returnToUser": true
}
```

### When to Enable `allowTools`

Only enable `allowTools` on nodes where tool calling makes sense. In practice, this means the final responding node: the node whose output is sent back to the user. Enabling it on non-responding nodes (internal "thinking" steps, summarizers, categorizers, etc.) is not useful, because those nodes are not communicating with the frontend and tool call responses would have nowhere to go.

Enable `allowTools` only on the responding `Standard` node. On the OpenAI chat route,
`tool_choice: "none"` tells Wilmer to discard proposals from that node even when the request
omits `tools`. The Ollama chat route ignores `tool_choice`.

### Delivering the Live Tool Exchange Natively: `appendNativeToolExchange`

In legacy mode, a node with a nonempty `prompt` can render tool calls and results as part of a text
transcript. Some models then write JSON in their reply when the frontend expects a structured tool call.
For a compatible chat backend, you can send the latest exchange using its original message roles.
Variables mode keeps the exchange in the XML history and ignores `appendNativeToolExchange`.

Setting `appendNativeToolExchange: true` on a legacy node changes how that trailing exchange is delivered. The final
assistant `tool_calls` turn and its contiguous `role: "tool"` result(s) are removed from the text the prompt
variables render, and are instead appended to the outgoing request as native messages after the authored prompt:

```
system:    (the node's systemPrompt)
user:      (the authored prompt: conversation as text, WITHOUT the trailing exchange)
assistant: (the frontend's tool_calls turn, verbatim)
tool:      (the tool result, verbatim)
```

The model generates from the standard position immediately after a tool result (the position tool-capable models
are trained for) while still seeing the authored framing, and the exchange is seen exactly once. Because exactly
one user turn is still sent, chat templates that reject consecutive same-role turns are unaffected.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "title": "Respond to User",
  "type": "Standard",
  "endpointName": "Main-Endpoint",
  "systemPrompt": "You are a helpful assistant.",
  "prompt": "Consider the conversation:\n{chat_user_prompt_last_twenty}\nRespond to the latest message. If a tool call is required, make the tool call.",
  "allowTools": true,
  "appendNativeToolExchange": true,
  "returnToUser": true
}
```

Behavior details:

- The flag only engages for legacy history on authored-prompt nodes bound to chat backends. It is inert on
  collection-mode nodes (they already send native tool history) and on completions-paradigm backends (which cannot
  carry structured turns).
- Only the TRAILING exchange is delivered natively: the call the frontend just executed. Earlier, completed tool
  exchanges remain part of the text transcript as ordinary history.
- If the conversation does not end with a tool exchange (a normal chat turn), the flag does nothing and the node
  behaves exactly as before.
- Trailing empty assistant filler (for example the bare "Assistant:" turn added by `chatCompleteAddUserAssistant`
  setups) is recognized and excluded.
- Enable it together with `allowTools` on the responding node. It is designed for tool-loop frontends (searches,
  file tools, code execution, image generation retries) talking to authored-prompt workflows.
- The history-delivery behavior is independent of `allowTools`. An authored-prompt internal planner may enable
  `appendNativeToolExchange` while leaving `allowTools` disabled. This lets the planner inspect the live assistant
  call and matching result in their native roles without receiving tool definitions or giving the planner's output a
  frontend execution path. Enable both properties on a legacy responder that needs native history and tool definitions.
- **Old-model escape hatch:** a backend whose chat template cannot render tool turns (older models,
  strict-alternation templates without tool support) can opt out endpoint-wide with
  `"backendSupportsToolTurns": false` in its endpoint config; the node then falls back to the text-transcript
  behavior for that endpoint. This matters when a frontend lets the user switch a conversation that already
  contains tool history onto a different model mid-chat: without the opt-out, native tool turns reaching a
  template that does not know the `tool` role can produce a backend template error rather than a reply.

### Lowercasing Tool Call Function Names

Some local models (Gemma, Qwen, and others) produce tool call function names with capitalized first letters (e.g., `Glob` instead of `glob`, `Grep` instead of `grep`). This breaks frontends that expect exact lowercase matches against their tool definitions. Setting `lowercaseToolCallFunctionNames` to `true` on the responding node causes WilmerAI to lowercase tool names before relaying them to the frontend. A function explicitly selected by the client with `tool_choice` keeps its original casing. This works for both streaming and non-streaming responses.

This is off by default because some frontends (e.g., Claude Code) expect the original casing. Only enable it when proxying local models that produce incorrectly cased tool names.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "title": "Respond to User",
  "type": "Standard",
  "endpointName": "Local-Model-Endpoint",
  "systemPrompt": "You are a helpful assistant.",
  "prompt": "",
  "allowTools": true,
  "lowercaseToolCallFunctionNames": true,
  "returnToUser": true
}
```

### Tool history in older conversations

The optional [`livenessToolCall` setting](../Configuration_Files/User.md#livenesstoolcall) applies only
to incoming history. Wilmer keeps a matching exchange as feedback when it ends the conversation
and filters older matches. It also groups three or more consecutive matching tool calls and results into one pair
with a count. Without this setting, both filters are off.

### Related: Tool Call Visibility in Conversation Variables

When tool calls are present in the conversation history, assistant messages with `tool_calls` but no text `content`
appear as blank turns in conversation variables by default. Setting `includeToolCallsInConversation` to `true` on a
node injects a text summary of each tool call (formatted as `[Tool Call: {name}] {summary}`) into those messages,
and prefixes tool result messages with a `[Tool Result: {name}]` label recovered from the originating call, making
both visible to downstream prompts.

* **Key Node**: `Standard` (with `allowTools` flag)
* **Detailed Documentation**: `A Comprehensive Guide to WilmerAI Workflow Nodes`

---

## Structured Output (Grammar-Constrained Responses)

WilmerAI can request a response constrained to a JSON schema using the backend's constrained-decoding support
(grammar sampling). Enforcement depends on the backend and its support for the schema; consumers should validate
the returned JSON before using it. The capability is declared per API type and used in two ways: automatically,
for demanded tool calls, and explicitly, by workflow authors specifying a node's output shape.

### Backend Support (declared per API type)

An ApiType config declares its constraint mechanism in a declarative `structuredOutput` block. `field` is the
request-body key the schema is written to (dotted for nesting), and `style` is the wrapper shape:

Configuration property fragment; insert these fields into the containing JSON object.

```jsonc
"structuredOutput": {
  "field": "response_format",
  "style": "openaiJsonSchema"
}
```

| ApiType | Block | Notes |
|---|---|---|
| `LlamaCppServer` | `field: "response_format", style: "openaiJsonSchema"` | llama.cpp `/v1/chat/completions` json_schema |
| `Open-AI-API` | `field: "response_format", style: "openaiJsonSchema"` | Real OpenAI, LM Studio, vLLM all honor this |
| `OllamaApiChat` | `field: "format", style: "raw"` | Ollama's top-level `format` (full JSON schema, Ollama >= 0.5.0) |
| vLLM native (custom ApiType) | `field: "structured_outputs.json", style: "raw"` | Expressible in pure JSON, no code |
| Claude | none needed | Anthropic enforces forced `tool_choice` natively server-side |
| mlx-lm server, completions-paradigm types | none | mlx-lm silently ignores `response_format`; completions APIs are unsupported |

Declaring no block means no mechanism: structured output requests on such endpoints send unconstrained (with a
warning) and tool enforcement does not engage. A custom API type whose backend takes a schema at any field, in
either wrapper style, needs only this JSON block (no Python changes).

Three important caveats apply on every backend:

- **The model does not see the schema.** Grammar constraint happens at decode time; the schema is not injected into
  the prompt. Describe the desired structure in the prompt as well: an enforced grammar constrains syntax,
  while the prompt supplies intent.
- **A 200 response does not prove enforcement.** Some backends accept the constraint field and fail open (llama.cpp
  on a schema its converter cannot translate) or ignore it silently. WilmerAI parse-checks constrained tool rounds
  and never assumes; author-declared node schemas should be treated the same way by downstream consumers.
- **Disable thinking on constrained nodes.** Reasoning blocks and output grammars fight each other; use endpoints
  with thinking disabled for constrained nodes.

### Automatic Tool Enforcement (forced and required `tool_choice`)

When a frontend request demands a tool call (`tool_choice` is a forced-function object or the string
`"required"`) and the responding node's endpoint declares a mechanism, WilmerAI requests constrained output.

1. A schema is built from the tool definitions (the pinned tool's parameter schema, or an `anyOf` across all tools
   for `"required"`).
2. Native `tools`/`tool_choice` are dropped from the backend payload (combining them with an explicit schema is
   unsupported on llama.cpp and Ollama), and the tool definitions are injected as text instead.
3. WilmerAI checks the proposed function name, including when a backend returns a native call in this mode.
   A pin permits only the named function. With `"required"`, the name must match an advertised function.
   WilmerAI converts accepted JSON proposals into a standard `tool_calls` response.
4. An invalid proposal can trigger one retry. If that fails, WilmerAI returns any text and logs an error.
   A reported output limit on either attempt ends the round with any available text and no tool call.
   The frontend decides whether to execute a proposal and should check the arguments first.

Rounds with `tool_choice: "auto"` (the normal agentic case, where the model decides) are never touched: tools pass
through natively exactly as before. Streaming rounds under a demanded call are buffered; the client declared the
round machine-consumed, and the constrained output is one short JSON object.

### Author-Declared Node Schemas: `structuredOutputFile`

A `Standard` node can pin its own output shape. Write a JSON Schema file under
`Public/Configs/StructuredOutputs/<your-folder>/` and reference it by name:

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "title": "Verdict Node",
  "type": "Standard",
  "endpointName": "Worker-Endpoint",
  "systemPrompt": "Decide whether to approve the request. Respond ONLY with JSON: {\"verdict\": approve|reject|unsure, \"reason\": string}.",
  "prompt": "Review this request:\n\n{chat_user_prompt_last_twenty}",
  "structuredOutputFile": "RequestVerdict",
  "returnToUser": false
}
```

`Public/Configs/StructuredOutputs/<sub>/RequestVerdict.json`:

```json
{
  "type": "object",
  "properties": {
    "verdict": {"type": "string", "enum": ["approve", "reject", "unsure"]},
    "reason": {"type": "string"}
  },
  "required": ["verdict", "reason"]
}
```

The node's output is the constrained JSON text, flowing into `{agentNOutput}` (or to the client, for a responder)
exactly like any other output. Resolution follows the usual named-collection rules: the file is looked up in the
subdirectory named by the user config's `structuredOutputConfigsSubDirectory` (defaulting to the username), then in
the `StructuredOutputs` root.

This supports routing decisions consumed by `ConditionalCustomWorkflow`, extraction nodes, state-document
maintenance, and classification with fixed enums. Validate the returned JSON and required fields before using
the result, including when a backup endpoint serves the request.

Details:

- Supported on chat-completions-paradigm endpoints whose API type declares a mechanism. On completions-paradigm
  endpoints the property is ignored with a warning.
- A node cannot combine `structuredOutputFile` with an active tool-enforcement round (forced/required `tool_choice`
  arriving through `allowTools`); this raises a configuration error rather than silently picking one constraint.
- The schema dialect is the backend's. llama.cpp-derived backends support a documented subset of JSON Schema
  (type/properties/required/enum/const/anyOf/arrays/nesting; no external `$ref`).

---

## Curly Brace Handling in Agent Outputs

When a node produces output containing literal curly braces (common with JSON or code), those braces could be
misinterpreted as variable placeholders by `str.format()` in subsequent nodes. WilmerAI handles this automatically:
agent output and input values (`{agent#Output}`, `{agent#Input}`) are escaped before variable substitution using
internal sentinel tokens, and the real braces are restored after substitution completes. This means workflow authors
do not need to worry about JSON or code in agent outputs breaking the variable system.

Custom workflow variables (top-level keys in the workflow JSON) are intentionally NOT escaped, because they may
contain nested variable references that need to be resolved (e.g., `"my_path": "data/{Discussion_Id}/output.txt"`).

---

## Consecutive Assistant Message Normalization

Agentic frontends (coding assistants, tool-calling clients, etc.) can produce conversation histories with multiple
assistant messages in a row without a user message between them. Most LLM APIs reject this as invalid turn structure.
WilmerAI provides two strategies to fix this automatically, configured per-node on `Standard` nodes.

Both strategies only apply when `prompt` is empty (the raw conversation is sent to the LLM). They are tool-call-aware:
the valid sequence `assistant(tool_calls) -> tool(result) -> assistant(text)` is never modified, because the `tool`
role message separates the assistant turns.

### Option A: Merge Consecutive Assistants

Set `mergeConsecutiveAssistantMessages` to `true`. Runs of consecutive assistant messages are collapsed into a single
assistant message, with their content joined by the delimiter (default `"\n"`).

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "type": "Standard",
  "prompt": "",
  "mergeConsecutiveAssistantMessages": true,
  "mergeConsecutiveAssistantMessagesDelimiter": "\n---\n"
}
```

### Option B: Insert Synthetic User Turns

Set `insertUserTurnBetweenAssistantMessages` to `true`. A synthetic user message is inserted between each pair of
consecutive assistant messages. The default text is `"Continue."`, but it can be customized.

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

```json
{
  "type": "Standard",
  "prompt": "",
  "insertUserTurnBetweenAssistantMessages": true,
  "insertedUserTurnText": "Proceed with the next step."
}
```

### Precedence

If both `mergeConsecutiveAssistantMessages` and `insertUserTurnBetweenAssistantMessages` are set to `true`, merging
takes precedence.

### Automatic User Message Recovery

In addition to the above normalization strategies, WilmerAI includes an automatic safety net for the
`lastMessagesToSendInsteadOfPrompt` path. When `prompt` is empty and the selected message window contains no user
messages at all (common in long agentic tool-calling chains where `tool`-role messages separate each assistant turn),
WilmerAI automatically recovers the most recent user message from the full conversation history and inserts it after
any system messages. This prevents backend chat templates from rejecting the request due to a missing user query.

This behavior is always active in the chat API path when `prompt` is empty. It runs after any merge/insert
normalization and is a no-op if the message window already contains at least one user message.

* **Key Node**: `Standard`

---

## Debugging and Performance Monitoring

At the end of a workflow, Wilmer logs a node timing summary at `INFO`. The default log level in
`server.py` is `ERROR`, so the summary is hidden unless you enable `INFO` or `DEBUG` logging.

**Example Output:**
```
=== Workflow Node Execution Summary: MainWorkflow ===
Node 1: Standard || 'Prepare Response' || Responder-Endpoint || http://127.0.0.1:5001 || 182.4 seconds
Node 2: GetCustomFile || 'Load Context' || N/A || N/A || 0.1 seconds
Node 3: CustomWorkflow || 'Route to Helper -> HelperWorkflow' || N/A || N/A || 45.2 seconds
=== End of Summary: MainWorkflow ===
```

**Information Displayed:**
- **Node index**: 1-based position in the workflow
- **Node type**: The type of node (Standard, GetCustomFile, CustomWorkflow, etc.)
- **Node name**: From the `title` field, falling back to `agentName`, or "N/A"
- **Endpoint details**: The endpoint name and URL for LLM-calling nodes
- **Execution time**: Time spent executing this node in seconds

For `CustomWorkflow` and `ConditionalCustomWorkflow` nodes, the summary also shows the target workflow name(s) to help
trace execution through nested workflows.

* **Use Cases**: Identifying slow nodes, debugging workflow execution order, performance optimization
