# Middleware/models/generated_text.py
"""Keep provider text and terminal status distinct from tool proposals."""


class CappedText(str):
    """Provider text that reached an output limit and cannot authorize a tool call."""


class FilteredText(str):
    """Empty response after removing an unsolicited tool call without accompanying text."""


def provider_text(value: object) -> str:
    """Read a provider text field without converting malformed JSON into a reply.

    Args:
        value (object): Candidate content or token.

    Returns:
        str: The original string, or an empty string for a non-text value.
    """
    return value if isinstance(value, str) else ""


def has_complete_text(value: object) -> bool:
    """Check for usable generated text before replacing saved memory.

    Args:
        value (object): The provider or workflow result before string conversion.

    Returns:
        bool: Whether the result has nonblank text without a limit or filter marker.
    """
    return isinstance(value, str) and not isinstance(value, (CappedText, FilteredText)) and bool(value.strip())
