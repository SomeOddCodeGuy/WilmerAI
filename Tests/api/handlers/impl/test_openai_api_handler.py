import pytest

from Middleware.common import instance_global_variables

_HANDLER = 'Middleware.api.handlers.impl.openai_api_handler'


@pytest.fixture(autouse=True)
def isolate_user_config(mocker):
    """Pin the per-user config reads to benign defaults so these endpoint tests
    cannot be broken (or silently repurposed) by edits to the repo's
    Public/Configs user files, which the handler would otherwise read for the
    _current-user.json user. Tests that need other values re-patch locally."""
    mocker.patch(f'{_HANDLER}.get_is_chat_complete_add_user_assistant', return_value=False)
    mocker.patch(f'{_HANDLER}.get_is_chat_complete_add_missing_assistant', return_value=False)
    mocker.patch(f'{_HANDLER}.get_encrypt_using_api_key', return_value=False)
    mocker.patch(f'{_HANDLER}.get_redact_log_output', return_value=False)
    mocker.patch(f'{_HANDLER}.check_openwebui_tool_request', return_value=None)
    mocker.patch('Middleware.api.api_helpers.get_allow_shared_workflows', return_value=False)


@pytest.fixture
def multi_user_mode():
    """Configure two users for the duration of a test, restoring afterwards."""
    original_users = instance_global_variables.USERS
    instance_global_variables.USERS = ['user-one', 'user-two']
    yield
    instance_global_variables.USERS = original_users
    instance_global_variables.clear_request_user()
    instance_global_variables.clear_workflow_override()


def test_duplicate_request_logs_request_ids_without_the_client_key(mocker):
    from Middleware.api.handlers.impl.openai_api_handler import _admit_idempotency_key

    mocker.patch(f"{_HANDLER}.api_helpers.extract_idempotency_key", return_value="client-marker")
    mocker.patch(f"{_HANDLER}.idempotency_service.register", return_value="previous")
    cancel = mocker.patch(f"{_HANDLER}.cancellation_service.request_cancellation")
    info = mocker.patch(f"{_HANDLER}.logger.info")

    assert _admit_idempotency_key("current", None) == "client-marker"
    cancel.assert_called_once_with("previous")
    assert "client-marker" not in str(info.call_args_list)
    assert "previous" in str(info.call_args_list) and "current" in str(info.call_args_list)


def test_get_models(client, mocker):
    """Tests the /v1/models endpoint."""
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_models_response.return_value = {"data": [{"id": "test-model"}]}

    response = client.get('/v1/models')
    assert response.status_code == 200
    assert response.json["data"][0]["id"] == "test-model"


@pytest.mark.parametrize("path,payload", [
    ('/chat/completions', {
        "model": "chat-ui", "messages": [{"role": "user", "content": "Hello"}], "stream": False,
    }),
    ('/v1/completions', {"model": "chat-ui", "prompt": "Hello", "stream": False}),
])
def test_shared_mode_requires_advertised_workflow_model(client, mocker, path, payload):
    """OpenAI-compatible request routes reject shared mode without a workflow model."""
    mocker.patch(
        f'{_HANDLER}.api_helpers.require_shared_workflow_selection',
        return_value="Shared workflow mode requires a workflow model.",
    )
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt')

    response = client.post(path, json=payload)

    assert response.status_code == 400
    assert "Shared workflow mode" in response.json["error"]
    mock_handle_prompt.assert_not_called()


