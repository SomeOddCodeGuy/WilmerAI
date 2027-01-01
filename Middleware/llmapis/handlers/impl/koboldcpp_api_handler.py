# Middleware/llmapis/handlers/impl/koboldcpp_api_handler.py
"""Translate KoboldCpp generation requests and read buffered or streamed responses."""

import json
from typing import Dict, List, Optional, Any

from Middleware.llmapis.handlers.base.base_completions_handler import BaseCompletionsHandler
from Middleware.utilities.text_utils import strip_data_uri_prefix

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


class KoboldCppApiHandler(BaseCompletionsHandler):
    """
    Handles interactions with the KoboldCpp API.

    This class extends `BaseCompletionsHandler` to manage requests to KoboldCpp's
    generation endpoints. It implements the logic required for both streaming and
    non-streaming modes, correctly parsing KoboldCpp's specific Server-Sent Event (SSE)
    format and standard JSON responses.

    This handler also supports multimodal inputs when image data is included in the
    request. It extracts image content and includes it in the generation parameters.
    """

    def _prepare_payload(self, conversation: Optional[List[Dict[str, str]]], system_prompt: Optional[str],
                         prompt: Optional[str], *, tools: Optional[list] = None,
                         tool_choice=None, structured_output_schema: Optional[Dict] = None) -> Dict:
        """
        Prepares the payload by adding image data before calling the parent implementation.

        This method overrides the standard payload preparation to handle multimodal
        inputs. It inspects each message in the `conversation` for a per-message
        `images` key containing base64-encoded image data. If found, it extracts
        the image data, strips any data URI prefix to produce raw base64, and adds
        it to the `gen_input` dictionary. It then calls the parent class's
        `_prepare_payload` method to construct the text prompt and assemble the
        rest of the request payload.

        KoboldCpp does not support tool definitions; tools and tool_choice are
        accepted for interface compatibility but silently ignored.

        Args:
            conversation (Optional[List[Dict[str, str]]]): The history of the conversation,
                which may include per-message images keys.
            system_prompt (Optional[str]): The system-level instruction for the LLM.
            prompt (Optional[str]): The latest user text prompt.
            tools (Optional[list]): Ignored for KoboldCpp.
            tool_choice: Ignored for KoboldCpp.

        Returns:
            Dict: The final JSON payload, including image data if present, ready to be
            sent to the API.
        """
        # Clear any images left in gen_input by a prior request on this handler;
        # without this, an image-free request reuses the previous request's images.
        self.gen_input.pop("images", None)
        if conversation:
            image_contents = []
            for msg in conversation:
                if msg.get("role") == "user":
                    image_contents.extend(msg.get("images", []))
            if image_contents:
                self.gen_input["images"] = [strip_data_uri_prefix(img) for img in image_contents]

        return super()._prepare_payload(conversation, system_prompt, prompt)

    def _get_api_endpoint_url(self) -> str:
        """
        Constructs the full API endpoint URL for the KoboldCpp request.

        This method dynamically selects the appropriate endpoint based on whether
        streaming is enabled, switching between the streaming and non-streaming
        generation endpoints provided by KoboldCpp.

        Returns:
            str: The complete URL for the KoboldCpp API endpoint.
        """
        base = self.base_url.rstrip('/')
        return f"{base}/api/extra/generate/stream" if self.stream else f"{base}/api/v1/generate"

    @property
    def _iterate_by_lines(self) -> bool:
        """
        Specifies the streaming format; False for standard Server-Sent Events.

        KoboldCpp uses the standard SSE format (e.g., 'event: message', 'data: {...}')
        rather than a simple line-delimited JSON stream. This property tells the base
        streaming handler to look for 'data:' prefixes.

        Returns:
            bool: Returns False to disable line-by-line JSON processing.
        """
        return False

    @property
    def _required_event_name(self) -> Optional[str]:
        """
        Specifies an SSE event name to filter for.

        KoboldCpp's streaming endpoint can send multiple event types. This ensures
        that only events named 'message', which contain the text tokens, are processed.

        Returns:
            str: The required event name 'message'.
        """
        return "message"

    def _process_stream_data(self, data_str: str) -> Optional[Dict[str, Any]]:
        """
        Parses a single chunk of data from a KoboldCpp streaming response.

        This method is called for each 'data:' line received from the stream that
        has a matching event name. It loads the JSON string and extracts the token.

        Args:
            data_str (str): A string containing a single JSON object from the stream.

        Returns:
            Optional[Dict[str, Any]]: A dictionary containing the 'token', or None
            if the chunk is empty or cannot be parsed.
        """
        try:
            if not data_str:
                return None
            chunk_data = json.loads(data_str)
            token = chunk_data.get("token", "")
            return {'token': token, 'finish_reason': None}
        except (json.JSONDecodeError, AttributeError):
            # AttributeError covers a data line whose JSON parses to a non-dict;
            # malformed chunks are skipped, not fatal to the stream.
            logger.warning("Could not parse KoboldCpp stream data string.")
            return None

    def _parse_non_stream_response(self, response_json: Dict) -> str:
        """
        Extracts the generated text from a non-streaming KoboldCpp API response.

        This method navigates the JSON structure of a complete KoboldCpp response
        to find and return the main generated text content.

        Args:
            response_json (Dict): The parsed JSON dictionary from the API response.

        Returns:
            str: The extracted text content, or an empty string if not found.
        """
        try:
            return response_json['results'][0]['text'] or ""
        except (KeyError, IndexError, TypeError):
            logger.error("Could not find text in KoboldCpp response.")
            return ""