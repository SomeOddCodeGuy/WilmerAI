# WilmerAI Memory System Reference

## Memory System

WilmerAI has a four-part memory system tied to a `discussionId` (conversation identifier). Without a `discussionId`,
memory nodes either fall back to stateless mode or return empty results.

**Providing a discussionId:** Include `[DiscussionId]my-unique-id[/DiscussionId]` anywhere in a user or system
message. WilmerAI strips the tag before processing. The ID links all memory files for that conversation.

### The Four Memory Stores

1. **Long-Term Memory File** (`memories.json`): Chronological summarized chunks of conversation. Each chunk covers
   a range of messages. Created by `QualityMemory` when enough new messages accumulate.

2. **Rolling Chat Summary** (`chat_summary.json`): A single continuously-updated high-level summary of the entire
   conversation. Updated by `FullChatSummary` or `chatSummarySummarizer`.

3. **Vector Memory Database** (`vector_memory.db` in the discussion folder). Without an API key, if this file is
   absent, Wilmer checks for a legacy `Public/<id>_vector_memory.db` under the project root and then
   the working directory. SQLite stays readable even with encryption enabled. The database holds structured memories
   (title, summary, entities). Query them via full-text keyword search (SQLite FTS5 with BM25 ranking), with optional
   embedding-based semantic/hybrid search via `searchMode`. Created by `QualityMemory` when `useVectorForQualityMemory`
   is enabled in the discussion's memory settings.

4. **State Document** (`state_document.md` in the discussion folder). **Experimental** automatic merges
   with `useStateDocument` can overwrite hand edits. Keep independent backups before use and retain
   the original profile and API key. An API key separates directories. Document encryption also requires
   `encryptUsingApiKey: true`. The first write creates no backup. A replacement reuses one
   `state_document.md.bak` containing the previous bytes, which may still be plaintext.

