# Middleware/models/conversation_message.py
"""Keep request-local history metadata separate from wire and bookmark fields."""


class DerivedContextMessage(dict):
    """Identify an injected caption and its source without adding message keys."""

    descriptions: dict[int, str] | None = None


class ToolResultMessage(dict):
    """Carry optional frontend reports outside the provider message mapping."""

    def __init__(self, message: dict, *, is_error=None, tool_name=None):
        """Preserve explicitly reported error flags and names.

        Args:
            message (dict): Normalized result with existing wire fields.
            is_error (bool | None): Optional literal error flag.
            tool_name (str | None): Optional nonempty tool name.
        """
        super().__init__(message)
        self.is_error = is_error if type(is_error) is bool else None
        self.tool_name = tool_name if isinstance(tool_name, str) and tool_name.strip() else None


class RepeatedToolResult(ToolResultMessage):
    """Identify a gateway-generated count without adding fields to the client message."""

    mixed_error_reports = False
    mixed_tool_names = False

    def __init__(self, result: dict, count: int):
        """Copy the first result and append a factual count.

        Args:
            result (dict): First tool result in a matching run.
            count (int): Number of consecutive exchanges.
        """
        super().__init__(result, is_error=getattr(result, 'is_error', None),
                         tool_name=getattr(result, 'tool_name', None))
        content = result.get("content")
        self.note = f"\n\n[Wilmer note: this tool call occurred {count} consecutive times with matching results.]"
        self.count = count
        self["content"] = ("" if content is None else str(content)) + self.note


def reported_tool_name(message: dict):
    """Read the optional frontend name before falling back to the wire name.

    Args:
        message (dict): Normalized tool result or a plain history mapping.

    Returns:
        object: Supplied name, or None when absent. Plain mappings may contain non-text values.
    """
    return getattr(message, 'tool_name', None) or message.get('tool_name') or message.get('name')


def bookmark_content(message: dict) -> str:
    """Reproduce the text used by existing bookmarks only for gateway-generated notes.

    Args:
        message (dict): Message after normal conversation formatting.

    Returns:
        str: Content used for memory comparisons, including any edits before the note.
    """
    content = message.get("content", "")
    if isinstance(message, RepeatedToolResult) and isinstance(content, str) and content.endswith(message.note):
        return (
            f"{content.removesuffix(message.note)}\n\n[Wilmer note: this exact tool call was made "
            f"{message.count} consecutive times and every result was identical. "
            "Repeating it again will not change the outcome; take a different action.]"
        )
    return content
