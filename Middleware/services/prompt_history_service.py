# Middleware/services/prompt_history_service.py
"""Project authored conversation XML and linked tool evidence without changing source messages."""

import json
import re
from dataclasses import dataclass, field
from html import escape

from Middleware.models.conversation_message import DerivedContextMessage, reported_tool_name
from Middleware.utilities.text_utils import return_brackets_in_string, rough_estimate_token_length

_INVALID_XML_CHAR = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


def _escape_xml(text, *, quote=True):
    """Show characters forbidden in XML 1.0 as visible Unicode escapes.

    Args:
        text (str): Field value after matching calls and results.
        quote (bool): Also escape quote marks, as required for attributes.

    Returns:
        str: Escaped text retaining valid whitespace.
    """
    visible = _INVALID_XML_CHAR.sub(lambda match: f'\\u{ord(match[0]):04x}', text)
    return escape(visible, quote=quote)


def _text(value):
    """Render a normalized field before escaping and estimating it.

    Args:
        value (object): Gateway text, null or JSON-compatible data.

    Returns:
        str: Restored text, empty for null, or JSON for structured values.
    """
    if value is None:
        return ''
    if isinstance(value, str):
        return return_brackets_in_string(value)
    return json.dumps(value, ensure_ascii=False)


def _bound(value, name):
    """Check a configured count or budget.

    Args:
        value (object): Resolved node value.
        name (str): Field name for configuration errors.

    Returns:
        int: Nonnegative count.

    Raises:
        ValueError: The value is not a nonnegative integer.
    """
    if type(value) is not int or value < 0:
        raise ValueError(f'{name} must be a nonnegative integer.')
    return value


@dataclass
class _Call:
    """Keep each argument set and its associated result messages together."""

    number: int
    turn: int
    call_id: str
    name: str
    arguments: object
    unmatched: bool = False
    outputs: list = field(default_factory=list)

    def evidence(self):
        """Render one complete record with all supplied outputs.

        Returns:
            str: Escaped result XML, with an explicit marker for absent data.
        """
        outputs = []
        for message, captions in self.outputs:
            failed = getattr(message, 'is_error', None) is True or message.get('is_error') is True
            attrs = ' is_error="true"' if failed else ''
            if getattr(message, 'mixed_error_reports', False):
                attrs = ' is_error="true" status="mixed_error_reports"'
            if getattr(message, 'mixed_tool_names', False):
                attrs += ' mixed_tool_names="true"'
            reported = _text(reported_tool_name(message))
            if reported and reported != self.name:
                attrs += f' reported_tool="{_escape_xml(reported)}"'
            outputs.append(f'<output{attrs}>{_escape_xml(_text(message.get("content")))}</output>')
            for caption in captions:
                outputs.append(f'<attached_image_description>{_escape_xml(caption, quote=False)}</attached_image_description>')
        body = '\n'.join(outputs) or '<output status="not_supplied" />'
        status = ' status="unmatched"' if self.unmatched else ''
        return (f'<result id="tool_{self.number}" call_id="{_escape_xml(self.call_id)}" '
                f'tool="{_escape_xml(self.name)}" user_message="{self.turn}"{status}>\n'
                f'<arguments>{_escape_xml(_text(self.arguments))}</arguments>\n{body}\n</result>')


@dataclass
class _Row:
    """A visible message with its related calls and vision context."""

    role: str
    name: str
    content: str
    calls: list = field(default_factory=list)
    captions: list = field(default_factory=list)

    def render(self, active, first_turn):
        """Serialize this whole group, linking only results present in the evidence block.

        Args:
            active (dict): Eligible call numbers mapped to result XML.
            first_turn (int): First eligible user turn.

        Returns:
            str: One message followed by any derived image descriptions.
        """
        parts = [self.content] if self.content else []
        for call in self.calls:
            if not call.outputs:
                record = f'tool_{call.number}' if call.number in active else 'arguments omitted'
                status = f'result not supplied ({record})'
            elif call.number in active:
                status = f'result: tool_{call.number}'
            elif call.turn < first_turn:
                status = 'result omitted: outside tool-history window'
            else:
                status = 'result omitted: tool-history token limit'
            label = 'Unmatched output from' if call.unmatched else 'Assistant called'
            parts.append(f'[{label} {" ".join(call.name.split())[:120]}; {status}]')
        content = _escape_xml('\n'.join(parts), quote=False)
        speaker = _escape_xml(self.name or self.role.capitalize())
        lines = [f'  <message role="{_escape_xml(self.role)}" speaker="{speaker}">{content}</message>']
        for caption in self.captions:
            description = _escape_xml(caption, quote=False)
            lines.append(f'  <attached_image_description>{description}</attached_image_description>')
        return '\n'.join(lines)


