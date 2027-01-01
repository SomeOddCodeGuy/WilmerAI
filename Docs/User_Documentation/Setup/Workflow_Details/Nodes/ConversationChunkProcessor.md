## Resumable History Processing: The `ConversationChunkProcessor` Node

The **`ConversationChunkProcessor` Node** runs a sub-workflow over the conversation in fixed-size chunks of messages,
one chunk at a time, and remembers where it left off between turns. Put the node before the responder if the
reply needs records built from the supplied history.

### The problem it solves

A record maintained turn-by-turn (a running list of events, a per-persona tracker) normally only ever sees the most
recent handful of messages. If you resume a conversation of hundreds of messages under a new discussion id, that record
starts blank and stays blind to everything that happened before the recent window. File memory avoids this by
backfilling its summaries from the whole history on first contact. This node extends the same idea to any sub-workflow.

### How It Works

A small **cursor file**, named by the node's required `id`, stores **one boundary hash per processed chunk** (the
hash of the last message in each chunk) rather than a hash of every message. Keeping one hash per chunk lets a
regenerated or reformatted tail re-anchor on an earlier chunk boundary while the cursor stays small. On every run:

1. It reads the cursor and uses the same message-hash matching the memory system uses to determine how many messages are
   new since that cursor. With no cursor (a fresh discussion id), *everything* is new.
2. It slices those new messages into `chunkSize`-message groups and runs `workflowName` once for **every complete group**,
   oldest first. There is **no per-run cap**, so a large backlog can delay later nodes.
3. After each completed chunk it advances the cursor.

If a child uses `QualityMemory`, run it before file writes, Python scripts or external actions, and keep
its extraction workflow free of those actions. When a memory update fails while the group is safe to repeat,
Wilmer stops the child and leaves that group and later groups pending. Supply the same history and discussion
ID on the next request. If an independent action has already started, Wilmer can advance the cursor despite
the missed update to avoid repeating the action.

When vector memory has already saved part of a group, the retry checks its message and token thresholds
against the whole eligible group. Only messages after the matching vector bookmark form new extraction chunks.
A custom extraction workflow still has access to the group's messages.

The freshest partial group (fewer than `chunkSize` messages) and the `lookbackMessages` tail are left for a later turn;
they are picked up once enough messages accumulate to complete a chunk. A live responder still sees those recent
messages directly, so nothing is invisible in the meantime.

The cursor stores the last-message hash of each completed chunk. If the latest boundary message changes, matching
can resume from an earlier stored chunk boundary. It cannot re-anchor to arbitrary messages within the last chunk.

-----

### Properties

| Property               | Type             | Required | Default | Description                                                                                                                                                                                             |
|:-----------------------|:-----------------|:---------|:--------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **`type`**             | String           | Yes      | N/A     | Must be `"ConversationChunkProcessor"`.                                                                                                                                                                |
| **`id`**               | String           | Yes      | N/A     | A unique, stable, path-safe identifier (letters, digits, `.`, `-`, `_`). It names the cursor file, so two of these nodes in one workflow keep separate cursors. Must be author-supplied; a generated id could change and orphan the cursor, forcing a full re-processing of history. |
| **`workflowName`**     | String           | Yes      | N/A     | The sub-workflow to run once per chunk (without `.json`).                                                                                                                                              |
| **`chunkSize`**        | Integer          | No       | `10`    | Number of messages per chunk.                                                                                                                                                                          |
| **`lookbackMessages`** | Integer          | No       | `4`     | How many of the freshest messages to leave unprocessed each run (they are handled once they fall into a completed chunk). Larger values keep the very latest exchanges out of the record for longer.   |
| **`cursorDirectory`**  | String           | Yes      | N/A     | Directory the cursor file is written to. Use `"{Discussion_Directory}"` so the cursor follows the discussion's optional API-key storage scope.                                                        |
| **`returnFile`**       | String           | No       | `null`  | If set, the node returns this file's resolved content after processing, so a later node can keep reading the record it maintains. If unset, the node returns a short status string. Supports variables. |
| **`scoped_variables`** | Array of Strings | No       | `[]`    | Extra inputs passed to the sub-workflow *after* the chunk. See Data Flow. May only reference outputs of nodes that ran earlier in the parent workflow.                                                  |

-----

### Data Flow

Each chunk is passed to the sub-workflow as its `messages` (a copy of just that chunk, never the whole conversation) and
also, as text, as **`{agent1Input}`**. Any `scoped_variables` follow it as `{agent2Input}`, `{agent3Input}`, and so on:

```json
{
  "type": "ConversationChunkProcessor",
  "id": "keyEvents",
  "workflowName": "KeyEvents_ChunkUpdate",
  "chunkSize": 10,
  "lookbackMessages": 4,
  "cursorDirectory": "{Discussion_Directory}",
  "returnFile": "{Discussion_Directory}/key_events.md",
  "scoped_variables": [ "{agent7Output}" ]
}
```

Inside `KeyEvents_ChunkUpdate`, `{agent1Input}` is the chunk's text and `{agent2Input}` is the resolved `{agent7Output}`
from the parent. Because `scoped_variables` are resolved from the parent's earlier node outputs, any value a chunk's
sub-workflow needs (a summary, world info, a loaded file) must be produced by a node that runs **before** this one.

### The cursor file

The node writes one cursor file per `id` per discussion, named `chunk_cursor_<id>_<DiscussionId>.txt`, into
`cursorDirectory`. Each completed chunk has one bookmark for its last message. The bookmark
can include a context hash to distinguish repeats. Wilmer reads older plain hashes, but a
downgrade can cause earlier software to miss the new bookmarks and repeat work.

**Experimental reset.** Deleting the cursor can replay earlier chunks and repeat any writes or other actions
in the child workflow. Before a reset, stop processing and back up both the cursor and the data the child updates.

### Notes

- **Complete chunks only.** A remainder smaller than `chunkSize` is not processed until it grows into a full chunk, so a
  record can lag behind by the `lookbackMessages` tail plus up to `chunkSize - 1` messages even after a successful run.
- **Per-discussion isolation.** Set `cursorDirectory` to `{Discussion_Directory}`. It includes the discussion ID and,
  when supplied, the Bearer key's storage scope.
- **No discussion ID.** `{Discussion_Directory}` fails closed without a discussion ID. The processor does not write a
  cursor into a shared fallback directory.
- **Weak models.** If the per-chunk sub-workflow asks a model to emit a list, keep its response size capped. A chunk is
  small and bounded, so this is far less prone to the runaway repetition that open-ended "summarize everything" prompts
  can trigger on small models. Pairing it with a periodic de-duplication pass (see
  [Periodic Gating](../Patterns/Periodic_Gating.md)) guards against the failures that remain.

### Related

- [The `CustomWorkflow` Node](CustomWorkflow.md) and [The `ConditionalCustomWorkflow` Node](ConditionalCustomWorkflow.md):
  the other ways to run a workflow from inside another; this node shares their `scoped_variables` mechanism but adds
  the chunked, resumable iteration.
- [The Decision Tree to Return a File](../Patterns/Decision_Tree_To_Return_File.md): the per-turn shape this node
  replaces when a record needs to survive being resumed from history.
