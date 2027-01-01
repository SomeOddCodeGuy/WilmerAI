### **Developer Guide: WilmerAI Memory System**

This guide provides a deep dive into the architecture and implementation of the conversational memory features within
WilmerAI, covering the workflow-based memory generation system, the vector search implementation, and the complete data
schemas.

-----

## 1\. Core Concepts & Architecture

WilmerAI's memory system is a multi-layered feature set implemented through specialized nodes within the
workflow engine. This design allows for different types of memory operations (creation, retrieval, and summarization) to
be strategically placed within workflows.

#### **Key Architectural Principles:**

* **Activation via `discussionId`**: All persistent, stateful memory features are tied to a `discussionId`. Its presence
  activates persistent storage mechanisms; its absence causes memory nodes to fall back to stateless, in-memory
  operations using the current chat history.

* **Separation of Concerns: Creators vs. Retrievers**: The system is fundamentally split into two categories of
  operations, handled by distinct services:

    * **Memory Creation (Write)**: These are computationally expensive processes that analyze conversation history,
      generate new summarized memories, and write them to persistent storage. This is the exclusive responsibility of
      the **`SlowButQualityRAGTool`**. This tool can generate memories either by executing a full sub-workflow for
      complex logic or by making a direct LLM call.
    * **Memory Retrieval (Read)**: These are inexpensive, fast operations that read from storage or the current chat
      history to provide context for an LLM. This is the primary responsibility of the **`MemoryService`**.

* **Node-Based Implementation**: Each memory operation is defined as a specific `node_type` in a workflow's JSON
  configuration. This gives developers explicit control over when to perform expensive write operations versus cheap
  read operations.

* **Centralized Routing and Registration**:

    * The **`MemoryNodeHandler`** acts as a central router, directing requests for different memory `node_type`s to the
      appropriate service (`MemoryService` or `SlowButQualityRAGTool`).
    * The **`WorkflowManager`** acts as the system registrar where new memory `node_type`s must be mapped to the
      `MemoryNodeHandler`.

* **Persistent Storage**: When a `discussionId` is active, the system maintains state in a user-specific directory using
  a set of discussion-specific files. When an API key is present on the request, these files are stored under a
  hash-based subdirectory. Supported files are encrypted at rest only when `encryptUsingApiKey` is enabled (see
  `Encryption.md` for details). The file path functions in
  `config_utils.py` and the I/O functions in `file_utils.py` accept optional `api_key_hash` and `encryption_key`
  parameters respectively to support this:

    New files for a given `discussionId` normally share a folder returned by
    `config_utils.get_discussion_folder_path(discussion_id, api_key_hash=...)`. Resolution order for that folder is CLI
    `--DiscussionDirectory` > `discussionDirectory` user config > `{get_root_public_directory()}/DiscussionIds/`. The
    public root resolves to `--PublicDirectory` when set, otherwise `{project_root}/Public/`. If the selected
    folder is absent, Wilmer can reuse an existing folder with the same key scope under
    `{project_root}/Public/DiscussionIds/`. For unkeyed discussions, an existing flat
    `{discussion_id}_{file_name}.json` beside that discussion folder takes precedence when the nested
    file is missing. Wilmer uses these legacy files in place. For vector databases,
    `vector_db_utils` prefers the discussion's `vector_memory.db`. Only when that file is absent and
    `api_key_hash is None` does it check for an existing `Public/{discussion_id}_vector_memory.db`
    under the project root, then the working directory. If storage access prevents the database
    lookup from establishing which file to use, the connection is unavailable for that attempt.

    Operator-authored workflow state should use `{Discussion_Directory}` as its base path. The variable delegates to
    the same `get_discussion_folder_path()` call, including the request's API-key scope, and fails closed when no
    discussion ID exists. A path built from only `{Discussion_Id}` does not inherit the API-key scope.

    1. **Memory File (`memories.json`)**: Stores discrete, summarized chunks of the conversation for file-based
       memory. Each chunk carries a hash of its last source message. Condensation can replace older chunks.
    2. **Chat Summary File (`chat_summary.json`)**: Stores a single, continuously updated "rolling summary" of the
       entire conversation. It's linked via a hash to the last memory chunk from the memory file that it incorporated.
    3. **Vector Memory Database (`vector_memory.db`)**: A **discussion-specific SQLite database** created on-demand
       for each `discussionId` and co-located with the other discussion files inside the discussion folder. Note:
       SQLite databases are **not** encrypted by the per-user encryption feature. It uses the FTS5 extension for
       weighted, full-text search across two main tables:
        * **`memories` table**: Stores the generated summary in `memory_text` and structured fields in
          `metadata_json`. A model can include sensitive details in either.
        * **`memories_fts` table**: A virtual table that indexes the metadata for fast searching. The indexed columns
          are `title`, `summary`, `entities`, `key_phrases`, and the original `memory_text`. Search relevance is
          determined by the **`bm25`** ranking function. When `vectorMemoryIndexTopics` is enabled in the discussion
          settings, `store_vector_chunk(..., index_topics=True)` folds the metadata's `topics` list into the
          `key_phrases` column at write time (no schema change; the stored `metadata_json` is untouched). Off by
          default, preserving the historical index contents exactly.
        * **`memory_embeddings` table**: An optional, purely additive store of float32 embedding vectors keyed by
          `(memory_id, model)`, powering semantic/hybrid search. See Section 7 for the full design.
        * **Recency Scoring**: The database connection is initialized with a custom SQL function, `recency_score`,
          which calculates a time-decay boost for memories. The default search query uses only `bm25` ranking, but
          `search_memories_by_keyword` accepts opt-in ranking options surfaced on the `VectorMemorySearch` node:
          `bm25_weights` (five per-column weights) and `use_recency` (multiplies the rank by
          `recency_score(date_added)`; BM25 scores are negative, so a boost > 1 ranks newer matches higher under
          `ORDER BY ... ASC`). `MemoryService.search_vector_memories` additionally supports `include_dates`, which
          prefixes each result with its `date_added` date so the consuming LLM can arbitrate stale facts. All three
          default to off to preserve historical ranking for existing configurations.
    4. **Vector Memory Tracker (`vector_memory_hash_log` table)**: Located inside `vector_memory.db`, this table
       records progress by source message hash. The next pass checks up to ten recent bookmarks, newest first.
       If none still matches, it considers all eligible messages again.
    5. **State Document (`state_document.md`)**: An optional Markdown snapshot read by
       `GetCurrentStateDocument`. The vector pipeline can replace this file automatically
       (Experimental, see Section 6). The path resolves via
       `config_utils.get_discussion_state_document_file_path(discussion_id, api_key_hash=...)`.

