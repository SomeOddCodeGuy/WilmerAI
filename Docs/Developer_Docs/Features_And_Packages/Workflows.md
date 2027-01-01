### **Developer Guide: WilmerAI Logic Engine (`Middleware/workflows/`)**

This guide provides a deep dive into the architecture and implementation of the WilmerAI logic engine, which is built
around a central `ExecutionContext` object. Understanding this structure is essential for debugging and extending the
workflow system.

-----

## 1\. Core Concepts & Architecture

The system is designed to be modular and state-driven, transforming user requests into a series of coordinated actions
defined by a workflow.

### Core Components

- **Workflow:** A JSON file that defines a sequence of steps, or "nodes." It serves as a blueprint for handling a
  specific type of request. The system supports both a legacy list-based format and a modern dictionary-based format
  that can contain top-level configuration.
- **Node:** A single JSON object within a workflow's `nodes` array. Each node represents one operational step and has a
  `type` that dictates its function (e.g., `Standard`, `PythonModule`, `CustomWorkflow`).
- **`$WorkflowManager$`:** The high-level orchestrator and primary entry point. Its static methods (e.g.,
  `run_custom_workflow`) are called by external services to initiate a workflow. The manager is responsible for loading
  the workflow configuration, instantiating all necessary dependencies (including all node handlers), and delegating
  execution to the `$WorkflowProcessor$`.
- **`$WorkflowProcessor$`:** The low-level execution engine. It iterates through the nodes of a loaded workflow. For
  **each node**, it assembles a new, comprehensive **`$ExecutionContext$`** object containing the complete runtime state.
  It then dispatches this context to the appropriate handler for execution.
- **`$ExecutionContext$`:** A central dataclass object that encapsulates all runtime data for a single node's execution.
  It holds the node's configuration, the entire conversation history, outputs from previous nodes (`agent_outputs`),
  inputs from a parent workflow (`agent_inputs`), the current LLM handler, and references to core services. This object
  is the sole argument passed to a node handler, simplifying the development of new nodes.
- **`$...NodeHandler$`:** A specialized class designed to execute a specific `type` of node. For every possible node
  `type` (e.g., `"Standard"`, `"PythonModule"`), there is a corresponding handler class. Each handler implements a
  `handle(context: ExecutionContext)` method, making it a primary extension point for new functionality.
- **`$WorkflowVariableManager$`:** A utility service responsible for dynamically substituting placeholders in strings (
  like prompts or tool arguments) with their real-time values from the workflow's state. Its methods take the
  `$ExecutionContext$` as an argument, giving it access to all necessary data for substitutions. It resolves two primary
  variable types:
    - **Agent Output (`{agent1Output}`):** The result from a previously completed node within the *same* workflow run.
      String values are sentinel-escaped (`{`/`}` → `__WILMER_L_CURLY__`/`__WILMER_R_CURLY__`) before entering the
      variables dictionary to prevent `str.format()` from misinterpreting literal braces as placeholders.
    - **Agent Input (`{agent1Input}`):** A value passed from a *parent* workflow into a *child* sub-workflow. It is
      available to all nodes within the child workflow. Also sentinel-escaped for the same reason.
- **`$StreamingResponseHandler$`:** A dedicated class that processes a raw data stream from an LLM. It applies content
  modifications, such as removing `<think>` tags or custom prefixes defined in the workflow or endpoint configuration,
  and formats OpenAI SSE or Ollama line-delimited JSON. Tool call chunks bypass the text processing pipeline.

### Architectural Flow

1. **Initiation:** An external service, like the API gateway, calls a static method on `$WorkflowManager$` (e.g.,
   `run_custom_workflow`), providing the workflow name and initial conversation history.
2. **Setup & Preparation:** The `$WorkflowManager$` is instantiated. It loads the specified workflow JSON file and
   creates a registry (`self.node_handlers`) mapping node types to handlers. It keeps empty tool results
   and image-only turns when removing blank messages. A blank discussion ID selects stateless processing.
   It passes the node list to the processor in the order defined by the workflow. For a JSON object,
   the manager reads the list from `nodes` and passes the object as the workflow configuration.
3. **Delegation to Processor:** The Manager creates an instance of `$WorkflowProcessor$`, injecting all dependencies,
   the full workflow configuration, the handler registry, and the request data.
