# Middleware/llmapis/handlers/impl/ollama_generate_api_handler.py
"""Translate requests and responses for the Ollama generate API."""

import json
import logging
from typing import Dict, Optional, Any, List

from Middleware.llmapis.handlers.base.base_completions_handler import BaseCompletionsHandler
from Middleware.models.generated_text import CappedText, provider_text
from Middleware.utilities.sensitive_logging_utils import sensitive_log

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


class OllamaGenerateApiHandler(BaseCompletionsHandler):
    """
    Handles interactions with the Ollama /api/generate endpoint.

    This class extends `BaseCompletionsHandler` to adapt the prompt
    completion logic for the Ollama `/api/generate` endpoint. It flattens the
    conversation into a single prompt string and handles Ollama's specific
    payload structure, which uses a nested 'options' object for generation
    parameters and its line-delimited JSON streaming format.
    """

    def _get_api_endpoint_url(self) -> str:
        """
        Constructs the full API endpoint URL for the Ollama generate request.

        Returns:
            str: The complete URL for the Ollama `/api/generate` endpoint.
        """
        return f"{self.base_url.rstrip('/')}/api/generate"

    def _prepare_payload(self, conversation: Optional[List[Dict[str, str]]], system_prompt: Optional[str],
                         prompt: Optional[str], *, tools: Optional[list] = None,
                         tool_choice=None, structured_output_schema: Optional[Dict] = None) -> Dict:
        """
        Prepares the Ollama-specific payload for the /api/generate request.

        This method overrides the base implementation to structure the payload
        as required by the Ollama API. It combines the system and user prompts
        into a single string and moves generation parameters into a nested
        'options' dictionary.

        The /api/generate endpoint does not support tool definitions; tools and
        tool_choice are accepted for interface compatibility but silently ignored.

        Args:
            conversation (Optional[List[Dict[str, str]]]): Unused by this handler.
            system_prompt (Optional[str]): A system-level instruction for the LLM.
            prompt (Optional[str]): The latest user prompt to be processed.
            tools (Optional[list]): Ignored for generate APIs.
            tool_choice: Ignored for generate APIs.
            structured_output_schema (Optional[Dict]): Ignored for generate APIs.

        Returns:
            Dict: The JSON payload ready to be sent to the Ollama API.
        """
        self.set_gen_input()
        full_prompt = self._build_prompt_from_conversation(system_prompt, prompt)

        # Ollama reads the reasoning toggle as a top-level "think" field; every other
        # generation parameter belongs under "options". A preset can therefore set
        # "think": false (or true) and the handler lifts it out of options to the top level.
        # The stream flag injected by set_gen_input is likewise a top-level transport
        # field, not a valid Ollama option, so it must not ride along inside "options".
        options = dict(self.gen_input or {})
        think = options.pop("think", None)
        if self.stream_property_name:
            options.pop(self.stream_property_name, None)

        payload = {
            "model": self.model_name,
            "prompt": full_prompt,
            "stream": self.stream,
            "raw": True,
            "options": options
        }

        if think is not None:
            payload["think"] = think

        logger.info(f"Payload prepared for {self.__class__.__name__}")
        sensitive_log(logger, logging.DEBUG, "URL: %s, Payload: %s", self.base_url, json.dumps(payload, indent=2))
        return payload

    @property
    def _iterate_by_lines(self) -> bool:
        """
        Specifies the streaming format; True for line-delimited JSON.

        Ollama's /api/generate endpoint sends responses as a stream of JSON
        objects, one per line. This property directs the base streaming handler
        to iterate line-by-line.

        Returns:
            bool: Always returns True to enable line-by-line stream processing.
        """
        return True

    def _process_stream_data(self, data_str: str) -> Optional[Dict[str, Any]]:
        """
        Parses a single JSON object from the Ollama streaming response.

        Each line from the Ollama stream is a complete JSON string. This method
        loads that string and extracts the content token ("response") and the
        stream completion status ("done").

        Args:
            data_str (str): A string containing a single JSON object from the stream.

        Returns:
            Optional[Dict[str, Any]]: A dictionary with 'token' and 'finish_reason'
            keys, or None if parsing fails.
        """
        try:
            if not data_str:
                return None
            chunk_data = json.loads(data_str)
            token = provider_text(chunk_data.get("response"))
            finish_reason = "stop" if chunk_data.get("done") else None
            if chunk_data.get("done_reason") in ("length", "max_tokens"):
                finish_reason = "length"
            return {'token': token, 'finish_reason': finish_reason}
        except (json.JSONDecodeError, AttributeError):
            # AttributeError covers a line whose JSON parses to a non-dict;
            # malformed chunks are skipped, not fatal to the stream.
            logger.warning("Could not parse Ollama stream data string.")
            return None

    def _parse_non_stream_response(self, response_json: Dict) -> str:
        """
        Extracts the generated text from a non-streaming Ollama API response.

        This method navigates the JSON structure of a complete response from the
        /api/generate endpoint to find and return the main content.

        Args:
            response_json (Dict): The parsed JSON dictionary from the API response.

        Returns:
            str: Text or an empty string, marked as CappedText at an explicit limit.
        """
        response_text = response_json.get('response')
        if response_json.get('done_reason') in ('length', 'max_tokens'):
            return CappedText(provider_text(response_text))
        if response_text is None:
            logger.error("Could not find 'response' key in Ollama generate response.")
            return ""
        return provider_text(response_text)