def test_chat_completions_non_streaming(client, mocker):
    """Tests the /v1/chat/completions endpoint with stream=False."""
    # Mock the configuration functions to ensure predictable behavior
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=True)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=True)

    # Mock the backend gateway and response builder
    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "This is a test response."
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "chatcmpl-123"}

    # Define the original payload
    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": False
    }

    # Define the expected transformed messages that the handler will create
    expected_transformed_messages = [
        {"role": "user", "content": "User: Hello"},
        {"role": "assistant", "content": "Assistant:"}
    ]

    # Make the request
    response = client.post('/chat/completions', json=payload)

    # Assertions
    assert response.status_code == 200
    assert response.json["id"] == "chatcmpl-123"

    # Check that handle_user_prompt was called with request_id and correct arguments
    assert mock_handle_prompt.call_count == 1
    call_args = mock_handle_prompt.call_args[0]
    assert isinstance(call_args[0], str)  # First arg is request_id (UUID string)
    assert call_args[1] == expected_transformed_messages
    assert mock_handle_prompt.call_args[1] == {'stream': False, 'api_key': None, 'tools': None, 'tool_choice': None}

    mock_builder.build_openai_chat_completion_response.assert_called_once_with("This is a test response.")


def test_chat_completions_streaming(client, mocker):
    """Tests the /v1/chat/completions endpoint with stream=True."""
    # Mock the configuration functions
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=True)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=True)

    def stream_generator():
        yield "data: chunk1\n\n"
        yield "data: chunk2\n\n"

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }

    # Define the expected transformed messages
    expected_transformed_messages = [
        {"role": "user", "content": "User: Hello"},
        {"role": "assistant", "content": "Assistant:"}
    ]

    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert 'text/event-stream' in response.content_type
    # The response may include keep-alive newlines from the watchdog
    assert b"data: chunk1" in response.data
    assert b"data: chunk2" in response.data

    # Check that handle_user_prompt was called with request_id and correct arguments
    assert mock_handle_prompt.call_count == 1
    call_args = mock_handle_prompt.call_args[0]
    assert isinstance(call_args[0], str)  # First arg is request_id (UUID string)
    assert call_args[1] == expected_transformed_messages
    assert call_args[2] == True  # stream=True


def test_chat_completions_streaming_omits_application_connection_header(client, mocker):
    """Tests that streaming /chat/completions leaves connection headers to the WSGI server."""
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield "data: chunk1\n\n"

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert 'Connection' not in response.headers
    assert response.data
    response.close()


def test_completions_streaming_omits_application_connection_header(client, mocker):
    """Tests that streaming /v1/completions leaves connection headers to the WSGI server."""

    def stream_generator():
        yield "data: chunk1\n\n"

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"prompt": "Test prompt", "stream": True}
    response = client.post('/v1/completions', json=payload)

    assert response.status_code == 200
    assert 'Connection' not in response.headers
    assert response.data
    response.close()