-----

## 2\. Anatomy of Memory Node Types

Understanding the creator/retriever pattern clarifies the role of each node type.

#### **Memory Creation & Persistence (Write)**

These nodes perform the "heavy lifting" of creating and saving memories. They are powered by
**`SlowButQualityRAGTool`**.

* **`QualityMemory`**: This is the primary **memory creator** node. It's designed to be run periodically in a workflow
  to keep persistent memory up-to-date.
    * **Process Flow**:
        1. The node triggers `SlowButQualityRAGTool.handle_discussion_id_flow`.
        2. The tool checks if new memories are needed by comparing the current conversation history against the last
           processed point.
        3. It checks the `useVectorForQualityMemory` flag from the config to determine its
           behavior: if `true`, it generates **vector memories**; if `false`, it generates **file-based memories**. This
           flag controls the behavior of the `QualityMemory` node specifically. Other nodes (like `RecentMemory`) can
           trigger the creation of file-based memories independently of this flag's value.
        4. For the chosen memory type, the tool generates memories using one of two methods, based on its configuration:
            * **A) Workflow-Based Generation (Recommended)**: If the config specifies a `fileMemoryWorkflowName` or
              `vectorMemoryWorkflowName`, the tool executes that sub-workflow.
                * **File-Based Workflow**: Passes the raw text chunk, recent memories, full memories, and the current
                  chat summary as `scoped_inputs`. Return a single nonblank summary for each chunk.
                * **Vector-Based Workflow**: Passes only the raw text chunk as a `scoped_input`. The workflow's final
                  output **must be a JSON string representing a single object or an array of objects**.
            * **B) Direct LLM Call**: With no workflow name, file memory uses the configured prompts.
              Vector memory uses a built-in extraction prompt.
        5. After a vector chunk's bookmark commits, optional embedding and state document updates can run.

#### Generated memory checks

`memory_source_utils` compares automatic file and vector proposals against the selected chunk
and the available conversation. It also checks rolling summaries, condensation and state updates
against conversation text. The comparison runs in memory before publication. It recognizes
plain text, common speaker labels and JSON message lists, normalizing whitespace and escaped
braces. Checks include JSON lists after a heading and sequences split across vector titles.
A single line must match a whole generated field. A complete sequence of turns can also
match within a longer result. Partial quotations, paraphrases and other formats can still contain
private details. The comparison does not change explicit file saves or rewrite existing data.

Treat file and vector bookmarks and `ConversationChunkProcessor` cursors as opaque strings.
They can include a context hash to distinguish repeated boundaries. Wilmer still reads plain
hashes, but identical turns can make old progress ambiguous. Older versions cannot match the
added context after a downgrade.

