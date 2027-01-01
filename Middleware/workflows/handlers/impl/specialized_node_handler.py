# Middleware/workflows/handlers/impl/specialized_node_handler.py
"""Dispatch workflow nodes for file operations, image descriptions, and data processing."""

import json
import logging
import re
import threading
from copy import deepcopy
from dataclasses import replace as dc_replace
from typing import Any, Union, List
from weakref import WeakValueDictionary

from Middleware.common import instance_global_variables
from Middleware.exceptions.early_termination_exception import EarlyTerminationException
from Middleware.models.conversation_message import DerivedContextMessage
from Middleware.models.generated_text import CappedText
from Middleware.services.cancellation_service import cancellation_service
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.services.locking_service import LockingService
from Middleware.services.vision_caption_selection_service import VisionCaptionSelection
from Middleware.utilities.config_utils import get_discussion_vision_responses_file_path
from Middleware.utilities.file_utils import load_custom_file, save_custom_file, read_vision_responses, \
    write_vision_responses
from Middleware.utilities.memory_lock_utils import get_memory_lock
from Middleware.utilities.recovery_utils import report_degradation
from Middleware.utilities.streaming_utils import stream_static_content
from Middleware.workflows.handlers.base.base_workflow_node_handler import BaseHandler
from Middleware.workflows.models.execution_context import ExecutionContext

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)

_caption_guard = threading.Lock()
_live_caption_locks = WeakValueDictionary()
_caption_locks = {}

# Default template for the message injected into the conversation when an
# ImageProcessor node runs with addAsUserMessage enabled.
_DEFAULT_VISION_MESSAGE_TEMPLATE = (
    "[SYSTEM: The user recently added one or more images to the conversation. "
    "The images have been analyzed by an advanced vision AI, which has described them"
    " in detail. The descriptions of the images can be found below:\n\n"
    "<vision_llm_response>\n[IMAGE_BLOCK]\n</vision_llm_response>]")


