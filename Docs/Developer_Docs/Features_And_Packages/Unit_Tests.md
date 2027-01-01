### **Developer Guide: WilmerAI Unit Testing Suite**

This document provides a comprehensive overview of the WilmerAI unit testing suite. Its purpose is to ensure code
quality, prevent regressions, and make development more predictable. All new code should be accompanied by corresponding
unit tests.

The testing suite is built on the **pytest** framework, used alongside plugins for mocking (`pytest-mock`) and
code coverage (`pytest-cov`).

-----

## 1\. Environment Setup

Use **Python 3.13.14 or a later 3.13 patch**, or **3.14.5 or a later 3.14 patch**, to run the full test suite.
The `.python-version` file records **3.14.6** as the development default; it does not restrict tests to that version.

With your chosen Python selected, create a virtual environment using `python -m venv .venv`
(use `python3` if that is your installation's command).
Activate it with `source .venv/bin/activate` on macOS/Linux or
`.venv\Scripts\activate.bat` in Windows Command Prompt before installing dependencies or running tests.
Verify the selected interpreter with `python -c "import sys; print(sys.executable); print(sys.version)"`.

Before running or writing tests, install the application dependencies from `requirements.txt` and the testing
dependencies below into that environment.

### **Dependencies**

The testing requirements are defined in `requirements-test.txt` in the project root.

**`requirements-test.txt`**

```
pytest==9.1.1
pytest-mock==3.15.1
pytest-cov==7.1.0
```

To install them, run the following command from your project's root directory:

```bash
pip install -r requirements-test.txt
```

### **Configuration**

The `pytest.ini` file configures the test runner. It tells pytest that our source code is in the root directory (`.`)
and that all test files are located within the `Tests/` directory.

**`pytest.ini`**

```ini
[pytest]
pythonpath = .
testpaths = Tests
```

-----

## 2\. Directory Structure

This overview shows selected files. Use `Tests/unit/` for isolated tests and `Tests/integration/`
for components and synthetic storage. Earlier tests also mirror the `Middleware/` package directly
under `Tests/`.

```plaintext
WilmerAI
│
├── Tests/
│   ├── api/
│   │   ├── handlers/
│   │   │   └── impl/
│   │   │       ├── test_api_cancellation.py
│   │   │       ├── test_ollama_api_handler.py
│   │   │       └── test_openai_api_handler.py
│   │   ├── test_api_helpers.py
│   │   ├── test_api_server.py
│   │   ├── test_concurrency_middleware.py
│   │   └── test_workflow_gateway.py
│   ├── common/
│   │   ├── test_instance_global_variables.py
│   │   └── test_launch_arguments.py
│   ├── integration/
│   │   ├── conftest.py
│   │   ├── test_discussion_captions.py
│   │   ├── test_example_history.py
│   │   ├── test_memory_maintenance.py
│   │   ├── test_memory_source_retention.py
│   │   ├── test_nested_workflow_cancellation.py
│   │   ├── test_project_manager.py
│   │   ├── test_response_limits.py
│   │   ├── test_tabletop_game_master.py
│   │   └── test_vector_chunk_progress.py
│   ├── llmapis/
│   │   ├── conftest.py
│   │   ├── handlers/
│   │   │   ├── base/
│   │   │   │   ├── test_base_chat_completions_handler.py
│   │   │   │   └── test_base_llm_api_handler_cancellation.py
│   │   │   └── impl/
│   │   │       ├── test_llmapis_claude_api_handler.py
│   │   │       ├── test_llmapis_embedding_api_handler.py
│   │   │       ├── test_llmapis_koboldcpp_api_handler.py
│   │   │       ├── test_llmapis_ollama_chat_api_handler.py
│   │   │       ├── test_llmapis_ollama_generate_api_handler.py
│   │   │       ├── test_llmapis_openai_chat_handler.py
│   │   │       └── test_llmapis_openai_completions_api_handler.py
│   │   ├── test_endpoint_preset_resolution.py
│   │   ├── test_llm_api.py
│   │   ├── test_llm_api_concurrency_gate.py
│   │   ├── test_llm_api_embedding_guard.py
│   │   ├── test_llm_api_failover.py
│   │   └── test_sampler_translation.py
│   ├── models/
│   │   └── test_llm_handler.py
│   ├── services/
│   │   ├── test_cancellation_service.py
│   │   ├── test_embedding_service.py
│   │   ├── test_llm_dispatch_service.py
│   │   ├── test_llm_service.py
│   │   ├── test_locking_service.py
│   │   ├── test_memory_service.py
│   │   ├── test_prompt_categorization_service.py
│   │   ├── test_response_builder_service.py
│   │   ├── test_timestamp_service.py
│   │   └── test_web_page_fetch_service.py
│   ├── scripts/
│   │   ├── __init__.py
│   │   ├── test_backfill_embeddings.py
│   │   ├── test_install_requirements.py
│   │   └── test_launch.py
│   ├── unit/
│   │   ├── services/
│   │   │   └── test_prompt_history_service.py
│   │   ├── test_buffered_tool_limits.py
│   │   └── test_discussion_progress.py
│   ├── utilities/
│   │   ├── test_config_utils.py
│   │   ├── test_datetime_utils.py
│   │   ├── test_encryption_utils.py
│   │   ├── test_file_utils.py
│   │   ├── test_hashing_utils.py
│   │   ├── test_network_security_utils.py
│   │   ├── test_prompt_extraction_utils.py
│   │   ├── test_prompt_template_utils.py
│   │   ├── test_search_utils.py
│   │   ├── test_sensitive_logging_utils.py
│   │   ├── test_streaming_utils.py
│   │   ├── test_text_utils.py
│   │   ├── test_vector_db_utils.py
│   │   └── test_vector_math_utils.py
│   ├── workflows/
│   │   ├── test_shipped_config_integrity.py
│   │   ├── test_shipped_workflow_state_isolation.py
│   │   ├── handlers/
│   │   │   └── impl/
│   │   │       ├── test_context_compactor_handler.py
│   │   │       ├── test_curl_command_handler.py
│   │   │       ├── test_mcp_tool_call_handler.py
│   │   │       ├── test_memory_node_handler.py
│   │   │       ├── test_specialized_node_handler.py
│   │   │       ├── test_standard_node_handler.py
│   │   │       ├── test_sub_workflow_node_handler.py
│   │   │       ├── test_tool_node_handler.py
│   │   │       ├── test_web_fetch_handler.py
│   │   │       └── test_web_page_fetch_handler.py
│   │   ├── managers/
│   │   │   ├── test_workflow_manager.py
│   │   │   └── test_workflow_variable_manager.py
│   │   ├── processors/
│   │   │   ├── test_workflow_processor_cancellation.py
│   │   │   └── test_workflows_processor.py
│   │   ├── streaming/
│   │   │   └── test_response_handler.py
│   │   └── tools/
│   │       ├── test_dynamic_module_loader.py
│   │       ├── test_mcp_client_tool.py
│   │       ├── test_mcp_client_tool_list_tools.py
│   │       ├── test_offline_wikipedia_api_tool.py
│   │       └── test_slow_but_quality_rag_tool.py
│   ├── test_server_logging.py
│   └── conftest.py
```

-----

## 3\. Core Testing Concepts

Our suite relies on a few key pytest features to create isolated and maintainable tests.

### **Fixtures (`conftest.py`)**

Fixtures are reusable functions that set up a specific state or object for your tests. Our primary fixtures are defined
in `Tests/conftest.py` and are available automatically to all tests.

* **`app()`**: Creates and configures a single instance of our Flask application for the entire test session. It ensures
  all API routes are registered before any tests run.
* **`client(app)`**: Uses the `app` fixture to create a Flask test client. This client is the **primary tool** for
  testing our API handlers, as it can simulate HTTP requests (`GET`, `POST`, etc.) without needing to run a live server.

### **Mocking and Patching (`pytest-mock`)**

Unit tests should test one "unit" of code in isolation. To achieve this, we **mock** its dependencies, such as database
calls, file system operations, or calls to other complex services. The `mocker` fixture (from `pytest-mock`) is our tool
for this.

**Key Mocking Strategy:** We mock the "boundaries" of the component being tested.

* For **API Handler tests**, the most important mock is for the `$workflow_gateway.handle_user_prompt()` function. The
  API layer's job is to translate requests and format responses, so we don't need to run the entire workflow engine. We
  patch this function to return predictable data.
* For **Service-level tests**, we mock their specific dependencies. For example, `test_llm_dispatch_service.py` mocks
  prompt utility functions and the underlying `$LlmApiService$` to isolate its own prompt-building logic.

*Example of mocking the workflow gateway in an API test:*

```python
def test_chat_completions_non_streaming(client, mocker):
    # Mock the gateway to return a simple string
    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "This is a test response."

    # Make a simulated POST request
    response = client.post('/v1/chat/completions', json={...})

    # Assert that our mock was called and the response is correct
    mock_handle_prompt.assert_called_once()
    assert response.status_code == 200
```

-----

## 4\. Test File Breakdown

Here is a summary of what each test file is responsible for.

### **`Tests/api/`**

* **`handlers/impl/test_openai_api_handler.py` & `test_ollama_api_handler.py`**

    * **Purpose**: To ensure the public-facing API endpoints correctly handle incoming requests, call the backend
      gateway, and format the final response.
    * **Strategy**: These tests use the `client` fixture to make simulated HTTP requests to each endpoint (e.g.,
      `/v1/chat/completions`, `/api/generate`). They test both **streaming** and **non-streaming** behavior by mocking
      the return value of `handle_user_prompt` to be either a generator or a string. They also verify critical
      pre-processing logic.

* **`handlers/test_waitress_streaming.py`**

    * **Purpose**: To verify that streaming responses satisfy the WSGI server contract.
    * **Strategy**: Passes shared SSE and NDJSON responses through Waitress's `WSGITask` with an in-memory output
      channel. Checks framing, termination, and cleanup without opening sockets.

* **`test_workflow_gateway.py`**

    * **Purpose**: To test the bridge between the API layer and the workflow engine.
    * **Strategy**: It tests the main routing function, `handle_user_prompt`, ensuring it correctly chooses between a
      custom workflow and the standard prompt categorization service.

* **`test_api_helpers.py`**

    * **Purpose**: To test the utility functions in the `api` layer.
    * **Strategy**: Uses parameterized tests (`@pytest.mark.parametrize`) to efficiently test helper functions against
      various input formats.

* **`test_api_server.py`**

    * **Purpose**: To test the logic of the `ApiServer` class itself.
    * **Strategy**: Mocks the file system (`os.walk`) and module importer (`importlib`) to verify that the server
      correctly discovers and loads all API handler classes on startup.

* **`test_concurrency_middleware.py`**

    * **Purpose**: To test the WSGI concurrency-limiting middleware and its semaphore-releasing iterator.
    * **Strategy**: Uses real `threading.BoundedSemaphore` instances and threads to verify correct semaphore
      lifecycle under all conditions: non-streaming responses, streaming responses held across chunks, inner app
      exceptions, mid-iteration exceptions, early `close()` without double-release, close delegation to the
      underlying iterable, concurrency=2 blocking a third request, 503 on acquire timeout, and the no-middleware
      path when the semaphore is None. Synchronization uses `threading.Event` and `threading.Semaphore` instead
      of `time.sleep()` for deterministic assertions. Also covers the `--concurrency-level` short-circuit:
      `endpoint` mode causes the middleware to pass through without touching the semaphore, while `wilmer` mode
      preserves the original acquire/503 behaviour.

* **`test_llm_api_concurrency_gate.py`**

    * **Purpose**: To test the `endpoint`-mode concurrency gate that lives inside `LlmApiService.get_response_from_llm`.
    * **Strategy**: Uses real `threading.BoundedSemaphore` instances and (for the cross-request test) real threads
      with `threading.Event` synchronization. A fixture patches `CONCURRENCY_LEVEL`, `CONCURRENCY_LIMIT`,
      `CONCURRENCY_TIMEOUT`, and `_request_semaphore` per test and restores them on teardown so tests cannot
      leak global state. Covers: `wilmer` mode is a no-op at the LLM-call layer (non-streaming and streaming);
      `endpoint` mode holds the gate during a non-streaming handler call and releases on success or exception;
      timeouts at `--concurrency 1` raise `TimeoutError` without invoking the handler; non-streaming failover
      releases the gate *before* delegating to the backup; streaming holds the gate from the first iteration
      through generator exhaustion or `close()`; streaming failover before the first token also releases before
      delegating; and two concurrent requests against the same gate serialize at the LLM call rather than at
      the request boundary.

### **`Tests/llmapis/`**

* **`test_llmapis_claude_api_handler.py`**

    * **Purpose**: To test the Claude API handler's message building and multimodal content block formatting.
    * **Strategy**: Tests `_build_messages_from_conversation` for text-only messages, base64 images, data URI images,
      HTTP URL images, and mixed content. Also tests PIL-based format detection for raw base64 strings, MIME regex
      coverage for SVG+XML and vendor types, and graceful handling of invalid or unsupported image sources.

* **`test_llmapis_koboldcpp_api_handler.py`**

    * **Purpose**: To test the handler for the KoboldCpp `generate` and `stream` endpoints.
    * **Strategy**: Verifies correct URL generation for streaming vs. non-streaming. Tests the parsing of KoboldCpp's
      specific SSE message format and non-streaming JSON response. It uses `mocker` to simulate `requests.post` calls
      for end-to-end tests, asserting the correct payload is sent and the response is handled. Also tests image
      extraction from conversation history for multimodal capabilities.

* **`test_ollama_chat_api_handler.py`**

    * **Purpose**: To test the handler for Ollama's `/api/chat` endpoint.
    * **Strategy**: Verifies correct URL generation. Tests the unique payload structure for Ollama, which nests
      generation parameters under an `options` key. It also tests parsing of Ollama's line-delimited JSON stream and
      includes parameterized tests for various valid and malformed stream chunks. Also tests the
      `_build_messages_from_conversation` method for multimodal support, verifying that messages with an `images` key
      are correctly passed through to the Ollama API format.

* **`test_ollama_generate_api_handler.py`**

    * **Purpose**: To test the handler for Ollama's legacy `/api/generate` endpoint, which takes a single string prompt.
    * **Strategy**: Similar to the Ollama chat handler test, but for the completions-style endpoint. It verifies URL
      generation, payload creation (including `raw=True`), and parsing of the line-delimited JSON stream specific to
      this endpoint.

* **`test_openai_api_handler.py`**

    * **Purpose**: To test the primary handler for OpenAI-compatible `/v1/chat/completions` endpoints.
    * **Strategy**: Verifies correct URL generation. Tests the parsing of standard OpenAI SSE streams and non-streaming
      JSON responses. Uses parameterized tests to ensure graceful handling of malformed or incomplete response data from
      the API. Also tests the `_build_messages_from_conversation` method for multimodal support, verifying that
      messages with an `images` key are transformed into OpenAI's multimodal content block format on their originating
      message, including handling of various image source types: HTTP URLs, data URIs, and raw base64 strings.
      File URIs (`file://`) are rejected for security reasons.

* **`test_openai_completions_api_handler.py`**

    * **Purpose**: To test the handler for legacy OpenAI-compatible `/v1/completions` endpoints.
    * **Strategy**: Verifies the correct URL and payload generation, including logic for optionally omitting the `model`
      key. It tests the parsing logic for both streaming and non-streaming responses from this older API format.

* **`test_llm_api_failover.py`**

    * **Purpose**: To test per-endpoint failover via `backupEndpointName` inside the LLM call path.
    * **Strategy**: Mocks endpoint config loading and the underlying request to drive failure, then asserts the
      request is retried against the named backup. Covers failover on any backend exception (including
      `requests.exceptions.Timeout`), failover-cycle detection (`A` -> `B` -> `A` and self-reference) raising a clear
      error, the at-most-once-per-distinct-endpoint guarantee, and that streaming failover is only attempted before
      the first token is emitted.

### **`Tests/models/`**

* **`test_llm_handler.py`**

    * **Purpose**: Contract tests that verify the `LlmHandler` class has all expected public attributes and behaves
      correctly based on `llm_type`.
    * **Strategy**: Validates that all expected attributes exist on `LlmHandler` instances (catching issues where code
      references removed attributes). Also tests the `takes_message_collection` flag logic for different API types and
      documents intentionally removed attributes (like `takes_image_collection`) to prevent accidental re-introduction.

### **`Tests/services/`**

* **`test_llm_dispatch_service.py`**

    * **Purpose**: To test the core prompt-building logic that prepares data for an LLM call.
    * **Strategy**: A pure business logic test. It verifies the service correctly handles two major paths: building a
      single flattened string for legacy **Completions** APIs, and assembling a structured message list for modern *
      *Chat Completions** APIs.

* **`test_llm_service.py`**

    * **Purpose**: To verify that the `LlmHandlerService` correctly reads endpoint configuration files to construct and
      initialize `LlmHandler` objects.
    * **Strategy**: Mocks file I/O functions to provide fake config data. It then asserts that the `LlmApiService` and
      `LlmHandler` are instantiated with the correct parameters derived from that config.

* **`test_response_builder_service.py`**

    * **Purpose**: To verify that every API response (both full JSON and streaming chunks) is constructed with the
      correct schema and data.
    * **Strategy**: Straightforward tests that call the service's `build_*` methods with sample data and assert that the
      output dictionaries match the expected API format.

* **`test_web_page_fetch_service.py`**

    * **Purpose**: To verify the process-wide publisher-cautious page retrieval policy.
    * **Strategy**: Uses fake Requests sessions, responses, raw streams, URL checker, monotonic and wall clocks, and
      sleep function. No real DNS, HTTP, proxy, or wait occurs. Tests robots decisions and caching, pacing across
      subdomains, redirect revalidation, library-default User-Agent and matching robots rules, cooldowns, content-type checks, independent header,
      transferred, and decoded limits, gzip/deflate handling, and no-retry behavior.

* **`test_mcp_client_tool.py`**

    * **Purpose**: To test `MCPClient.call_tool` and the async transport dispatch in `mcp_client_tool`.
    * **Strategy**: Fully mocks the `mcp` SDK (transports, `ClientSession`) with async context managers, so no real
      subprocess or network is used. Covers transport validation/dispatch (stdio/sse/streamable_http), config loading
      by server name, result flattening (structured vs. text content), error wrapping into `MCPToolCallError`, the
      `asyncio.wait_for` timeout bound on a hung handshake, and rejection of path separators (and a `:` drive-letter
      prefix) in the server name. The transport tests import `mcp` directly. Install the version pinned in
      `requirements.txt` before running them. A missing package causes a test error.

### **`Tests/scripts/`**

* **`test_launch.py`**

    * **Purpose**: To verify environment validation, argument forwarding, and setup failure behavior.
    * **Strategy**: Uses temporary installations and intercepted setup/server subprocesses. The shell wrapper runs
      against a Python command stub. Windows file layouts and reparse tags are simulated; native platform checks
      are required separately.

* **`test_install_requirements.py`**

    * **Purpose**: To verify pip policy preservation and rejection of conflicting installation destinations.
    * **Strategy**: Exercises pip configuration parsing in temporary locations with installation intercepted.
      A test-only bootstrap isolates configuration discovery and interpreter re-execution. Unit tests do not
      install packages or contact services.

### **`Tests/utilities/`**

* **`test_encryption_utils.py`**

    * **Purpose**: To test the per-user encryption utilities including Fernet key derivation, encrypt/decrypt round-trips,
      and API key hashing.
    * **Strategy**: Tests `derive_fernet_key` with various username/key combinations, verifies encrypt/decrypt symmetry
      for `encrypt_bytes`/`decrypt_bytes`, and validates `hash_api_key` output format and determinism.

* **`test_sensitive_logging_utils.py`**

    * **Purpose**: To test the thread-local sensitive logging context and redaction behavior.
    * **Strategy**: Verifies that `sensitive_log` and `sensitive_log_lazy` correctly redact log messages when the
      encryption context is active, and pass them through unchanged when it is not.

* **`test_encryption_data_preservation.py`**

    * **Purpose**: To verify encryption opt-in, historical ciphertext compatibility, and preservation of existing
      runtime data when keys or file operations fail.
    * **Strategy**: Uses synthetic temporary files and real Fernet keys to check incompatible-key rejection, plaintext
      reads, atomic state backups, short writes, and metadata failures.

### **`Tests/workflows/handlers/impl/`**

* **`test_context_compactor_handler.py`**

    * **Purpose**: To test the ContextCompactor node handler including boundary calculation, compaction triggers, and
      state persistence.
    * **Strategy**: Tests `_calculate_boundaries` with various token budgets, `_should_compact` with different state
      combinations (first run, boundary shift, hash changes), and the full `handle` method with mocked settings and
      LLM calls.

* **`test_web_fetch_handler.py`**

    * **Purpose**: To test the `WebFetch` node's HTTP request handling and output formatting.
    * **Strategy**: Mocks the single-hop Requests helper and `subprocess.Popen` (no real network or curl process) and asserts both
      transport paths, method/header/body/proxy handling, generic User-Agent behavior, variable substitution, the four
      output formats including the stdlib HTML stripper, redirects and address guards, `onError` raise/return branches,
      timeout validation/coercion, TLS verification and CA bundles, response-size enforcement, process errors, and
      streaming pass-through.

* **`test_web_page_fetch_handler.py`**

    * **Purpose**: To test `WebPageFetch` config validation, policy construction, and output formatting.
    * **Strategy**: Injects a mocked page service and asserts default-on policy values, every explicit policy override,
      URL/proxy/host/CA variable substitution, GET/body/header/transport invariants, output formats, `onError`, and
      streaming. No network boundary is reached.

* **`test_curl_command_handler.py`**

    * **Purpose**: To test the `CurlCommand` node's subprocess invocation and output formatting.
    * **Strategy**: Mocks `subprocess.Popen` (no real curl/process) and asserts `shell=False` list-argv construction,
      per-arg variable substitution, proxy (`-x`) prepending, the three output formats, `onError`/timeout/non-zero-exit
      branches, timeout validation/coercion, the missing-binary `FileNotFoundError`, and streaming pass-through.

* **`test_mcp_tool_call_handler.py`**

    * **Purpose**: To test the `MCPToolCall` node's config validation and delegation to `MCPClient.call_tool`.
    * **Strategy**: Mocks `MCPClient.call_tool` (no real MCP/subprocess) and asserts required-field and enum validation,
      timeout validation, nested-argument variable substitution, the `onError` raise/return branches, and streaming
      pass-through.

-----

## 5\. How to Run Tests & Check Coverage

To run the entire suite, execute the following command from the **project root directory**:

```bash
pytest --cov=Middleware --cov-report=term-missing
```

* `pytest`: Runs the test discovery and execution.
* `--cov=Middleware`: Specifies that we want to measure code coverage against the `Middleware` source directory.
* `--cov-report=term-missing`: Prints a coverage report to the console after the tests finish, highlighting the specific
  line numbers that were **not** executed.

This report is your best tool for identifying parts of the code that still need tests. Aim for high coverage on all new
logic you add.

-----

## 6\. Writing a New Test: A Quick Guide

Let's say you've added a new endpoint: `/v1/my_new_endpoint` in a new handler file. Here’s how you would test it.

1. **Create the Test File**: Put this Flask client test in `Tests/integration/test_my_new_handler.py`.

2. **Write the Test Function**: Define a test function that accepts the `client` and `mocker` fixtures.

3. **Mock Dependencies**: Patch the `handle_user_prompt` function within your new handler's namespace. Define what it
   should return for this test case.

4. **Make the Request**: Use the `client` to make a `POST` or `GET` request to your new endpoint, including any
   necessary JSON payload.

5. **Assert the Results**: Check that the response status code is correct (e.g., `200`). Verify that the response data (
   e.g., `response.get_json()`) is what you expect. Finally, assert that your mocked functions were called with the correct
   arguments.

**Example Template:**

```python
# In Tests/integration/test_my_new_handler.py

def test_my_new_endpoint_success(client, mocker):
    # 1. Mock the backend gateway to provide a predictable return value
    mock_gateway = mocker.patch('Middleware.api.handlers.impl.my_new_handler.handle_user_prompt')
    mock_gateway.return_value = "Backend processed the request"

    # 2. Define the request payload
    payload = {"input": "some data"}

    # 3. Make the simulated request to your new endpoint
    response = client.post('/v1/my_new_endpoint', json=payload)

    # 4. Assert the outcome
    assert response.status_code == 200
    assert response.get_json()["data"] == "Backend processed the request"

    # 5. Verify the backend was called correctly
    mock_gateway.assert_called_once()
```

### Shared-boundary regression coverage

Additional tests cover failures that simple mock-only assertions can miss:

- `Tests/api/handlers/test_stream_response_ownership.py`: pre-iteration and partial WSGI closure, real Eventlet scheduling, upstream closure, and post-response work.
- `Tests/llmapis/handlers/base/test_abort_pool_cleanup.py`: pool disposal through a real Requests Session.
- `Tests/services/test_fetch_transport_boundaries.py` and `Tests/workflows/handlers/impl/test_redirect_semantics.py`: real Requests with memory-only adapters, bounded redirect bodies, and method/body compatibility.
- `Tests/services/test_web_page_fetch_service.py`: concurrent pacing and cooldown updates, plus acquisition cleanup.
- `Tests/utilities/test_atomic_file_writes.py`: partial writes and failed replacement preservation.
- `Tests/utilities/test_encryption_data_preservation.py`: encryption opt-in, historical ciphertext, incompatible keys, atomic backups, metadata failures, and encrypted short writes.
- `Tests/workflows/handlers/impl/test_extension_log_redaction.py`: CurlCommand diagnostics and exception details, using synthetic content.
- `Tests/workflows/managers/test_discussion_directory_templates.py`: nested format specifications retain request directory scope.
- `Tests/api/handlers/test_reader_cleanup_redaction.py`: actual Eventlet completion/disconnect with a failing source close, private and ordinary diagnostics, and request release.
- `Tests/services/test_page_fetch_error_boundaries.py`: real handler/service error envelopes, URL parsing, numeric publisher metadata, robots failure policy and log redaction.
- `Tests/wilmer_proxy/test_proxy_redirect_boundaries.py`: real Requests and Flask with memory-only responses, delayed body consumption, invalid URL response headers, and status/body relay.

These tests use temporary files and mocked network/process boundaries. They do not certify live socket interruption timing or frontend behavior.