#### Vector progress

`generate_and_store_vector_memories()` processes chunks in order. Return exactly `[]` for a review
with no new facts. Surrounding whitespace or one complete JSON code block is allowed.
Empty tool results without a call ID or an image stay in prompt history but do not count toward
automatic memory chunks. An empty array writes no bookmark of its own. A later
chunk can still succeed and advance the bookmark past it. A trailing no-change chunk may be reviewed again.

A blank or capped reply, a parse failure or a chunk with no stored record stops the pass at that chunk.
For a nonempty batch, entries need `title`, `summary`, `entities` and `key_phrases` and a nonblank
summary string. The writer skips unusable entries. New automatic records keep only these four
fields plus `topics` when `vectorMemoryIndexTopics` is enabled. The title must be text. Search terms
can be strings or lists of strings. Nested objects are discarded. A detected source echo in the
retained fields leaves the entire chunk pending. With at least one accepted entry,
`vector_db_utils.store_vector_chunk()` commits the accepted facts, their full-text index entries
and the bookmark in one SQLite transaction. A failed insert rolls back that chunk and stops the
pass. Earlier committed chunks remain searchable. If the progress history cannot be read,
generation defers instead of treating the database as new.

#### Rolling chat summary

`chatSummarySummarizer` uses `[CHAT_SUMMARY]` and `[LATEST_MEMORIES]` in the prompt templates.
The node inserts saved text literally. Braces and placeholder names in that text are data.
The summary text and bookmark come from one read. Each accepted batch advances to its last
source hash. With neither placeholder, pending memories trigger one call using the configured
prompts. The node does not insert memory text automatically. An accepted result advances the
bookmark to the last pending memory.
Before saving, it checks the previous summary under a process-local lock. A competing save
discards the stale draft and stops the batch loop. Generation runs outside this lock.

On `OSError`, `InvalidLlmResponseError`, blank or capped output or a recognized source copy,
the node stops and returns the last available summary. A missing summary yields
`There is not yet a summary file`. An initial summary read error yields empty text.
If the summary cannot be read again before saving, the node returns the last accepted summary.
A separate `WriteCurrentSummaryToFileAndReturnIt` advances to the latest memory,
so chaining that writer could skip unfinished batches.

#### **Memory Retrieval (Read)**

These nodes perform fast, inexpensive "read" operations and are powered by **`MemoryService`**.

* **`RecentMemory` & `RecentMemorySummarizerTool`**: The primary **file-based memory retriever**.

    * **With `discussionId` (Stateful)**: Calls `MemoryService.get_recent_memories`, which reads the last `N` memory
      chunks from `<id>_memories.json`.
    * **Without `discussionId` (Stateless)**: Falls back to an in-memory operation, grabbing the last `N` turns from the
      current `messages` list.

* **`VectorMemorySearch`**: The primary **RAG search node**.

    * **Purpose**: Performs a relevance-ranked, keyword-based search against the discussion-specific vector memory
      database.
    * **Process Flow**: This node takes a string of keywords. The keywords **must be separated by semicolons (`;`)**.
      The `MemoryService` calls `vector_db_utils.search_memories_by_keyword`.
    * **Keyword Handling**: Internally, this process handles several edge cases:
        * **Sanitization**: Each keyword is passed through the `_sanitize_fts5_term` function, which wraps it in double
          quotes (`"`) to handle multi-word phrases and prevent FTS5 syntax errors.
        * **Query Construction**: The sanitized terms are combined into a `MATCH` query using **`OR` logic**.
        * **Limits**: The system truncates the keyword list to a maximum of `60` (`MAX_KEYWORDS_FOR_SEARCH`) to avoid
          exceeding SQLite's expression depth limit.
        * **Ranking**: The final results are ranked by relevance using the `bm25` algorithm.
    * **Entity Expansion (opt-in)**: When the node sets `useEntityExpansion`, `MemoryService._expand_with_entity_pass`
      runs after the base search (in any `searchMode`): entities from the `metadata_json` of the top
      `ENTITY_EXPANSION_SEED_ROWS` (10) results are deduplicated case-insensitively against the query terms and
      become the query for a second `search_memories_by_keyword` pass (capped at `MAX_KEYWORDS_FOR_SEARCH`) with the
      same ranking options. The second pass deliberately does NOT repeat the original terms: re-including them lets
      every seed row re-match on its own entities and crowd true bridge hits out of the ranking. Hits the base search
      did not return get a reserved share of the final slots (`min(max(1, limit // 3), novel_count, limit - 1)`, so
      expansion can never evict the strongest direct match), appended
      after the base results, because a memory reachable only through a bridge entity would otherwise be outranked by
      direct matches. No embeddings are involved; the pass degrades to a no-op when nothing new is harvested or found.