4. **Execution Loop:** The `$WorkflowProcessor.execute()` method is called, which begins iterating through each node
   defined in the workflow's configuration. At the start of each iteration, the processor checks if a cancellation has
   been requested for this workflow execution and raises an `EarlyTerminationException` if so.
5. **Context Creation:** For each node in the loop, the `$WorkflowProcessor$` **assembles a new `ExecutionContext`
   object**. This object is populated with the node's specific configuration, the full conversation history, the
   top-level workflow configuration, all available agent inputs and outputs, the appropriate LLM handler for that node,
   and other runtime data.
6. **Handler Dispatch:** The `$WorkflowProcessor$` reads the node's `type` field, validates it against the
   `VALID_NODE_TYPES` whitelist in `Middleware/common/constants.py`, and uses its injected registry to find the matching
   **Node Handler** instance. **When adding a new node type, it must be registered in three places:** the
   `VALID_NODE_TYPES` list in `constants.py`, the `node_handlers` dictionary in `$WorkflowManager$.__init__`, and the
   handler's dispatch method (e.g., `SpecializedNodeHandler.handle`).
7. **Node Execution:** The `$WorkflowProcessor$` calls the `handle()` method on the selected handler, passing it the
   single, comprehensive **`ExecutionContext` object**.
8. **State Update:** The output returned by the handler is captured by the `$WorkflowProcessor$` and stored in its
   internal `agent_outputs` dictionary. This makes the result available as an **Agent Output** (e.g., `{agent1Output}`,
   `{agent2Output}`) to all subsequent nodes in the current workflow.
9. **Response generation.** The first node marked `is_responder` (legacy alias `returnToUser`) supplies
   the reply. The last node responds by default. Subsequent nodes still run.
    - **Non-streaming.** The manager consumes the entire workflow before returning text or a tool response.
    - **Streaming.** `StreamingResponseHandler` formats model chunks for the client. A streaming child
      workflow can supply already formatted events.

-----

## 2\. Directory & File Breakdown

This section details the responsibility of each key file in the `Middleware/workflows/` directory.

#### `managers/`

- **`workflow_manager.py` (`$WorkflowManager$`)**

    - **Responsibility:** The main entry point and setup coordinator.
    - **Details:** Contains static methods for initiating workflows. Its `__init__` method acts as the central registry
      where all **Node Handlers** are instantiated and mapped to their corresponding node `type` strings. It delegates
      the step-by-step execution to the `$WorkflowProcessor$`.

- **`workflow_variable_manager.py` (`$WorkflowVariableManager$`)**

    - **Responsibility:** Dynamic substitution of placeholders in strings.
    - **Details:** Provides the `apply_variables` method, which accepts an `ExecutionContext` object to resolve
      placeholders using the full runtime state of the workflow.

#### `processors/`

- **`workflows_processor.py` (`$WorkflowProcessor$`)**
    - **Responsibility:** To execute a pre-configured workflow step-by-step and manage the final response.
    - **Details:** Contains the main `execute()` loop. Its most critical function is to create a new, fully populated
      `ExecutionContext` for each node before dispatching it to the correct handler. It also maintains the
      `agent_outputs` dictionary to manage state between nodes.
    - **Node Execution Logging:** At the end of each workflow, logs an INFO-level summary of all executed nodes using
      `NodeExecutionInfo` objects. The summary includes node index, type, name (from `title` or `agentName`), endpoint
      details, and execution time. Helper methods include `_get_node_name()` (extracts display name, showing workflow
      destinations for sub-workflow nodes), `_get_endpoint_details()` (resolves endpoint name/URL with variable
      substitution), and `_log_node_execution_summary()` (formats and logs the summary).
    - **Variable Substitution:** The `maxResponseSizeInTokens` field supports workflow variable substitution (e.g.,
      `{agent#Input}`), allowing parent workflows to dynamically control response size limits for child workflows.

#### `handlers/`

- **`base/base_workflow_node_handler.py` (`$BaseHandler$`)**

    - **Responsibility:** Defines the abstract interface for all node handlers.
    - **Details:** An Abstract Base Class (ABC) ensuring all handlers implement a `handle(context: ExecutionContext)`
      method.

