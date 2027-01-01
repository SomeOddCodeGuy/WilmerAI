# Middleware/services/vision_caption_selection_service.py
"""Match saved descriptions to visible source messages in a discussion."""

import json
import re
from collections import Counter, defaultdict

from Middleware.models.conversation_message import DerivedContextMessage, bookmark_content, reported_tool_name
from Middleware.utilities.hashing_utils import hash_content, hash_message_with_images

_REFERENCE_PREFIX = 'vision-source-ref-v1:'
_REFERENCE = re.compile(
    _REFERENCE_PREFIX + r'([0-9a-f]{64}):([0-9a-f]{64}):([0-9a-f]{64})(?::(?P<request>[0-9a-f]{64}))?'
)


def _fingerprint(*fields) -> str:
    """Keep field and attachment boundaries distinct from legacy concatenated keys.

    Args:
        *fields (object): Ordered JSON values identifying the source or attachment group.

    Returns:
        str: A digest in the existing cache key format.
    """
    return hash_content(json.dumps(fields, separators=(',', ':')))


def _index_tool_calls(calls: object, by_id: dict, by_name: dict) -> None:
    """Index calls for caption matching, leaving ambiguous entries unusable.

    Args:
        calls (object): Tool calls supplied with the assistant message.
        by_id (dict): Calls indexed by ID within the current user turn.
        by_name (dict): Calls indexed by function name for the current assistant message.
    """
    if not isinstance(calls, list):
        return
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get('function'), dict):
            continue
        function = call['function']
        name, arguments = function.get('name'), function.get('arguments')
        call_id = call.get('id')
        valid_name = isinstance(name, str) and bool(name.strip())
        valid_id = isinstance(call_id, str) and bool(call_id.strip())
        origin = None
        if valid_name and (valid_id or call_id in (None, '')) and isinstance(arguments, (str, dict)):
            try:
                origin = (name, _fingerprint(call_id, name, arguments))
            except (TypeError, ValueError, RecursionError):
                origin = None
        if valid_id:
            by_id[call_id] = origin if call_id not in by_id else None
        if valid_name:
            by_name[name] = origin if name not in by_name else None


def _source_keys(messages: list[dict]) -> dict[int, str]:
    """Identify sources by message context and bind tool results to their originating calls.

    Args:
        messages (list[dict]): Current workflow history, possibly including injected captions.

    Returns:
        dict[int, str]: Source keys by native message index.
    """
    keys = {}
    previous = '-'
    request_key = None
    by_id, by_name = {}, {}
    for index, message in enumerate(messages):
        if isinstance(message, DerivedContextMessage):
            continue
        role, text = message.get('role'), bookmark_content(message)
        if role != 'tool':
            by_name.clear()
        if role == 'user':
            by_id.clear()
            request_key = None
        if not isinstance(role, str) or not role or not isinstance(text, str):
            previous = None
            continue
        current = _fingerprint(role, text)
        if role == 'tool':
            # Regenerated calls often have blank assistant text and identical result text.
            call_id = message.get('tool_call_id')
            reported = reported_tool_name(message)
            if isinstance(call_id, str) and call_id.strip():
                origin = by_id.get(call_id)
            elif call_id in (None, '') and isinstance(reported, str):
                origin = by_name.pop(reported, None)
            else:
                origin = None
            if (request_key and previous and origin and (not reported or reported == origin[0])
                    and not getattr(message, 'mixed_error_reports', False)
                    and not getattr(message, 'mixed_tool_names', False)):
                failed = getattr(message, 'is_error', None) is True or message.get('is_error') is True
                keys[index] = _fingerprint('vision-tool-v2', request_key, current, previous, origin[1], call_id, failed)
        elif previous is not None:
            keys[index] = _fingerprint('vision-source-v1', current, previous)
        if role == 'user':
            request_key = current
        elif role == 'assistant':
            _index_tool_calls(message.get('tool_calls'), by_id, by_name)
        if role != 'system':
            previous = current
    return keys


def _linked_caption(cache: dict[str, str], reference: re.Match) -> str | None:
    """Resolve one reference only while its original caption remains intact.

    Args:
        cache (dict[str, str]): Captions and references in the selected discussion.
        reference (re.Match): Saved reference for a unique occurrence.

    Returns:
        str | None: Verified description, or None for absent or invalid references.
    """
    target, digest = reference[1], reference[2]
    caption = cache.get(target, '')
    if caption.strip() and not caption.startswith(_REFERENCE_PREFIX) and _fingerprint(caption) == digest:
        return caption
    return None


