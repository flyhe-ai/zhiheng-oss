"""Decode a LibreChat foreground Responses SSE turn into server-side events.

The caller must handle transport cancellation/timeout. Successful completion is
explicit; HTTP 200, EOF and [DONE] are not model outcomes. Provider response IDs
are internal to the gateway and must not be forwarded to the browser.
"""
import json


async def read_turn(lines):
    fields = []
    size = 0
    outcome = None
    tool_observed = False
    async for line in lines:
        if line.startswith('data:'):
            data = line[5:].removeprefix(' ')
            size += len(data) + 1
            if size > 1_048_576:
                yield {'type': 'error', 'code': 'invalid_upstream_event'}
                return
            fields.append(data)
            continue
        if line or not fields:
            continue
        data = '\n'.join(fields); fields.clear(); size = 0
        if data == '[DONE]':
            break
        try:
            event = json.loads(data)
        except ValueError:
            event = None
        if not isinstance(event, dict) or not isinstance(event.get('type'), str) or outcome is not None:
            yield {'type': 'error', 'code': 'invalid_upstream_event'}
            return
        kind = event['type']
        item = event.get('item')
        event_family = kind.removeprefix('response.').split('.', 1)[0]
        # A call seen on the wire still counts if an inconsistent terminal
        # payload omits it. Normal semantic turns may use verified MCP tools.
        if (event_family.endswith(('_call', '_call_arguments', '_call_output'))
                or (kind in {'response.output_item.added', 'response.output_item.done'}
                    and isinstance(item, dict) and item.get('type') not in (None, 'message', 'reasoning'))):
            tool_observed = True
        if kind == 'response.output_text.delta':
            if not isinstance(event.get('delta'), str):
                yield {'type': 'error', 'code': 'invalid_upstream_event'}
                return
            yield {'type': 'delta', 'text': event['delta']}
        elif kind == 'response.completed':
            response = event.get('response')
            if isinstance(response, dict) and response.get('status') == 'completed' and isinstance(response.get('id'), str) and response['id']:
                outcome = {'type': 'completed', 'upstream_id': response['id']}
                if 'output' in response:
                    outcome['output'] = response['output']
                if tool_observed:
                    outcome['tool_observed'] = True
            else:
                outcome = {'type': 'error', 'code': 'invalid_upstream_event'}
        elif kind in {'response.failed', 'response.incomplete', 'response.cancelled', 'error'}:
            outcome = {'type': 'error', 'code': 'upstream_failed'}
    yield outcome or {'type': 'error', 'code': 'upstream_incomplete'}
