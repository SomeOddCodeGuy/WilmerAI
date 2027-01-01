## The `chatSummarySummarizer` Node

This guide provides an overview of the `chatSummarySummarizer` node. It details its
iterative logic and its role as the core engine for creating and updating rolling chat summaries.

### Core Purpose

The **`chatSummarySummarizer`** node updates a discussion's rolling summary from saved memory chunks.
Batching limits how many new chunks go into each prompt.

-----

### Internal Execution Flow

1. The node reads the current summary and pending memory chunks. With no new chunks it returns the current summary.
2. With either placeholder in the prompts, the node processes batches of `loopIfMemoriesExceed` chunks while more
   than that number remain. It processes the final batch when it has at least `minMemoriesPerSummary` chunks.
3. Each saved result replaces the summary and records the last memory covered by that batch.
   Blank text, a reported output limit or a failed save stops processing. The node returns the last
   available summary. A missing summary yields `There is not yet a summary file`. An initial summary read
   error yields empty text. If the check before saving cannot read the summary again, the node
   returns the last accepted summary. If another request in the same process saves a different summary
   during generation, the node discards its draft. A later run can retry the unfinished work.

With neither placeholder, the node makes one call using the configured prompts whenever new chunks exist.
The same checks apply to that result.

-----

### The `[CHAT_SUMMARY]` and `[LATEST_MEMORIES]` Placeholders

Use both placeholders to include the previous summary and the new memories in each batch.

* **Valid Context**: They can **only** be used within the `prompt` and `systemPrompt` strings of a
  `chatSummarySummarizer` node.
* **Function**:
    * `[CHAT_SUMMARY]` is the location where the node inserts the *previous* rolling summary.
    * `[LATEST_MEMORIES]` is where the node inserts the *current batch* of new memory chunks.
* **Warning**: Do not use these placeholders in any other node type. They will be treated as literal text.

-----

### Node Properties

| Property                      | Type    | Required? | Description                                                                                                                          |
|:------------------------------|:--------|:----------|:-------------------------------------------------------------------------------------------------------------------------------------|
| **`type`**                    | String  | Yes     | Must be exactly `"chatSummarySummarizer"`.                                                                                           |
| **`systemPrompt` / `prompt`** | String  | Yes     | The prompts for the summarization LLM. Use `[CHAT_SUMMARY]` and `[LATEST_MEMORIES]` for rolling updates. |
| **`endpointName`**            | String  | Yes, for generation | The LLM endpoint to use for summarization. **Supports LIMITED variables: only `{agent#Input}` from parent workflows and static workflow variables, NOT `{agent#Output}`.**|
| **`preset`**                  | String  | Yes, for generation | The generation preset to use. **Supports LIMITED variables like endpointName.** |
| **`minMemoriesPerSummary`**   | Integer | No      | Minimum size of the final batch. Defaults to `3`. |
| **`loopIfMemoriesExceed`**    | Integer | No      | Batch size. Defaults to `3`. With both defaults, seven new memories produce two batches of three and leave one pending. |

-----

### Workflow Strategy and Annotated Example

Place `chatSummarySummarizer` before the final responder and leave `is_responder` off on the summarizer.
This lets it receive the complete text it needs to save each batch. A streaming responder receives a generator.
Use the summary directly in the responder's prompt.
Passing the output to `WriteCurrentSummaryToFileAndReturnIt` would mark the newest memory as covered,
even if some chunks are still pending.

Annotated JSON example. Remove comments before saving it as a configuration file.

```jsonc
{
  "title": "Update the Rolling Conversation Summary",
  "type": "chatSummarySummarizer",
  "minMemoriesPerSummary": 2,
  "loopIfMemoriesExceed": 5,
  "systemPrompt": "You are a summarization AI. Your task is to seamlessly integrate new conversation memories into the existing summary.",
  "prompt": "EXISTING SUMMARY:\n[CHAT_SUMMARY]\n\n---\n\nNEW MEMORIES TO INTEGRATE:\n[LATEST_MEMORIES]\n\n---\n\nPRODUCE THE NEW, UPDATED SUMMARY:",
  "endpointName": "Memory-Generation-Endpoint",
  "preset": "Memory-Generation-Endpoint"
  // --- BEHAVIOR CONTROL ---
  // This node will only run if there are at least 2 new memories.
  // It will process them in batches of 5 to create the final summary,
  // which is then available in its {agent#Output}.
}
```