* **`FullChatSummary`**: Retrieves the holistic, rolling summary of the conversation from `chat_summary.json` or its legacy flat file.

* **`GetCurrentStateDocument`**: Retrieves the full text of the discussion's state document via
  `MemoryService.get_current_state_document`. A pure read with no update logic; returns
  `"No state document has been created yet"` when the file is missing, empty, or no `discussionId` is active.

On a storage `OSError`, `GetCurrentStateDocument`, `GetCurrentSummaryFromFile` and
`GetCurrentMemoryFromFile` report the access problem on the console and return empty text.
Their usual missing-data messages still apply when no data exists.

-----

## 3\. Critical Files for Development

To modify or extend the memory system, you will primarily work with these nine files:

1. **`Middleware/workflows/tools/slow_but_quality_rag_tool.py`**: The heart of **memory creation**. Modify this file to
   change how memories are generated, including the logic for choosing between vector/file and workflow/LLM-call
   methods.
2. **`Middleware/services/memory_service.py`**: The core of **memory retrieval**. Modify this file to change how
   memories are read from `.json` files or retrieved from the vector database.
3. **`Middleware/utilities/vector_db_utils.py`**: The **database abstraction layer**. This contains all logic for
   interacting with the discussion-specific SQLite databases, including table creation, data insertion, FTS5 search
   query construction, and term sanitization.
4. **`Middleware/workflows/handlers/impl/memory_node_handler.py`**: The **central router**. You must update this file's
   `handle` method to route any new `node_type` you create to the correct service or tool.
5. **`Middleware/workflows/managers/workflow_manager.py`**: The **system registrar**. You must register your new
   `node_type` in the `node_handlers` dictionary within this manager's constructor. This manager is also responsible for
   executing the memory generation sub-workflows.
6. **`Middleware/services/embedding_service.py`**: The **embedding tier's service layer**. `EmbeddingService` resolves
   an embeddings endpoint config (an ordinary `Endpoints/` file whose ApiType `type` is one of the embeddings types),
   validates it, and provides batch embedding; presets and prompt templates do not apply to embeddings.
7. **`Middleware/utilities/vector_math_utils.py`**: The **vector math layer**. Stdlib-only float32 blob
   serialization/deserialization and brute-force cosine similarity used by the semantic search path (no numeric
   library dependency).
8. **`Middleware/llmapis/handlers/impl/embedding_api_handler.py`**: The **embedding transport**. `EmbeddingApiHandler`
   builds on `BaseApiTransport` to POST to the configured embeddings endpoint (`openAIEmbeddings` or
   `ollamaEmbeddings`) and parse the vectors from the response.
9. **`Scripts/backfill_embeddings.py`**: The **standalone bulk backfill script**. Embeds an existing database's
   backlog of un-embedded memories in one pass, taking the DB path and endpoint directly on the command line; the
   normal write path only backfills `embeddingBackfillBatchSize` memories per cycle.

-----

## 4\. Memory Generation Triggering Logic

This section details the internal logic that determines when new file-based memories are generated. Understanding this
is essential for debugging memory timing issues.

### Key Configuration Fields

The triggering logic is governed by four fields in the discussion ID workflow configuration file:

* **`chunkEstimatedTokenSize`** (default: 1000): The estimated token count threshold. When the accumulated new messages
  reach or exceed this many tokens, memory generation triggers.
* **`maxMessagesBetweenChunks`** (default: 5): The message count threshold. When this many new messages have
  accumulated, memory generation triggers. This threshold only applies when the memory file exists on disk
  (standard mode). It is disabled when the file does not exist (consolidation mode).
* **`maxResponseSizeInTokens`** (default: 400): The maximum number of tokens in the LLM's summarization response.
* **`lookbackStartTurn`** (default: 3): The number of most recent conversation turns to exclude from memory processing.
  This prevents recent, potentially incomplete exchanges (such as frontend command messages) from being included in
  memories.

### Triggering Modes

The system operates in two modes depending on whether the memory file exists on disk:

#### Standard Mode (Memory File Exists)

Both thresholds are active. Memory generation triggers when **either** threshold is reached first:

* `estimated_tokens >= chunkEstimatedTokenSize`, OR
* `message_count >= maxMessagesBetweenChunks`

This "whichever comes first" logic allows the system to generate memories based on either volume (tokens) or frequency
(messages), depending on which condition is met first.

The memory file does not need to contain any chunks for standard mode to apply; it just needs to exist on disk. In a
new conversation, the file is created (as an empty `[]`) on the first check (around message 3, after the early return
for conversations with fewer than 3 messages). From that point on, standard mode applies and both thresholds are active.