def test_chat_completions_streaming_stops_after_done(client, mocker):
    """Tests that the streaming generator stops yielding after the [DONE] sentinel.

    Simulates a workflow where post-stream chunks follow [DONE] (e.g., from
    non-responding workflow nodes executing after the stream completes).
    The generator must stop after [DONE] to prevent the connection from
    staying open during post-stream workflow processing.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield 'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        yield 'data: [DONE]\n\n'
        # This chunk simulates post-stream workflow processing and must NOT reach the client.
        yield 'data: {"choices":[{"delta":{"content":"ghost"}}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_completions_streaming_stops_after_done(client, mocker):
    """Tests that the /v1/completions streaming generator stops after [DONE]."""

    def stream_generator():
        yield 'data: {"choices":[{"text":"Hello"}]}\n\n'
        yield 'data: [DONE]\n\n'
        yield 'data: {"choices":[{"text":"ghost"}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"prompt": "Test prompt", "stream": True}
    response = client.post('/v1/completions', json=payload)

    assert response.status_code == 200
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_chat_completions_streaming_delivers_all_chunks_before_done(client, mocker):
    """Tests that all content chunks before [DONE] are delivered to the client.

    Ensures the stream-complete detection only stops AFTER yielding the [DONE]
    chunk, not before it. All preceding content must reach the client intact.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield 'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{"content":" world"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{"content":"!"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        yield 'data: [DONE]\n\n'
        yield 'data: {"choices":[{"delta":{"content":"ghost"}}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert b'"content":"Hello"' in response.data
    assert b'"content":" world"' in response.data
    assert b'"content":"!"' in response.data
    assert b'"finish_reason":"stop"' in response.data
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_completions_streaming_delivers_all_chunks_before_done(client, mocker):
    """Tests that all content chunks before [DONE] are delivered for /v1/completions."""

    def stream_generator():
        yield 'data: {"choices":[{"text":"The "}]}\n\n'
        yield 'data: {"choices":[{"text":"sky "}]}\n\n'
        yield 'data: {"choices":[{"text":"is blue."}]}\n\n'
        yield 'data: [DONE]\n\n'
        yield 'data: {"choices":[{"text":"ghost"}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"prompt": "Test prompt", "stream": True}
    response = client.post('/v1/completions', json=payload)

    assert response.status_code == 200
    assert b'"text":"The "' in response.data
    assert b'"text":"sky "' in response.data
    assert b'"text":"is blue."' in response.data
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_chat_completions_streaming_immediate_done(client, mocker):
    """Tests a stream that sends [DONE] as the very first chunk (immediate completion).

    Some backends may send [DONE] immediately with no content chunks, for example
    when the model generates an empty response or encounters a stop sequence.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield 'data: [DONE]\n\n'
        yield 'data: {"choices":[{"delta":{"content":"ghost"}}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_completions_streaming_immediate_done(client, mocker):
    """Tests /v1/completions with [DONE] as the first and only chunk."""

    def stream_generator():
        yield 'data: [DONE]\n\n'
        yield 'data: {"choices":[{"text":"ghost"}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"prompt": "Test prompt", "stream": True}
    response = client.post('/v1/completions', json=payload)

    assert response.status_code == 200
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_chat_completions_streaming_excludes_multiple_ghost_chunks(client, mocker):
    """Tests that ALL chunks after [DONE] are excluded, not just the first one.

    In practice, post-stream workflow processing may produce many chunks as
    non-responding nodes execute and the workflow processor performs cleanup.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        yield 'data: [DONE]\n\n'
        yield 'data: {"choices":[{"delta":{"content":"ghost1"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{"content":"ghost2"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{"content":"ghost3"}}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert b'"content":"Hi"' in response.data
    assert b'[DONE]' in response.data
    assert b'ghost1' not in response.data
    assert b'ghost2' not in response.data
    assert b'ghost3' not in response.data