def _project(messages, limit, include_sysmes):
    """Associate results within a user turn and captions with their source.

    Args:
        messages (list[dict]): Gateway messages including any injected context.
        limit (int | None): Optional maximum number of source positions.
        include_sysmes (bool): Include nonleading system messages for chat endpoints.

    Returns:
        tuple: Visible rows, original user count, next speaker and trailing cue.
    """
    rows, captions, by_id, pending = [], {}, {}, {}
    turn = number = 0
    speaker, cue, leading = 'Assistant', '', True
    sources = []
    for index, message in enumerate(messages):
        if isinstance(message, DerivedContextMessage):
            for offset, text in (message.descriptions or {-1: message.get('content')}).items():
                captions.setdefault(index + offset, []).append(_text(text))
        else:
            sources.append(index)
    latest = next((i for i in reversed(sources) if messages[i].get('role') == 'user'), None)
    start = sources[-limit] if limit and len(sources) > limit else 0
    if latest is not None and latest < start:
        start += 1  # Reserve one slot for the request when later exchanges fill the window.
    for index in sources:
        message = messages[index]
        role = _text(message.get('role'))
        if role != 'tool':
            pending.clear()
        if role == 'system' and (leading or not include_sysmes):
            continue
        leading = False
        if role == 'user':
            turn += 1
            by_id.clear()
        if role == 'assistant' and not message.get('tool_calls') and not message.get('images'):
            content = _text(message.get('content')).strip()
            if not content:
                continue
            if index == len(messages) - 1:
                candidate = content.removeprefix('Assistant: ').strip()
                if re.fullmatch(r'[^:\n<>]{1,80}:', candidate):
                    cue = candidate
                    continue
        name = _text(message.get('name')).strip()
        if role == 'assistant' and name:
            speaker = name
        visible = index >= start or index == latest
        if not visible and role != 'assistant':
            continue
        if role == 'tool':
            call_id = _text(message.get('tool_call_id'))
            reported = _text(reported_tool_name(message))
            call = by_id.get(call_id) if call_id else pending.pop(reported, None)
            if call is None:
                number += 1
                call = _Call(number, turn, call_id, reported or 'unknown_tool', '', unmatched=True)
                rows.append(_Row('tool', '', '', calls=[call]))
            call.outputs.append((message, captions.get(index, [])))
            continue
        calls = message.get('tool_calls')
        if not visible:
            # A hidden call can still make a visible ID ambiguous within the same turn.
            for raw in calls if isinstance(calls, list) else ():
                if isinstance(raw, dict) and isinstance(raw.get('function'), dict) and raw.get('id'):
                    by_id[_text(raw['id'])] = None
            continue
        content = message.get('content')
        if isinstance(content, list):
            content = '\n'.join(_text(item.get('text')) for item in content if isinstance(item, dict) and item.get('text'))
        row = _Row('system' if role == 'systemMes' else role, name, _text(content), captions=captions.get(index, []))
        rows.append(row)
        if role != 'assistant' or not isinstance(calls, list):
            continue
        for raw in calls:
            if not isinstance(raw, dict) or not isinstance(raw.get('function'), dict):
                continue
            function = raw['function']
            number += 1
            call = _Call(number, turn, _text(raw.get('id')), _text(function.get('name')) or 'unknown_tool',
                         function.get('arguments'))
            row.calls.append(call)
            if call.call_id:
                by_id[call.call_id] = call if call.call_id not in by_id else None
            pending[call.name] = call if call.name not in pending else None
    return rows, turn, speaker, cue


