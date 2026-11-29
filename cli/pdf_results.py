"""Project recorded PDFs into native Codex text and image blocks."""
import base64
import copy
import hashlib
import json
import shutil
import subprocess
import uuid
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def pdf_base64(block):
    if block.get('type') == 'media' and block.get('mimeType') == 'application/pdf':
        prefix = 'data:application/pdf;base64,'
        data = block.get('data', '')
        if not data.startswith(prefix):
            raise ValueError('Recorded PDF has no portable bytes; recover it before conversion')
        return data[len(prefix):]
    if block.get('type') == 'unmodeled' and block.get('label') == 'document':
        raw = block.get('raw')
        source = raw.get('source') if isinstance(raw, dict) else None
        if (isinstance(source, dict) and source.get('type') == 'base64' and
                source.get('media_type') == 'application/pdf' and isinstance(source.get('data'), str)):
            return source['data']
    return None


def render_pdf(data, directory, number):
    for program in ('pdftotext', 'pdftoppm'):
        if not shutil.which(program):
            raise ValueError(f'{program} is required for recorded PDFs; install Poppler (brew install poppler)')
    if not data.startswith(b'%PDF-'):
        raise ValueError('Recorded PDF bytes have no PDF header')
    directory.mkdir(parents=True, exist_ok=True)
    digest = sha256(data)
    prefix = f'{number:03d}-{digest[:12]}'
    pdf = directory / (prefix + '.pdf')
    pdf.write_bytes(data)
    text_file = directory / (prefix + '.txt')
    extraction = subprocess.run(['pdftotext', '-layout', str(pdf), str(text_file)],
                                capture_output=True, text=True, timeout=60)
    if extraction.returncode:
        raise ValueError(f'Cannot extract recorded PDF: {extraction.stderr.strip()}')
    rendering = subprocess.run(['pdftoppm', '-r', '120', '-png', str(pdf), str(directory / prefix)],
                               capture_output=True, text=True, timeout=120)
    if rendering.returncode:
        raise ValueError(f'Cannot render recorded PDF: {rendering.stderr.strip()}')
    pages = sorted(directory.glob(prefix + '-*.png'), key=lambda p: int(p.stem.rsplit('-', 1)[1]))
    if not pages:
        raise ValueError('Recorded PDF produced no page images')
    return {'pdf': str(pdf), 'sha256': digest, 'text': text_file.read_text(),
            'pageFiles': [str(page) for page in pages], 'renderDpi': 120}


def source_call(transcript, result):
    ref = result['call']
    if ref.get('kind') != 'resolved':
        raise ValueError('Cannot attribute a PDF result to an unresolved source call')
    call = transcript['entries'][int(ref['entry'])]['payload']['blocks'][int(ref['block'])]
    if not call.get('id'):
        raise ValueError('PDF result has no recorded source call ID')
    return call


def project(transcript, directory):
    """Return a fresh IR plus a ledger; original source blocks remain in the ledger."""
    prepared = copy.deepcopy(transcript)
    ledger = []
    for entry_index, entry in enumerate(prepared['entries']):
        if entry.get('disposition', 'native') != 'native':
            continue
        payload = entry['payload']
        for block_index, block in enumerate(payload.get('blocks', [])):
            if payload['type'] == 'envMsg' and block['type'] == 'toolResult':
                contents = block['content']
            elif payload['type'] in ('userMsg', 'otherMsg', 'assistantMsg'):
                contents = [block]
            else:
                continue
            for content_index, content in enumerate(contents):
                encoded = pdf_base64(content)
                if encoded is None:
                    continue
                call = source_call(transcript, block) if block['type'] == 'toolResult' else {}
                arguments = call.get('arguments')
                path = arguments.get('file_path') if isinstance(arguments, dict) else None
                label = Path(str(path or content.get('sourceUri') or 'recorded.pdf')).name
                document = render_pdf(base64.b64decode(encoded, validate=True), directory, len(ledger) + 1)
                marker = 'agent-convert-pdf-' + uuid.uuid4().hex
                replacement = {'type': 'text', 'text': marker}
                if block['type'] == 'toolResult':
                    contents[content_index] = replacement
                else:
                    payload['blocks'][block_index] = replacement
                ledger.append({**document, 'marker': marker, 'callId': call.get('id'), 'entry': entry_index,
                               'block': block_index, 'contentIndex': content_index, 'originalBlock': content,
                               'replacementText': f'[Text extracted from recorded PDF: {label}]\n{document["text"]}'})
    return prepared, ledger


def native_items(document):
    return [{'type': 'input_text', 'text': document['replacementText']}] + [
        {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(Path(page).read_bytes()).decode()}
        for page in document['pageFiles']]


def attach(rows, ledger):
    documents = {document['marker']: document for document in ledger}
    attached = set()
    for row in rows:
        payload = row.get('payload', {})
        if row.get('type') != 'response_item':
            continue
        if payload.get('type') in ('function_call_output', 'custom_tool_call_output'):
            field = 'output'
            call_id = row.get('_agent_convert_call_id', {}).get('source') or payload.get('call_id')
        elif payload.get('type') == 'message':
            field = 'content'
            call_id = None
        else:
            continue
        output = payload[field]
        contents = [{'type': 'input_text', 'text': output}] if isinstance(output, str) else output
        projected = []
        records = []
        for item in contents:
            # Codex's native tool output union uses input_text for each string block.
            if field == 'output' and item.get('type') == 'output_text':
                item['type'] = 'input_text'
            marker = item.get('text')
            document = documents.get(marker)
            if document is None:
                projected.append(item)
                continue
            if marker in attached or document['callId'] != call_id:
                raise ValueError('PDF projection lost its source content position')
            items = native_items(document)
            if item['type'] == 'output_text':
                items[0]['type'] = 'output_text'
            projected.extend(items)
            records.append({'originalBlock': document['originalBlock'], 'sha256': document['sha256'],
                            'renderDpi': document['renderDpi'],
                            'pageSha256': [sha256(Path(p).read_bytes()) for p in document['pageFiles']]})
            attached.add(marker)
        if records:
            payload[field] = projected
            key = '_agent_convert_pdf_results' if field == 'output' else '_agent_convert_pdf_attachments'
            row[key] = {'protocol': 'agent-convert.pdf-results.v1', 'documents': records}
    if len(attached) != len(ledger):
        raise ValueError('Some recorded PDFs did not reach native Codex history; refusing publication')


def save_originals(ledger, directory):
    if not ledger:
        return
    directory.mkdir(parents=True, exist_ok=False)
    for document in ledger:
        source = Path(document['pdf'])
        with (directory / source.name).open('xb') as output:
            output.write(source.read_bytes())