def test_chat_completions_streaming_runs_post_return_nodes_after_done(client, mocker):
    """Post-returnToUser nodes must run to completion after [DONE].

    The fix keeps the backend generator being driven past the [DONE] sentinel so
    non-responding post-return nodes execute, even though their output is not
    delivered to the client. This asserts the backend is fully drained (the side
    effect fires), not merely that post-[DONE] ghost chunks are excluded.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    executed = []

    def stream_generator():
        yield 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        yield 'data: [DONE]\n\n'
        # Simulates a post-returnToUser non-responding node running after the
        # client stream has already terminated.
        executed.append("post_return_node_ran")
        yield 'data: {"choices":[{"delta":{"content":"ghost"}}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"messages": [{"role": "user", "content": "Hello"}], "stream": True}
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    body = response.data
    assert b'[DONE]' in body
    assert b'ghost' not in body
    # The backend was driven past [DONE]: the post-return node executed.
    assert executed == ["post_return_node_ran"]


def test_completions_streaming_runs_post_return_nodes_after_done(client, mocker):
    """The /v1/completions fallback path also drives post-return nodes past [DONE]."""
    executed = []

    def stream_generator():
        yield 'data: {"choices":[{"text":"Hi"}]}\n\n'
        yield 'data: [DONE]\n\n'
        executed.append("post_return_node_ran")
        yield 'data: {"choices":[{"text":"ghost"}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"prompt": "Hello", "stream": True}
    response = client.post('/v1/completions', json=payload)

    assert response.status_code == 200
    body = response.data
    assert b'[DONE]' in body
    assert b'ghost' not in body
    assert executed == ["post_return_node_ran"]


def test_eventlet_path_runs_post_return_nodes_to_completion(app, mocker):
    """The Eventlet reader must finish post-response work after [DONE].

    The delay lets the client-facing generator finish first. Normal completion
    must leave the reader running so it can process the remaining workflow nodes.
    """
    eventlet = pytest.importorskip("eventlet")
    from Middleware.api.handlers.base import base_streaming
    from Middleware.api.handlers.impl import openai_api_handler as h

    executed = []

    def stream_generator():
        yield 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        yield 'data: [DONE]\n\n'
        # Let the client-facing generator return (and run its finally) before the reader
        # resumes, so this exercises the stop_signal-on-natural-completion path.
        eventlet.sleep(0.1)
        # A post-returnToUser node that yields a chunk after the stream terminated; the reader
        # must not be cut off here.
        yield 'data: {"choices":[{"delta":{"content":"post"}}]}\n\n'
        executed.append("post_return_ran")

    mocker.patch.object(h, 'handle_user_prompt', return_value=stream_generator())

    with app.test_request_context('/v1/chat/completions'):
        response = base_streaming.stream_with_eventlet_optimized(
            h._STREAMING_CONFIG, h.handle_user_prompt,
            'req-evt', [{"role": "user", "content": "hi"}], True)
        client_chunks = list(response.response)

    # Give the background reader greenlet time to drain the generator and run the post-return node.
    for _ in range(200):
        if executed:
            break
        eventlet.sleep(0.01)

    joined = b"".join(c if isinstance(c, bytes) else c.encode("utf-8") for c in client_chunks)
    assert b'[DONE]' in joined
    # The post-terminator chunk was not delivered to the client...
    assert b'"post"' not in joined
    # ...but the post-return node still executed to completion in the background greenlet.
    assert executed == ["post_return_ran"]


def test_post_done_exception_is_swallowed_in_fallback(client, mocker):
    """A post-[DONE] node failure must not propagate out of the WSGI generator.

    The client already received a visually-complete stream; re-raising would corrupt
    connection teardown. The fallback path logs and swallows it instead.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        yield 'data: [DONE]\n\n'
        raise RuntimeError("post-return node blew up")

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"messages": [{"role": "user", "content": "Hello"}], "stream": True}
    response = client.post('/chat/completions', json=payload)

    # The response completes cleanly (no exception escapes) and the client saw [DONE].
    assert response.status_code == 200
    assert b'[DONE]' in response.data


def test_chat_completions_streaming_handles_bytes_input(client, mocker):
    """Tests that stream-complete detection works when the generator yields bytes.

    The handler encodes str chunks to bytes but passes bytes through as-is.
    Both paths must trigger the [DONE] detection.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    def stream_generator():
        yield b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        yield b'data: [DONE]\n\n'
        yield b'data: {"choices":[{"delta":{"content":"ghost"}}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {
        "messages": [{"role": "user", "content": "Hello"}],
        "stream": True
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data


def test_completions_streaming_handles_bytes_input(client, mocker):
    """Tests /v1/completions stream-complete detection with bytes input from the generator."""

    def stream_generator():
        yield b'data: {"choices":[{"text":"Hi"}]}\n\n'
        yield b'data: [DONE]\n\n'
        yield b'data: {"choices":[{"text":"ghost"}]}\n\n'

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = stream_generator()

    payload = {"prompt": "Test prompt", "stream": True}
    response = client.post('/v1/completions', json=payload)

    assert response.status_code == 200
    assert b'[DONE]' in response.data
    assert b'ghost' not in response.data



def test_chat_completions_with_openai_multimodal_images(client, mocker):
    """
    Tests that OpenAI multimodal format (content as list with image_url parts)
    is correctly parsed into text content + images key.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "What's in this image?"},
                    {"type": "image_url", "image_url": {"url": "https://example.local/cat.jpg"}}
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert len(called_messages) == 1
    assert called_messages[0]["role"] == "user"
    assert called_messages[0]["content"] == "What's in this image?"
    assert called_messages[0]["images"] == ["https://example.local/cat.jpg"]


