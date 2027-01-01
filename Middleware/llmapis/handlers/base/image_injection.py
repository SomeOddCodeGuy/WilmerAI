# Middleware/llmapis/handlers/base/image_injection.py
"""Convert per-message images for chat APIs and retain text on conversion failure."""

from typing import Any, Callable, Dict, List, Optional

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


def inject_images_into_messages(messages: List[Dict[str, Any]],
                                to_image_block: Callable[[str], Optional[Dict]],
                                images_first: bool,
                                api_label: str) -> List[Dict[str, Any]]:
    """Converts each user message's 'images' key into multimodal content blocks.

    Messages without images pass through untouched. For each user message with
    images, the string content is wrapped in a text block and the converted
    image blocks are placed before or after it. Any error during processing
    reverts the whole conversation to text-only via build_text_only_fallback.

    Args:
        messages (List[Dict[str, Any]]): The messages built by the base handler.
        to_image_block (Callable[[str], Optional[Dict]]): The handler's converter
            from one image source string to an API content block (None to skip).
        images_first (bool): True to place image blocks before the text block
            (Claude recommends images first), False to place them after.
        api_label (str): API name used in the error log message.

    Returns:
        List[Dict[str, Any]]: The messages with images converted, or the
        text-only fallback conversation when processing failed.
    """
    try:
        if not any("images" in msg for msg in messages):
            return messages

        for msg in messages:
            if msg.get("role") == "user" and "images" in msg:
                image_list = msg.pop("images")
                image_blocks = []
                for img_source in image_list:
                    block = to_image_block(img_source)
                    if block:
                        image_blocks.append(block)

                if image_blocks:
                    if isinstance(msg["content"], str):
                        msg["content"] = [{"type": "text", "text": msg["content"]}]
                    if images_first:
                        msg["content"] = image_blocks + msg["content"]
                    else:
                        msg["content"] = msg["content"] + image_blocks

        for msg in messages:
            msg.pop("images", None)

        return messages

    except Exception:
        logger.error("Could not process images for %s. Continuing with text only.", api_label)
        return build_text_only_fallback(messages)


def build_text_only_fallback(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove image data without adding diagnostics to the conversation.

    Args:
        messages (List[Dict[str, Any]]): Partially converted chat messages.

    Returns:
        List[Dict[str, Any]]: The messages with user text blocks restored to strings.
    """
    for msg in messages:
        msg.pop("images", None)
        if msg.get("role") == "user" and isinstance(msg.get("content"), list):
            msg["content"] = "\n".join(
                item["text"] for item in msg["content"]
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
            )
    return messages