- **`impl/` (Implementations)**

    - `standard_node_handler.py`: Handles the `"Standard"` node type for LLM calls. Supports optional image
      passthrough via the `acceptImages` config flag, with `maxImagesToSend` controlling how many images reach the
      backend. When `acceptImages` is `true`, the handler passes `llm_takes_images=True` and the resolved
      `max_images` count to `LLMDispatchService.dispatch()`. The final `LlmApiService` boundary applies the resolved
      endpoint's `backendSupportsImages` flag and strips images when that flag is `false`, regardless of the node.
    - `tool_node_handler.py`: Routes `PythonModule` and `OfflineWikiApi...` nodes to their tool implementations.
    - `memory_node_handler.py`: A router for memory-related nodes (`"RecentMemory"`, `"VectorMemorySearch"`, etc.).
    - `sub_workflow_handler.py`: Handles nodes that trigger other workflows (`"CustomWorkflow"`,
      `"ConditionalCustomWorkflow"`, and `"ConversationChunkProcessor"`). It calls back to the `$WorkflowManager$`
      to run a nested workflow, resolving and passing any `scoped_variables` from the parent context. See the
      [ConversationChunkProcessor guide](../../User_Documentation/Setup/Workflow_Details/Nodes/ConversationChunkProcessor.md)
      for chunk inputs, cursor state, and discussion-directory configuration.
    - `specialized_node_handler.py`: A router for miscellaneous nodes: `"WorkflowLock"`, `"GetCustomFile"`,
      `"SaveCustomFile"`, `"StaticResponse"`, `"ImageProcessor"`, `"JsonExtractor"`, `"ArithmeticProcessor"`,
      `"Conditional"`, `"StringConcatenator"`, `"TagTextExtractor"`, and `"DelimitedChunker"`.
    - `context_compactor_handler.py`: Handles the `"ContextCompactor"` node type, which compacts conversation
      history into rolling summaries.
    - `web_fetch_handler.py`: Handles the `"WebFetch"` node through `transport: "requests"` (the default) or
      `"curl"`. Both transports share status handling, bounded response loading, redirect policy, and output formatting.
      The curl transport disables curl configuration-file loading, restricts protocols to HTTP/HTTPS, and uses
      private temporary files for configured headers and bodies so credentials stay out of process arguments.
      It does not add a User-Agent option or header. Curl uses its own proxy and TLS configuration; address checks
      remain best-effort because Python and curl parse and resolve the destination separately. See the
      [WebFetch guide](../../User_Documentation/Setup/Workflow_Details/Nodes/WebFetch.md) for configuration and
      redirect method/body rules, and the transport ownership section below for shared implementation contracts.
    - `web_page_fetch_handler.py`: Handles the separate `"WebPageFetch"` node type. It enforces the GET-only,
      bodyless, caller-headerless, and Requests-only node contract, validates all default-on policy fields, resolves
      workflow variables, and delegates to the process-wide `WebPageFetchService`. It returns stripped page text by
      default, with text and full JSON envelope options. See `WebPageFetch.md` for the complete service state machine,
      robots rules, pacing, response bounds, and test boundaries.
    - `curl_command_handler.py`: Handles `"CurlCommand"` through the system curl binary with `shell=False`.
      JSON-list arguments receive variable substitution per element; the optional proxy becomes `-x <url>`.
      It returns stdout, stdout plus stderr, or a JSON envelope with returncode, using the same `onError`
      semantics as WebFetch. Raised timeouts and nonzero exit errors omit arguments and captured
      output. Explicit `onError: "return"` results can still include output. Both curl nodes share
      bounded output collection and process cleanup.
    - `mcp_tool_call_handler.py`: Handles the `"MCPToolCall"` node type, which invokes a single tool on a named MCP
      server. The server registry lives under `Public/Configs/MCPServers/` and is loaded via
      `config_utils.load_mcp_server_config`. The actual transport handling (stdio / sse / streamable_http) is
      delegated to `Middleware/workflows/tools/mcp_client_tool.py`, which uses the official `mcp` Python SDK and bridges
      sync-to-async via `asyncio.run` (one fresh connection per call; no pooling in v1). `MCPClient.call_tool` rejects a
      `server_name` containing path separators or a `:` drive-letter prefix (path-traversal guard), and bounds the
      whole operation (transport connect, the `initialize` handshake, and the tool call) with
      `asyncio.wait_for(timeout)`. The synchronous bridge blocks the calling greenlet. Cancellation and
      cleanup can take additional time. The node shares the `onError` options with `WebFetch`.
      With `onError: "return"`, MCP call failures and curl timeouts (including `WebFetch` without a
      response) reach later nodes as `WorkflowErrorText`. The processor suppresses direct replies
      from these failures. Explicit substitutions in prompts or replies can still expose details.
    - `extension_node_helpers.py`: Shared helper module for the four extension-node handlers above (`WebFetch`,
      `WebPageFetch`, `CurlCommand`, `MCPToolCall`): config-field validation (`validate_timeout`, `validate_bool`,
      `validate_max_bytes`), `resolve_allowed_hosts` (resolves the optional `allowedHosts` allowlist with per-entry
      variable substitution), and `maybe_stream` (wraps the result string in a static-content generator when the
      node is streaming).