def test_chat_completions_with_claude_multimodal_images(client, mocker):
    """
    Tests that Claude multimodal format (content as list with image parts
    containing source objects) is correctly parsed.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe this image"},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": "iVBORw0KGgoAAAANSUhEUg=="
                        }
                    }
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert len(called_messages) == 1
    assert called_messages[0]["content"] == "Describe this image"
    assert called_messages[0]["images"] == ["data:image/jpeg;base64,iVBORw0KGgoAAAANSUhEUg=="]


def test_chat_completions_with_claude_url_image(client, mocker):
    """
    Tests that Claude multimodal format with URL-based image source is parsed correctly.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "What is this?"},
                    {
                        "type": "image",
                        "source": {
                            "type": "url",
                            "url": "https://example.local/photo.png"
                        }
                    }
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert called_messages[0]["images"] == ["https://example.local/photo.png"]


def test_chat_completions_with_mixed_image_and_text_messages(client, mocker):
    """
    Tests that a conversation with some messages having images and some
    without preserves per-message image association correctly.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Look at this"},
                    {"type": "image_url", "image_url": {"url": "https://example.local/img.jpg"}}
                ]
            },
            {"role": "assistant", "content": "I see it"},
            {"role": "user", "content": "What do you think?"},
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert len(called_messages) == 5

    assert called_messages[0]["content"] == "Hello"
    assert "images" not in called_messages[0]

    assert called_messages[2]["content"] == "Look at this"
    assert called_messages[2]["images"] == ["https://example.local/img.jpg"]

    assert called_messages[4]["content"] == "What do you think?"
    assert "images" not in called_messages[4]


def test_chat_completions_with_images_and_add_user_assistant(client, mocker):
    """
    Tests that the "User:" prefix is applied to the extracted text content,
    not the raw list, when add_user_assistant is enabled.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=True)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe this"},
                    {"type": "image_url", "image_url": {"url": "https://example.local/img.jpg"}}
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert called_messages[0]["content"] == "User: Describe this"
    assert called_messages[0]["images"] == ["https://example.local/img.jpg"]


def test_chat_completions_with_no_text_in_image_message(client, mocker):
    """
    Tests edge case where a multimodal message has only image_url parts
    and no text part. Content should be an empty string.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "https://example.local/img.jpg"}}
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert called_messages[0]["content"] == ""
    assert called_messages[0]["images"] == ["https://example.local/img.jpg"]


def test_chat_completions_with_multiple_text_parts(client, mocker):
    """
    Tests that multiple text parts in a multimodal message are joined with newlines.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Line one"},
                    {"type": "text", "text": "Line two"},
                    {"type": "image_url", "image_url": {"url": "https://example.local/img.jpg"}}
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert called_messages[0]["content"] == "Line one\nLine two"
    assert called_messages[0]["images"] == ["https://example.local/img.jpg"]


def test_chat_completions_claude_image_empty_data_skipped(client, mocker):
    """
    Tests that a Claude-format image with empty data is skipped.
    """
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    mock_handle_prompt = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.handle_user_prompt')
    mock_handle_prompt.return_value = "Response"
    mock_builder = mocker.patch('Middleware.api.handlers.impl.openai_api_handler.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Hello"},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": ""
                        }
                    }
                ]
            }
        ],
        "stream": False
    }

    client.post('/chat/completions', json=payload)

    called_messages = mock_handle_prompt.call_args[0][1]
    assert called_messages[0]["content"] == "Hello"
    assert "images" not in called_messages[0]


def test_chat_completions_returns_400_on_empty_body(client, mocker):
    """Tests that /v1/chat/completions returns 400 when the request body is empty."""
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_user_assistant',
                 return_value=False)
    mocker.patch('Middleware.api.handlers.impl.openai_api_handler.get_is_chat_complete_add_missing_assistant',
                 return_value=False)

    response = client.post('/chat/completions', data=b'', content_type='application/json')
    assert response.status_code == 400
    assert "Invalid JSON" in response.json["error"]


def test_completions_returns_400_on_empty_body(client, mocker):
    """Tests that /v1/completions returns 400 when the request body is empty."""
    response = client.post('/completions', data=b'', content_type='application/json')
    assert response.status_code == 400
    assert "Invalid JSON" in response.json["error"]


