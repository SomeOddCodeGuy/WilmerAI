# WilmerAI Overview for LLMs

## What WilmerAI Is

WilmerAI is middleware between a frontend (chat UI, coding assistant, etc.) and LLM backends. It exposes
OpenAI-compatible and Ollama-compatible API endpoints. Internally, it runs a **workflow**: a JSON file defining a
sequence of **nodes** that execute top-to-bottom. Each node does one thing: call an LLM, search memory, run a script,
extract data, etc. The output of each node is available to all subsequent nodes.

The final node's output (or whichever node is designated the responder) is returned to the frontend as if WilmerAI were
a normal LLM.

WilmerAI also has a separate `wilmerproxy` runtime mode. WilmerProxy mode is an allowlisted OpenAI relay to another
WilmerAI instance. It does not execute nodes or load the normal request through workflows. Start it with
`--Mode WilmerProxy --WilmerProxyConfig <name>` and configure it under `Public/Configs/WilmerProxy/`.

## Endpoints

WilmerAI serves:

- `/v1/chat/completions`: OpenAI chat completions. The frontend sends a messages array; WilmerAI runs the workflow.
- `/v1/completions`, `/api/generate`: Text/Ollama completion. Requires tag-formatted prompt:
  `[Beg_Sys]system text[Beg_User]username: msg[Beg_Assistant]assistant: msg[Beg_User]username: next msg[Beg_Assistant]`
- `/v1/models`, `/api/tags`: Lists available workflows as selectable "models."

Generation parameters (temperature, top_k, etc.) are controlled per-node via **presets**, not by the frontend.

## Workflow Selection and Routing

- **Model field routing**: The frontend's `model` field selects a workflow. Format: `username:workflow-name` or just
  `workflow-name`. Workflows in `_shared/` folders (containing `_DefaultWorkflow.json`) appear in the models list.
- **Prompt routing**: An optional routing engine analyzes user intent and dispatches to the appropriate workflow.
- **In-workflow routing**: `ConditionalCustomWorkflow` nodes branch to different sub-workflows based on prior node output.

## Configuration Structure

```
Public/Configs/
  ApiTypes/        # API schema definitions (OpenAI, Ollama, etc.)
  Endpoints/       # LLM connection configs (URL, API type, model name)
  Presets/         # Generation parameters (temperature, top_k, etc.)
  PromptTemplates/ # Chat templates for different model families
  WilmerProxy/     # Named WilmerProxy-mode allowlists and upstream policies
  Routing/         # Prompt router config (domains -> workflows)
  Users/           # Per-user settings (port, paths, features)
  Workflows/       # Workflow JSON files
    _shared/       # Shared workflows listed by models endpoint
    <username>/    # User-specific workflows
```

Each Standard node requires an `endpointName` (which LLM to call) and a `preset` (generation parameters or an endpoint
with embedded preset samplers). Specialized nodes that do not load LLM settings have their own required fields.
These are **references to JSON config filenames** (without `.json`) that the user has created in those directories.
For example, `"endpointName": "My-Claude-Endpoint"` refers to `Public/Configs/Endpoints/<subdirectory>/My-Claude-Endpoint.json`,
where `<subdirectory>` is the user's `endpointConfigsSubDirectory` setting (e.g. `_shared` for the default `chat-ui` user).
When writing workflows, use endpoint and preset names the user has already defined, or ask them what names to use.

## Multi-User Mode

Start with multiple `--User` flags. All users share one instance and concurrency gate. The models endpoint aggregates
workflows from all users. Requests route to the correct user via the model field (`user-two:coding`).

## Workflow JSON Structure

Illustrative fragment; replace omitted content before using it in a configuration.

```text
{
  "my_custom_var": "Reusable instructions",
  "nodes": [
    {
      "title": "Step 1",
      "type": "NodeType",
      ...
    },
    {
      "title": "Step 2",
      "type": "Standard",
      "systemPrompt": "{my_custom_var}",
      "prompt": "Context from step 1: {agent1Output}\n\nUser said: {chat_user_prompt_last_one}"
    }
  ]
}
```

- Top-level keys (other than `nodes`) become custom variables usable in content fields as `{key_name}`.
- Node outputs are `{agent1Output}`, `{agent2Output}`, etc. (1-indexed by position).
- Child workflows (called via `CustomWorkflow` node) receive data through `scoped_variables`, accessed as
  `{agent1Input}`, `{agent2Input}`, etc. Child workflows cannot see parent `{agent#Output}` values.

## Responder Node

To select an earlier responder, set `"is_responder": true` (legacy alias `returnToUser`). The first
selected node supplies the reply. Otherwise the last node responds. Later nodes still run, and
non-streaming requests wait for them to finish.

## Tool Call Passthrough

Set `"allowTools": true` on the responding `Standard` node to forward tool definitions from the frontend to the backend
LLM and relay tool call responses back. Only useful on the responding node. Add `"lowercaseToolCallFunctionNames": true`
if the client expects lowercase function names. A forced function keeps its original spelling.

The shared General and Task examples include tool results in their XML prompts. Variables mode skips
native appending. An authored prompt using legacy history can set `"appendNativeToolExchange": true`
to send the trailing tool exchange as native messages on a compatible chat backend.

