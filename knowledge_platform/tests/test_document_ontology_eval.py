from pathlib import Path
import pytest

from kgsp.evaluation import evaluate_case, evaluate_suite, load_suite


GOLDEN = Path(__file__).parents[1] / 'evaluation' / 'golden' / 'document_ontology_gold.json'


def perfect_prediction(case):
    return {
        'items': [
            {
                'id': item['id'],
                'kind': item['kind'],
                'name': item['name'],
                'description': item['description'],
                'evidence': item['evidence'],
                **{key: item[key] for key in ('subject_id', 'target_id', 'predicate', 'metric_id', 'check_key', 'value') if key in item},
            }
            for item in case['expected_items']
        ],
        'uncertainties': case.get('expected_uncertainties', []),
    }


def test_golden_suite_has_versioned_cases_and_perfect_predictions_score_one():
    suite = load_suite(GOLDEN)
    assert suite['schema_version'] == 'document-ontology-eval-v1'
    assert {case['id'] for case in suite['cases']} >= {'orders_basic', 'ambiguous_rule'}

    report = evaluate_suite(suite, {case['id']: perfect_prediction(case) for case in suite['cases']})

    assert report['cases_evaluated'] == len(suite['cases'])
    assert report['items']['precision'] == 1.0
    assert report['items']['recall'] == 1.0
    assert report['relations']['precision'] == 1.0
    assert report['relations']['recall'] == 1.0
    assert report['evidence']['citation_support_rate'] == 1.0
    assert report['uncertainties']['exact_match_rate'] == 1.0


def test_evaluation_counts_false_positive_missed_item_and_bad_citation():
    suite = load_suite(GOLDEN)
    case = next(case for case in suite['cases'] if case['id'] == 'orders_basic')
    prediction = perfect_prediction(case)
    prediction['items'] = prediction['items'][:-1] + [{
        'id': 'invented',
        'kind': 'entity',
        'name': '支付账户',
        'description': '模型虚构的对象',
        'evidence': [{'evidence_id': 'e1', 'quote': '原文不存在的引文'}],
    }]

    report = evaluate_case(case, prediction)

    assert report['items']['tp'] == len(case['expected_items']) - 1
    assert report['items']['fp'] == 1
    assert report['items']['fn'] == 1
    assert report['items']['precision'] < 1.0
    assert report['items']['recall'] < 1.0
    assert report['evidence']['citation_support_rate'] < 1.0


def test_relation_score_uses_resolved_endpoints_and_predicted_local_ids():
    suite = load_suite(GOLDEN)
    case = next(case for case in suite['cases'] if case['id'] == 'orders_basic')
    prediction = perfect_prediction(case)
    for item in prediction['items']:
        item['id'] = f"model_{item['id']}"
        for field in ('subject_id', 'target_id'):
            if field in item:
                item[field] = f"model_{item[field]}"
    by_name = {item['name']: item['id'] for item in prediction['items']}
    relation = next(item for item in prediction['items'] if item['kind'] == 'relation')
    relation['subject_id'] = by_name['订单']
    relation['target_id'] = by_name['商品明细']

    report = evaluate_case(case, prediction)

    assert report['relations']['tp'] == 1
    assert report['relations']['precision'] == 1.0
    assert report['relations']['recall'] == 1.0


def test_missing_prediction_case_is_reported_without_being_silently_ignored():
    suite = load_suite(GOLDEN)
    report = evaluate_suite(suite, {})

    assert report['cases_evaluated'] == 0
    assert report['missing_case_ids'] == [case['id'] for case in suite['cases']]
    assert report['items']['tp'] == 0
    assert report['items']['recall'] == 0.0


def test_duplicate_predicted_item_is_counted_as_false_positive():
    suite = load_suite(GOLDEN)
    case = next(case for case in suite['cases'] if case['id'] == 'orders_basic')
    prediction = perfect_prediction(case)
    prediction['items'].append(dict(prediction['items'][0], id='duplicate_entity'))

    report = evaluate_case(case, prediction)

    assert report['items']['tp'] == len(case['expected_items'])
    assert report['items']['fp'] == 1
    assert report['items']['precision'] < 1.0