#### Fetch transport ownership

`WebFetchHandler.handle()` owns its response through status validation, bounded loading, and formatting, closing
it on success, error, or interruption. Body-loading helpers leave caller-owned responses open. Acquisition errors
can carry a separate response, which is also closed. `request_without_redirects()` creates a private single-hop
Requests session and binds its disposal to response closure. Implicit redirect preparation is disabled so
intermediate bodies are not consumed before destination checks.

Every redirect rechecks enabled address guards and applies the shared host, scheme, and effective-port
credential policy.

WebFetch keeps a cookie jar per node execution. Each Requests redirect rebuilds Cookie from that jar using normal
domain, path, expiry, and Secure rules. It carries effective Authorization from the completed prepared request,
including URL-derived Basic authentication, subject to destination authentication precedence. Crossing the
credential boundary clears both inherited authentication and cookies, including on chains returning to the original
origin. Prepared source and destination URLs determine that boundary so equivalent IDNA hostnames compare equally.
WebPageFetch uses its separate stateless policy; curl authentication handling is transport-specific.

`redirect_policy.resolve_redirect_url()` handles Location decoding and joining for both WebFetch transports and
WebPageFetch. It interprets Latin-1-decoded header text as UTF-8, matching Requests, without reading a body or issuing
a request. Invalid encoding follows the caller's redirect error policy. Curl header parsing preserves those bytes
using CRLF/LF boundaries and space/tab trimming, including folded values.

Both curl nodes invoke list-form commands with `shell=False` and drain stdout and stderr concurrently. Stdout is
counted while reading and the child is killed when `maxResponseBytes` is exceeded, including for unknown-length
responses; stderr is also bounded. `process_utils.run_process_readers()` owns reader startup and process waiting. On an incomplete
wait or partial startup, it tries to kill the child and waits up to one more second for exit.
If that wait times out, the console reports an unconfirmed exit without command arguments.
The node's timeout policy still applies. Each reader join has a separate one-second budget.
Cleanup attempts to close both pipes and preserves an original interruption. Descendant process trees and platform-specific termination require separate handling.

#### `streaming/`

- **`response_handler.py` (`$StreamingResponseHandler$`)**
    - **Responsibility:** Converts a raw LLM data stream into a final, client-facing SSE stream.
    - **Details:** Its `process_stream` method consumes a generator, strips `<think>` tags, removes configured
      prefixes (from both the node and endpoint configs), and formats the cleaned content into valid SSE messages.

#### `models/`

- **`execution_context.py`**
    - **`ExecutionContext`:** A `dataclass` that holds all runtime state for a single node's execution, including
      request IDs, node/workflow configs, messages, agent inputs/outputs, and service handlers.
    - **`NodeExecutionInfo`:** A `dataclass` for tracking node execution metrics used in logging. Contains fields for
      `node_index`, `node_type`, `node_name`, `endpoint_name`, `endpoint_url`, and `execution_time_seconds`. Includes
      a `format_time()` method that returns human-readable time strings and a `__str__()` method for formatted log output.

-----

## 3\. Tool Call Passthrough

WilmerAI can forward tool definitions from the incoming request to the backend LLM and relay tool call responses back
to the client. This is controlled per-node via the `allowTools` boolean configuration property.

### Node Configuration

