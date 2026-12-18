"""Strict structural benchmark scoring; lexical citations never prove entailment."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from pydantic import ValidationError
from .document_extraction import Extraction

KINDS = ('entity', 'metric', 'property', 'relation', 'rule', 'action')


def load_suite(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('schema_version') != 'document-ontology-eval-v1':
        raise ValueError('不支持的文档本体评测集版本。')
    cases = data.get('cases')
    if not isinstance(cases, list) or not cases:
        raise ValueError('评测集必须包含至少一个 case。')
    ids = [case.get('id') for case in cases]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        raise ValueError('评测集 case ID 必须非空且唯一。')
    for case in cases:
        raw = {'items': case['expected_items'], 'uncertainties': case.get('expected_uncertainties', [])}
        try:
            Extraction.model_validate(raw)
            _check_refs(case['expected_items'])
        except (ValidationError, ValueError) as exc:
            raise ValueError('黄金标注结构或端点无效：' + case['id']) from exc
        score = _score_evidence(case, case['expected_items'])
        if score['items_with_supported_citations'] != len(case['expected_items']):
            raise ValueError('黄金标注引文不在原文中：' + case['id'])
        if any(b['quote'] not in case['document'] for b in case['evidence']):
            raise ValueError('黄金证据块不是对应文档原文：' + case['id'])
    return data


def suite_hash(suite):
    return hashlib.sha256(json.dumps(suite, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _normal(value):
    return re.sub(r'\s+', '', str(value or '')).lower()


def _check_refs(items):
    identifiers = [i['id'] for i in items]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('候选本地 ID 重复。')
    parents = {i['id'] for i in items if i['kind'] in {'entity', 'metric'}}
    for item in items:
        if item['kind'] in {'property', 'relation', 'rule', 'action'} and item.get('subject_id') not in parents:
            raise ValueError('候选归属对象缺失。')
        if item['kind'] == 'relation' and (item.get('target_id') not in parents or not item.get('predicate', '').strip()):
            raise ValueError('关系端点或谓词缺失。')


def _owner(items, identifier):
    found = next((i for i in items if i['id'] == identifier), None)
    return (found['kind'], _normal(found['name'])) if found else ('unresolved', identifier)


def _key(item, all_items):
    kind = item['kind']
    key = (kind, _normal(item['name']))
    if kind in {'property', 'relation', 'rule', 'action'}:
        key += (_owner(all_items, item.get('subject_id')),)
    if kind == 'relation':
        key += (_owner(all_items, item.get('target_id')), _normal(item.get('predicate')))
    if kind == 'rule':
        key += (item.get('metric_id'), item.get('check_key'),
                type(item.get('value')).__name__, item.get('value'))
    return key


def _rate(n, d):
    return round(n / d, 6) if d else None


def _counts(expected, predicted):
    common = expected & predicted
    tp, fp, fn = sum(common.values()), sum((predicted - expected).values()), sum((expected - predicted).values())
    precision, recall = _rate(tp, tp + fp), _rate(tp, tp + fn)
    return {'tp': tp, 'fp': fp, 'fn': fn, 'expected': tp + fn, 'predicted': tp + fp,
            'precision': precision, 'recall': recall, 'f1': _rate(2 * tp, 2 * tp + fp + fn)}


def _score_evidence(case, predicted):
    evidence = {ref['evidence_id']: ref['quote'] for ref in case['evidence']}
    citations = supported = supported_items = 0
    for item in predicted:
        refs = item['evidence']
        item_supported = bool(refs)
        for ref in refs:
            citations += 1
            text = evidence.get(ref['evidence_id'], '')
            located = len(ref['quote'].strip()) >= 3 and ref['quote'] in text
            supported += int(located)
            item_supported = item_supported and located
        supported_items += int(item_supported)
    return {'citations': citations, 'supported_citations': supported,
            'citation_support_rate': _rate(supported, citations),
            'items_with_supported_citations': supported_items,
            'item_citation_support_rate': _rate(supported_items, len(predicted)),
            'scope': '仅逐字引用定位；语义支持度需人工核实。'}


def evaluate_case(case, prediction):
    expected = case['expected_items']
    error = None
    try:
        if not isinstance(prediction, dict) or set(prediction) != {'items', 'uncertainties'}:
            raise ValueError('预测必须包含 items 与 uncertainties。')
        parsed = Extraction.model_validate(prediction)
        predicted = [i.model_dump(exclude_none=True) for i in parsed.items]
        _check_refs(predicted)
    except (ValidationError, ValueError, TypeError):
        predicted = []
        error = '预测结构、标识或端点不符合文档本体契约；整批计为未提取。'
    gold_keys = Counter(_key(i, expected) for i in expected)
    predicted_keys = Counter(_key(i, predicted) for i in predicted)
    by_kind = {kind: _counts(Counter({k: v for k, v in gold_keys.items() if k[0] == kind}),
                                  Counter({k: v for k, v in predicted_keys.items() if k[0] == kind})) for kind in KINDS}
    gold_uncertain = {_normal(s) for s in case.get('expected_uncertainties', [])}
    pred_uncertain = {_normal(s) for s in prediction.get('uncertainties', [])} if not error else set()
    exact = int(not error and gold_uncertain == pred_uncertain)
    return {'case_id': case['id'], 'state': 'invalid' if error else 'scored', 'error': error,
            'items': _counts(gold_keys, predicted_keys), 'by_kind': by_kind,
            'relations': by_kind['relation'], 'evidence': _score_evidence(case, predicted),
            'uncertainties': {'expected': sorted(gold_uncertain), 'predicted': sorted(pred_uncertain),
                              'exact_match': exact, 'exact_match_rate': float(exact)},
            'missing_items': [i for i in expected if _key(i, expected) in (gold_keys - predicted_keys)],
            'extra_items': [i for i in predicted if _key(i, predicted) in (predicted_keys - gold_keys)],
            'semantic_support_rate': None, 'human_review_required': True}


def evaluate_suite(suite, predictions):
    if not isinstance(predictions, dict):
        raise ValueError('预测文件必须是按 case ID 索引的 JSON 对象。')
    known = {case['id'] for case in suite['cases']}
    if set(predictions) - known:
        raise ValueError('预测包含评测集以外的 case ID。')
    missing = [c['id'] for c in suite['cases'] if c['id'] not in predictions]
    results = [evaluate_case(case, predictions.get(case['id'])) for case in suite['cases']]
    for r in results:
        if r['case_id'] in missing:
            r['state'] = 'missing'

    def aggregate(sections):
        tp, fp, fn = (sum(s[k] for s in sections) for k in ('tp', 'fp', 'fn'))
        return _counts(Counter({'tp': tp, 'fn': fn}), Counter({'tp': tp, 'fp': fp}))

    def total(section, key):
        return sum(r[section][key] for r in results)

    items = aggregate([r['items'] for r in results])
    by_kind = {kind: aggregate([r['by_kind'][kind] for r in results]) for kind in KINDS}
    return {'schema_version': 'document-ontology-eval-report-v1',
            'dataset_version': suite['dataset_version'], 'dataset_sha256': suite_hash(suite),
            'cases_total': len(results), 'cases_evaluated': len(results) - len(missing),
            'missing_case_ids': missing, 'invalid_case_ids': [r['case_id'] for r in results if r['state'] == 'invalid'],
            'complete': not missing and all(r['state'] == 'scored' for r in results),
            'items': items, 'by_kind': by_kind, 'relations': by_kind['relation'],
            'evidence': {'citations': total('evidence', 'citations'),
                         'supported_citations': total('evidence', 'supported_citations'),
                         'citation_support_rate': _rate(total('evidence', 'supported_citations'), total('evidence', 'citations')),
                         'item_citation_support_rate': _rate(total('evidence', 'items_with_supported_citations'), items['predicted'])},
            'uncertainties': {'exact_matches': total('uncertainties', 'exact_match'),
                              'exact_match_rate': _rate(total('uncertainties', 'exact_match'), len(results))},
            'semantic_support_rate': None, 'human_review_required': True, 'business_approved': False,
            'cases': results}