#### Consolidation Mode (Memory File Does Not Exist)

Only the token threshold applies on a check that starts without a memory file. This includes a first
check for a new discussion.

### Implementation Details

`SlowButQualityRAGTool.handle_discussion_id_flow()` acquires the process-local lock for the discussion
and API key namespace before checking the file. It holds the lock through generation, saving and
condensation. A waiting request therefore checks the latest saved bookmarks. If the wait exceeds
`condensationLockTimeoutSeconds` (default 600 seconds), it skips this check. Zero or a negative value
allows an indefinite wait. Invalid values and waits above the platform limit use the default.
Direct calls to `condense_memories()` skip a busy lock without waiting.

1. **File existence check**: Before reading, the system checks `os.path.exists(filepath)` to determine whether the
   memory file exists on disk. This check must happen before `read_chunks_with_hashes()`, which creates the file as an
   empty `[]` if it does not exist (see "File Creation Side-Effect" below).
2. **New message detection**: The method uses hash-based tracking (`find_last_matching_hash_message`) to identify
   messages that have been added since the last memory generation run. Only unprocessed messages are considered. If the
   file has no chunks (new chat or freshly created file), all messages minus the lookback are treated as new.
   A zero lookback includes the latest message.
3. **Token estimation**: The content of all new messages is joined and passed through `rough_estimate_token_length()` to
   get an approximate token count. This function intentionally overestimates by using the higher of a word-based estimate
   (1.35 tokens/word) and a character-based estimate (3.5 chars/token), then applying a `safety_margin` multiplier
   (default 1.10). See `text_utils.py` for details.
4. **Trigger evaluation**: The two boolean conditions are evaluated. `trigger_by_messages` is gated on `file_exists`
   (from step 1). Diagnostic logging reports the exact counts, thresholds, and which trigger(s) fired (or why none did).
5. **Batch validation**: File memory generation requires one complete summary per chunk. A count
   mismatch, a failed generation or a blank or capped reply leaves the batch pending when the source
   is supplied again on a qualifying turn.
   The tool skips bookmark updates, tracker seeding and condensation for that batch.

For direct file prompts, rolling summaries and condensation, `fill_memory_prompt()` fills the
bracketed placeholders in one pass and escapes braces in inserted data before workflow formatting.
Direct file prompts and condensation also accept `[TextChunk]` inside workflow and user-wide variables.
An `OSError` or `InvalidLlmResponseError` during a `QualityMemory` update defers that work and
allows an independent responder to run. Cancellation still propagates. Memory extraction
keeps the output-limit marker through joins of chunk summaries and direct variable substitutions.
Custom code and Jinja filters can lose it.

### Memory inside a ConversationChunkProcessor

`ChunkProgress` tracks a synchronous child and its nested workflows. If memory generation must
defer while the group is safe to repeat, the processor stops that child and leaves the group cursor
unchanged. The next request needs the source messages again. Once a node with independent effects
has started, the processor can advance despite a missed memory update. Put `QualityMemory`
before those actions and keep extraction workflows free of side effects.
See [chunk processing](../../User_Documentation/Setup/Workflow_Details/Nodes/ConversationChunkProcessor.md).

### File Creation Side-Effect

The `read_chunks_with_hashes()` function calls `ensure_json_file_exists()`, which creates the memory file as an empty
JSON array (`[]`) if it does not exist on disk. This is why the `file_exists` check must happen before that call;
otherwise the file would always appear to exist. The side-effect is intentional: it means that on the first memory
check of a new conversation (around message 3), the file is created, and from message 4 onward the system operates in
standard mode with both thresholds active.

-----

## 5\. Memory Condensation

**Experimental.** Condensation replaces older file-based memories with an LLM summary. Bugs or
inaccurate summaries can lose details. Back up the memory file and condensation tracker before use.

### How It Works

Condensation runs automatically after `process_new_memory_chunks()` writes new file-based memories, provided the
feature is enabled in the discussion ID workflow configuration. The process:

1. The writer calls `_condense_memories_already_locked()` under the discussion lock.
2. The method reads all memories from `memories.json`.
3. It reads `condensation_tracker.json` to find `lastCondensationHash`.
4. Memories after that hash are considered "new since last condensation" (or all memories if no tracker exists).
5. If `count(new_memories) >= memoriesBeforeCondensation + memoryCondensationBuffer`, the oldest
   `memoriesBeforeCondensation` memories from the new batch are condensed.
6. The memory text blocks are joined with `\n--------------\n` and substituted into the `[MemoriesToCondense]`
   placeholder in the condensation prompt. The 3 memories immediately before the condensed batch are substituted
   into the `[Memories_Before_Memories_to_Condense]` placeholder to provide narrative context.
