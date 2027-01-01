# Middleware/utilities/hashing_utils.py
"""Compute conversation bookmarks and find the latest matching memory."""

import hashlib
import logging
from collections import Counter, defaultdict, deque
from typing import List, Dict, Tuple

from Middleware.models.conversation_message import bookmark_content
from Middleware.utilities.sensitive_logging_utils import sensitive_log
from Middleware.utilities.text_utils import chunk_messages_by_token_size, messages_to_text_block

from Middleware.utilities.sensitive_logging_utils import get_sensitive_logger

logger = get_sensitive_logger(__name__)


def chunk_messages_with_hashes(messages: List[Dict[str, str]], chunk_size: int = 500,
                               use_first_message_hash: bool = False, *,
                               bookmarks: List[str] | None = None) -> List[Tuple[str, str]]:
    """Pair each token-sized chunk with the bookmark of its boundary message.

    Args:
        messages (List[Dict[str, str]]): Messages in conversation order.
        chunk_size (int): Target token count for each chunk.
        use_first_message_hash (bool): Use the first message instead of the last.
        bookmarks (List[str] | None): Optional progress markers aligned with the supplied messages.
            By default, use the content hash of each boundary.

    Returns:
        List[Tuple[str, str]]: Text and bookmark for each nonempty chunk.
    """
    logger.debug("In chunk messages with hash")
    chunked_messages = chunk_messages_by_token_size(messages, chunk_size)

    result = []
    offset = 0
    for chunk in chunked_messages:
        if not chunk:
            continue
        index = 0 if use_first_message_hash else len(chunk) - 1
        marker = bookmarks[offset + index] if bookmarks is not None else hash_single_message(chunk[index])
        result.append((messages_to_text_block(chunk), marker))
        offset += len(chunk)
    return result


def extract_text_blocks_from_hashed_chunks(chunked_texts_and_hashes: List[Tuple[str, str]]) -> List[str]:
    """
    Extracts only the text blocks from a list of hashed message chunks.

    This function iterates through a list of tuples, where each tuple contains
    a text block and its corresponding hash, and returns a new list containing
    only the text blocks.

    Args:
        chunked_texts_and_hashes (List[Tuple[str, str]]): A list of tuples, each containing a
                                                          text block and its bookmark.

    Returns:
        List[str]: A list of strings, where each string is a text block from the input.
    """
    return [text_block for text_block, _ in chunked_texts_and_hashes]


def hash_single_message(message: Dict[str, str]) -> str:
    """
    Generates a SHA-256 hash for the content of a single message.

    Use the historical form of gateway repeat notes for existing bookmarks.
    Include sorted image data when the message has no text.

    Args:
        message (Dict[str, str]): A message dictionary containing at least a 'content' key.

    Returns:
        str: The SHA-256 hash of the message content as a hexadecimal string.
    """
    content = bookmark_content(message)
    if not content.strip() and message.get('images'):
        # Image-only messages all share empty content; a content-only hash would
        # give every one of them the SAME value, letting the memory systems'
        # backward hash search anchor on the wrong message and silently
        # under-count new messages. Fold the image payload in so each is
        # distinct. Messages with real content must keep the content-only hash:
        # hashes already stored in existing memory files have to keep matching.
        message_hash = hash_content(content + "".join(sorted(message['images'])))
    else:
        message_hash = hash_content(content)
    sensitive_log(logger, logging.DEBUG, "Hashing message: %s", message['content'])
    logger.debug("Hash is: %s", message_hash)
    logger.debug("***************************************")
    return message_hash


def hash_message_with_images(message: Dict[str, str]) -> str:
    """
    Generates a SHA-256 hash for a message that may contain images.

    Combine the role, bookmark content and any sorted image data. Gateway
    repeat notes use the same historical wording as text-only bookmarks.

    Args:
        message (Dict[str, str]): A message dictionary containing at least 'role' and 'content' keys,
                                   and optionally an 'images' key with a list of image data strings.

    Returns:
        str: The SHA-256 hash of the composite string as a hexadecimal string.
    """
    role = message.get('role', '')
    content = bookmark_content(message)
    images = message.get('images', [])

    if images:
        composite = role + content + "".join(sorted(images))
    else:
        composite = role + content

    return hash_content(composite)


def _bookmark_width(suffix: str) -> int:
    """Read the saved context width from a compound bookmark.

    Args:
        suffix (str): Bookmark text following the first separator.

    Returns:
        int: Width in messages, or zero if the size is unavailable.
    """
    size = suffix.partition(":")[0]
    return int(size) if len(size) <= 10 and size.isdecimal() else 0


