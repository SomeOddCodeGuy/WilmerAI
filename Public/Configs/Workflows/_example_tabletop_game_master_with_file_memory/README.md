# Simplistic Tabletop Game Master with File Memory

Play a short fantasy adventure. The player chooses actions and the narrator describes the consequences.

## Try it

1. Configure `Responder-Endpoint.json` and `Memory-Generation-Endpoint.json` under
   `Public/Configs/Endpoints/_example_users/`. Both can use the same chat model.
2. Start Wilmer from the installation folder with `--User _example_tabletop_game_master_with_file_memory`
   and connect your client to port `5072`. See the [setup guide](../../../../Docs/User_Documentation/Setup/_Getting-Start_Wilmer-Api.md).
3. Send the conversation history on each request. Include a tag like `[DiscussionId]keep-42[/DiscussionId]`
   in a system or user message each time. Use a fresh ID per campaign, with letters, numbers and hyphens.
   Profiles can share storage. Without a valid ID, only the supplied context is available.

Optionally give the narrator a setting and style in the first system message. For example, try
“A guard watches a flooded keep. A brass key hangs across a broken walkway. Narrate like a ship's log.”
With no setting or prior story, the narrator is asked to invent an opening.

1. I ask the guard which planks are sound.
2. `/roll I cross the broken walkway to reach the key.`
3. What can I reach from here?

## Follow the turn

Open [the main workflow](_DefaultWorkflow.json). Edit the final node's `systemPrompt` to change the
narration. It receives the client's leading system notes, the campaign recap, this turn's check and up
to five recent messages.

* `QualityMemory` uses the [scene prompt and thresholds](_DiscussionId-MemoryFile-Workflow-Settings.json).
  It leaves out the latest non-system message. On the first pass without `memories.json`, only the
  threshold of about 1,000 tokens triggers scene notes. The file can start empty. Once it exists,
  four new non-system messages also trigger notes.
* `chatSummarySummarizer` folds new notes into `chat_summary.json` before narration. Otherwise it reads
  the existing recap. Both files contain generated text and progress hashes. Scene notes accumulate.
  The model sees earlier messages and can omit or retain unintended details.
* `ConditionalCustomWorkflow` checks only the latest message. Start a player message with `/roll`,
  a space and an action to run [Roll_D20](Roll_D20.json). Case and surrounding whitespace are ignored.
  Other messages take the `No roll` route. The [Python script](../../../workflow_python_scripts/tabletop_d20.py)
  rolls once, with success on 11 or higher and a setback below 11. Keep it in the installation's
  `Public/workflow_python_scripts/` when copying configs.

Scene notes and recap updates run before narration. If the memory endpoint is unreachable, the
narrator can still use recent messages and any saved recap. Keep sending the same discussion ID
and history so a later turn can retry the unfinished update.

Regenerating a roll sends a new request and rolls again. The narrator is asked to show and follow
the result. Check its interpretation if the outcome matters. The workflow applies no other game rules.
