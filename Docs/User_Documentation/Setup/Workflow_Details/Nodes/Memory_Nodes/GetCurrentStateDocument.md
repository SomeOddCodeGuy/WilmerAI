## The `GetCurrentStateDocument` Node

This guide provides an overview of the `GetCurrentStateDocument` node. It details the
node's function as a direct reader of the discussion's state document.

### Core Purpose

The **`GetCurrentStateDocument`** node is a simple, direct **"dumb" reader**. Its sole function is to
read the complete contents of the discussion's state document (`state_document.md`) and return it as a
single string. It performs no staleness checks, triggers no updates, and has no complex logic.

The state document summarizes current information such as project milestones. Older decisions
may still be searchable in vector memory. A generated snapshot can be inaccurate or out of date.

The merge workflow's prompts define the sections, such as `## Milestones`, `## Decisions` and `## Open Questions`.
The [memory nodes guide](../../Workflow_Nodes_Memories.md#the-state-document) explains how to create and update them.

**Experimental automatic replacement.** Bugs or model errors can erase hand edits to
`state_document.md`. Keep independent copies before enabling updates. Retain the original profile
and exact API key for encrypted files.

Edit only unencrypted Markdown while updates are stopped. This reader does not change the document.
The first write creates no backup. Before replacing an existing file, Wilmer copies its bytes to
`state_document.md.bak`, replacing any previous backup. A plaintext version stays plaintext in that
copy even if the new document is encrypted.

-----

### Internal Execution Flow

1. **File Location**: The node identifies the path to the `state_document.md` file inside the active
   discussion's folder using the `discussionId`.
2. **File Read**: It reads the document's full text.
3. **Return**: It returns the text as a single string. If no `discussionId` is available, or the file
   does not exist yet, it returns a fallback message.

-----

### Data Flow

* **Direct Output (`{agent#Output}`)**: The node returns the document text. Without a
  `discussionId`, or if the document is absent or blank, it returns `"No state document has been created yet"`.
  A storage I/O error yields empty text. Check the console and storage before assuming the file is absent.

-----

### Node Properties

| Property   | Type   | Required? | Description                                      |
|:-----------|:-------|:----------|:--------------------------------------------------|
| **`type`** | String | Yes       | Must be exactly `"GetCurrentStateDocument"`.     |

-----

### Workflow Strategy and Annotated Example

To include the latest project status in every response, place this node early in the workflow and insert its
output into the responder's system prompt. Use `VectorMemorySearch` alongside it to find older decisions and
their context.

Annotated JSON example. Remove comments before saving it as a configuration file.

```jsonc
[
  {
    "title": "Step 1: Load the current state document",
    "type": "GetCurrentStateDocument"
    // --- BEHAVIOR CONTROL ---
    // This is a direct file read. No update is triggered here; the document is
    // written by the QualityMemory vector pipeline when useStateDocument is
    // enabled in the discussion settings.
  },
  {
    "title": "Step 2: Respond with the state document as context",
    "type": "Standard",
    "endpointName": "Responder-Endpoint",
    "preset": "Responder-Endpoint",
    "returnToUser": true,
    "systemPrompt": "Use the following project status to answer questions about milestones and decisions.\n<current_state>\n{agent1Output}\n</current_state>",
    "prompt": "Answer the request and flag any gaps in the project records.\n{chat_user_prompt_last_one}"
  }
]
```