7. An LLM call produces a single condensed summary.
8. The condensed batch is replaced with a single memory entry (using the hash of the last memory in the batch).
9. The memory file is rewritten and the tracker is updated with the new hash.

### Configuration Fields

These fields are added to the `_DiscussionId-MemoryFile-Workflow-Settings.json` file:

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `condenseMemories` | bool | `false` | Master toggle for the feature. |
| `memoriesBeforeCondensation` | int | (required if enabled) | N: how many new memories trigger a condensation pass. |
| `memoryCondensationBuffer` | int | `0` | X: number of most recent memories excluded from condensation. |
| `condenseMemoriesSystemPrompt` | str | built-in default | System prompt for the condensation LLM call. |
| `condenseMemoriesPrompt` | str | built-in default | User prompt; supports `[MemoriesToCondense]` and `[Memories_Before_Memories_to_Condense]` placeholders. |
| `condenseMemoriesEndpointName` | str | falls back to `endpointName` | Optional endpoint override for condensation. |
| `condenseMemoriesPreset` | str | falls back to `preset` | Optional preset override for condensation. |
| `condenseMemoriesMaxResponseSizeInTokens` | int | falls back to `maxResponseSizeInTokens` | Optional max token override. |

### Tracking Mechanism

State is tracked in a separate file (`condensation_tracker.json`) containing
`{"lastCondensationHash": "..."}`. This file is kept separate from the memory file to preserve the existing
`[{text_block, hash}]` schema. The relevant utility functions are:

* `config_utils.get_discussion_condensation_tracker_file_path(discussion_id)`: returns the tracker file path.
* `file_utils.read_condensation_tracker(filepath)`: reads the tracker dict (or empty dict if missing).
* `file_utils.write_condensation_tracker(filepath, data)`: writes the tracker dict, creating directories as needed.

### Edge Cases

* **No tracker file**: All memories are treated as new (first condensation).
* **Stale tracker hash**: If the hash from the tracker is not found in the memory file, all memories are treated as new
  and a warning is logged. This can happen if the memory file was manually edited or regenerated.
* **Not enough memories**: If `new_count < N + X`, condensation is skipped silently.
* **Blank or capped generation**: The handler skips replacement and retains the original entries.
* **Missing chat summary hash**: When `find_how_many_new_memories_since_last_summary()` returns
  `-1`, the summary node considers all available memory chunks again.
* **Vector memory path**: Condensation only applies to file-based memories, not vector memories.

### Implementation Location

Both the file writer and `SlowButQualityRAGTool.condense_memories()` use `_condense_memories_locked()`.

-----

## 6\. The State Document

**Experimental automatic replacement.** Bugs or inaccurate merges can overwrite hand edits.
Keep independent copies before enabling this feature. An API key selects a separate discussion
directory. State document writes are encrypted only with both the key and `encryptUsingApiKey: true`.
Retain the exact key and profile for encrypted files.

### Update Flow

After a chunk commits, `SlowButQualityRAGTool._merge_stored_facts()` supplies pending and new facts
to `_update_state_document()`. A failed merge leaves the vector bookmark in place. Even on handled
cancellation during embedding or merging, Wilmer tries to keep the latest 32 missed memory IDs
in `pending_state_facts` in the same database. A scope hash groups them by discussion, profile
and merge workflow. The next scheduled merge reads their summaries in
order before the new facts. After saving, Wilmer clears only the pending IDs supplied to that merge.
The file and SQLite updates are separate. Concurrent merges, interruptions or storage failures
can cause omissions or repeats.

1. The current document is read via `file_utils.read_plain_text_file()` (empty string if missing).
2. The sub-workflow named by `stateDocumentWorkflowName` runs with two `scoped_inputs`:
    * `{agent1Input}`: Pending and new summaries, formatted as a bullet list.
    * `{agent2Input}`: The current state document text.
3. The workflow's final output replaces the document, subject to the safety guards below.
4. The write goes through `file_utils.write_plain_text_file()`: atomic (temp file + rename), with the previous
   version copied to `state_document.md.bak` first if the document exists. If the backup copy fails, the write is aborted.

### Safety Guards

Because an LLM performs the merge, the save path defends the existing document:

* **Blank or capped output and detected source copies**: The writer keeps the existing document.
* **Shrink guard**: If the output is smaller than `stateDocumentMinRetentionRatio` (default `0.5`) times the
  current document's length, it is rejected. The guard only activates once the document exceeds
  `STATE_DOCUMENT_SHRINK_GUARD_FLOOR_CHARS` (500), so small early documents can settle freely. A ratio of `0`
  disables the guard.
