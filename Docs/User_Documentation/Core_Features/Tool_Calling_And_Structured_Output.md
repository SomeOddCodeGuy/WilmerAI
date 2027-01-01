# Tool Calling and Structured Output

WilmerAI can relay OpenAI-style tool proposals to a front-end. The front-end decides whether to run a tool
and send a new request with the result. Some backends can also constrain proposals and other node outputs
to a JSON schema. See [Workflow Features](../Setup/Workflow_Details/Workflow_Features.md) for configuration.

## Tool Call Passthrough

A front-end that sends OpenAI-format `tools` can use them through WilmerAI without WilmerAI needing to
understand the tools itself. Set `"allowTools": true` on the responding node of a workflow and tool definitions
are forwarded to the backend LLM; tool call responses are relayed back to the front-end in the correct format
(OpenAI or Ollama shape, whichever the client connected with). Claude, OpenAI-compatible, and Ollama backends
are supported, with format conversion handled automatically in both directions.

On the OpenAI chat route (`/v1/chat/completions` or `/chat/completions`), set `tool_choice: "none"`
to discard proposals from the tool-enabled node. WilmerAI also omits tool definitions when sending
that request to a Claude or Ollama backend. The Ollama chat route (`/api/chat`) ignores `tool_choice`.

For streamed calls, wait for the final status before acting. OpenAI clients
can receive fragments before a reported limit. Discard the call if generation reaches the limit.
A buffered reply ending at the limit can have empty text if the model produced only a call. Check
`finish_reason` (OpenAI) or `done_reason` (Ollama) for `"length"`.

## Returning tool results to a model

The shared General and Task workflows place a short reference beside the call and put the
corresponding arguments and outputs in a separate block of the same prompt. See the
[conversation XML example](../Setup/Workflow_Details/Workflow_Variables.md#conversation-xml-and-tool-results).
Check that the model can use the result and still propose calls in the format your client expects.
Some models perform better with native turns.

### Native delivery with `appendNativeToolExchange`

Direct Model passes chat history through as messages. For an authored prompt using legacy
history, setting `appendNativeToolExchange` to `true` sends the trailing assistant call and
tool responses after the prompt as native messages on supported chat endpoints. Set
`backendSupportsToolTurns` to `false` on an incompatible endpoint to keep text delivery.
Variables mode already carries tool history as text and skips native appending.

The property controls history delivery independently of `allowTools`. An authored-prompt internal planner can use
`appendNativeToolExchange: true` with `allowTools` left disabled to inspect the live call and result in their native
roles without receiving tool definitions or giving the planner's output a frontend execution path. Only the responding
node should enable `allowTools` when the frontend must execute the model's calls.

## Enforced Tool Calls (forced and `required` `tool_choice`)

When a client demands a call (`tool_choice` pinned to a function, or `"required"`) and the endpoint's API
type declares a structured-output mechanism, WilmerAI requests a tool-call JSON shape through the backend's
constrained decoding and converts successfully parsed output into a standard `tool_calls` response. Backend
enforcement can vary. In this mode WilmerAI checks the proposed name against the pin, or against the
advertised tools for `"required"`. An invalid proposal can trigger one retry. If both attempts fail, WilmerAI
returns the available text and logs an error. If the provider reports an output limit on either attempt,
WilmerAI returns any text without a tool call or another attempt. Rounds with `tool_choice: "auto"` retain
native tool handling. Clients should validate a proposal and its arguments before acting on it.

## Structured Node Outputs: `structuredOutputFile`

Any `Standard` node can pin its own output to a JSON Schema. Write the schema as a file under
`Public/Configs/StructuredOutputs/` and reference it from the node:

Configuration property fragment; insert these fields into the containing JSON object.

```jsonc
"structuredOutputFile": "RequestVerdict"
```

WilmerAI requests schema-constrained output for routing decisions, extraction results, classifications, or
state-document updates. Enforcement depends on the backend and its support for the schema. Downstream nodes
should validate the returned JSON and required fields before using the result.

Two rules of thumb: describe the desired structure in the prompt as well (grammar backends do not show the
model the schema), and use endpoints with thinking disabled on constrained nodes.

Avoid combining `structuredOutputFile` with `allowTools: true` on the same node. When the client forces a
tool call the combination is rejected as a configuration error; when `tool_choice` is `auto` the schema
grammar-locks the output, so the model cannot emit a native tool call even though tools were advertised (a
warning is logged). Constrained nodes should not be the node that handles tools.

Note on failover: whether a round is constrained is decided by the primary endpoint's API type. If a
`backupEndpointName` endpoint of a *different* API type serves the call, the schema is re-attached using the
backup's own declared mechanism; a backup whose API type declares no `structuredOutput` block runs the round
unconstrained (prompt steering plus the parse/redraw backstop only).

## Backend Support

Structured output is declared per API type in a `structuredOutput` block (see the
[ApiType configuration guide](../Setup/Configuration_Files/ApiType.md)). Shipped API types cover llama.cpp
(`response_format`), OpenAI-compatible servers including LM Studio and vLLM (`response_format`), and Ollama
0.5+ (`format`). Claude enforces forced `tool_choice` natively and needs no declaration. Backends without
per-request constraint support (for example the stock mlx-lm server) simply do not engage the feature. A custom
API type whose backend accepts a schema at any request field can declare support in pure JSON, with no code
changes.