The `allowTools` property is a boolean that defaults to `false`. When set to `true` on a node, any `tools` and
`tool_choice` values from the original client request are forwarded to the LLM for that node. When `false` (the
default), tool definitions are silently suppressed.

```json
{
  "type": "Standard",
  "allowTools": true,
  "endpointName": "my-endpoint",
  "preset": "my-preset",
  "prompt": ""
}
```

Memory nodes, summarizer nodes, categorizer nodes, and other internal processing nodes should never have `allowTools`
enabled. Only nodes that produce a final response to the client should use it, and typically only the responder node
in a workflow.

### Tool data flow

1. **Ingestion:** The API gateway (`openai_api_handler.py`) extracts `tools` and `tool_choice` from the incoming
   request payload and passes them into the workflow system.
2. **ExecutionContext:** The `$WorkflowProcessor$` stores `tools` and `tool_choice` on the `$ExecutionContext$`
   dataclass, making them available to every node.
3. **Dispatch Gate:** `$LLMDispatchService.dispatch()$` reads `allowTools` from the node config. If `true`, it
   forwards `context.tools` and `context.tool_choice` to the LLM handler. If `false`, it passes `None` for both.
   Note that `allowTools` only governs the tool DEFINITIONS; how the conversation's tool HISTORY reaches the
   backend depends on the node's delivery mode. Chat nodes with an empty prompt use native messages.
   In authored prompts, [XML history](Workflow_Variables.md#serialized-conversation) links calls to
   result records in the text. Dispatch disables native appending in variables mode. A legacy
   authored prompt can opt into the native trailing exchange described below.

3b. **Tool Enforcement (structured output):** when `tool_choice` is a forced-function object or `"required"` AND
   the endpoint's ApiType declares a `structuredOutput` mechanism, `dispatch()` constrains the round instead of
   steering it: `build_tool_enforcement_schema()` (utilities/structured_output_utils.py) derives a JSON schema
   from the tool definitions, native `tools`/`tool_choice` are DROPPED from the payload (the combination with an
   explicit schema is unsupported on llama.cpp and Ollama), `build_tools_description_text()` injects the tool
   definitions as text into the system prompt, and the schema rides the call as `structured_output_schema`
   (threaded through `LlmApiService.get_response_from_llm` -> handler `handle_*` -> `_prepare_payload`, where
   `LlmApiHandler._attach_structured_output()` writes it per the ApiType's declarative block: `field` names the
   payload key (dotted for nesting), `style` the wrapper, "openaiJsonSchema" or "raw"; new API types reusing an
   existing style need JSON only). `parse_constrained_tool_response()` requires object arguments and
   an allowed function name. A pinned function permits only that exact name. With `"required"`, the name
   must appear in the supplied definitions. The same name check applies to each native call returned in
   a buffered dictionary. `build_tool_calls_result()` converts valid JSON text into a call. Constrained
   streams are buffered before conversion. Invalid proposals get one retry unless cancelled.
   If the retry fails or offers no usable prose, dispatch can retain ordinary text from the
   first attempt without its rejected call. A reported `length` or `max_tokens` finish on either
   attempt returns the available text without a call or retry, even for valid-looking JSON.
   `tool_choice: "auto"` bypasses this path, as do the stock Claude API types. See
   `LLMDispatchService._execute_constrained_tool_round()`. Tests: Tests/services/test_llm_dispatch_service.py
   (`TestToolEnforcementDispatch`), Tests/utilities/test_structured_output_utils.py,
   Tests/llmapis/test_structured_output_attachment.py.
3c. **Author-Declared Node Schemas (`structuredOutputFile`):** a node may pin its own output shape to a schema
   loaded by `load_structured_output_schema()` from `Configs/StructuredOutputs/<sub>/<name>.json` (sub = user
   config `structuredOutputConfigsSubDirectory`, default username, root fallback; path-unsafe names rejected).
   The schema rides the same `structured_output_schema` plumbing; the node output IS the constrained JSON text
   (no conversion). Colliding with an engaged tool-enforcement round raises ValueError; completions-paradigm
   endpoints log a warning and ignore the property. Tests: `TestNodeStructuredOutputDispatch`,
   `TestLoadStructuredOutputSchema`.
3a. **Native Trailing Exchange (`appendNativeToolExchange`, optional):** Variables mode skips this step.
   For legacy authored prompts on chat backends, this property makes `dispatch()` detect the trailing tool
   exchange via `_extract_trailing_tool_exchange()` (the final assistant `tool_calls` turn plus its contiguous
   `role: "tool"` results, skipping trailing empty/"Assistant:" filler). When found, the exchange is (a) excluded
   from the messages the prompt variables render (context.messages is swapped to a trimmed copy around the
   `apply_variables` calls and restored in a `finally`), and (b) appended verbatim as native messages after the
   authored-prompt user message in the outgoing collection. The model therefore generates from the standard
   post-tool-result position while the authored wrapper still carries the earlier conversation as text, and the
   exchange is delivered exactly once. Exactly one user turn is still sent, preserving compatibility with chat
   templates that reject consecutive same-role turns. The flag is inert on collection-mode nodes (native turns
   already flow), on completions-paradigm backends (no structured turns possible), when the conversation does
   not end with a tool exchange, and on endpoints that declare `"backendSupportsToolTurns": false` in their
   endpoint config (the escape hatch for models whose chat template cannot render the `tool` role: one old
   backend opts out endpoint-wide instead of every workflow dropping the flag; read in `dispatch()` from
   `llm_handler.llm.endpoint_file`, defaulting to true). Tests: `Tests/services/test_llm_dispatch_service.py`
   (`TestExtractTrailingToolExchange`, `TestAppendNativeToolExchangeDispatch`).
   An internal summarizer can read native history with `appendNativeToolExchange` and `allowTools: false`.
   Enable both properties on a legacy responder that needs native history and tool definitions.
4. **LLM Handler:** `$LlmApiService.get_response_from_llm()$` includes the tool definitions in the payload sent to
   the backend. The internal canonical format is OpenAI's tool format; the Claude and Ollama handlers convert as
   needed (see the LLM APIs developer documentation).
5. **Response:** Tool call responses from the LLM are returned as structured dictionaries rather than plain strings.
   For streaming, `$StreamingResponseHandler$` detects `tool_calls` in the chunk data and emits them directly as SSE
   output, bypassing the text processing pipeline (prefix stripping, think-block removal); text already buffered by
   that pipeline is flushed ahead of the tool call so ordering is preserved, and for Ollama front-ends the deltas
   are buffered until a successful finish. For Ollama, missing arguments and blank strings
   become `{}`. Malformed nonblank JSON and non-object arguments cause the call to be omitted.
   An OpenAI frontend can receive native deltas before the provider reports a limit, so the client
   should check completion and validate the assembled arguments before acting. For
   non-streaming, the dispatch service returns a `Dict` with `content`, `tool_calls`, and `finish_reason` keys
   instead of a plain string; `$WorkflowProcessor$` runs the dict's text `content` through the same
   `post_process_llm_output` cleaning as a plain string response, leaving the `tool_calls` untouched.
6. **Name normalization.** `lowercaseToolCallFunctionNames` defaults to false. Enable it for clients
   expecting lowercase function names. A forced function keeps its exact spelling for both streamed
   and buffered responses.

-----

## 4\. Consecutive Assistant Message Normalization

Agentic frontends (e.g., coding assistants using tool calling) can produce conversation histories with multiple
assistant messages in a row without an intervening user message. Most LLM APIs reject this as invalid turn
structure. WilmerAI provides two mutually exclusive normalization strategies, controlled per-node in the config.

### Implementation

Both strategies are implemented as static methods on `$LLMDispatchService$` in `services/llm_dispatch_service.py`,
following the same pattern as `_apply_image_limit`:

- **`_merge_consecutive_assistant_messages(messages, delimiter)`:** Walks the message list and collapses runs of
  consecutive assistant messages into a single message, joining their content with the delimiter. Non-content keys
  (e.g., `tool_calls`, `images`) from the first message in a run are preserved.

- **`_insert_user_turns_between_assistant_messages(messages, text)`:** Walks the message list and inserts a synthetic
  `{"role": "user", "content": text}` between each pair of consecutive assistant messages.

Both methods modify the message list in place and are tool-call-aware: the standard sequence
`assistant(tool_calls) -> tool(result) -> assistant(response)` is NOT considered consecutive because the `tool`
role message separates the assistant messages. This is critical: that sequence is valid per the OpenAI API spec.

### Integration Point

The methods are called in `dispatch()` within the chat API path, after the message collection is fully assembled
(after `collection.extend(last_n_turns)` and after image limiting). They only run when `prompt` is empty (the
raw-conversation path). When a text prompt is set, the conversation is flattened into a single user message, so
consecutive assistants are impossible.

Merge takes precedence if both booleans are enabled.

### Automatic User Message Recovery

After normalization, a separate safety net runs unconditionally in the `use_last_n_messages` chat API path:

- **`_ensure_user_message_present(collection, full_messages)`:** Checks whether `collection` contains any message
  with `role == "user"`. If not, it scans `full_messages` (the complete conversation history) in reverse to find
  the most recent user message and inserts a copy after any leading system messages.

This addresses a scenario that the merge/insert strategies do not cover: long agentic tool-calling chains where
`tool`-role messages separate every assistant message, preventing any direct assistant-to-assistant adjacency.
The `lastMessagesToSendInsteadOfPrompt` window can end up containing only `assistant` and `tool` messages with
no `user` message at all. Many backend chat templates (e.g., `multi_step_tool`) raise errors when no user query
is found.

The method is a no-op when the collection already contains a user message. It modifies `collection` in place
and uses `dict()` to shallow-copy the inserted message.

### Node Config Properties

| Property | Type | Default | Description |
|:---------|:-----|:--------|:------------|
| `mergeConsecutiveAssistantMessages` | Boolean | `false` | Merge runs of consecutive assistant messages into one. |
| `mergeConsecutiveAssistantMessagesDelimiter` | String | `"\n"` | Delimiter for joined content. |
| `insertUserTurnBetweenAssistantMessages` | Boolean | `false` | Insert a synthetic user turn between consecutive assistants. |
| `insertedUserTurnText` | String | `"Continue."` | Content of the synthetic user message. |

-----

## 5\. How to Extend the Workflow System

Adding new functionality typically involves one of the following methods.

### A. Add a New Node Type

This is the most flexible way to extend the system.

1. **Define the Node Configuration:** Decide on the JSON parameters your node will need in the workflow file.

   ```json
   {
     "type": "DatabaseQuery",
     "connectionString": "your_db_connection_string",
     "query": "SELECT name FROM users ORDER BY name LIMIT 10;"
   }
   ```

2. **Create the Handler File:** Create a new file (e.g., `database_query_handler.py`) in
   `Middleware/workflows/handlers/impl/`. The class must inherit from `BaseHandler` and implement the `handle` method.

   ```python
   # Middleware/workflows/handlers/impl/database_query_handler.py
   from Middleware.workflows.handlers.base.base_workflow_node_handler import BaseHandler
   from Middleware.workflows.models.execution_context import ExecutionContext

   class DatabaseQueryHandler(BaseHandler):
       def handle(self, context: ExecutionContext) -> str:
           query = context.config["query"]
           
           connection_string = context.config.get("connectionString")
           
           # ... (database connection and query logic) ...
           
           result = "Query completed"
           return result
   ```

   This is an extension outline, not a built-in database node. Keep query structure operator-authored. If the handler
   accepts user values, pass them as database-driver bound parameters; never format conversation text into SQL.

3. **Register the Handler:** In `Middleware/workflows/managers/workflow_manager.py`, import your new handler and add it
   to the `self.node_handlers` dictionary in the `__init__` method.

   ```python
   # In Middleware/workflows/managers/workflow_manager.py
   # 1. Import your new handler
   from Middleware.workflows.handlers.impl.database_query_handler import DatabaseQueryHandler

   class WorkflowManager:
       def __init__(self, workflow_config_name, **kwargs):
           # ... (existing setup) ...
           
           # 2. Add your handler to the registry
           self.node_handlers = {
               "Standard": StandardNodeHandler(**common_dependencies),
               # ... (existing handlers) ...
               "DatabaseQuery": DatabaseQueryHandler(**common_dependencies),
           }
   ```

4. **Update Constants:** Add your new node type string (`"DatabaseQuery"`) to the `VALID_NODE_TYPES` list in
   `Middleware/common/constants.py` to ensure it's recognized as a valid type and to prevent warnings.

5. **Use It:** Your new node type is now ready to be used in any workflow JSON file.
