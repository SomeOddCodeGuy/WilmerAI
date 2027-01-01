# Middleware/utilities/memory_source_utils.py
"""Compare automatic memory proposals with request-local conversation text."""

import json
import re

from Middleware.models.generated_text import has_complete_text
from Middleware.utilities.text_utils import return_brackets_in_string


_TURN_LABEL = re.compile(r'^[ \t]*(?:>[ \t]*)?(?:\*\*)?(?:user|assistant|tool|function|system):(?:\*\*)?[ \t]*',
                         re.IGNORECASE | re.MULTILINE)
_LIST_START = re.compile(r'(?:(```|~~~)(?:json)?\s*)?(?=\[\s*\{)', re.IGNORECASE)
_LIST_END = re.compile(r'\s*(```|~~~)')


def _comparison_text(text: str) -> str:
    """Normalize prompt escaping, speaker labels and whitespace for literal comparisons.

    Args:
        text (str): Source or generated text.

    Returns:
        str: Comparison text with original punctuation and case preserved.
    """
    return ' '.join(_TURN_LABEL.sub('', return_brackets_in_string(text)).split())


def _proposal_text(text: str) -> str:
    """Normalize a narrative and any embedded JSON message lists.

    Args:
        text (str): One generated field before storage.

    Returns:
        str: Normalized conversation bodies or the normalized narrative.
    """
    if '"content"' not in text:
        return _comparison_text(text)

    decoder = json.JSONDecoder()
    parts = []
    cursor = 0
    for start in _LIST_START.finditer(text):
        if start.start() < cursor:
            continue
        try:
            rows, end = decoder.raw_decode(text, start.end())
        except (ValueError, RecursionError):
            continue
        if not all(isinstance(row, dict) and 'role' in row and isinstance(row.get('content'), str)
                   for row in rows):
            continue
        parts.append(text[cursor:start.start()])
        parts.extend(row['content'] for row in rows if row['role'] != 'system')
        closing = _LIST_END.match(text, end)
        cursor = closing.end() if closing and closing.group(1) == start.group(1) else end
    parts.append(text[cursor:])
    return _comparison_text('\n'.join(parts))


def _contains_block(body: str, block: str) -> bool:
    """Find a complete block at whitespace or punctuation boundaries.

    Args:
        body (str): Normalized proposal text.
        block (str): Nonempty normalized source text.

    Returns:
        bool: Whether a match starts and ends outside a longer word.
    """
    start = body.find(block)
    while start >= 0:
        end = start + len(block)
        if (start == 0 or not body[start - 1].isalnum()) and (end == len(body) or not body[end].isalnum()):
            return True
        start = body.find(block, start + 1)
    return False


def _copies_all_turns(fields: list[str], turns: list[str]) -> bool:
    """Check for exact source turns among interleaved generated fields.

    Args:
        fields (list[str]): Normalized retained fields in storage order.
        turns (list[str]): Nonempty normalized source turns in conversation order.

    Returns:
        bool: Whether every turn has its own matching field in order.
    """
    remaining = iter(fields)
    return bool(turns) and all(turn in remaining for turn in turns)


def retains_memory_source(text: str | list[str], messages: list[dict], chunk: str = '') -> bool:
    """Recognize a complete conversation or a selected chunk in a proposed memory.

    Args:
        text (str | list[str]): Generated text or the retained fields of a vector extraction.
        messages (list[dict]): Conversation available to the workflow.
        chunk (str): Optional plain text of a smaller selection supplied to the generator.

    Returns:
        bool: Whether a complete source block is repeated. For a single line, require
            a whole-field match so a note can quote a fact or code fragment.
    """
    fields = [_proposal_text(text)] if isinstance(text, str) else [_proposal_text(item) for item in text]
    body = ' '.join(filter(None, fields))
    if not body:
        return False
    if chunk:
        selected = _comparison_text(chunk)
        if selected and (selected in fields or ('\n' in chunk.strip() and _contains_block(body, selected))):
            return True

        if len(fields) > 1:
            lines = [_comparison_text(line) for line in chunk.splitlines() if line.strip()]
            if _copies_all_turns(fields, lines):
                return True
            if len(lines) > 1 and any(len(item.splitlines()) > 1 for item in text):
                field_lines = [_comparison_text(line) for item in text for line in item.splitlines() if line.strip()]
                if _copies_all_turns(field_lines, lines):
                    return True

    # Most summaries are much shorter than the available history.
    turns = []
    remaining = len(body)
    for message in messages:
        if message.get('role') == 'system' or not isinstance(message.get('content'), str):
            continue
        turn = _comparison_text(message['content'])
        if turn:
            remaining -= len(turn)
            if remaining < 0:
                return False
            turns.append(turn)
    return _copies_all_turns(fields, turns) or (len(turns) > 1 and _contains_block(body, ' '.join(turns)))


def has_usable_memory(value: object, messages: list[dict], chunk: str = '') -> bool:
    """Check a generated memory before accepting it for automatic storage.

    Args:
        value (object): Raw workflow or provider output with any output-limit marker.
        messages (list[dict]): Conversation available to the workflow.
        chunk (str): Optional selected source text.

    Returns:
        bool: True for complete text without a recognized source echo.
    """
    return has_complete_text(value) and not retains_memory_source(value, messages, chunk)
