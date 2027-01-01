### **Feature Guide: WilmerAI's Adaptable API Gateway**

WilmerAI's Adaptable API Gateway acts as a compatibility layer for front-end applications. This allows you to connect
existing tools and UIs (like SillyTavern, OpenWebUI, or your own custom scripts) as if you were connecting directly to
industry-standard services like OpenAI or Ollama, without needing to learn a new API.

This means you can use your existing user interface while utilizing the multi-step workflow capabilities of the WilmerAI
engine on the backend.

-----

## How It Works: API Emulation

WilmerAI works by emulating the API schemas of popular LLM providers. It accepts requests in a familiar format,
processes them through its node-based workflow engine, and then packages the final response in the format the client
application expects.

The client application is not aware of the backend processing, which allows it to access more advanced capabilities.

**A typical flow looks like this:**

1. **Standard Request:** Your UI (e.g., OpenWebUI) sends a standard request to WilmerAI's `/api/chat` endpoint, as if it
   were communicating with an Ollama server.
2. **Internal Processing:** WilmerAI receives the request and passes it to its workflow engine. The engine may execute a
   chain of actions, like using a local model to extract keywords, searching a database, and then sending the results to
   a cloud model like GPT-4o for the final answer.
3. **Standard Response:** WilmerAI takes the final generated text and formats it into an Ollama-compliant JSON response.
4. **Display:** Your UI receives the formatted response and displays it to the user, unaware of the multi-LLM
   workflow that just occurred.

-----

## Supported API Endpoints

WilmerAI provides compatibility with commonly used API specifications.

Both the Eventlet and Waitress launchers support streaming OpenAI and Ollama responses.

### OpenAI API Compatibility (Recommended)

This is a widely adopted standard and provides significant flexibility. By pointing your OpenAI-compatible client at
WilmerAI's address, you can use the following endpoints:

* **`/v1/chat/completions`**: The primary endpoint for chat-based interactions. It supports message histories with
  roles (`user`, `assistant`). Closing the connection can trigger cancellation during streaming.
* **`/v1/completions`**: The legacy endpoint for single-prompt text completion. Streaming uses the same cancellation handling.
* **`/v1/models`**: Allows clients to query for a list of available models, which can be configured within WilmerAI.

### Ollama API Compatibility

For users whose tools and scripts are already integrated with the Ollama ecosystem.

* **`/api/chat`**: The standard endpoint for Ollama chat models.
* **`/api/generate`**: Used for direct text generation with a single prompt.
* **`/api/tags`**: Provides a list of available models, mirroring the behavior of a local Ollama server
* **`DELETE /api/chat`** and **`DELETE /api/generate`**: Request cancellation with the JSON body
  `{"request_id": "your-request-id"}`. An in-flight backend call may take time to stop.

-----

## Key Features Available Through Any API

The following features of the WilmerAI engine are available regardless of the API standard used.

### Streaming and Non-Streaming Responses

Set `"stream": true` for a streamed response or `"stream": false` for a single reply. The default is
`false` for `/v1/chat/completions` and `true` for `/v1/completions`, `/api/chat` and `/api/generate`.

### Stateful Conversation Memory

For workflows that use persistent memory, include a `[DiscussionId]` tag in the message text.

For example:

```json
{
  "model": "gpt-4o",
  "messages": [
    {
      "role": "user",
      "content": "[DiscussionId]my-unique-chat-session-123[/DiscussionId]\n\nHello, who are you?"
    }
  ]
}
```

Keep the ID stable across requests for the same chat. The workflow determines which memories, summaries
or other state to load and save.

### Per-User Encryption and Data Isolation

An `Authorization: Bearer <key>` header selects a directory for built-in discussion files. It does not authenticate
the caller. **Experimental** encryption with `encryptUsingApiKey` covers supported discussion JSON and built-in state
documents on write. SQLite and custom text files remain readable. Before enabling encryption, make an independent
backup and keep the original key and exact workflow selection. See [Per-User Encryption](Per_User_Encryption.md).

### Request Cancellation and Idempotent Retries

A detected streaming disconnect requests cancellation. Detection can be delayed while a backend call is blocked.
Non-streaming requests have no general disconnect watcher. Ollama clients can also use the DELETE endpoints above.

For OpenAI-compatible retries, a client can send this optional header:

```
X-Idempotency-Key: 9f6c1c1e-8e42-4a6f-b1a2-3c4d5e6f7a8b
```

The contract is:

* Send **one** value per logical request, and reuse the **same** value across every retry of that request. Use a
  fresh value for each new logical request. An opaque string of at most 128 characters (a UUID4 is ideal); the
  header name is case-insensitive.
* Only retry after an attempt failed **before** its response started (a connection error, or an accepted connection
  that closed with no HTTP response). Never retry once tokens have begun arriving; replaying a half-delivered
  stream corrupts the transcript.

If the key still identifies an in-flight request, WilmerAI requests cancellation of that attempt and starts a
fresh response. The backend may still be processing the earlier request. The key does not undo workflow actions
or replay a saved response.

The idempotency key is applied to the OpenAI-compatible completion endpoints (`/v1/chat/completions` and
`/v1/completions`). Keys are only meaningful within a single running WilmerAI instance; they are not persisted
across restarts. Requests with different API keys use separate scopes. Clients without a key share one scope.

### Access to Complex Workflows

A simple API call can trigger a backend workflow. The client does not need to be aware of the workflow's structure. It
sends a message and gets a response, while WilmerAI handles the orchestration of multiple models, tools, and memory
systems in the background.

-----

## The Next Step: Backend Connections

Once your request is received through the Adaptable API Gateway, it's processed by WilmerAI's workflow engine, which can
in turn connect to a variety of backend LLMs.

To learn more about how WilmerAI manages these backend connections, see our guide on the **Adaptable LLM Connector**.
