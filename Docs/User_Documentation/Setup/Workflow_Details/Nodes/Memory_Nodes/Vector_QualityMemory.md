## The `QualityMemory` Node

This guide provides an overview of the `QualityMemory` node. It details the node's precise
execution logic, configuration, and best practices, establishing it as the cornerstone of the WilmerAI memory creation
system.

### Core Purpose

The **`QualityMemory`** node is the primary and **only recommended creator node** in the memory system. Its exclusive
function is to analyze the conversation history for new messages and, if certain thresholds are met, generate and save
new memories to persistent storage. It intelligently switches between creating classic file-based memories (`.json`)
and modern, searchable vector memories (`.db`) based on the discussion's configuration.

With a discussion ID, this node saves memories without returning the facts as node output. Put it before a search
to include newly saved facts in the current reply, or after the responder to defer the work.

-----

### Internal Execution Flow

The node's logic is a multi-step process orchestrated by an internal tool:

1. **Mode Detection**: The node first checks if a `discussionId` is present in the context.
    * **Stateful (Default)**: If a `discussionId` is present, it proceeds with the full memory creation flow.
    * **Stateless (Fallback)**: Without a discussion ID, the node runs `recentMemoryToolWorkflow` if configured.
      Otherwise, it skips generation.
2. **Configuration Check**: In stateful mode, it reads the discussion-specific settings file to determine the master
   memory strategy (vector vs. file-based).
3. **History Analysis**: It compares the current conversation history against a "last processed" marker to identify new,
   unprocessed messages.
4. **Threshold Evaluation**: It determines if enough new messages exist to warrant creating a new memory chunk, based on
   configured token counts or message counts.
5. **Memory Generation**: If the threshold is met, it generates the memory summary by either executing a dedicated
   sub-workflow or making a direct LLM call.
6. **Persistence**: The newly generated memory is saved to the appropriate storage (`.db` or `.json`), and the "last
   processed" marker is updated for the next run. On the vector path, if `vectorMemoryIndexTopics` is enabled in the
   discussion settings, the metadata's `topics` list is folded into the searchable index (the key_phrases column) as
   the memory is written, so keyword searches can match a memory by its conversation-level topic (e.g. the campaign,
   project, or event a fact belongs to) even when the memory text never restates it. Defaults to off, which indexes
   exactly what was indexed historically.
7. **Embedding Storage (Optional, vector path only)**: If `embeddingEndpointName` is set in the discussion
   settings, the newly stored memories are embedded and saved for semantic search, along with a small backfill
   batch of older un-embedded memories (`embeddingBackfillBatchSize`, default 20). Best-effort: a failed or
   unreachable embeddings endpoint is logged and skipped, and the memories remain fully searchable by keyword.
8. **Experimental State Document Update (Optional, vector path only)**: If `useStateDocument` is enabled in the discussion
   settings, `stateDocumentWorkflowName` selects the workflow that updates `state_document.md`. It receives
   up to 32 summaries from missed updates before the new facts. If the merge fails, the saved facts
   remain searchable. The merge can overwrite hand edits.
   Keep a separate copy before enabling [automatic replacement](../../Workflow_Nodes_Memories.md#the-state-document).

-----

### Vector Extraction Results

Have the extractor return a JSON object or an array of objects. Each fact needs a `title`, a nonblank
`summary`, and lists of `entities` and `key_phrases`. When there are no facts, return just `[]` without
commentary. A single JSON code block containing only `[]` also works. This lets the next chunk
proceed without saving a bookmark for the empty result.
The node may review that chunk again until a later chunk stores facts and advances the bookmark.
New automatic records keep those four fields and, when `vectorMemoryIndexTopics` is enabled,
the optional `topics` list. Extra fields and nested objects are discarded. Use strings for search terms.

The chunk stays pending if output is blank, unparseable, cut short or recognized as a copy of the source.
The same applies to a nonempty batch with no facts saved. Processing stops there for this pass so a
later chunk cannot advance past it.

-----

### Node Properties

| Property   | Type   | Required? | Description                        |
|:-----------|:-------|:----------|:-----------------------------------|
| **`type`** | String | Yes        | Must be exactly `"QualityMemory"`. |

**Note**: All functional configuration for this node (e.g., LLM endpoints, prompts, vector vs. file strategy) is
controlled externally in a discussion-specific settings file, not within the workflow node itself.

-----

### Workflow Strategy and Annotated Example

This example uses `Responder-Endpoint` from `_example_users` and puts `QualityMemory` after the responder.
The reply uses previously stored facts. Configure the endpoint and vector memory settings first.

Annotated JSON example. Remove comments before saving it as a configuration file.

```jsonc
{
  "nodes": [
    {
      "title": "Step 1: Search for relevant facts in memory",
      "type": "VectorMemorySearch",
      "input": "{chat_user_prompt_last_one}"
    },
    {
      "title": "Step 2: Respond to the user using the facts",
      "type": "Standard",
      "endpointName": "Responder-Endpoint",
      "preset": "Responder-Endpoint",
      "returnToUser": true,
      "prompt": "Relevant Information: {agent1Output}\n\nRespond to this request: {chat_user_prompt_last_one}"
    },
    {
      "title": "Step 3: Lock the workflow to allow background processing",
      "type": "WorkflowLock",
      "workflowLockId": "memory-generation-lock"
    },
    {
      "title": "Step 4: (In Background) Update memories with the latest turn",
      "type": "QualityMemory"
      // --- BEHAVIOR CONTROL ---
      // This node runs last and has no output. It analyzes the conversation
      // that just happened and writes a new memory chunk to the database
      // if enough new content exists.
    }
  ]
}
```