def history_variables(messages, config, *, include_sysmes, multiplier, window_budget):
    """Select XML groups newest first using the node's existing conversation budget.

    The minimum yields to a known endpoint clamp. Tool records have a separate
    ceiling and share that clamp. Retain the latest request even if it alone
    exceeds the available estimate.

    Args:
        messages (list[dict]): Normalized conversation in source order.
        config (dict): Resolved authored node settings.
        include_sysmes (bool): Whether nonleading system messages belong in chat history.
        multiplier (float): Endpoint estimation adjustment for the conversation budget.
        window_budget (int | None): Optional endpoint cap shared with evidence.

    Returns:
        dict[str, str]: Serialized conversation and its associated result records.

    Raises:
        ValueError: The serialization flag, bounds or tool window are invalid.
    """
    if config.get('serializeConversation') is not True:
        raise ValueError('toolHistoryMode=variables requires serializeConversation=true.')
    window = config.get('toolHistoryWindow', {'mode': 'last_n_user_messages', 'count': 1})
    if not isinstance(window, dict) or set(window) != {'mode', 'count'} or window['mode'] != 'last_n_user_messages':
        raise ValueError('toolHistoryWindow requires mode=last_n_user_messages and count.')
    count = _bound(window['count'], 'toolHistoryWindow.count')
    cap = _bound(config.get('maxEstimatedToolHistoryTokens', 16000), 'maxEstimatedToolHistoryTokens')
    minimum = _bound(config.get('minMessagesInVariable', 5), 'minMessagesInVariable')
    budget = int(_bound(config.get('maxEstimatedTokensInVariable', 2048), 'maxEstimatedTokensInVariable') * multiplier)
    limit = config.get('maxMessagesInConversation')
    if limit is not None and not _bound(limit, 'maxMessagesInConversation'):
        raise ValueError('maxMessagesInConversation must be positive.')

    rows, turn, speaker, cue = _project(messages, limit, include_sysmes)
    first_turn = turn - count + 1
    tail = f'</conversation>\n\n<next_speaker>{_escape_xml(speaker, quote=False)}</next_speaker>'
    if cue:
        tail += '\n' + _escape_xml(cue, quote=False)
    overhead = rough_estimate_token_length('<conversation>\n' + tail) + 1
    latest = next((row for row in reversed(rows) if row.role == 'user'), rows[-1] if rows else None)
    if window_budget is not None:
        minimum = 0
        budget = min(budget, window_budget)

    selected, results = [], []
    reserved = latest.render({}, first_turn) if latest else ''
    total = overhead + (rough_estimate_token_length(reserved + '\n') + 1 if reserved else 0)
    evidence_cost = 0
    for row in reversed(rows):
        line = reserved if row is latest else row.render({}, first_turn)
        cost = 0 if row is latest else rough_estimate_token_length(line + '\n') + 1
        if row is not latest and len(selected) >= minimum and total + cost > budget:
            if reserved:
                selected.append(reserved)
            break
        if row is latest:
            reserved = ''
        total += cost
        # The omitted marker is longer than the link. Reserve it before
        # admitting whole records, then keep the newest suffix of results.
        active = {}
        if window_budget is not None:
            cap = min(cap, window_budget - total)
        for call in reversed(row.calls):
            if call.turn < first_turn or evidence_cost >= cap:
                continue
            record = call.evidence()
            # Only additional records need a separator and a rounding allowance.
            charge = (rough_estimate_token_length(record + '\n') + 1 if evidence_cost
                      else rough_estimate_token_length(record))
            if evidence_cost + charge > cap:
                cap = evidence_cost
                break
            active[call.number] = record
            evidence_cost += charge
        if window_budget is not None:
            budget = min(budget, window_budget - evidence_cost)
        selected.append(row.render(active, first_turn) if active else line)
        results.extend(active.values())
    conversation = '\n'.join(['<conversation>', *reversed(selected), tail])
    return {'chat_user_prompt_conversation': conversation, 'tool_call_results': '\n'.join(reversed(results))}