def test_chat_completions_missing_messages_returns_400(client, mocker):
    """The 'messages' field is required; its absence is a 400, not a crash."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt')

    response = client.post('/chat/completions', json={"stream": False})

    assert response.status_code == 400
    assert "messages" in response.json["error"]
    mock_handle_prompt.assert_not_called()


def test_chat_completions_message_missing_role_returns_400(client, mocker):
    """Each message must carry a 'role'; a role-less message is a 400."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt')

    payload = {"messages": [{"content": "hi"}], "stream": False}
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 400
    assert "role" in response.json["error"]
    mock_handle_prompt.assert_not_called()


def test_chat_completions_message_missing_content_and_tool_calls_returns_400(client, mocker):
    """A message with neither 'content' nor 'tool_calls' is a 400."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt')

    payload = {"messages": [{"role": "user"}], "stream": False}
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 400
    assert "content" in response.json["error"]
    mock_handle_prompt.assert_not_called()


def test_chat_completions_assistant_tool_calls_without_content_accepted(client, mocker):
    """An assistant message may omit 'content' when it carries 'tool_calls';
    the tool-call fields (tool_calls, tool_call_id, name) must survive the
    transformation into the internal message format."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt', return_value="ok")
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    tool_calls = [{"id": "call_1", "type": "function",
                   "function": {"name": "get_weather", "arguments": '{"city":"Oslo"}'}}]
    payload = {
        "messages": [
            {"role": "user", "content": "Weather in Oslo?"},
            {"role": "assistant", "tool_calls": tool_calls},
            {"role": "tool", "content": "12C", "tool_call_id": "call_1", "name": "get_weather"},
        ],
        "stream": False,
    }
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    called_messages = mock_handle_prompt.call_args[0][1]
    assert called_messages[1] == {"role": "assistant", "content": "", "tool_calls": tool_calls}
    assert called_messages[2] == {"role": "tool", "content": "12C",
                                  "tool_call_id": "call_1", "name": "get_weather"}


def test_chat_completions_multi_user_unidentified_returns_400(client, mocker, multi_user_mode):
    """In multi-user mode a request whose model resolves to no configured user
    is rejected with a 400 listing the available users, before any dispatch."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt')

    payload = {"model": "gpt-4", "messages": [{"role": "user", "content": "hi"}], "stream": False}
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 400
    assert 'user-one' in response.json["error"]
    assert 'user-two' in response.json["error"]
    mock_handle_prompt.assert_not_called()


def test_chat_completions_multi_user_model_routes_request_user(client, mocker, multi_user_mode):
    """In multi-user mode a model field naming a configured user sets the
    request-scoped user for the duration of the dispatch."""
    seen = {}

    def capture(*args, **kwargs):
        seen['request_user'] = instance_global_variables.get_request_user()
        return "ok"

    mocker.patch(f'{_HANDLER}.handle_user_prompt', side_effect=capture)
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {"model": "user-two", "messages": [{"role": "user", "content": "hi"}], "stream": False}
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    assert seen['request_user'] == 'user-two'


def test_chat_completions_non_streaming_dict_result_builds_tool_call_response(client, mocker):
    """A dict result from the gateway (tool-call surface) must be unpacked into
    full_text + tool_calls for the response builder, not stringified."""
    tool_calls = [{"id": "call_9", "type": "function",
                   "function": {"name": "lookup", "arguments": "{}"}}]
    mocker.patch(f'{_HANDLER}.handle_user_prompt',
                 return_value={"content": "the answer", "tool_calls": tool_calls})
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {"messages": [{"role": "user", "content": "hi"}], "stream": False}
    response = client.post('/chat/completions', json=payload)

    assert response.status_code == 200
    mock_builder.build_openai_chat_completion_response.assert_called_once_with(
        full_text="the answer", tool_calls=tool_calls)


def test_chat_completions_passes_tools_and_tool_choice_to_gateway(client, mocker):
    """Client-supplied tools/tool_choice must reach the workflow gateway intact."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt', return_value="ok")
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    tools = [{"type": "function", "function": {"name": "get_weather", "parameters": {}}}]
    payload = {
        "messages": [{"role": "user", "content": "hi"}],
        "stream": False,
        "tools": tools,
        "tool_choice": "auto",
    }
    client.post('/chat/completions', json=payload)

    kwargs = mock_handle_prompt.call_args[1]
    assert kwargs["tools"] == tools
    assert kwargs["tool_choice"] == "auto"


