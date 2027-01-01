# Middleware/llmapis/handlers/impl/openai_api_handler.py
"""Translate messages and responses for OpenAI-compatible chat APIs."""

import base64
import binascii
import io
import json
import logging
import re
from typing import Dict, List, Optional, Any, Union
from urllib.parse import urlparse

from PIL import Image

from Middleware.exceptions.invalid_llm_response_error import InvalidLlmResponseError
from Middleware.llmapis.handlers.base.base_chat_completions_handler import BaseChatCompletionsHandler
from Middleware.llmapis.handlers.base.image_injection import inject_images_into_messages
from Middleware.models.generated_text import CappedText, provider_text

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


class OpenAiApiHandler(BaseChatCompletionsHandler):
    """
    Handles interactions with any OpenAI-compatible Chat Completions API.

    This class extends `BaseChatCompletionsHandler` and is designed for APIs
    that follow the standard OpenAI request and response schema. It relies on
    the base class's payload preparation and primarily overrides methods to
    specify the correct API endpoint and to parse the specific structure of
    OpenAI's streaming and non-streaming responses.

    This handler also supports multimodal conversations including images.
    Image blocks accept HTTP(S) URLs, data URIs and base64 images.
    """

    @property
    def _iterate_by_lines(self) -> bool:
        """
        Specifies the streaming format; False for standard Server-Sent Events (SSE).

        OpenAI-compatible APIs use the standard SSE format where each message is
        prefixed with 'data: '. This property tells the base streaming handler not
        to treat each line as a standalone JSON object.

        Returns:
            bool: Returns False to disable line-by-line JSON stream processing.
        """
        return False

    def _get_api_endpoint_url(self) -> str:
        """
        Constructs the full API endpoint URL for the OpenAI chat request.

        Returns:
            str: The complete URL for the standard `/v1/chat/completions` endpoint.
        """
        return f"{self.base_url.rstrip('/')}/v1/chat/completions"

    def _process_stream_data(self, data_str: str) -> Optional[Dict[str, Any]]:
        """
        Parses a single JSON data chunk from an OpenAI-compatible stream.

        This method is called for each 'data: ' line in the SSE stream. It loads
        the JSON string and extracts the content token and finish reason from
        the `choices` array.

        Args:
            data_str (str): A string containing a single JSON object from the stream.

        Returns:
            Optional[Dict[str, Any]]: A dictionary with 'token' and 'finish_reason'
            keys, or None if the chunk is empty or cannot be parsed.
        """
        try:
            if not data_str:
                return None

            chunk_data = json.loads(data_str)
            choice = chunk_data.get("choices", [{}])[0]
            delta = choice.get("delta", {})
            finish_reason = choice.get("finish_reason")
            if finish_reason in ("length", "max_tokens") and not isinstance(delta, dict):
                return {"token": "", "finish_reason": finish_reason}
            token = provider_text(delta.get("content"))

            result = {'token': token, 'finish_reason': finish_reason}
            tool_calls_delta = delta.get("tool_calls")
            # Only attach real tool-call deltas. Some OpenAI-compatible backends put
            # an empty "tool_calls": [] on ordinary text deltas; forwarding that would
            # make the streaming handler treat plain text as a tool-call chunk.
            if tool_calls_delta:
                result['tool_calls'] = tool_calls_delta
            return result
        except (json.JSONDecodeError, IndexError, TypeError, AttributeError):
            # TypeError/AttributeError cover chunks whose JSON parses to a non-dict,
            # or whose 'choices' entries are not dicts; malformed chunks are skipped,
            # not fatal to the stream.
            logger.warning("Could not parse OpenAI stream data string.")
            return None

    def _parse_non_stream_response(self, response_json: Dict) -> Union[str, Dict[str, Any]]:
        """
        Extracts the generated text from a non-streaming OpenAI-compatible API response.

        This method navigates the JSON structure of a complete OpenAI response
        to find and return the main message content. For uncapped tool calls it
        returns a dictionary with content, tool_calls, and finish_reason.

        Args:
            response_json (Dict): The parsed JSON dictionary from the API response.

        Returns:
            Union[str, Dict[str, Any]]: The extracted text content from
            `choices[0].message.content`, or a dictionary with 'content',
            'tool_calls', and 'finish_reason' keys for uncapped tool calls,
            or an empty string for a valid message without text. An explicit limit
            returns CappedText even when the message or content is invalid.

        Raises:
            InvalidLlmResponseError: If the envelope or uncapped message fields
                have invalid structure. The error does not include the body.
        """
        if not isinstance(response_json, dict):
            raise InvalidLlmResponseError("OpenAI response must be an object.")
        choices = response_json.get('choices')
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise InvalidLlmResponseError("OpenAI response requires a nonempty choices array of objects.")
        message = choices[0].get('message')
        if choices[0].get('finish_reason') in ('length', 'max_tokens'):
            return CappedText(provider_text(message.get('content')) if isinstance(message, dict) else "")
        if not isinstance(message, dict):
            raise InvalidLlmResponseError("OpenAI response requires a choices[0].message object.")
        content = message.get('content')
        if content is not None and not isinstance(content, str):
            raise InvalidLlmResponseError("OpenAI response message content must be a string or null.")
        tool_calls = message.get('tool_calls')
        if tool_calls is not None and (not isinstance(tool_calls, list)
                                       or any(not isinstance(call, dict) for call in tool_calls)):
            raise InvalidLlmResponseError("OpenAI response tool_calls must be an array of objects or null.")
        if tool_calls:
            return {
                'content': content or "",
                'tool_calls': tool_calls,
                'finish_reason': choices[0].get('finish_reason', 'tool_calls')
            }
        return content or ""

    def _build_messages_from_conversation(self, conversation: Optional[List[Dict[str, str]]],
                                          system_prompt: Optional[str], prompt: Optional[str]) -> List[Dict[str, Any]]:
        """
        Overrides the base message building to process and inject image data.

        This method first calls the parent implementation to get a standard, clean
        conversation list, then runs the shared image-injection traversal with the
        OpenAI block format (images appended after the text block). On failure the
        conversation is reverted to text only.

        Assistant messages carrying an empty or null ``tool_calls`` key (residue
        from clients replaying history) have the key stripped, because the OpenAI
        API rejects an assistant message whose ``tool_calls`` is an empty array.

        Args:
            conversation (Optional[List[Dict[str, str]]]): The historical conversation.
            system_prompt (Optional[str]): The system prompt.
            prompt (Optional[str]): The latest user prompt.

        Returns:
            List[Dict[str, Any]]: The final list of messages, potentially containing
            multimodal content with formatted image data, ready for the API payload.
        """
        messages = super()._build_messages_from_conversation(conversation, system_prompt, prompt)
        messages = [
            {k: v for k, v in msg.items() if k != "tool_calls"}
            if msg.get("role") == "assistant" and "tool_calls" in msg
               and not (isinstance(msg.get("tool_calls"), list) and msg.get("tool_calls"))
            else msg
            for msg in messages
        ]
        return inject_images_into_messages(
            messages,
            to_image_block=self._process_single_image_source,
            images_first=False,
            api_label="OpenAI",
        )

    @staticmethod
    def _process_single_image_source(content: str) -> Optional[Dict]:
        """
        Processes a single image source string into an API-compatible dictionary.

        This method identifies if the string is a data URI, a raw base64 string,
        or an HTTP(S) URL. It converts raw base64 into data URIs and wraps the
        result in the dictionary format required by the OpenAI API's multimodal
        endpoints. File URIs (file://) are rejected for security reasons.

        Args:
            content (str): The string representing the image source.

        Returns:
            Optional[Dict]: A dictionary formatted for the API (e.g.,
            `{'type': 'image_url', 'image_url': {'url': 'data:...'}}`), or
            None if the source format is unrecognized or invalid.
        """
        if content.startswith('data:image/'):
            return {"type": "image_url", "image_url": {"url": content}}

        if OpenAiApiHandler.is_base64_image(content):
            try:
                decoded_data = base64.b64decode(content)
                with Image.open(io.BytesIO(decoded_data)) as image:
                    image_format = image.format.lower() if image.format else 'jpeg'
                data_uri = f"data:image/{image_format};base64,{content}"
                return {"type": "image_url", "image_url": {"url": data_uri}}
            except (binascii.Error, ValueError, Image.UnidentifiedImageError):
                logger.warning("Pillow could not identify image from base64 data. Skipping.")
                return None

        if content.startswith('file://'):
            logger.warning("file:// URIs are not supported for security reasons. Skipping.")
            return None

        if OpenAiApiHandler.is_valid_http_url(content):
            return {"type": "image_url", "image_url": {"url": content}}

        logger.warning("Skipping unrecognized image source.")
        return None

    @staticmethod
    def is_valid_http_url(url: str) -> bool:
        """
        Validates if a string is a well-formed HTTP or HTTPS URL.

        Args:
            url (str): The string to validate.

        Returns:
            bool: True if the URL has a valid HTTP/HTTPS scheme and network location,
            False otherwise.
        """
        try:
            result = urlparse(url)
            return all([result.scheme in ('http', 'https'), result.netloc])
        except Exception:
            return False

    @staticmethod
    def is_base64_image(s: str) -> bool:
        """
        Provides a heuristic check to see if a string is likely base64 encoded.

        This check uses a regex and a length modulus check, which is a reliable
        indicator but not a guarantee of valid base64 image data.

        Args:
            s (str): The string to check.

        Returns:
            bool: True if the string resembles a base64 encoding, False otherwise.
        """
        if not isinstance(s, str) or len(s) < 100:
            return False
        return bool(re.match(r'^[A-Za-z0-9+/]+={0,2}$', s)) and len(s) % 4 == 0