def message_bookmarks(messages: List[dict], hashes: List[str], stored: List[str], *,
                      group_size: int = 1, group_number: int | None = None,
                      earlier_hashes: set[str] | None = None) -> List[str]:
    """Distinguish repeated boundaries without tying progress to absolute chat positions.

    Args:
        messages (List[dict]): History in conversation order, including already processed turns.
        hashes (List[str]): Existing content hashes in the same order.
        stored (List[str]): Saved bookmarks, including any from before a front trim.
        group_size (int): Number of messages per fixed group or memory trigger. Defaults to one.
        group_number (int | None): Number of groups already committed by the parent.
            None indicates an ordinary conversation.
        earlier_hashes (set[str] | None): Prior content hashes outside this child.

    Returns:
        List[str]: One marker per message. Repeats and empty turns add a digest of
            group context and its size to the content hash. Identical groups also
            use an occurrence count within that context.
    """
    saved = {key for key in stored if isinstance(key, str) and ":" in key}
    widths = defaultdict(set)
    for key in saved:
        digest, _, suffix = key.partition(":")
        size = _bookmark_width(suffix)
        if 0 < size <= len(messages):
            widths[digest].add(size)

    isolated = group_number is not None
    earlier_hashes = earlier_hashes or set()
    width = len(messages) if isolated else group_size
    # Isolated children can have many repeated turns, all sharing one growing prefix.
    prefix = hashlib.sha256()
    if isolated:
        prefix.update(f"{group_number}:".encode())
    counts = Counter() if isolated else Counter(hashes)
    occurrences = Counter()
    bookmarks = []
    for i, (message, digest) in enumerate(zip(messages, hashes)):
        if i < width:
            prefix.update(digest.encode('utf-8'))
        role = message.get("role")
        empty = not message.get("content", "").strip() and not message.get("images")
        if isolated:
            # Editing an unfinished suffix must not change an accepted prefix.
            counts[digest] += 1
        repeated = counts[digest] > 1 or digest in earlier_hashes
        if not repeated and digest not in widths and not empty and not (isolated and role in ("assistant", "tool")):
            bookmarks.append(digest)
            continue
        if isolated:
            bookmarks.append(f"{digest}:{i + 1}:{prefix.hexdigest()}")
            continue

        # A threshold change must not invalidate an already completed group.
        depth = min(i + 1, max(width, 3 if role == "tool" else 2))
        marker = None
        for size in sorted(widths.get(digest, set()) | {depth}):
            if size > i + 1:
                continue
            neighborhood = (prefix.hexdigest() if size == i + 1 and i < width
                            else hash_content("".join(hashes[i + 1 - size:i + 1])))
            occurrences[neighborhood] += 1
            context = hash_content(f"{neighborhood}:{occurrences[neighborhood]}")
            candidate = f"{digest}:{size}:{context}"
            if candidate in saved or (size == depth and marker is None):
                marker = candidate
        bookmarks.append(marker)
    return bookmarks


def find_last_matching_hash_message(messagesOriginal: List[Dict[str, str]],
                                    hashed_chunks_original: List[Tuple[str, str]],
                                    skip_system: bool = False, turns_to_skip_looking_back=4, *,
                                    bookmarks: List[str] | None = None, group_size: int | None = None,
                                    earlier_hashes: set[str] | None = None) -> int:
    """Count eligible messages following the most recent surviving bookmark.

    Args:
        messagesOriginal (List[Dict[str, str]]): The full conversation.
        hashed_chunks_original (List[Tuple[str, str]]): Stored text and bookmarks, oldest first.
        skip_system (bool): Ignore system messages if True.
        turns_to_skip_looking_back (int): Number of recent messages left for a later turn.
        bookmarks (List[str] | None): Precomputed markers for the filtered messages.
            When omitted, derive them from the conversation and saved progress.
        group_size (int | None): Fixed cursor interval, if known. Defaults to None.
        earlier_hashes (set[str] | None): Hashes preceding an isolated child, including saved
            parent boundaries. None indicates an ordinary conversation.

    Returns:
        int: Number of messages after the match and before the lookback tail,
            or the entire eligible count when no bookmark survives.
    """
    messages = [m for m in messagesOriginal if m["role"] != "system"] if skip_system else messagesOriginal
    stored = [marker for _, marker in hashed_chunks_original if isinstance(marker, str)]
    boundary = max(0, len(messages) - turns_to_skip_looking_back)
    if not stored or not boundary:
        return boundary
    if bookmarks is None:
        bookmarks = message_bookmarks(messages, [hash_single_message(m) for m in messages], stored,
                                      group_size=group_size or 1)
    if earlier_hashes is not None:
        # A child can resume a partially saved prefix, but cannot have a truncated head.
        positions = {marker: i for i, marker in enumerate(bookmarks[:boundary])}
        for marker in reversed(stored):
            if marker in positions:
                return boundary - positions[marker] - 1
            # A completed group can have older interior bookmarks no longer visible after a trim.
            # A shorter compound marker can instead belong to an edited, unfinished prefix.
            digest, separator, suffix = marker.partition(":")
            if digest in earlier_hashes and (not separator or _bookmark_width(suffix) >= boundary):
                break
        return boundary

    # Include the first lookback message in case regeneration shortened the chat.
    # Each bare hash can cover only one occurrence, even on an older cursor
    # that recorded several groups ending in the same reply.
    candidates = {marker.partition(":")[0]: deque() for marker in stored}
    positions = {}
    for i, marker in enumerate(bookmarks[:boundary + 1]):
        digest = marker.partition(":")[0]
        if digest in candidates:
            positions[marker] = i
            candidates[digest].append(i)

    last = None
    for marker in stored:
        digest, separator, suffix = marker.partition(":")
        matches = candidates.get(digest)
        if separator:
            if marker in positions:
                last = positions[marker]
                continue
            if not matches:
                continue
            if last is None and matches[0] + 1 < _bookmark_width(suffix):
                # Front trimming can leave the boundary but remove its preceding context.
                last = matches[0]
        elif matches:
            # A repeated reply inside an accepted fixed group is not its boundary.
            if last is not None and group_size:
                expected = last + group_size
                if (expected <= boundary and expected < len(bookmarks)
                        and bookmarks[expected].partition(":")[0] == digest):
                    while matches and matches[0] < expected:
                        matches.popleft()
            if matches:
                last = matches.popleft()
    return boundary if last is None else max(0, boundary - last - 1)


def hash_content(content: str) -> str:
    """
    Generates a SHA-256 hash for a given string.

    Args:
        content (str): The string content to be hashed.

    Returns:
        str: The SHA-256 hash of the input string as a hexadecimal string.
    """
    encoded_content = content.encode('utf-8')
    hash_object = hashlib.sha256(encoded_content)
    return hash_object.hexdigest()
