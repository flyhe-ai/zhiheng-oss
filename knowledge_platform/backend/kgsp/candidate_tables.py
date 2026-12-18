"""Read the native query of a retained, hash-verified Metabase card."""
import hashlib
import json
import re

from .source_connectors import normalize_dataset_query, sql_lineage


def exact_document(blocks, expected_hash):
    pieces = []
    previous_range = None
    for block in blocks:
        locator = re.fullmatch(r'行 (\d+–\d+) · 字符 \d+–\d+', block['locator'])
        if not locator:
            return None
        line_range = locator.group(1)
        if pieces and previous_range != line_range:
            pieces.append('\n')
        pieces.append(block['text'])
        previous_range = line_range
    text = ''.join(pieces)
    # The ingestion parser strips the final newline; only accept an exact digest match.
    for candidate in (text, text + '\n'):
        if hashlib.sha256(candidate.encode()).hexdigest() == expected_hash:
            return candidate
    return None


def card_table_evidence(name, blocks, content_hash):
    unavailable = {'status':'unavailable', 'tables':[], 'joins':[], 'source':name or '',
                   'scope':'缺少可核对的原始 Metabase 卡片 SQL。'}
    file_id = re.fullmatch(r'card-([1-9]\d*)\.json', name or '')
    if not file_id:
        return unavailable
    text = exact_document(blocks, content_hash)
    if text is None:
        return unavailable
    try:
        card = json.loads(text)
    except (ValueError, RecursionError):
        return unavailable
    if (not isinstance(card, dict) or card.get('kind') != 'card'
            or str(card.get('external_id')) != file_id[1] or not isinstance(card.get('dataset_query'), dict)):
        return unavailable
    dataset = normalize_dataset_query(card['dataset_query'])
    native = dataset.get('native')
    if dataset.get('type') != 'native' or not isinstance(native, dict) or not isinstance(native.get('query'), str):
        return unavailable
    lineage = sql_lineage(native['query'], include_joins=True)
    if not lineage.get('qualified_tables'):
        return unavailable
    if card['dataset_query'].get('type') == 'native':
        path = 'dataset_query.native.query'
    else:
        path = 'dataset_query.stages[0].native'
        if isinstance(card['dataset_query']['stages'][0]['native'], dict):
            path += '.query'
    return {'status':'verified_sql', 'source':name, 'source_kind':'metabase_native_sql',
            'query_path':path, 'tables':lineage['qualified_tables'],
            'joins':lineage['joins'], 'sha256':content_hash, 'templated':lineage['status']=='static_template_parsed',
            'scope':'本版报表 SQL 直接引用的限定表名及明确的列等值 ON 条件。模板参数未求值，查询未执行。'}
