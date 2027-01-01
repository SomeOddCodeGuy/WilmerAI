## The `ImageProcessor` Node

This guide provides an overview of the `ImageProcessor` node for WilmerAI. It details the
node's precise execution logic, properties, and best practices to enable developers and AI agents to author effective
image-aware workflows.

### Core Purpose

The **`ImageProcessor`** node serves as the essential bridge between conversation images and the text-based nodes of a
workflow. Its primary function is to call a vision-capable LLM to generate detailed text descriptions of any images
present in the conversation. These text descriptions are then consolidated and made available to all subsequent
nodes, allowing text-only LLMs to "understand" and reason about visual content.

When there are no images to process and no matching saved descriptions, the node returns `"There were no images attached to the message"`.
When images were found but no usable descriptions qualify for return, the output is empty.

-----

### Internal Execution Flow: How It Handles Multiple Images

The following steps describe the uncached path. With [caching](#vision-response-caching), Wilmer can reuse saved
descriptions throughout the supplied history. The scan window limits new vision calls.

1. **Identify Images**: The node scans all supplied messages for images, including earlier turns and tool results.
   Each image stays associated with its source message.

2. **Sequential Processing Loop**: The node iterates through each individual image one by one. For **each individual
   image**, it performs the following steps:

    * It creates a temporary, isolated context for the LLM call.
    * This context includes the **entire conversation history**, but with only the **single image** currently being
      processed attached to its originating message.
    * With the required nonempty authored `prompt`, the selected image is also passed explicitly to the outbound request builder. Its original position in a long conversation does not affect whether the vision endpoint receives it. Leaving `prompt` blank selects chat-history dispatch instead, where the message window can exclude an older image; use a nonempty prompt for the per-image behavior described here.
    * It calls the vision LLM specified in `endpointName` with this context, the `systemPrompt`, and the `prompt`.
    * The resulting text description for that single image is stored.

3. **Result Aggregation**: After the loop has finished and every image has been described, the node takes all the
   individual text descriptions it generated and joins them together into **one single string**. The descriptions are
   separated by the delimiter `\n-------------\n`.

4. **Final Output**: This final, consolidated string of all image descriptions becomes the node's output. This output is
   then handled in two ways simultaneously, depending on the node's configuration.

This logic directly answers the common question: *"Does the node wait for all descriptions before proceeding?"* **Yes,
it does.** It processes all images, combines their descriptions into a single block of text, and only then does it
complete its execution and allow the workflow to proceed to the next node.

-----

### Data Flow: The Two Ways to Access Image Descriptions

1. **Direct output (`{agent#Output}`)**. Use the node's result in a later prompt. If this is
   the first node, use `{agent1Output}`. With caching enabled and injection off, the result
   includes only descriptions from the last ten messages.

2. **Message injection (`addAsUserMessage: true`)**. With caching, each group of descriptions
   follows its source message, even if the frontend has since removed the attachment.
   Without caching, the node adds a combined message near the end of the conversation.
   XML history keeps each description with its source when applying the history budget.

-----

### Node Properties

This table describes the configuration properties for an `ImageProcessor` node.

| Property               | Type    | Required? | Description                                                                                                                                                                                                                                                                               |
|:-----------------------|:--------|:----------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **`type`**             | String  | Yes     | Must be exactly `"ImageProcessor"`.                                                                                                                                                                                                                                                       |
| **`endpointName`**     | String  | Yes     | The name of the vision-capable LLM endpoint that will analyze the image. The endpoint must not set `backendSupportsImages: false`, which forces a text-only backend payload. **Supports LIMITED variables: only `{agent#Input}` from parent workflows and static workflow variables, NOT `{agent#Output}` which doesn't exist yet.**                                                        |
| **`systemPrompt`**     | String  | Yes     | The system prompt sent to the **vision LLM**. This instructs the model on *how* to describe the image (e.g., its persona, desired level of detail, output format). It supports all standard workflow variables.                                                                           |
| **`prompt`**           | String  | Yes     | The user prompt sent to the **vision LLM**. This guides the model on *what* to focus on, often using conversation variables like `{chat_user_prompt_last_five}` for context. It supports all standard workflow variables.                                                                 |
| **`preset`**           | String  | Yes     | The name of the generation preset (defining temperature, tokens, etc.) to be used by the vision LLM endpoint. **Supports LIMITED variables like endpointName.**                                                                                                                            |
| **`addAsUserMessage`** | Boolean | No      | **Default: `false`**. Enable to insert descriptions into the conversation. With caching, each group follows its matching source. Otherwise one combined message is inserted near the end. |
| **`message`**          | String  | No      | **Only used if `addAsUserMessage` is `true`**. A template string for the message that gets injected. It **must** contain the special `[IMAGE_BLOCK]` placeholder. If this property is omitted, the default template is used instead. This field supports standard workflow variables. |
| **`saveVisionResponsesToDiscussionId`** | Boolean | No | **Default: `false`**. If `true` and a `discussion_id` is available, the node caches vision LLM responses to a per-discussion file (`vision_responses.json`, stored in the discussion's folder). On subsequent runs, images that have already been described are served from the cache without calling the vision LLM again. This also changes the `addAsUserMessage` behavior to per-message injection. See the "Vision Response Caching" section below. |
| **`nMessagesToIncludeInVariable`** | Integer | No | **Default: `5`**. Controls how many messages are included in the `{chat_user_prompt_n_messages}` and `{templated_user_prompt_n_messages}` variables. Set this to any integer to pull a custom number of conversation turns into these variables. |
| **`estimatedTokensToIncludeInVariable`** | Integer | No | **Default: `2048`**. Controls the estimated token budget for the `{chat_user_prompt_estimated_token_limit}` and `{templated_user_prompt_estimated_token_limit}` variables. Messages are included from most recent backwards until the budget is reached. At least one message is always included. |
| **`minMessagesInVariable`** | Integer | No | **Default: `5`**. Used together with `maxEstimatedTokensInVariable`. Sets the minimum number of messages always included in the `{chat_user_prompt_min_n_max_tokens}` and `{templated_user_prompt_min_n_max_tokens}` variables, regardless of their token count. After this minimum is met, older messages continue to be added up to the token budget. |
| **`maxEstimatedTokensInVariable`** | Integer | No | **Default: `2048`**. Used together with `minMessagesInVariable`. Sets the estimated token budget for expansion beyond the minimum message count. The minimum message count always takes precedence: if the minimum messages alone exceed this budget, they are all still included. |
| **`maintenanceFailurePolicy`** | String | No | Vision request errors stop the workflow by default. Set `"optional"` to continue with available descriptions, as in the three General vision workflows. Cancellation still stops processing. |
| **`visionScanMessageLimit`** | Integer | No | **Default: `20`**. With caching enabled, only uncached images in this many recent messages can trigger new vision calls. Saved descriptions can be reused farther back. |

#### The `[IMAGE_BLOCK]` Placeholder: A Critical Note

The `[IMAGE_BLOCK]` placeholder is a special, context-specific keyword.

* **Valid Context**: It can **only** be used within the `message` property string of an `ImageProcessor` node.
* **Function**: Wilmer inserts the descriptions for one source with caching, or all descriptions without caching.
* **Warning**: Do **not** attempt to use `[IMAGE_BLOCK]` in any other node type (e.g., `Standard`) or in any other
  property (e.g., `prompt`). It has no function outside of the `ImageProcessor`'s `message` property and will be treated
  as literal text.

If `addAsUserMessage` is `true` and the `message` property is not provided, the system uses this default template:
`[SYSTEM: The user recently added one or more images to the conversation. The images have been analyzed by an advanced vision AI, which has described them in detail. The descriptions of the images can be found below:\n\n<vision_llm_response>\n[IMAGE_BLOCK]\n</vision_llm_response>]`

-----

### Vision Response Caching

Set `saveVisionResponsesToDiscussionId` to `true` and supply a nonblank discussion ID. For example, a
frontend might send an image with message 5, then send just the text of that message by message 40.
With `addAsUserMessage` enabled, Wilmer can still place the saved description after message 5. The
responding node must include that turn in its history for the model to see the description.

#### How It Works

1. **Saving a description.** Wilmer stores the caption in `vision_responses.json` in the discussion
   folder, under the API key's subdirectory when per-user isolation applies. It links the caption
   to the source using fingerprints. The link contains no copy of the message text or image.
2. **Reusing a description.** When an image is present, Wilmer checks the attached image group.
   If the attachment is gone, Wilmer looks for a unique match using the source message and its
   preceding non-system message. A missing source, an edit or an ambiguous match can prevent reuse.
   For a tool result, keep the original user request and tool call in the history too. Wilmer
   checks the request text, function, arguments and call ID when supplied. Without a result ID,
   the reported tool name must identify a single call in the preceding assistant message.
   Conflicting names or error flags in a grouped result prevent reuse without the tool image.
   If you replace a request image and omit the tool image, Wilmer skips the old tool
   description when it sees the change. Sending both images lets Wilmer link the tool
   description again. When both images drop out of the history, Wilmer can still use
   both descriptions if it can verify the saved request image link.
   If the match is unclear, the reply can continue without that caption.
   Restoring a description needs no vision call. A text-only follow-up can still trigger a
   retry for an earlier uncached image that the frontend continues to send.
3. **Calling the vision model.** Only uncached images within the last `visionScanMessageLimit`
   messages (default 20) trigger new descriptions. A partial description can help on the current
   turn. Wilmer saves a group only if every image gets a nonblank caption without a reported output
   limit. An incomplete group can be retried while the images remain in the processing window.
4. **Updating the cache.** Existing flat caches remain readable. Older entries need one request
   that still includes the original image to link the saved caption to its source. Wilmer can do
   this without another vision call. An unreadable cache is left alone. A failed save leaves
   current descriptions available for the reply. A changed or incomplete replacement only
   invalidates the old link on disk after a successful save. The scan limit does not expire entries.

#### Behavioral Changes When Caching Is Enabled

When caching is enabled, the `addAsUserMessage` behavior changes from the default (uncached) behavior:

- **Without caching (`addAsUserMessage: true`)**: A single aggregated message containing all image descriptions is
  inserted near the end of the conversation.

- **With caching (`addAsUserMessage: true`)**: Each description appears immediately after its source,
  including a restored description when the original message is still present without the image.

When `addAsUserMessage` is `false` and caching is enabled, the node's return value (`{agent#Output}`) contains only
descriptions whose sources are within the **last 10 messages** of the conversation.

#### When to Use Caching

Caching is most useful when:
- Your workflow runs on every message (including non-image messages), and you want to avoid re-describing previously
  seen images each time.
- The conversation includes images early on that remain relevant throughout the discussion.
- You want to reduce API costs and latency by not re-processing unchanged images.

Caching is not needed when:
- The workflow only runs once per image (e.g., a dedicated image-handling workflow).
- You always want fresh descriptions (e.g., if you change the vision LLM prompt frequently).

-----

### Workflow Strategy and Annotated Example

The recommended strategy is to place the `ImageProcessor` as the **very first node** in a workflow. This
ensures that any visual information is immediately converted to text and made available to all subsequent text-based
nodes. Using the message injection method (`addAsUserMessage: true`) is highly recommended as it simplifies the logic
for the final responding node.

The examples use the `_example_users` endpoint collection. Configure `Vision-Endpoint` for a vision model
and `Responder-Endpoint` for the final answer, or substitute your own endpoints and presets.

#### Annotated Example Workflow (Basic)

This workflow demonstrates the recommended pattern. The first node processes any images and injects the description
directly into the chat history. The second node is a standard text-based agent that can now "see" the image content
because it's part of the conversation log it receives.

Annotated JSON example. Remove comments before saving it as a configuration file.

```jsonc
[
  {
    "title": "Step 1: Describe Conversation Images",
    "type": "ImageProcessor",
    "endpointName": "Vision-Endpoint",
    "preset": "Vision-Endpoint",
    "addAsUserMessage": true,
    // --- BEHAVIOR CONTROL ---
    // This is the key. The aggregated description will be added to the chat history
    // as a single new user message, making it visible to the next node.
    "message": "[SYSTEM: Image descriptions from the conversation follow.\n\n[IMAGE_BLOCK]]",
    // --- VISION LLM PROMPTS ---
    "systemPrompt": "You are a world-class visual analysis AI. Your task is to describe an image in meticulous detail for a text-only AI assistant. Be objective, precise, and capture everything.",
    "prompt": "Based on our recent conversation context provided below, analyze the attached image.\n\nRecent Messages:\n{chat_user_prompt_last_five}\n\nDescribe the image's contents in extreme detail. Transcribe any and all text you see verbatim. Leave no stone unturned; the assistant's response depends entirely on the quality of your description."
  },
  {
    "title": "Step 2: Formulate Final Response to User",
    "type": "Standard",
    // This is a regular, text-only LLM node.
    "endpointName": "Responder-Endpoint",
    "preset": "Responder-Endpoint",
    "returnToUser": true,
    // --- FINAL RESPONSE PROMPTS ---
    "systemPrompt": "You are a helpful AI assistant. Today is {todays_date_pretty}. The conversation may include image descriptions from a vision system. Analyze the full history, including the image description, and provide a comprehensive response.",
    // The main prompt is left empty, as we instruct the node to use the conversation history,
    // which now contains the injected message from the ImageProcessor node.
    "prompt": "",
    "lastMessagesToSendInsteadOfPrompt": 25
    // This sends the last 25 messages, including the newly injected description, to the LLM.
  }
]
```

#### Annotated Example Workflow (With Caching)

This example adds `saveVisionResponsesToDiscussionId` to cache vision responses. On subsequent workflow runs within the
same discussion, a saved description can appear after its source even when the frontend omits the image.
The responder below uses a 25-message window. Increase it to include older sources, for example
to keep an image from message 5 in view at message 40.

```json
[
  {
    "title": "Step 1: Describe Conversation Images (Cached)",
    "type": "ImageProcessor",
    "endpointName": "Vision-Endpoint",
    "preset": "Vision-Endpoint",
    "addAsUserMessage": true,
    "saveVisionResponsesToDiscussionId": true,
    "message": "[SYSTEM: An image analysis module has described the following image:\n\n[IMAGE_BLOCK]]",
    "systemPrompt": "You are a world-class visual analysis AI. Describe the image in meticulous detail.",
    "prompt": "Analyze the attached image.\n\nRecent Messages:\n{chat_user_prompt_last_five}\n\nDescribe the image in extreme detail. Transcribe all visible text verbatim."
  },
  {
    "title": "Step 2: Formulate Final Response to User",
    "type": "Standard",
    "endpointName": "Responder-Endpoint",
    "preset": "Responder-Endpoint",
    "returnToUser": true,
    "systemPrompt": "You are a helpful AI assistant. Image descriptions from a vision system may appear in the conversation history after messages containing images.",
    "prompt": "",
    "lastMessagesToSendInsteadOfPrompt": 25
  }
]
```
