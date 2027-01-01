## **The Default Example Endpoints and Presets**

WilmerAI ships with several example users, and those come with pre-defined endpoints and presets that are meant to be
updated with connection info from the user, so that they can be used in workflows.

These names describe the shipped examples. Confirm the user's selected endpoint collection before generating a workflow.

Endpoints live in `Public/Configs/Endpoints/<collection>/`. The shared workflows use endpoint names as preset
donors: for example, both `endpointName` and `preset` can be `General-Endpoint`. Its embedded `presetSamplers`
are translated to the target endpoint's ApiType. A different endpoint name can also donate sampler values.

Legacy preset files live in `Public/Configs/Presets/<ApiPresetType>/<collection>/`, with fallback to the ApiType
root. Names such as `General-Preset` are valid only when that file exists in the selected collection. A node must
supply `preset`; there is no implicit endpoint default. An endpoint's optional `appendPresetName` file supplies
native sampler overrides after donor translation or legacy file loading.

-----

### The Shared Collections

The six `chat-ui` profiles draw from four endpoint collections. Check the available roles before switching.

| Collection          | Folder                            | Reasoning                                          | Images                              |
|---------------------|-----------------------------------|----------------------------------------------------|-------------------------------------|
| Base                | `_shared`                         | Native (the reasoning roles think for themselves)  | Direct on compatible nodes and models |
| Manual CoT          | `_shared_manual_cot`              | Enforced by the workflow; model thinking disabled  | Direct on compatible nodes and models |
| Base + Vision       | `_shared_discussionid`            | Native                                             | Yes, via a discussion-id vision node |
| Manual CoT + Vision | `_shared_manual_cot_discussionid` | Enforced by the workflow; model thinking disabled  | Yes, via a discussion-id vision node |

#### Roles

Use each role's endpoint name for its embedded preset donor:

* `General-Endpoint`: General response model. Non-reasoning; thinking disabled.
* `General-Reasoning-Endpoint`: General reasoning model. Thinking enabled.
  Present only in the non-CoT collections (`_shared`, `_shared_discussionid`).
* `Fast-Endpoint`: A small, fast generalist. Non-reasoning; thinking disabled.
* `Fast-Reasoning-Endpoint`: A small, fast reasoning model. Thinking enabled. Present only in
  the non-CoT collections.
* `Worker-Endpoint`: Task-processing model. Thinking disabled.
* `Vision-Endpoint`: The vision model. Present only in the `*_discussionid` collections. The vision
  node can reuse complete [cached descriptions](../Setup/Workflow_Details/Nodes/Image_Processor.md#vision-response-caching)
  even when the original message is outside the window for new vision calls.

#### Native reasoning vs. manual chain-of-thought

The reasoning roles (`*-Reasoning`) exist only in the base and vision collections, where a reasoning-capable model is
trusted to think on its own (thinking enabled).

The `*_cot` collections drop those reasoning roles. In them, a request that would have gone to a reasoning model is
instead routed through a manual chain-of-thought workflow whose **thinker and responder both run on the plain,
non-reasoning `Fast` or `General` model with thinking disabled**. This is the option for models that lack reasoning, or
whose native reasoning is unreliable: the workflow supplies the reasoning step explicitly rather than relying on the
model.

Whether "thinking disabled" can be enforced from the preset depends on the backend. See
[Disabling Model Reasoning via Presets](../Setup/Configuration_Files/Preset.md) for the per-backend matrix.

#### Manual CoT V2 configuration

The `fast-reasoning` and `general-reasoning` routes in `_shared_manual_cot_v2*` use a Reasoner followed by a
Responder. Configure their models and output limits through the `ThinkingModel`, `RespondingModel`,
`ThinkingResponseTokenSize`, and `RespondingResponseTokenSize` variables in each route's `_DefaultWorkflow.json`.
The discussion-ID collection uses a dedicated vision model to supply image descriptions to text-only Reasoner
and Responder models.

-----

### The Wikipedia Example Users

The Wikipedia example users (`_wikipedia_multi_step_workflow`, `_wikipedia_quick_workflow`) use
`Public/Configs/Endpoints/_example_wikipedia` with embedded sampler settings. Use each endpoint name
for both `endpointName` and `preset`.

* `Rag-Fast-Endpoint`: A fast, light model that handles its context window well,
  used to read and summarize retrieved article text. Thinking disabled.
* `Vision-Endpoint`: The vision model, used by the image-capable wiki workflows.

These two roles are what the `_offline_wikipedia_researcher/Wiki_*` workflows reference, so any user that runs those
workflows resolves them against its own endpoint/preset collection.

-----

### Optional Endpoint Templates

`Public/Configs/Endpoints/_example_users` contains reusable endpoint templates for custom workflows.
The generation endpoints include embedded sampler settings. Set `preset` to the endpoint name to use them.

* `Responder-Endpoint` writes a final response after other models have analyzed the task.
* `Thinker-Endpoint` breaks down a task for the responder.
* `Memory-Generation-Endpoint` writes memories.
* `Vision-Endpoint` describes images.
* `Worker-Endpoint` handles intermediate tasks.
* `Embedding-Endpoint` supplies embeddings for semantic memory search.