Check [the active file paths](../User_Documentation/Core_Features/Memories.md#maintenance-regenerating-memories)
before making backups. Wilmer checks each nested file first. Without an API key, an existing
`<id>_memories.json` or `<id>_chat_summary.json` still applies if its nested file is absent.

### Writer vs. Reader Nodes

- **Writers** create/update memories. They can involve LLM calls and run in workflow order.
- **Readers** retrieve memories. They are fast and used inline to inject context into prompts.

### Memory Configuration

Memory behavior is configured per-discussion in a settings file
(`_DiscussionId-MemoryFile-Workflow-Settings.json`) that specifies the endpoint, preset, chunk sizes, and whether to
use vector or file-based memory. See 6_Configuration_Reference.md for the full settings file schema.

### Running Multiple Memory Systems Together

Vector memories, file-based memories, rolling chat summary, and the ContextCompactor are all independent and
can run simultaneously:

- **`useVectorForQualityMemory: true`** makes `QualityMemory` write to vector DB. File-based memory still
  works via `FullChatSummary`, `RecentMemory`, or other update-capable nodes.
- **ContextCompactor** is completely separate from the memory system. It has its own settings file and
  summarizes raw conversation messages directly (not memory chunks). See 6_Configuration_Reference.md.
- **Rolling Chat Summary** is updated by `chatSummarySummarizer` or `FullChatSummary` from file-based
  memory chunks, independently of vector memory.

**Example: Read existing context and update file memory**

Use the `_example_users` endpoint and preset collection, an existing vector index and a discussion
ID. Configure the context compactor. In the memory settings, set `useVectorForQualityMemory` to
`false` and `condensationLockTimeoutSeconds` to a positive value, such as `1`.

```json
{
  "report_instructions": "Summarize the project status and distinguish past decisions from open questions.",
  "nodes": [
    {
      "title": "Search Vector Memory",
      "type": "VectorMemorySearch",
      "input": "{chat_user_prompt_last_one}",
      "limit": 5
    },
    {
      "title": "Get Chat Summary",
      "type": "GetCurrentSummaryFromFile"
    },
    {
      "title": "Compact Context",
      "type": "ContextCompactor"
    },
    {
      "title": "Extract Old Context",
      "type": "TagTextExtractor",
      "tagToExtractFrom": "{agent3Output}",
      "fieldToExtract": "context_compactor_old"
    },
    {
      "title": "Extract Oldest Context",
      "type": "TagTextExtractor",
      "tagToExtractFrom": "{agent3Output}",
      "fieldToExtract": "context_compactor_oldest"
    },
    {
      "title": "Respond to User",
      "type": "Standard",
      "is_responder": true,
      "endpointName": "Responder-Endpoint",
      "preset": "Responder-Endpoint",
      "systemPrompt": "{report_instructions}\n\nBroad conversation history:\n{agent2Output}\n\nOldest context:\n{agent5Output}\n\nRecent context:\n{agent4Output}\n\nRelevant memories:\n{agent1Output}",
      "prompt": "",
      "lastMessagesToSendInsteadOfPrompt": 10,
      "maxResponseSizeInTokens": 4000
    },
    {
      "title": "Update Memories",
      "type": "QualityMemory"
    }
  ]
}
```

Nodes 1 through 5 read vector memory, the chat summary and compacted context. Node 6 generates the reply.
Node 7 updates file memory under its own process-local lock. If the wait expires, the reply can
still finish. Send the history again on later turns so the next eligible update can catch up.
A busy `WorkflowLock` after the responder can stop a buffered reply before delivery. For vector
updates or writers in separate processes, serialize writes separately.

---

## Memory Nodes

### QualityMemory (Writer)

Analyzes recent conversation and generates new memory chunks at its position in the workflow.
Non-streaming requests wait for the workflow to finish, including nodes after the responder.

```json
{ "type": "QualityMemory" }
```

With `useVectorForQualityMemory: false`, the node prepares a file update. A blank or capped summary
or a mismatch between chunk and summary counts leaves the batch pending.

With `useVectorForQualityMemory: true`, return a JSON object or an array of objects with
`title`, `summary`, `entities` and `key_phrases`. Use a nonblank summary. Return exactly `[]` if
there are no facts. This allows later chunks to run without writing a separate bookmark for the
empty result. A later successful chunk can advance past it. A trailing empty result can be reviewed again.

New automatic vector records retain the four search fields. They also keep `topics` when
`vectorMemoryIndexTopics` is enabled. Extra fields and nested objects are discarded. Ask for summaries in the model's
own words. A detected copy of the conversation or source chunk leaves the file or vector update pending.
Blank, capped or unparseable output stops the pass, as does a nonempty batch with no stored facts.
The writer skips unusable entries and commits the accepted facts, index entries and bookmark
together. A failed insert leaves the chunk pending.
An optional state merge runs after the bookmark. If it fails or is cancelled, up to 32 recent missed facts can be
included on the next scheduled merge for the same discussion, profile and workflow.

### VectorMemorySearch (Reader)

Searches the vector memory database by keywords. Returns matched memories joined by `\n\n---\n\n`.

| Property | Type | Description |
|---|---|---|
| `input` | String | Keywords separated by semicolons (`;`). **[var]** |
| `limit` | Int | Max results. Default: 5. |
| `bm25Weights` | List | Optional five per-column BM25 weights (title, summary, entities, key_phrases, memory text). Suggested: `[3.0, 2.0, 2.0, 2.0, 0.5]`. |
| `useRecencyScoring` | Bool | Default false. Boosts newer memories via time decay. |
| `includeDates` | Bool | Default false. Prefixes results with creation date, e.g. `[2026-01-01]`. |
| `useEntityExpansion` | Bool | Default false. Entities from the metadata of the top results seed a second keyword pass, with roughly a third of the result slots reserved for memories only that pass found. Bridges facts connected by an entity the query could not name. Pure keyword/BM25; works in every `searchMode`, never requires embeddings. Expansion-only hits are appended after the base results. |
| `searchMode` | String | Default `"keyword"`. `"semantic"` = embedding similarity; `"hybrid"` = both merged via RRF. Both need `embeddingEndpointName`; both degrade to keyword if embeddings unavailable. |
| `semanticQuery` | String | Raw text to embed as the semantic query. **[var]** Defaults to keywords with `;` replaced by spaces. |
| `embeddingEndpointName` | String | Endpoints config with an embeddings ApiType (`openAIEmbeddings`/`ollamaEmbeddings`). |

### GetCurrentStateDocument (Reader)

Reads `state_document.md` without updating it. Include its output in a prompt when useful.
Generated summaries can be incomplete. The node returns `"No state document has been created yet"`
for an absent or blank document or a missing discussion ID. On a storage I/O error this node,
`GetCurrentSummaryFromFile` and `GetCurrentMemoryFromFile` return empty text. Check the console
before assuming a new file is needed.

```json
{ "type": "GetCurrentStateDocument" }
```

### RecentMemorySummarizerTool (Reader)

Retrieves the most recent memory chunks from the memory file. Fast, no search logic.

| Property | Type | Description |
|---|---|---|
| `maxSummaryChunksFromFile` | Int | Number of recent chunks to retrieve (stateful mode). |
| `maxTurnsToPull` | Int | Recent turns to pull (stateless fallback). |
| `customDelimiter` | String | Separator between chunks. Default: `"--ChunkBreak--"`. |
| `lookbackStart` | Int | Turns to skip from end before pulling. Default: 0. |

### GetCurrentSummaryFromFile (Reader)

Reads the rolling chat summary file directly. No updates, no checks. Extremely fast.

```json
{ "type": "GetCurrentSummaryFromFile" }
```

### GetCurrentMemoryFromFile (Reader)

Reads all memory chunks from the memory file, joined by a delimiter.

| Property | Type | Description |
|---|---|---|
| `customDelimiter` | String | Separator. Default: `"--ChunkBreak--"`. |

### FullChatSummary (Reader/Writer)

By default, updates memories and summary before returning the summary. Set `"isManualConfig": true` to skip updates
and just read (fast mode).

| Property | Type | Description |
|---|---|---|
| `isManualConfig` | Bool | If true, read-only. Default: false. |

### WriteCurrentSummaryToFileAndReturnIt (Writer)

Writes an explicitly provided summary and returns it. The bookmark advances to the latest memory.
Only use this writer for summaries that cover all available chunks.

| Property | Type | Description |
|---|---|---|
| `input` | String | The summary text to write. **[var]** Required. |

```json
{
  "title": "Save Updated Summary",
  "type": "WriteCurrentSummaryToFileAndReturnIt",
  "input": "{agent2Output}"
}
```

### chatSummarySummarizer (Writer)

Low-level node that generates an updated rolling summary from existing summary + new memory chunks. Uses two special
placeholders in its `systemPrompt` and `prompt` fields (both placeholders can appear in either field):
- `[CHAT_SUMMARY]`: replaced with the current rolling summary
- `[LATEST_MEMORIES]`: replaced with new memory chunks to integrate

The node inserts saved text literally and saves each completed batch itself.
Handled endpoint and storage failures, blank or capped results and detected source copies leave
unfinished work pending. The node returns
the latest available summary, `"There is not yet a summary file"` for a missing summary or empty text
if the initial summary read fails. If the summary cannot be read again before saving, the node
returns the last accepted summary. Run it before the streaming responder and use its result directly. A
separate writer could advance the bookmark past unfinished work.

| Property | Type | Description |
|---|---|---|
| `minMemoriesPerSummary` | Int | Minimum final batch size. Defaults to 3. |
| `loopIfMemoriesExceed` | Int | Batch size for processing. Default: 3. |
| `systemPrompt` | String | Summarization instructions. Can contain `[CHAT_SUMMARY]` and/or `[LATEST_MEMORIES]`. |
| `prompt` | String | Summarization prompt. Can contain `[CHAT_SUMMARY]` and/or `[LATEST_MEMORIES]`. |
| `endpointName` | String | LLM endpoint. **[limited var]** |
| `preset` | String | Generation preset. **[limited var]** |

### Legacy Nodes (not recommended for new workflows)

- **RecentMemory**: Combines memory creation + retrieval in one blocking step. Use `QualityMemory` + `RecentMemorySummarizerTool` instead.
- **ChatSummaryMemoryGatheringTool**: Gathers unsummarized memory chunks. Property: `maxTurnsToPull` (int).
- **ConversationMemory**: Runs a hardcoded internal memory workflow. Inflexible.

### Memory Condensation

Optional feature that consolidates older file-based memories into fewer, denser summaries. Configured in the discussion
memory settings file:

| Field | Description |
|---|---|
| `condenseMemories` | **Experimental.** Replaces older entries with a summary. Back up the [active memory file](../User_Documentation/Core_Features/Memories.md#maintenance-regenerating-memories) and tracker first. |
| `memoriesBeforeCondensation` | Int. How many new memories trigger a condensation pass. |
| `memoryCondensationBuffer` | Int. Most recent memories to keep granular (excluded from condensation). |
| `condenseMemoriesEndpointName` | Optional endpoint override. |
| `condenseMemoriesPreset` | Optional preset override. |
| `condenseMemoriesSystemPrompt` | Custom system prompt for condensation LLM. |
| `condenseMemoriesPrompt` | Custom prompt. Placeholders: `[MemoriesToCondense]`, `[Memories_Before_Memories_to_Condense]`. |
| `condensationLockTimeoutSeconds` | Float. Wait up to 600 seconds by default before skipping a busy file memory check. The process-local lock covers bookmark selection, generation and condensation for one discussion and API key namespace. Zero or a negative value allows an indefinite wait. |
