"""Verify a paired MCP ask result against the current owner's stored semantic answer."""
import json


def verified_answer(output, tool_name, answers, actor, question):
    if not tool_name or not isinstance(output, list):
        return None
    calls = {}
    results = {}
    for item in output:
        if not isinstance(item, dict):
            return None
        kind = item.get('type')
        if kind not in {'function_call', 'function_call_output'}:
            continue
        call_id = item.get('call_id')
        if not isinstance(call_id, str) or not call_id:
            return None
        target = calls if kind == 'function_call' else results
        if call_id in target:
            return None
        target[call_id] = item
    matches = []
    for call_id, call in calls.items():
        if call.get('name') != tool_name or call_id not in results:
            continue
        result = results[call_id].get('output')
        try:
            args = call.get('arguments')
            if isinstance(args, str):
                args = json.loads(args)
            if not isinstance(args, dict) or args.get('question') != question:
                continue
            if isinstance(result, str):
                result = json.loads(result)
            if not isinstance(result, dict) or result.get('isError') is True:
                continue
            if 'content' in result and 'isError' in result:
                content = result['content']
                if not isinstance(content, list) or len(content) != 1 or content[0].get('type') != 'text':
                    continue
                value = json.loads(content[0]['text'])
            else:
                # v0.8.9 Responses flattens a successful MCP text item to its JSON value.
                value = result
            if not isinstance(value, dict) or not isinstance(value.get('id'), str):
                continue
            current = answers.get(value['id'], actor)
            if value != current or current.get('question') != question or current.get('query_executed') is not False or not current.get('facts') or not current.get('citations'):
                continue
            citations = {c['id'] for c in current['citations']}
            if any(not f.get('citation_ids') or not set(f['citation_ids']) <= citations for f in current['facts']):
                continue
            matches.append(current)
        except Exception:
            continue
    return matches[0] if len(matches) == 1 else None