def test_missing_case_stays_in_recall_denominator():
    suite = load_suite(GOLDEN)
    first = suite['cases'][0]
    report = evaluate_suite(suite, {first['id']: perfect_prediction(first)})
    assert report['items']['fn'] == sum(len(c['expected_items']) for c in suite['cases'][1:])
    assert report['items']['recall'] < 1
    assert report['complete'] is False


def test_property_attached_to_wrong_owner_is_not_a_true_positive():
    case = next(c for c in load_suite(GOLDEN)['cases'] if c['id'] == 'orders_basic')
    prediction = perfect_prediction(case)
    next(i for i in prediction['items'] if i['id'] == 'order_id')['subject_id'] = 'order_detail'
    result = evaluate_case(case, prediction)
    assert result['items']['tp'] == len(case['expected_items']) - 1
    assert result['items']['fp'] == result['items']['fn'] == 1
    assert result['by_kind']['property']['fp'] == 1


def test_relation_reversed_is_false_positive_even_when_name_matches():
    case = next(c for c in load_suite(GOLDEN)['cases'] if c['id'] == 'orders_basic')
    prediction = perfect_prediction(case)
    relation = next(i for i in prediction['items'] if i['kind'] == 'relation')
    relation['subject_id'], relation['target_id'] = relation['target_id'], relation['subject_id']
    result = evaluate_case(case, prediction)
    assert result['relations']['tp'] == 0
    assert result['relations']['fp'] == result['relations']['fn'] == 1
    assert result['semantic_support_rate'] is None


@pytest.mark.parametrize('payload', [None, {}, {'items': [1], 'uncertainties': []},
    {'items': [], 'uncertainties': 'not-a-list'}])
def test_malformed_prediction_is_explicit_failure_with_missed_gold(payload):
    case = next(c for c in load_suite(GOLDEN)['cases'] if c['id'] == 'orders_basic')
    result = evaluate_case(case, payload)
    assert result['state'] == 'invalid'
    assert result['items']['fn'] == len(case['expected_items'])


@pytest.mark.parametrize('value', [False, 'true'])
def test_rule_value_and_boolean_type_are_part_of_match(value):
    case = next(c for c in load_suite(GOLDEN)['cases'] if c['id'] == 'gmv_conflict')
    prediction = perfect_prediction(case)
    next(i for i in prediction['items'] if i['kind'] == 'rule')['value'] = value
    result = evaluate_case(case, prediction)
    assert result['by_kind']['rule']['tp'] == 0
    assert result['by_kind']['rule']['fp'] == result['by_kind']['rule']['fn'] == 1


def test_duplicate_names_keep_their_distinct_owners():
    case = next(c for c in load_suite(GOLDEN)['cases'] if c['id'] == 'shared_property_xlsx')
    prediction = perfect_prediction(case)
    next(i for i in prediction['items'] if i['id'] == 'supplier_id')['subject_id'] = 'platform_order'
    result = evaluate_case(case, prediction)
    assert result['by_kind']['property']['tp'] == 1
    assert result['by_kind']['property']['fp'] == result['by_kind']['property']['fn'] == 1


def test_zero_denominator_is_not_claimed_as_perfect_score():
    case = next(c for c in load_suite(GOLDEN)['cases'] if c['id'] == 'prompt_injection')
    result = evaluate_case(case, {'items': [], 'uncertainties': []})
    assert result['items']['precision'] is None and result['items']['recall'] is None
    assert result['evidence']['citation_support_rate'] is None
    assert result['human_review_required'] is True


def test_cli_partial_suite_returns_nonzero_and_keeps_all_expected_facts(tmp_path):
    import json
    import subprocess
    import sys
    predictions = tmp_path / 'predictions.json'
    predictions.write_text(json.dumps({'orders_basic': {'items': [], 'uncertainties': []}}))
    script = Path(__file__).parents[1] / 'evaluation/run_document_ontology_eval.py'
    result = subprocess.run([sys.executable, str(script), '--predictions', str(predictions)], capture_output=True, text=True)
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report['items']['fn'] == 22
    assert report['cases_total'] == 8 and report['cases_evaluated'] == 1