class SpecializedNodeHandler(BaseHandler):
    """
    A router for miscellaneous workflow nodes like "WorkflowLock", "GetCustomFile", and "SaveCustomFile".
    """

    _NODE_HANDLER_NAMES = {
        "WorkflowLock": "handle_workflow_lock",
        "GetCustomFile": "handle_get_custom_file",
        "SaveCustomFile": "handle_save_custom_file",
        "ImageProcessor": "handle_image_processor_node",
        "StaticResponse": "handle_static_response",
        "ArithmeticProcessor": "handle_arithmetic_processor",
        "Conditional": "handle_conditional",
        "StringConcatenator": "handle_string_concatenator",
        "JsonExtractor": "handle_json_extractor",
        "TagTextExtractor": "handle_tag_text_extractor",
        "DelimitedChunker": "handle_delimited_chunker",
    }

    def __init__(self, **kwargs):
        """
        Initializes the SpecializedNodeHandler and its required services.

        Args:
            **kwargs: Keyword arguments passed to the base handler.
        """
        super().__init__(**kwargs)
        self.locking_service = LockingService()

    def handle(self, context: ExecutionContext) -> Any:
        """
        Dispatches execution to the appropriate handler based on the node's type.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            Any: The result from the specific node handler that was called.

        Raises:
            ValueError: If the node 'type' is unknown or not handled by this class.
        """
        node_type = context.config.get("type")
        logger.debug(f"Handling specialized node of type: {node_type}")

        handler_name = self._NODE_HANDLER_NAMES.get(node_type)
        if handler_name is None:
            raise ValueError(f"Unknown specialized node type: {node_type}")
        return getattr(self, handler_name)(context)

    def _parse_operand(self, s: str) -> Union[float, str, bool]:
        """
        Parses a string operand into its appropriate Python type.

        This helper function converts a string from a conditional expression into a float,
        a boolean (for "TRUE" or "FALSE"), or a string. It strips quotes from
        string literals.

        Args:
            s (str): The string operand to parse.

        Returns:
            Union[float, str, bool]: The parsed operand in its inferred type.
        """
        s = s.strip()
        s_upper = s.upper()

        if s_upper == 'TRUE':
            return True
        if s_upper == 'FALSE':
            return False

        if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
            return s[1:-1]
        try:
            return float(s)
        except ValueError:
            return s

    def handle_static_response(self, context: ExecutionContext) -> Any:
        """
        Handles the logic for a "StaticResponse" node.

        This method returns a hardcoded string from the node's 'content' field after
        resolving any workflow variables. If streaming is enabled for the workflow,
        it returns a generator that yields the content word-by-word.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            Any: The resolved content as a single string or a generator for streaming.
        """
        content_template = context.config.get("content", "")

        resolved_content = self.workflow_variable_service.apply_variables(
            content_template, context
        )

        if context.stream:
            logger.debug("Returning static content as a stream.")
            return stream_static_content(resolved_content)
        else:
            logger.debug("Returning static content as a single string.")
            return resolved_content

    def handle_arithmetic_processor(self, context: ExecutionContext) -> str:
        """
        Handles the logic for an "ArithmeticProcessor" node.

        This method evaluates a simple arithmetic expression (e.g., "10 + 5", "{agent1Output} / 2")
        from the node's 'expression' field. It returns the result as a string, or "-1"
        if the expression is invalid, malformed, or results in an error like division by zero.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: The result of the calculation as a string, or "-1" on failure.
        """
        expression_template = context.config.get("expression")
        if not expression_template:
            logger.warning("ArithmeticProcessor node is missing 'expression'.")
            return "-1"

        resolved_expression = self.workflow_variable_service.apply_variables(
            expression_template, context
        ).strip()

        try:
            match = re.match(r'^(-?\d+(?:\.\d+)?)\s*([+\-*/])\s*(-?\d+(?:\.\d+)?)$', resolved_expression)
            if not match:
                logger.warning(
                    f"Invalid arithmetic expression format: '{resolved_expression}'. Expected 'number operator number'.")
                return "-1"

            num1_str, operator, num2_str = match.groups()
            num1 = float(num1_str)
            num2 = float(num2_str)

            result = 0.0
            if operator == '+':
                result = num1 + num2
            elif operator == '-':
                result = num1 - num2
            elif operator == '*':
                result = num1 * num2
            elif operator == '/':
                if num2 == 0:
                    logger.warning(f"Division by zero in expression: '{resolved_expression}'")
                    return "-1"
                result = num1 / num2

            if result.is_integer():
                return str(int(result))
            return str(result)

        except (ValueError, TypeError):
            logger.warning(f"Could not parse numbers in expression: '{resolved_expression}'")
            return "-1"

    def handle_conditional(self, context: ExecutionContext) -> str:
        """
        Handles the logic for a "Conditional" node.

        This method evaluates a potentially complex logical expression from the node's
        'condition' field. The expression can include comparisons, AND/OR operators,
        and parentheses. It returns "TRUE" or "FALSE" as a string based on the outcome.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: "TRUE" if the condition evaluates to true, "FALSE" otherwise.
        """
        condition_template = context.config.get("condition")
        if not condition_template:
            logger.warning("Conditional node is missing 'condition'.")
            logger.info("Conditional node failed. Returning FALSE")
            return "FALSE"

        resolved_condition = self.workflow_variable_service.apply_variables(
            condition_template, context
        )

        try:
            result = self._evaluate_logical_expression(resolved_condition)
            if result:
                logger.info("Conditional node returned TRUE.")
                return "TRUE"
            else:
                logger.info("Conditional node returned FALSE.")
                return "FALSE"
        except Exception as e:
            logger.warning(f"Error evaluating condition '{resolved_condition}': {e}")
            logger.info("Conditional node failed. Returning FALSE")
            return "FALSE"

    def _evaluate_logical_expression(self, expression: str) -> bool:
        """
        Evaluates a complete logical expression string.

        This method orchestrates the conversion from infix notation to Reverse
        Polish Notation (RPN) and then evaluates the RPN queue to get the final
        boolean result.

        Args:
            expression (str): The logical expression to evaluate.

        Returns:
            bool: The result of the evaluated expression.
        """
        rpn_queue = self._infix_to_rpn(expression)
        return self._evaluate_rpn(rpn_queue)

    def _infix_to_rpn(self, expression: str) -> List[Any]:
        """
        Converts an infix logical expression to Reverse Polish Notation (RPN).

        This method implements the Shunting-yard algorithm to correctly handle operator
        precedence (AND before OR) and parentheses, producing an RPN queue
        that can be evaluated sequentially.

        Args:
            expression (str): The infix expression string.

        Returns:
            List[Any]: A list representing the expression in RPN.

        Raises:
            ValueError: If the expression has mismatched parentheses or a syntax error.
        """
        precedence = {'OR': 1, 'AND': 2}

        token_regex = re.compile(r"""
            \s*(
            -?\d+(?:\.\d+)?|     # Numbers (int or float, optional leading minus sign)
            '[^']*'|             # Single-quoted strings
            "[^"]*"|             # Double-quoted strings
            ==|!=|>=|<=|>|<|     # Comparison operators
            \(|\)|               # Parentheses
            \bAND\b|\bOR\b|      # Logical operators (case-insensitive due to re.I)
            [a-zA-Z_][a-zA-Z0-9_]* # Words (for TRUE, FALSE, or variable outputs)
            )\s*
        """, re.VERBOSE | re.IGNORECASE)

        tokens = [token for token in token_regex.findall(expression) if token]

        output_queue = []
        operator_stack = []

        # comp_buffer accumulates the tokens of a single comparison triple
        # (left-operand, operator, right-operand) before emitting it as a tuple
        # to the output queue. Buffering is necessary because the tokeniser
        # yields tokens one at a time; we can't emit a comparison until we've
        # seen all three parts. A logical operator (AND/OR) or parenthesis acts
        # as a flush trigger, signalling that the in-progress comparison is complete.
        comp_buffer = []

        def flush_comp_buffer():
            nonlocal comp_buffer
            if not comp_buffer:
                return
            if len(comp_buffer) == 1:
                output_queue.append(self._parse_operand(comp_buffer[0]))
            elif len(comp_buffer) == 3:
                output_queue.append(tuple(comp_buffer))
            else:
                raise ValueError(f"Invalid comparison format: {' '.join(comp_buffer)}")
            comp_buffer = []

        for token in tokens:
            token_upper = token.upper()

            if token not in ['(', ')', '==', '!=', '>=', '<=', '>', '<'] and token_upper not in ['AND', 'OR']:
                comp_buffer.append(token)
            elif token in ['==', '!=', '>=', '<=', '>', '<']:
                if len(comp_buffer) != 1:
                    raise ValueError(f"Syntax error: Operator '{token}' must follow a single value.")
                comp_buffer.append(token)
            elif token == '(':
                flush_comp_buffer()
                operator_stack.append(token)
            elif token == ')':
                flush_comp_buffer()
                while operator_stack and operator_stack[-1] != '(':
                    output_queue.append(operator_stack.pop())
                if not operator_stack or operator_stack.pop() != '(':
                    raise ValueError("Mismatched parentheses: missing '('")
            elif token_upper in ['AND', 'OR']:
                flush_comp_buffer()
                while (operator_stack and operator_stack[-1] != '(' and
                       precedence.get(operator_stack[-1].upper(), 0) >= precedence[token_upper]):
                    output_queue.append(operator_stack.pop())
                operator_stack.append(token)

        flush_comp_buffer()

        while operator_stack:
            op = operator_stack.pop()
            if op == '(':
                raise ValueError("Mismatched parentheses: missing ')'")
            output_queue.append(op)

        return output_queue

    def _evaluate_rpn(self, rpn_queue: List[Any]) -> bool:
        """
        Evaluates an expression in Reverse Polish Notation (RPN).

        This method processes an RPN queue, using a stack to perform comparisons
        and logical operations in the correct order to arrive at a final boolean result.

        Args:
            rpn_queue (List[Any]): The expression represented as an RPN queue.

        Returns:
            bool: The final boolean result of the expression.

        Raises:
            ValueError: If the RPN queue is malformed or has insufficient operands for an operator.
        """
        value_stack = []

        for token in rpn_queue:
            if isinstance(token, tuple):  # It's a comparison tuple
                lhs = self._parse_operand(token[0])
                op = token[1]
                rhs = self._parse_operand(token[2])
                value_stack.append(self._perform_comparison(lhs, op, rhs))
            elif isinstance(token, str) and token.upper() in ['AND', 'OR']:
                if len(value_stack) < 2:
                    raise ValueError(f"Syntax error: Not enough operands for '{token}'")
                rhs = bool(value_stack.pop())
                lhs = bool(value_stack.pop())
                if token.upper() == 'AND':
                    value_stack.append(lhs and rhs)
                else:  # OR
                    value_stack.append(lhs or rhs)
            else:  # It's a single operand
                value_stack.append(bool(token))

        if len(value_stack) != 1:
            raise ValueError("Invalid expression format.")

        return value_stack[0]

    def _perform_comparison(self, lhs, op, rhs) -> bool:
        """
        Performs a single comparison between two operands.

        This helper function handles ==, !=, >, <, >=, and <= comparisons. It gracefully
        handles type mismatches (e.g., comparing a number and a string) by returning False
        for invalid comparisons instead of raising an error.

        Args:
            lhs (Any): The left-hand side operand.
            op (str): The comparison operator string.
            rhs (Any): The right-hand side operand.

        Returns:
            bool: The result of the comparison.
        """
        try:
            if op == '==': return lhs == rhs
            if op == '!=': return lhs != rhs
            # Ordering operators are restricted to numeric types to prevent
            # lexicographic surprises (e.g. "9" > "10" is True in Python string
            # comparison). Returning False for mixed or non-numeric operands is
            # safer than raising an error from within a workflow condition.
            if isinstance(lhs, (int, float)) and isinstance(rhs, (int, float)):
                if op == '>': return lhs > rhs
                if op == '<': return lhs < rhs
                if op == '>=': return lhs >= rhs
                if op == '<=': return lhs <= rhs
            return False
        except TypeError:
            return False

    def handle_string_concatenator(self, context: ExecutionContext) -> Any:
        """
        Handles the logic for a "StringConcatenator" node.

        This method joins a list of strings from the 'strings' field using a specified
        'delimiter'. It resolves variables in each string before concatenation. If streaming
        is enabled, it returns the final string as a word-by-word generator.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            Any: Joined text or a stream, retaining any input limit marker.
        """
        strings_template = context.config.get("strings", [])
        delimiter = context.config.get("delimiter", "")

        if not isinstance(strings_template, list):
            logger.warning("StringConcatenator 'strings' property must be a list.")
            return ""

        resolved_strings = []
        for item_template in strings_template:
            if isinstance(item_template, str):
                resolved_item = self.workflow_variable_service.apply_variables(
                    item_template, context
                )
                resolved_strings.append(resolved_item)
            else:
                resolved_strings.append(str(item_template))

        concatenated_string = delimiter.join(resolved_strings)
        if any(isinstance(item, CappedText) for item in resolved_strings):
            concatenated_string = CappedText(concatenated_string)

        if context.stream:
            logger.debug("Returning concatenated string as a stream.")
            return stream_static_content(concatenated_string)
        else:
            logger.debug("Returning concatenated string as a single string.")
            return concatenated_string

    def handle_workflow_lock(self, context: ExecutionContext) -> None:
        """
        Handles the logic for a "WorkflowLock" node.

        This method checks for an existing lock. If a lock is found, it raises an
        EarlyTerminationException to stop the workflow. Otherwise, it acquires a new lock.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Raises:
            ValueError: If the 'workflowLockId' is missing from the node configuration.
            EarlyTerminationException: If an active lock is found for the specified ID.
        """
        workflow_lock_id = context.config.get("workflowLockId")
        if not workflow_lock_id:
            raise ValueError("A WorkflowLock node must have a 'workflowLockId'.")

        acquired = self.locking_service.acquire_lock(
            instance_global_variables.INSTANCE_ID, context.workflow_id, workflow_lock_id)
        if not acquired:
            logger.info(f"Lock for {workflow_lock_id} is active, terminating workflow.")
            raise EarlyTerminationException(f"Workflow is locked by {workflow_lock_id}.")
        logger.info(
            f"Lock for {workflow_lock_id} acquired by Instance '{instance_global_variables.INSTANCE_ID}' / Workflow '{context.workflow_id}'.")

    def handle_get_custom_file(self, context: ExecutionContext) -> str:
        """
        Handles the logic for a "GetCustomFile" node.

        This method loads the content of a text file specified by the 'filepath' field.
        It reads the file and returns its content as a single string. The filepath field
        supports variable substitution (e.g., {Discussion_Directory}, {YYYY_MM_DD}).

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: The content of the file, or an error message if the filepath is not specified.
        """
        filepath_template = context.config.get("filepath")
        if not filepath_template:
            return "No filepath specified"

        filepath = self.workflow_variable_service.apply_variables(filepath_template, context)

        delimiter = context.config.get("delimiter")
        custom_return_delimiter = context.config.get("customReturnDelimiter")

        if delimiter is None:
            delimiter = custom_return_delimiter if custom_return_delimiter is not None else "\n"
        if custom_return_delimiter is None:
            custom_return_delimiter = delimiter

        # Optional, opt-in head/tail limiting. Absent => whole file is returned.
        head_count = context.config.get("headCount")
        tail_count = context.config.get("tailCount")
        chunk_delimiter = context.config.get("chunkDelimiter")

        if head_count is not None and tail_count is not None:
            return "GetCustomFile: specify only one of 'headCount' or 'tailCount', not both"
        for field_name, field_value in (("headCount", head_count), ("tailCount", tail_count)):
            if field_value is not None and (not isinstance(field_value, int)
                                            or isinstance(field_value, bool) or field_value < 1):
                return f"GetCustomFile: '{field_name}' must be an integer >= 1"

        load_kwargs = {"filepath": filepath, "delimiter": delimiter, "custom_delimiter": custom_return_delimiter}
        if head_count is not None:
            load_kwargs["head_count"] = head_count
        if tail_count is not None:
            load_kwargs["tail_count"] = tail_count
        if chunk_delimiter is not None:
            load_kwargs["chunk_delimiter"] = chunk_delimiter

        return load_custom_file(**load_kwargs)

    def handle_save_custom_file(self, context: ExecutionContext) -> str:
        """
        Handles the logic for a "SaveCustomFile" node.

        This method saves the provided 'content' to a file specified by 'filepath'.
        It resolves any variables in both the content and filepath before writing the file.
        The filepath field supports variable substitution (e.g., {Discussion_Directory}, {YYYY_MM_DD}).

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: A success or error message indicating the result of the save operation.
        """
        filepath_template = context.config.get("filepath")
        if not filepath_template:
            return "No filepath specified"

        mode = context.config.get("mode")
        if mode is not None and mode not in ("overwrite", "append", "replace", "remove", "trim"):
            return (f"SaveCustomFile: 'mode' must be one of 'overwrite', 'append', "
                    f"'replace', 'remove', or 'trim', got '{mode}'")

        needs_find = mode in ("replace", "remove")

        # "remove" and "trim" edit whole lines and have no use for 'content'; every other
        # mode writes it, so it stays required there.
        content_template = context.config.get("content")
        if mode not in ("remove", "trim") and content_template is None:
            return "No content specified"

        # "replace"/"remove" act on an existing entry, so they need the text to find. "trim" does not.
        find_template = context.config.get("find")
        if needs_find and not find_template:
            return f"SaveCustomFile: mode '{mode}' requires a 'find' value"

        resolved_filepath = self.workflow_variable_service.apply_variables(
            filepath_template, context
        )
        resolved_content = self.workflow_variable_service.apply_variables(
            content_template, context
        ) if content_template is not None else ""

        save_kwargs = {"filepath": resolved_filepath, "content": resolved_content}
        if mode is not None:
            save_kwargs["mode"] = mode
        if needs_find:
            save_kwargs["find"] = self.workflow_variable_service.apply_variables(
                find_template, context
            )

        try:
            change_count = save_custom_file(**save_kwargs)
        except Exception as e:
            logger.error(f"Failed to save file to {resolved_filepath}. Error: {e}")
            return f"Error saving file: {e}"

        if mode == "replace":
            if change_count:
                return f"File successfully updated: replaced {change_count} occurrence(s) in {resolved_filepath}"
            return f"File unchanged: no occurrence of the target text found in {resolved_filepath}"
        if mode == "remove":
            if change_count:
                return f"File successfully updated: removed {change_count} line(s) from {resolved_filepath}"
            return f"File unchanged: no line matching the target text found in {resolved_filepath}"
        if mode == "trim":
            if change_count:
                return f"File successfully tidied: removed {change_count} blank line(s) from {resolved_filepath}"
            return f"File unchanged: no blank lines to remove in {resolved_filepath}"
        return f"File successfully saved to {resolved_filepath}"

    def handle_image_processor_node(self, context: ExecutionContext) -> str:
        """
        Handles the logic for an "ImageProcessor" node.

        This method processes images attached to the user's message. It uses a vision-capable
        LLM to generate a text description for each image. The combined descriptions are returned
        and can optionally be inserted back into the conversation history as a new user message.

        When ``saveVisionResponsesToDiscussionId`` is ``true`` and a nonblank ``discussion_id`` is available,
        the node can reuse a saved description after the frontend removes an attachment.
        In this mode, ``addAsUserMessage`` inserts descriptions after their source messages.
        Set ``maintenanceFailurePolicy`` to ``optional`` to continue with available descriptions
        when a vision request fails. Otherwise the failure propagates to the workflow.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: Combined descriptions, empty text when no caption is usable,
                or a message indicating no images were found.

        Raises:
            EarlyTerminationException: If cancellation is detected before publishing descriptions.
        """
        save_setting = context.config.get("saveVisionResponsesToDiscussionId", False)
        use_cache = save_setting and bool((context.discussion_id or "").strip())

        logger.debug(
            "ImageProcessor cache decision: saveVisionResponsesToDiscussionId=%s, "
            "discussion_id=%s, use_cache=%s",
            save_setting, context.discussion_id, use_cache
        )

        if use_cache:
            return self._handle_image_processor_cached(context)
        else:
            return self._handle_image_processor_legacy(context)

    @staticmethod
    def _describe_image(context: ExecutionContext, stripped_messages: list[dict], index: int, image: str) -> str:
        """Request one caption without sending the other attachments.

        Args:
            context (ExecutionContext): Current image node.
            stripped_messages (list[dict]): Conversation without images.
            index (int): Source message position.
            image (str): Attachment for this request.

        Returns:
            str: Available caption, or empty text for a missing or failed optional caption.

        Raises:
            EarlyTerminationException: The request was cancelled.
            Exception: A required vision request failed.
        """
        messages = [dict(message) for message in stripped_messages]
        messages[index]["images"] = [image]
        image_context = dc_replace(context, messages=messages)
        optional = context.config.get("maintenanceFailurePolicy") == "optional"
        try:
            response = LLMDispatchService.dispatch(
                context=image_context,
                llm_takes_images=True,
                explicit_images=[image],
            )
        except EarlyTerminationException:
            raise
        except Exception:
            if not optional:
                raise
            response = None

        if cancellation_service.is_cancelled(context.request_id):
            raise EarlyTerminationException("Image processing request cancelled")
        if isinstance(response, str) and response.strip():
            return response
        if optional:
            report_degradation("Vision captions", "Continuing without a description. Check the vision endpoint.")
        return ""

    def _handle_image_processor_legacy(self, context: ExecutionContext) -> str:
        """Original (uncached) image processing path.

        Processes all images found in the conversation by dispatching each to a
        vision-capable LLM individually, then aggregates the descriptions.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: Combined descriptions, empty text when no caption is usable,
                or a message indicating no images were found.

        Raises:
            EarlyTerminationException: If cancellation is detected before injecting descriptions.
        """
        image_tasks = []
        for i, msg in enumerate(context.messages):
            if "images" in msg and msg["images"]:
                for img in msg["images"]:
                    image_tasks.append((i, img))

        if not image_tasks:
            logger.debug("No images found in conversation.")
            return "There were no images attached to the message"

        # Deep copy once to produce a clean messages list with all images stripped.
        # Each per-image dispatch then shallow-copies that list and injects only its
        # own image, avoiding O(n_messages * n_images) deep copies.
        stripped_messages = deepcopy(context.messages)
        for m in stripped_messages:
            m.pop("images", None)

        llm_responses = []
        by_source = {}
        for msg_idx, single_image in image_tasks:
            response = self._describe_image(context, stripped_messages, msg_idx, single_image)
            if response:
                llm_responses.append(response)
                by_source.setdefault(msg_idx, []).append(response)

        if cancellation_service.is_cancelled(context.request_id):
            raise EarlyTerminationException("Image processing request cancelled")
        image_descriptions = "\n-------------\n".join(llm_responses)

        if image_descriptions and context.config.get("addAsUserMessage", False):
            message_template = context.config.get("message", _DEFAULT_VISION_MESSAGE_TEMPLATE)

            template = self.workflow_variable_service.apply_variables(message_template, context)
            final_message = template.replace("[IMAGE_BLOCK]", image_descriptions)

            insert_index = len(context.messages) - 1 if len(context.messages) > 1 else len(context.messages)
            derived = DerivedContextMessage(role="user", content=final_message)
            # Keep legacy combined text intact. XML selects descriptions with their source.
            derived.descriptions = {
                idx + int(idx >= insert_index) - insert_index: template.replace(
                    "[IMAGE_BLOCK]", "\n-------------\n".join(descriptions))
                for idx, descriptions in by_source.items()
            }
            context.messages.insert(insert_index, derived)

        return image_descriptions

    def _handle_image_processor_cached(self, context: ExecutionContext) -> str:
        """Recover visible captions and request descriptions for recent uncached images.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: Combined descriptions, empty text when none qualify for return,
                or a message indicating no images were found.

        Raises:
            EarlyTerminationException: If cancellation is detected before saving or injecting descriptions.
        """
        logger.debug(f"_handle_image_processor_cached: api_key={'[present]' if context.api_key else '[None]'}")
        messages = context.messages
        scan_limit = context.config.get("visionScanMessageLimit", 20)
        scan_start = max(0, len(messages) - scan_limit)

        def read_cache() -> dict[str, str]:
            """Read only a usable snapshot from the selected cache.

            Returns:
                dict[str, str]: Caption and reference map, empty for a new cache.

            Raises:
                OSError: The file could not be read.
                ValueError: The contents could not be decoded or had an unexpected shape.
            """
            snapshot = read_vision_responses(cache_path, encryption_key=context.encryption_key)
            if not isinstance(snapshot, dict) or not all(isinstance(text, str) for text in snapshot.values()):
                raise ValueError("Unexpected vision cache format")
            return snapshot

        try:
            cache_path = get_discussion_vision_responses_file_path(
                context.discussion_id, api_key_hash=context.api_key_hash)
            cache = read_cache()
        except (OSError, ValueError, RecursionError):
            logger.error("Cannot read the vision cache. Check the file and key. Skipping cache updates this turn.")
            cache_path = None
            cache = {}
        if not cache and not any(message.get("images") for message in messages[scan_start:]):
            return "There were no images attached to the message"
        saved = cache
        cache = saved.copy()
        selection = VisionCaptionSelection(messages, cache)

        def save_cache() -> None:
            """Retire replaced links even when a required caption could not be generated.

            Raises:
                EarlyTerminationException: The request was cancelled before publication.
            """
            selection.update_references(cache)
            if cancellation_service.is_cancelled(context.request_id):
                raise EarlyTerminationException("Image processing request cancelled")
            if cache_path and cache != saved:
                with _caption_guard:
                    lock = get_memory_lock(context.discussion_id, context.api_key_hash, _live_caption_locks,
                                           _caption_locks, 500)
                try:
                    with lock:
                        current = read_cache()
                        # A later request may already have replaced this source or another one.
                        updated = current.copy()
                        for key in saved.keys() | cache.keys():
                            if current.get(key) != saved.get(key):
                                continue
                            if key in cache:
                                updated[key] = cache[key]
                            else:
                                updated.pop(key, None)
                        if cancellation_service.is_cancelled(context.request_id):
                            raise EarlyTerminationException("Image processing request cancelled")
                        if updated != current:
                            write_vision_responses(cache_path, updated, encryption_key=context.encryption_key)
                except (OSError, ValueError, RecursionError):
                    report_degradation("Vision captions", "Cannot update saved descriptions. Check the vision cache.")

        # Delay copying history until a provider call needs an isolated image.
        stripped_messages = None

        per_message_descriptions = selection.restored
        for orig_idx, msg_hash in selection.image_keys.items():
            msg = messages[orig_idx]
            cached = cache.get(msg_hash)
            if isinstance(cached, str) and cached.strip():
                logger.debug("Vision cache hit for message at index %d", orig_idx)
                per_message_descriptions[orig_idx] = cached
            elif orig_idx >= scan_start:
                logger.debug("Vision cache miss for message at index %d, calling LLM", orig_idx)
                if stripped_messages is None:
                    stripped_messages = deepcopy(context.messages)
                    for m in stripped_messages:
                        m.pop("images", None)

                llm_responses = []
                for single_image in msg["images"]:
                    try:
                        response = self._describe_image(context, stripped_messages, orig_idx, single_image)
                    except EarlyTerminationException:
                        raise
                    except Exception:
                        save_cache()
                        raise
                    if response:
                        llm_responses.append(response)

                if not llm_responses:
                    continue
                description = "\n-------------\n".join(llm_responses)
                per_message_descriptions[orig_idx] = description
                # Partial captions remain useful this turn but must not prevent a later retry.
                if len(llm_responses) == len(msg["images"]) and not any(
                        isinstance(text, CappedText) for text in llm_responses):
                    cache[msg_hash] = description

        save_cache()

        if not per_message_descriptions and not any(index >= scan_start for index in selection.image_keys):
            return "There were no images attached to the message"

        if context.config.get("addAsUserMessage", False):
            message_template = context.config.get("message", _DEFAULT_VISION_MESSAGE_TEMPLATE)

            # Insert per-message descriptions in reverse order to avoid index shifting
            for orig_idx in sorted(per_message_descriptions.keys(), reverse=True):
                desc = per_message_descriptions[orig_idx]
                final_message = self.workflow_variable_service.apply_variables(message_template, context)
                final_message = final_message.replace("[IMAGE_BLOCK]", desc)
                context.messages.insert(orig_idx + 1, DerivedContextMessage(role="user", content=final_message))

            all_descriptions = [
                per_message_descriptions[idx]
                for idx in sorted(per_message_descriptions.keys())
            ]
            return "\n-------------\n".join(filter(None, all_descriptions))

        # When not injecting descriptions back into the message history we still
        # want to limit what we return, because older image descriptions may be
        # for images the user has long since stopped discussing. Limiting to the
        # last 10 messages keeps the returned string focused on recent context
        # without discarding it entirely.
        last_10_start = max(0, len(messages) - 10)
        filtered_descriptions = [
            per_message_descriptions[idx]
            for idx in sorted(per_message_descriptions.keys())
            if idx >= last_10_start
        ]
        return "\n-------------\n".join(filter(None, filtered_descriptions))

    def _strip_markdown_code_block(self, text: str) -> str:
        """
        Strips markdown code block formatting from a string if present.

        This helper function removes ```json, ```JSON, or ``` prefixes and trailing ```
        from a string to extract the raw content within a markdown code block.

        Args:
            text (str): The text that may contain markdown code block formatting.

        Returns:
            str: The text with markdown code block formatting removed, or the original
                text if no code block formatting was present.
        """
        stripped = text.strip()

        code_block_pattern = re.compile(
            r'^```(?:json|JSON)?\s*\n?(.*?)\n?```\s*$',
            re.DOTALL
        )
        match = code_block_pattern.match(stripped)
        if match:
            return match.group(1).strip()

        return text

    def handle_json_extractor(self, context: ExecutionContext) -> str:
        """
        Handles the logic for a "JsonExtractor" node.

        This method extracts a specific field from a JSON string. It supports:
        - Workflow variable substitution in both the JSON source and field name
        - JSON wrapped in markdown code blocks (```json or ```)

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: The extracted value as a string, or an empty string if the field is not found
                or the JSON is invalid.
        """
        json_template = context.config.get("jsonToExtractFrom")
        if not json_template:
            logger.warning("JsonExtractor node is missing 'jsonToExtractFrom'.")
            return ""

        field_template = context.config.get("fieldToExtract")
        if not field_template:
            logger.warning("JsonExtractor node is missing 'fieldToExtract'.")
            return ""

        resolved_json = self.workflow_variable_service.apply_variables(json_template, context)
        resolved_field = self.workflow_variable_service.apply_variables(field_template, context)

        resolved_json = self._strip_markdown_code_block(resolved_json)

        try:
            parsed_json = json.loads(resolved_json)
        except json.JSONDecodeError as e:
            logger.warning(f"JsonExtractor failed to parse JSON: {e}")
            return ""

        if not isinstance(parsed_json, dict):
            logger.warning(f"JsonExtractor expected a JSON object, got {type(parsed_json).__name__}.")
            return ""

        value = parsed_json.get(resolved_field)
        if value is None:
            logger.debug(f"JsonExtractor: Field '{resolved_field}' not found in JSON.")
            return ""

        if isinstance(value, (dict, list)):
            return json.dumps(value)
        return str(value)

    def handle_tag_text_extractor(self, context: ExecutionContext) -> str:
        """
        Handles the logic for a "TagTextExtractor" node.

        This method extracts the content between XML/HTML-style tags from a text string.
        It supports workflow variable substitution in both the source text and tag name.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: The extracted content between the tags (stripped of leading/trailing whitespace),
                or an empty string if the tags are not found.
        """
        text_template = context.config.get("tagToExtractFrom")
        if not text_template:
            logger.warning("TagTextExtractor node is missing 'tagToExtractFrom'.")
            return ""

        tag_template = context.config.get("fieldToExtract")
        if not tag_template:
            logger.warning("TagTextExtractor node is missing 'fieldToExtract'.")
            return ""

        resolved_text = self.workflow_variable_service.apply_variables(text_template, context)
        resolved_tag = self.workflow_variable_service.apply_variables(tag_template, context)

        pattern = re.compile(
            rf'<{re.escape(resolved_tag)}>\s*(.*?)\s*</{re.escape(resolved_tag)}>',
            re.DOTALL
        )

        match = pattern.search(resolved_text)
        if match:
            extracted = match.group(1).strip()
            if extracted:
                return extracted

        # A configured fallback keeps missing or empty tags usable by downstream nodes.
        default_template = context.config.get("defaultText")
        if default_template:
            return self.workflow_variable_service.apply_variables(default_template, context)

        logger.debug(f"TagTextExtractor: Tag '<{resolved_tag}>' not found in text.")
        return ""

    def handle_delimited_chunker(self, context: ExecutionContext) -> str:
        """
        Handles the logic for a "DelimitedChunker" node.

        This method splits a string on a delimiter and returns either the first N
        or last N chunks rejoined with the same delimiter. It functions like head/tail
        for delimited content.

        Args:
            context (ExecutionContext): The central object containing all runtime data for the node.

        Returns:
            str: The selected chunks rejoined with the delimiter, or an error message
                if a required field is missing or invalid.
        """
        content_template = context.config.get("content")
        if content_template is None:
            logger.warning("DelimitedChunker node is missing 'content'.")
            return "No content specified"

        delimiter_template = context.config.get("delimiter")
        if delimiter_template is None:
            logger.warning("DelimitedChunker node is missing 'delimiter'.")
            return "No delimiter specified"

        mode = context.config.get("mode")
        if mode is None:
            logger.warning("DelimitedChunker node is missing 'mode'.")
            return "No mode specified"

        count = context.config.get("count")
        if count is None:
            logger.warning("DelimitedChunker node is missing 'count'.")
            return "No count specified"

        if not isinstance(count, int) or isinstance(count, bool):
            logger.warning(f"DelimitedChunker 'count' must be an integer, got: {type(count).__name__}")
            return f"Invalid count: must be an integer, got {type(count).__name__}"

        if count < 1:
            logger.warning(f"DelimitedChunker 'count' must be >= 1, got: {count}")
            return f"Invalid count: must be >= 1, got {count}"

        if mode not in ("head", "tail"):
            logger.warning(f"DelimitedChunker 'mode' must be 'head' or 'tail', got: '{mode}'")
            return f"Invalid mode: must be 'head' or 'tail', got '{mode}'"

        resolved_content = self.workflow_variable_service.apply_variables(
            content_template, context
        )
        resolved_delimiter = self.workflow_variable_service.apply_variables(
            delimiter_template, context
        )

        if not resolved_content:
            return ""

        if not resolved_delimiter:
            # str.split("") raises ValueError; a delimiter that resolved to empty is a
            # misconfiguration, so report it like the other validation branches above.
            logger.warning("DelimitedChunker 'delimiter' resolved to empty; cannot split.")
            return "Invalid delimiter: must resolve to a non-empty string"

        chunks = resolved_content.split(resolved_delimiter)

        if count >= len(chunks):
            return resolved_content

        if mode == "head":
            selected = chunks[:count]
        else:
            selected = chunks[-count:]

        return resolved_delimiter.join(selected)