On compatible chat backends, a forced or required `tool_choice` requests a constrained tool response.
A node can also request a JSON Schema from `Configs/StructuredOutputs/` using `structuredOutputFile`
in a separate round. See 2_Features_Reference for validation and output limits.

---

## Example Workflows

### Example 1: Simple Chat Passthrough

The simplest useful workflow. Sends the conversation directly to an LLM with no processing.

```json
{
  "nodes": [
    {
      "title": "Chat with User",
      "type": "Standard",
      "endpointName": "My-LLM-Endpoint",
      "preset": "Default-Preset",
      "systemPrompt": "Answer the latest question in plain language.",
      "prompt": "",
      "lastMessagesToSendInsteadOfPrompt": 20,
      "maxResponseSizeInTokens": 4000,
      "maxContextTokenSize": 16000
    }
  ]
}
```

When `prompt` is empty, the node sends the raw conversation history to the LLM (last 20 turns here). The single node
is automatically the responder.

### Example 2: Project Questions with Memory

Searches vector memory for relevant context, retrieves the chat summary, then responds with both injected.

```json
{
  "report_instructions": "Use the project notes and conversation summary to explain the current status.",
  "nodes": [
    {
      "title": "Generate Search Keywords",
      "type": "Standard",
      "endpointName": "Fast-Endpoint",
      "preset": "Default-Preset",
      "systemPrompt": "Extract 3-5 search keywords from the user's message. Output only the keywords separated by semicolons.",
      "prompt": "{chat_user_prompt_last_one}",
      "maxResponseSizeInTokens": 100
    },
    {
      "title": "Search Memory",
      "type": "VectorMemorySearch",
      "input": "{agent1Output}",
      "limit": 5
    },
    {
      "title": "Get Chat Summary",
      "type": "GetCurrentSummaryFromFile"
    },
    {
      "title": "Respond to User",
      "type": "Standard",
      "endpointName": "Main-Endpoint",
      "preset": "Default-Preset",
      "systemPrompt": "{report_instructions}\n\nConversation summary:\n{agent3Output}\n\nRelevant memories:\n{agent2Output}",
      "prompt": "",
      "lastMessagesToSendInsteadOfPrompt": 10,
      "maxResponseSizeInTokens": 4000,
      "maxContextTokenSize": 16000
    }
  ]
}
```

Node 4 is the last node, so it automatically responds to the user. Its `systemPrompt` injects the search results
(`{agent2Output}`) and summary (`{agent3Output}`). Its empty `prompt` sends the actual conversation.

### Example 3: Categorize-Then-Route with Child Workflows

Analyzes the user's intent, then routes to a specialized sub-workflow.

```json
{
  "nodes": [
    {
      "title": "Categorize User Intent",
      "type": "Standard",
      "endpointName": "Fast-Endpoint",
      "preset": "Default-Preset",
      "systemPrompt": "Categorize the user's message into exactly one of: Coding, Research, Creative. Output only the category name.",
      "prompt": "{chat_user_prompt_last_one}",
      "maxResponseSizeInTokens": 20
    },
    {
      "title": "Route to Specialist",
      "type": "ConditionalCustomWorkflow",
      "conditionalKey": "{agent1Output}",
      "conditionalWorkflows": {
        "Coding": "CodingWorkflow",
        "Research": "ResearchWorkflow",
        "Creative": "CreativeWorkflow",
        "Default": "GeneralWorkflow"
      },
      "scoped_variables": [
        "{agent1Output}"
      ],
      "returnToUser": true
    }
  ]
}
```

The child workflow (e.g., `CodingWorkflow.json`) receives `{agent1Output}` as `{agent1Input}`.

### Example 4: Parent/Child Data Passing with scoped_variables

**Parent workflow (`main.json`):**
```json
{
  "nodes": [
    {
      "title": "Analyze User Request",
      "type": "Standard",
      "endpointName": "Fast-Endpoint",
      "preset": "Default-Preset",
      "systemPrompt": "Summarize what the user is asking for in one sentence.",
      "prompt": "{chat_user_prompt_last_three}",
      "maxResponseSizeInTokens": 200
    },
    {
      "title": "Call Helper Workflow",
      "type": "CustomWorkflow",
      "workflowName": "helper_respond",
      "scoped_variables": [
        "{agent1Output}",
        "Answer the latest question in plain language."
      ]
    }
  ]
}
```

**Child workflow (`helper_respond.json`):**
```json
{
  "nodes": [
    {
      "title": "Respond Using Parent Context",
      "type": "Standard",
      "endpointName": "Main-Endpoint",
      "preset": "Default-Preset",
      "systemPrompt": "{agent2Input}\n\nContext from analysis: {agent1Input}",
      "prompt": "",
      "lastMessagesToSendInsteadOfPrompt": 10,
      "maxResponseSizeInTokens": 4000
    }
  ]
}
```

The child cannot see the parent's `{agent1Output}`. It receives data only through `scoped_variables`:
- `{agent1Input}` = the analysis from the parent's first node
- `{agent2Input}` = the string "Answer the latest question in plain language."

The child's final node is the last node in the overall execution, so it automatically responds to the user.