* **Backup**: The initial write creates no backup. Each replacement reuses one `state_document.md.bak`
  containing the previous bytes, which may still be plaintext after enabling encryption.

### Configuration Fields

These fields live in the discussion ID workflow settings file, alongside the vector memory fields:

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `useStateDocument` | bool | `false` | Master toggle. Only effective on the vector memory path. |
| `stateDocumentWorkflowName` | str | (required if enabled) | Sub-workflow that merges new facts into the document. |
| `stateDocumentMinRetentionRatio` | float | `0.5` | Minimum output/current length ratio accepted by the shrink guard. |

### Design Notes

* The merge workflow's prompts define the document's sections. A project workflow might track current
  milestones, dependencies and open questions.
* The feature is incremental-only: enabling it on an existing discussion does **not** trigger any reprocessing of
  historical memories. The document builds from the next conversation exchange onward, and users can seed it by
  hand-writing the Markdown file only when unencrypted and updates are stopped.
* Static configuration files read from shared paths do not inherit API-key or discussion isolation. Every
  request selecting that configuration can read the same data. Keep client-specific information under
  `{Discussion_Directory}` or in the state document.

-----

## 7\. Embedding-Based Semantic Search

Optional semantic retrieval over the vector memory database, built with zero new dependencies: embeddings come from
whatever backend the user already runs (via an embeddings endpoint), storage is an additive SQLite table, and
similarity is brute-force cosine in the standard library.

### Components

* **`Middleware/llmapis/handlers/impl/embedding_api_handler.py`** (`EmbeddingApiHandler`): transport-level handler
  extending `BaseApiTransport` (a deliberate sibling of `LlmApiHandler`, which carries streaming/sampler machinery
  that does not apply). Supports two ApiType `type` values, declared in `constants.EMBEDDING_API_TYPES`:
  `openAIEmbeddings` (POST `{base}/v1/embeddings`) and `ollamaEmbeddings` (POST `{base}/api/embed`).
* **`Middleware/services/embedding_service.py`** (`EmbeddingService`): resolves an Endpoints config + ApiType into a
  handler; rejects non-embeddings ApiTypes. Conversely, `LlmApiService.__init__` rejects embeddings ApiTypes before
  preset resolution, so a misconfigured node fails with a clear message in either direction.
* **`Middleware/utilities/vector_math_utils.py`**: float32 blob serialization, cosine similarity (via
  `math.sumprod` when available, pure-Python fallback), `rank_by_cosine`, and `reciprocal_rank_fusion` (RRF, k=60).
* **`memory_embeddings` table** (in `vector_memory.db`): `(memory_id, model, dim, vector BLOB)` with
  `PRIMARY KEY (memory_id, model)`. Created by `initialize_vector_db` via `CREATE TABLE IF NOT EXISTS`, so
  pre-embedding databases gain it on next open. The composite key lets vectors from multiple models coexist:
  same-model writes replace, other models' rows are untouched, and search filters to the active endpoint's model.
  Cross-model cosine comparison is meaningless noise; the per-model filter is what prevents a model switch from
  silently poisoning search. Embeddings are derived data, always recomputable from `memories.memory_text`.

### Write Path

`SlowButQualityRAGTool._store_embeddings_for_new_memories()` runs per chunk, after the hash log (same rationale as
the state document: a failure must not cause re-extraction), when `embeddingEndpointName` is set in the discussion
settings. It embeds the chunk's new memories plus up to `embeddingBackfillBatchSize` (default 20) older un-embedded
memories per processed chunk (a single memory pass may process several chunks); this is the lazy backfill that heals
existing databases without a bulk job. Embedding errors are logged, and memories without
embeddings remain searchable via BM25. Cancellation propagates through both the embedding and state update steps. The standalone
`Scripts/backfill_embeddings.py` script performs the same backfill in bulk against a database file directly,
with no Wilmer config resolution.

### Search Path

`MemoryService.search_vector_memories` accepts `search_mode` ("keyword" | "semantic" | "hybrid"), `semantic_query`,
and `embedding_endpoint_name`, surfaced on the `VectorMemorySearch` node as `searchMode`, `semanticQuery`, and
`embeddingEndpointName`. Semantic mode embeds the query text, loads all stored blobs for the endpoint's model, ranks
by cosine, and fetches the top rows. Hybrid mode merges the keyword and semantic rankings with RRF (no score
normalization needed between BM25 and cosine). Every failure path degrades to keyword search rather than raising:
missing endpoint name, endpoint unreachable, no stored embeddings yet. The separate `use_entity_expansion` option
(node property `useEntityExpansion`, see Section 2) runs after whichever mode produced the base results and is pure
keyword search; it works with no embeddings endpoint at all.

-----

## 8\. How to Add a New Memory Feature

