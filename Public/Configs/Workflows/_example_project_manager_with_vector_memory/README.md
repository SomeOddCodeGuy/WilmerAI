# Project manager with vector memory

Use this example to answer two questions together. What is the current plan? Why did the team choose it?

> **Experimental automatic updates.** This example replaces `state_document.md` as new facts arrive.
> Bugs or model errors can erase hand edits. Keep independent copies before use, plus the original
> profile and API key for encrypted files. The first write creates no backup. Later writes replace
> a single `.bak` with the previous file, which may still be plaintext.

## Try it

1. Point `Memory-Generation-Endpoint.json` and `Responder-Endpoint.json` in
   `Public/Configs/Endpoints/_example_users/` at your chat model. One model can fill both roles.
2. Start Wilmer with `--User _example_project_manager_with_vector_memory` and connect your client to
   port `5071`. See the [setup guide](../../../../Docs/User_Documentation/Setup/_Getting-Start_Wilmer-Api.md).
3. Send the conversation history each time. Include a tag such as `[DiscussionId]pilot-42[/DiscussionId]`
   in a system or user message on every request. Pick a fresh ID per project, using letters, numbers and
   hyphens. Profiles can share storage. Without a valid ID the answer relies on recent messages alone.

Send these as separate turns.

1. We chose SQLite because the field kits must work offline. The pilot is due January 1.
2. Packaging is blocked. We moved the pilot to January 8. Sam owns the fix.
3. Give me the current pilot date, the blocker and its owner. Why did we choose SQLite?

Use explicit dates for deadlines. The example does not supply today's date to the model.
If the year matters, include it in your update.

## Follow the data

Open [the main workflow](_DefaultWorkflow.json). The last node controls the answer. Try changing its
`systemPrompt` to request a one-line status report.

1. `QualityMemory` checks for four new non-system messages or about 1,000 tokens, leaving the newest
   message out. Two short exchanges normally trigger this on the third request, before the reply.
   Adjust the thresholds in [discussion settings](_DiscussionId-MemoryFile-Workflow-Settings.json).
2. [Extraction](Extract_Project_Facts.json) turns each eligible chunk into searchable facts.
   [The merge](Update_Project_Status.json) receives saved summaries as `{agent1Input}` and the previous
   brief as `{agent2Input}`. It replaces superseded details in `state_document.md`. The earlier decisions
   stay in `vector_memory.db`. Blank merges and those marked as cut short are rejected. For briefs over 500
   characters, the default [shrink guard](../../../../Docs/User_Documentation/Setup/Workflow_Details/Workflow_Nodes_Memories.md#the-state-document)
   also rejects a result less than half the previous length.
3. `GetCurrentStateDocument` supplies current status. `VectorMemorySearch` looks up words from the
   latest message using SQLite full-text search. The template replaces spaces with semicolons to search
   for separate terms. No embedding service is needed. With fewer than three messages and no saved
   brief, the workflow skips the query to avoid searching an uninitialized database. If the first
   merge failed, send the continuing history so the search can find facts already saved.
4. The responder sees available results and up to five recent messages. Try asking again after several turns
   using a distinctive term like SQLite. Common words can bring back irrelevant matches.

The database stores readable text and metadata even with per-user encryption enabled. The memory model
sees earlier messages, including unrelated text. Its output can include mistakes or sensitive details.
Extraction runs before the reply. If the memory endpoint is unreachable, the responder can still
use recent messages and saved facts. Keep sending the same discussion ID and history so a later
request can retry unfinished extraction.

An explicit `[]` means there were no updates. The workflow can review that text again until it
saves a later fact. A missing response leaves the chunk pending and stops extraction for this pass.
If a merge fails, the brief can fall behind. When new facts arrive, the next merge can include
up to 32 recent missed facts. Earlier decisions remain searchable in the database.
Check important details against your records. This workflow sends no reminders.
