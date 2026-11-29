"""Checked projections for native Codex images and authenticated Claude peer context."""
import base64
import copy
import json
import uuid


def image_item(block):
    mime = block.get('mimeType', '').lower()
    locator = block.get('data', '')
    signatures = {'image/png': (b'\x89PNG\r\n\x1a\n',), 'image/jpeg': (b'\xff\xd8\xff',),
                  'image/gif': (b'GIF87a', b'GIF89a'), 'image/webp': (b'RIFF',)}
    if mime != 'image' and mime not in signatures:
        raise ValueError(f'Codex cannot project recorded media type {mime!r}')
    metadata, comma, encoded = locator.partition(',')
    if comma:
        header, *parameters = metadata.lower().split(';')
        if not header.startswith('data:') or 'base64' not in parameters:
            raise ValueError('Recorded image has no inline base64 data')
        data_mime = header.removeprefix('data:')
        if data_mime not in signatures or mime not in ('image', data_mime):
            raise ValueError('Recorded image has a mismatched or unsupported data URI MIME type')
    elif mime in signatures:
        # Pi and some Loom archives store raw base64 separate from the MIME.
        data_mime = mime
        encoded = locator
        locator = f'data:{mime};base64,{encoded}'
    else:
        raise ValueError('Recorded image has no inline base64 data')
    try:
        if len(encoded) % 4 or len(encoded) - len(encoded.rstrip('=')) > 2:
            raise ValueError('Invalid base64 length or padding')
        data = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise ValueError('Recorded image has no inline base64 data') from error
    if not data.startswith(signatures[data_mime]) or (data_mime == 'image/webp' and data[8:12] != b'WEBP'):
        raise ValueError('Recorded image data disagrees with its MIME type')
    return {'type': 'input_image', 'image_url': locator}


def structured_item(block):
    raw = block.get('raw', {})
    if not (block.get('label') == 'tool_reference' and isinstance(raw, dict) and
            raw.get('type') == 'tool_reference' and isinstance(raw.get('tool_name'), str)):
        raise ValueError('No checked native projection for structured source tool output')
    return {'type': 'input_text', 'text': json.dumps(raw, ensure_ascii=False, separators=(',', ':'), sort_keys=True)}


def project(transcript):
    prepared = copy.deepcopy(transcript)
    ledger = []
    for entry_index, entry in enumerate(prepared['entries']):
        if entry.get('disposition', 'native') != 'native':
            continue
        payload = entry['payload']
        if payload['type'] == 'otherMsg':
            raw = entry['origin'].get('extras', {}).get('claudeRawEnvelope', {})
            origin = raw.get('origin', {})
            if not (payload.get('role') == 'peer' and raw.get('promptSource') == 'system' and
                    raw.get('turnOrigin') == 'peer' and origin.get('kind') == 'peer'):
                raise ValueError(f"Codex has no checked projection for source role {payload.get('role')!r}")
            marker = 'agent-convert-role-' + uuid.uuid4().hex
            ledger.append({'kind': 'peer', 'marker': marker, 'entry': entry_index,
                           'originalPayload': copy.deepcopy(payload), 'originalOrigin': entry['origin']})
            # The importer already labels this text as "Peer message from …".
            # Codex stores peer context as a native user message; source role and
            # author evidence remain metadata rather than fresh user intent.
            payload['type'] = 'userMsg'
            payload.pop('role')
            payload['blocks'].insert(0, {'type': 'text', 'text': marker})
        for block_index, block in enumerate(payload.get('blocks', [])):
            contents = block['content'] if block['type'] == 'toolResult' else [block]
            for content_index, content in enumerate(contents):
                if content['type'] == 'media':
                    kind, item = 'image', image_item(content)
                elif (block['type'] == 'toolResult' and content['type'] == 'unmodeled' and
                      content.get('label') == 'tool_reference'):
                    kind, item = 'tool_reference', structured_item(content)
                else:
                    continue
                marker = 'agent-convert-content-' + uuid.uuid4().hex
                ledger.append({'kind': kind, 'marker': marker, 'entry': entry_index,
                               'block': block_index, 'contentIndex': content_index,
                               'originalBlock': copy.deepcopy(content), 'nativeItem': item})
                replacement = {'type': 'text', 'text': marker}
                if block['type'] == 'toolResult':
                    block['content'][content_index] = replacement
                else:
                    payload['blocks'][block_index] = replacement
    return prepared, ledger


def attach(rows, ledger):
    records = {record['marker']: record for record in ledger}
    seen = set()
    for row in rows:
        payload = row.get('payload', {})
        if payload.get('type') == 'message':
            field = 'content'
        elif payload.get('type') in ('function_call_output', 'custom_tool_call_output'):
            field = 'output'
        else:
            continue
        contents = payload.get(field, [])
        was_string = isinstance(contents, str)
        if was_string:
            contents = [{'type': 'input_text', 'text': contents}]
        projected = []
        for block in contents:
            record = records.get(block.get('text'))
            if record is None:
                projected.append(block)
                continue
            if record['marker'] in seen:
                raise ValueError('A native projection marker was emitted more than once')
            seen.add(record['marker'])
            if record['kind'] in ('image', 'tool_reference'):
                projected.append(record['nativeItem'])
                key = '_agent_convert_media' if record['kind'] == 'image' else '_agent_convert_structured_results'
                row.setdefault(key, []).append({'source': record['originalBlock']})
            else:
                row['_agent_convert_source_role'] = {
                    'protocol': 'agent-convert.source-role.v1', 'role': 'peer',
                    'payload': record['originalPayload'], 'origin': record['originalOrigin'],
                    'targetRole': 'user'}
        if was_string and len(projected) == 1 and projected[0].get('type') == 'input_text':
            payload[field] = projected[0]['text']
        else:
            payload[field] = projected
    if seen != set(records):
        raise ValueError('Some source images or peer context did not reach native Codex history')


def refresh_display_twins(rows, markers):
    """Replace temporary marker text in the display twin of each projected message."""
    if not markers:
        return rows
    output = []
    for index, row in enumerate(rows):
        payload = row.get('payload', {})
        if row.get('type') == 'event_msg' and payload.get('type') in ('user_message', 'agent_message'):
            message = payload.get('message', '')
            if any(marker in message for marker in markers):
                previous = rows[index - 1]['payload'] if index else {}
                role = 'user' if payload['type'] == 'user_message' else 'assistant'
                if previous.get('type') != 'message' or previous.get('role') != role:
                    raise ValueError('Projected Codex display event has no matching semantic message')
                text = ''.join(item.get('text', '') for item in previous['content'])
                if not text:
                    continue
                payload['message'] = text
        output.append(row)
    return output