def _retire_reference(cache: dict[str, str], source: str) -> None:
    """Keep the original image boundaries identifiable after a source changes.

    Args:
        cache (dict[str, str]): Captions and source references for this discussion.
        source (str): Occurrence whose previous attachment no longer applies.
    """
    prior = _REFERENCE.fullmatch(cache.get(source, ''))
    if prior:
        value = cache.pop(source)
        if prior[1] != prior[3]:
            if prior['request']:
                value = value.rsplit(':', 1)[0]
            # A legacy caption key alone cannot distinguish different image groupings.
            cache.setdefault(_fingerprint('vision-original-v1', prior[1]), value)


class VisionCaptionSelection:
    """Track current image groups and verified captions for sources missing their attachments.

    Attributes:
        restored (dict[int, str]): Verified descriptions by source position.
        image_keys (dict[int, str]): Caption cache keys by position of each attached image group.
    """

    def __init__(self, messages: list[dict], cache: dict[str, str]):
        """Index the supplied history before applying any generation or output limit.

        Args:
            messages (list[dict]): Current workflow messages in source order.
            cache (dict[str, str]): Discussion captions and optional source references.
        """
        self.restored = {}
        self.image_keys = {}
        sources = _source_keys(messages)
        counts = Counter(sources.values())
        self._sources = {index: key for index, key in sources.items() if counts[key] == 1}
        self._groups = {}
        self._request_groups = {}
        self._invalid_sources = set()
        known = defaultdict(set)
        for value in cache.values():
            reference = _REFERENCE.fullmatch(value)
            if reference:
                known[reference[1]].add(reference[3])

        legacy_keys = {}
        variants = defaultdict(set)
        request_index = None
        for index, message in enumerate(messages):
            images = message.get('images')
            source = sources.get(index)
            prior = _REFERENCE.fullmatch(cache.get(source, '')) if source else None
            if message.get('role') == 'user' and not isinstance(message, DerivedContextMessage):
                request_index = index
            elif message.get('role') == 'tool' and source and request_index is not None:
                # Frontends can drop the request image and the tool image on different turns.
                request_group = self._groups.get(request_index)
                stored_group = prior['request'] if prior else None
                if request_group:
                    self._request_groups[index] = request_group
                    if prior and request_group != stored_group:
                        self._invalid_sources.add(source)
                elif stored_group:
                    # A capped edit can retire the request link before the tool result arrives.
                    self._sources.pop(index, None)

            if images is None or images == []:
                if prior and index in self._sources and source not in self._invalid_sources:
                    if caption := _linked_caption(cache, prior):
                        self.restored[index] = caption
                        if index == request_index:
                            self._groups[index] = prior[3]
                continue

            role, text = message.get('role', ''), bookmark_content(message)
            if (not isinstance(images, (list, tuple)) or not images
                    or not all(isinstance(image, str) and image.strip() for image in images)
                    or not isinstance(role, str) or not isinstance(text, str)):
                if source:
                    self._invalid_sources.add(source)
                continue
            legacy = hash_message_with_images(message)
            group = _fingerprint('vision-group-v1', role, text, sorted(hash_content(image) for image in images))
            if prior and index not in self._sources and prior[3] != group:
                self._invalid_sources.add(source)
            legacy_keys[index] = legacy
            self._groups[index] = group
            variants[legacy].add(group)

        # Different text/image boundaries can produce the same published key.
        for index, legacy in legacy_keys.items():
            group = self._groups[index]
            candidates = known.get(legacy, variants[legacy])
            self.image_keys[index] = group if group in cache or candidates != {group} else legacy

    def update_references(self, cache: dict[str, str]) -> None:
        """Bind only complete captions and retire links to replaced groups.

        Args:
            cache (dict[str, str]): Working copy containing historical and newly completed captions.
        """
        for source in self._invalid_sources:
            _retire_reference(cache, source)
        for index, target in self.image_keys.items():
            source = self._sources.get(index)
            if not source:
                continue
            prior = _REFERENCE.fullmatch(cache.get(source, ''))
            if source in cache and not prior:
                continue
            caption = cache.get(target, '')
            group = self._groups[index]
            if prior and prior[3] != group:
                _retire_reference(cache, source)
            if caption.strip() and not caption.startswith(_REFERENCE_PREFIX):
                reference = f'{_REFERENCE_PREFIX}{target}:{_fingerprint(caption)}:{group}'
                if index in self._request_groups:
                    reference += f':{self._request_groups[index]}'
                cache[source] = reference
            else:
                cache.pop(source, None)