The system is designed for extension. Below are two common scenarios.

#### **Example A: Creating a New Memory *Retriever***

**Scenario**: Create a new retriever node called `FirstFiveMemories` that always gets the *first* five memories of a
conversation to provide context on its origin.

1. **Implement the Logic (in the Retriever)**: Open `Middleware/services/memory_service.py` and add the new method.

   ```python
   # In MemoryService class
   def get_first_five_memories(self, discussion_id: str, encryption_key=None, api_key_hash=None) -> str:
       filepath = get_discussion_memory_file_path(discussion_id, api_key_hash=api_key_hash)
       hashed_chunks = read_chunks_with_hashes(filepath, encryption_key=encryption_key)
       if not hashed_chunks:
           return "No memories have been generated yet"

       chunks = extract_text_blocks_from_hashed_chunks(hashed_chunks)
       return '--ChunkBreak--'.join(chunks[:5])
   ```

2. **Create and Route the Node Type (in the Router)**: Open `Middleware/workflows/handlers/impl/memory_node_handler.py`
   and add the new type to the `handle` method's router logic.

   ```python
   # In MemoryNodeHandler.handle()
   # ...
   elif node_type == "FirstFiveMemories":
       return self.memory_service.get_first_five_memories(
           context.discussion_id, encryption_key=context.encryption_key, api_key_hash=context.api_key_hash)
   # ...
   ```

3. **Register the Node Type (in the Registrar)**: Open `Middleware/workflows/managers/workflow_manager.py` and add the
   new `node_type` to the `node_handlers` dictionary in the constructor. Also add its exact name to
   `VALID_NODE_TYPES` in `Middleware/common/constants.py`, which validates workflow configurations.

   ```python
   # In WorkflowManager.__init__()
   self.node_handlers = {
       # ...
       "FirstFiveMemories": memory_node_handler,
       # ...
   }
   ```

#### **Example B: Using a Workflow for Memory *Creation***

**Scenario**: Use a multi-step workflow to generate higher-quality vector-based memories. The first step will identify
key topics, and the second step will write a structured JSON memory object for each topic.

1. **Configure the Memory System**: In your discussion ID config file, set `useVectorForQualityMemory` to `true` and
   specify the name of the workflow to run.

   ```json
   {
     "useVectorForQualityMemory": true,
     "vectorMemoryWorkflowName": "my-vector-memory-workflow",
     "fileMemoryWorkflowName": "my-file-memory-workflow"
   }
   ```

2. **Understand the Injected Context**: The system automatically passes context into your workflow as `scoped_inputs`,
   which are then available in the workflow prompts as `{agent1Input}`, `{agent2Input}`, etc. The order is critical.

    * For a **file-based** memory workflow:
        * `{agent1Input}`: The raw text chunk to be summarized.
        * `{agent2Input}`: The most recent memory chunks.
        * `{agent3Input}`: The full history of all memory chunks.
        * `{agent4Input}`: The current rolling chat summary.
    * For a **vector-based** memory workflow:
        * `{agent1Input}`: The raw text chunk to be processed.

3. **Create the Memory Workflow**: Create a new workflow file (e.g.,
   `Public/Configs/Workflows/<username>/my-vector-memory-workflow.json`). The writer parses the
   responder's output to obtain the memory records.

   *Workflow Definition (`.../my-vector-memory-workflow.json`):*

Partial workflow example: supply any omitted `endpointName` and `preset` fields for LLM nodes before running it.

   ```json
   [
     {
       "id": "agent1",
       "type": "Standard",
       "prompt": "You are a topic analyzer. Read the following conversation chunk and list the 3 most important topics discussed. Chunk: {agent1Input}",
       "returnToUser": false
     },
     {
       "id": "agent2",
       "type": "Standard",
       "prompt": "You are a summarizer. The original conversation chunk is: {agent1Input}. The topics identified were: {agent1Output}. Generate a JSON array of memory objects, with one object for each topic. Each object must have 'title', 'summary', 'entities', and 'key_phrases' fields.",
       "returnToUser": true
     }
   ]
   ```

   *Final Output from Workflow:* For a vector memory workflow, this **must be a JSON string** representing a single
   object or an array of objects. For example:

   ```json
   [
     {
       "title": "Topic A Summary",
       "summary": "A detailed summary about the first topic discussed in the chunk.",
       "entities": ["Entity1", "Entity2"],
       "key_phrases": ["key phrase 1", "key phrase 2"]
     },
     {
       "title": "Topic B Summary",
       "summary": "A detailed summary about the second topic discussed in the chunk.",
       "entities": ["Entity3"],
       "key_phrases": ["key phrase 3"]
     }
   ]
   ```
