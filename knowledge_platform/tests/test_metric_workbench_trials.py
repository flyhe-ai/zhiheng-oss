"""A source-bound trial must keep its exact computation, decision version and receipt."""
import json

import pytest

from kgsp.metric_workbench_trials import candidate_trial
from test_gmv_family import API, BASE, DAY, app, checked, client, execute, facts, preview, remote, request, submission
from test_metric_governance import import_code


@pytest.fixture
def selected(client):
    import_code(client)
    service = client.app.state.metric_governance
    with service.store.connect() as db:
        row = db.execute("SELECT * FROM kp_metric_governance_items WHERE stable_key='code:ec_gmv'").fetchone()
        return {'id': row['id'], 'content_hash': row['content_hash']}


def test_candidate_binds_preview_queue_execution_and_receipt(client, selected):
    body = request(BASE) | {'candidate_binding': selected}
    receipt = execute(client, body, 'selected-source')
    assert receipt['plan']['request']['candidate_binding'] == selected
    assert receipt['result']['rows'][0]['value'] == '50.00'
    original = preview(client, request(BASE))
    assert original['sql'] == receipt['plan']['sql']
    assert original['plan_hash'] != receipt['plan']['plan_hash']
    repeat = checked(client.post(API + '/query', json=submission(receipt['plan'], 'selected-source')))
    assert repeat['id'] == receipt['id']
    assert client.post(API + '/query', json=submission(original, 'selected-source')).status_code == 409


def test_reject_mismatched_metric_incomplete_stale_and_unchecked_candidates(client, selected):
    body = request(BASE) | {'candidate_binding': selected}
    plan = preview(client, body)
    assert client.post(API + '/query', json=body | {'expected_hash': plan['content_hash']}).status_code == 409
    for changes, status in [({'id':'missing-candidate'}, 404), ({'content_hash':'0'*64}, 409),
                            ({'standard_id':'unpaired'}, 422), ({'standard_version':1}, 422)]:
        assert client.post(API + '/preview', json=body | {'candidate_binding': selected | changes}).status_code == status
    assert client.post(API + '/preview', json=body | {'metric_id': DAY}).status_code == 409
    governance = client.app.state.metric_governance
    with governance.store.connect() as db:
        valid = db.execute("SELECT * FROM kp_metric_governance_items WHERE stable_key='code:ec_valid_order_cnt'").fetchone()
        trial = candidate_trial(governance, valid, {'role':'admin','groups':['team']})
        assert not trial['metric_id'] and '排除' in trial['reason']
        row = db.execute('SELECT * FROM kp_metric_governance_items WHERE id=?',(selected['id'],)).fetchone()
        source = governance._public(row)
        for field, change in [('filters', []), ('grain', 'hour'), ('formula', 'SUM(net_amt)')]:
            changed = source | {'lineage': source['lineage'] | {field: change}}
            assert candidate_trial(governance, changed, {'role':'reviewer','groups':['team']})['binding'] is None
        assert candidate_trial(governance, source | {'evidence':[]}, {'role':'admin','groups':['team']})['binding'] is None
    assert not client.app.state.ecommerce_worker.warehouse.executed


def test_worker_rechecks_archived_source_after_enqueue(client, selected):
    plan = preview(client, request(BASE) | {'candidate_binding': selected})
    run = checked(client.post(API + '/query', json=submission(plan, 'removed-source')))
    service = client.app.state.metric_governance
    with service.store.transaction() as db:
        db.execute('INSERT INTO kp_metric_intake_inactive(id) VALUES (?)', (selected['id'],))
    assert client.app.state.ecommerce_worker.step()
    stored = service.store.one('SELECT state,plan FROM kp_ec_runs WHERE id=?', (run['id'],))
    assert stored['state'] == 'failed'
    assert json.loads(stored['plan'])['request']['candidate_binding'] == selected
    assert not client.app.state.ecommerce_worker.warehouse.executed
    assert client.get(API + '/runs/' + run['id']).status_code == 409


def test_standard_trial_pins_approved_revision_and_rejects_execution_after_withdraw(client, selected):
    workbench = '/api/semantic/v1/metric-workbench'
    path = workbench + '/candidates/' + selected['id']
    detail = checked(client.get(path))
    decision = {'action':'adopt', 'kind':'atomic', 'reason':'核对来源定义和计入条件', 'usage':'隔离版本试算',
                'expected_hash': selected['content_hash'], 'expected_version':detail['review_version'],
                'idempotency_key':'adopt-source-for-trial'}
    decision.update({key:detail[key] for key in ('name','definition','unit','grain','formula')})
    saved = checked(client.post(path+'/decision', json=decision))
    standard = workbench + '/standards/' + saved['standard_id']
    checked(client.post(standard+'/publication',json={'action':'publish','reason':'本地验收',
                         'expected_version':saved['standard_version'],'idempotency_key':'publish-source-for-trial'}))
    published = checked(client.get(standard))
    binding = selected | {'standard_id':saved['standard_id'], 'standard_version':published['version']}
    assert published['trial']['binding'] == binding
    body = request(BASE) | {'candidate_binding':binding}
    receipt = execute(client, body, 'standard-trial-success')
    assert receipt['result']['rows'][0]['value'] == '50.00'
    plan = preview(client, body)
    queued = checked(client.post(API+'/query',json=submission(plan,'standard-withdraw-before-run')))
    checked(client.post(standard+'/publication',json={'action':'withdraw','reason':'隔离撤下验证',
                         'expected_version':published['version'],'idempotency_key':'withdraw-before-run'}))
    attempts = len(client.app.state.ecommerce_worker.warehouse.executed)
    assert client.app.state.ecommerce_worker.step()
    assert len(client.app.state.ecommerce_worker.warehouse.executed) == attempts
    assert client.get(API+'/runs/'+queued['id']).status_code == 409
    assert client.post(API+'/preview',json=body).status_code == 409
    assert client.post(API+'/preview',json=request(BASE) | {'candidate_binding':selected}).status_code == 200