def test_chat_completions_stream_defaults_to_false(client, mocker):
    """/v1/chat/completions defaults to non-streaming when 'stream' is omitted
    (matching the OpenAI spec)."""
    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt', return_value="ok")
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    response = client.post('/chat/completions', json={"messages": [{"role": "user", "content": "hi"}]})

    assert response.status_code == 200
    assert 'application/json' in response.content_type
    assert mock_handle_prompt.call_args[1]["stream"] is False
    mock_builder.build_openai_chat_completion_response.assert_called_once()


def test_completions_stream_defaults_to_true(client, mocker):
    """/v1/completions deliberately deviates from the OpenAI spec: legacy
    front-ends assume streaming and omit the flag, so the default is True."""

    def stream_generator():
        yield 'data: [DONE]\n\n'

    mock_handle_prompt = mocker.patch(f'{_HANDLER}.handle_user_prompt',
                                      return_value=stream_generator())

    response = client.post('/v1/completions', json={"prompt": "hi"})

    assert response.status_code == 200
    assert 'text/event-stream' in response.content_type
    # Positional stream argument is True on the streaming dispatch.
    assert mock_handle_prompt.call_args[0][2] is True


def test_chat_completions_encryption_context_true_with_bearer_key(client, mocker):
    """With encryptUsingApiKey enabled and a Bearer key present, the request's
    encryption context must be activated."""
    mocker.patch(f'{_HANDLER}.get_encrypt_using_api_key', return_value=True)
    spy = mocker.patch(f'{_HANDLER}.resolve_request_privacy')
    mocker.patch(f'{_HANDLER}.handle_user_prompt', return_value="ok")
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {"messages": [{"role": "user", "content": "hi"}], "stream": False}
    client.post('/chat/completions', json=payload, headers={'Authorization': 'Bearer secret-key'})

    spy.assert_called_once_with(True)


def test_chat_completions_encryption_context_false_without_bearer_key(client, mocker):
    """encryptUsingApiKey without an actual key must NOT activate encryption
    (and redaction is off), so the context is set to False."""
    mocker.patch(f'{_HANDLER}.get_encrypt_using_api_key', return_value=True)
    spy = mocker.patch(f'{_HANDLER}.resolve_request_privacy')
    mocker.patch(f'{_HANDLER}.handle_user_prompt', return_value="ok")
    mock_builder = mocker.patch(f'{_HANDLER}.response_builder')
    mock_builder.build_openai_chat_completion_response.return_value = {"id": "test"}

    payload = {"messages": [{"role": "user", "content": "hi"}], "stream": False}
    client.post('/chat/completions', json=payload)

    spy.assert_called_once_with(False)


class TestChunkSignalsDone:
    """The stream terminator predicate must match the [DONE] event exactly,
    never a '[DONE]' substring inside generated content."""

    def test_true_for_exact_terminator_event(self):
        from Middleware.api.handlers.impl.openai_api_handler import _chunk_signals_done
        assert _chunk_signals_done(b'data: [DONE]\n\n') is True

    def test_false_for_done_inside_content(self):
        from Middleware.api.handlers.impl.openai_api_handler import _chunk_signals_done
        chunk = b'data: {"choices":[{"delta":{"content":"the stream ends with data: [DONE] on its own line"}}]}\n\n'
        assert _chunk_signals_done(chunk) is False

    def test_false_for_ordinary_content_chunk(self):
        from Middleware.api.handlers.impl.openai_api_handler import _chunk_signals_done
        assert _chunk_signals_done(b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n') is False
