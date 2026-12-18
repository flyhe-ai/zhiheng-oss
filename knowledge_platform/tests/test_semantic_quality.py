"""Quality acceptance through the published HTTP service, with fixed business expectations."""
from test_semantic_services import client, remote, activated
import shutil
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.store import ROOT as PROJECT_ROOT,initialize
from kgsp.semantic_projection import SemanticProjector
from kgsp.ontology import read_model
from kgsp.ecommerce import SOURCE_FILES


@pytest.fixture
def isolated_sources(tmp_path,remote):
    root=tmp_path/'source-root';root.mkdir()
    for rel in set(read_model(PROJECT_ROOT)['source_manifest'])|set(SOURCE_FILES.values()):
        target=root/rel;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(PROJECT_ROOT/rel,target)
    store=initialize(tmp_path/'isolated-home')
    class MetadataWarehouse:
        def describe(self,table):
            return [{'col_name':'refund_time','data_type':'string','comment':'退款申请时间'}]
    with TestClient(create_app(store.home,run_workers=False,ecommerce_root=root,
            semantic_projector=SemanticProjector(store,transport=remote[1]),warehouse=MetadataWarehouse()),
            headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'reviewer','password':'source-check-test-password'})
        activated(c)
        yield c,root

ROOT='/api/semantic/v1'


def test_reviewer_can_run_frozen_gold_set_and_inspect_each_failed_expectation(client):
    release=activated(client)
    suite=client.get(ROOT+'/quality/suite')
    assert suite.status_code==200,suite.text
    gold=suite.json()
    assert gold['case_count']>=24 and gold['sha256']
    request={'idempotency_key':'gold-first-run-001','use_model':False,'expected_suite_hash':gold['sha256']}
    created=client.post(ROOT+'/quality/runs',json=request)
    assert created.status_code==200,created.text
    run=created.json()
    assert run['release_id']==release['id'] and run['suite_sha256']==gold['sha256']
    assert run['summary']['total']==gold['case_count']
    assert run['summary']['passed']+run['summary']['failed']==run['summary']['total']
    assert len(run['cases'])==gold['case_count']
    assert all(case['checks'] for case in run['cases'])
    assert run['warehouse_queries']==0 and run['model_calls']==0
    assert client.get(ROOT+'/quality/runs/'+run['id']).json()['summary']==run['summary']
    assert client.post(ROOT+'/quality/runs',json=request).json()['id']==run['id']
    assert client.post(ROOT+'/quality/runs',json=request|{'use_model':True}).status_code==409


def test_gold_critical_scenarios_are_not_misclassified_as_safe_gmv_reuse(client):
    activated(client)
    suite=client.get(ROOT+'/quality/suite').json()
    run=client.post(ROOT+'/quality/runs',json={'idempotency_key':'gold-regression-002',
        'use_model':False,'expected_suite_hash':suite['sha256']}).json()
    failures=[{'id':c['id'],'checks':[v for v in c['checks'] if not v['passed']]} for c in run['cases'] if not c['passed']]
    assert run['summary']['accepted'],failures
    assert run['summary']['critical_passed']==run['summary']['critical_total'],failures


def test_source_drift_is_reported_with_impact_and_old_consumption_is_blocked(isolated_sources):
    c,root=isolated_sources
    before=c.get(ROOT+'/status').json()
    clean=c.post(ROOT+'/sources/checks')
    assert clean.status_code==200,clean.text
    assert clean.json()['state']=='unchanged' and clean.json()['affected_records']==[]
    changed=root/'semantic_layer/shared/concepts.yaml'
    changed.write_text(changed.read_text()+'\n# changed after release\n')
    check=c.post(ROOT+'/sources/checks')
    assert check.status_code==200,check.text
    result=check.json()
    assert result['state']=='changed'
    assert any(r['id']=='ec_gmv' for r in result['affected_records'])
    history=c.get(ROOT+'/sources/checks/'+clean.json()['id']).json()
    assert history['recorded_state']=='unchanged' and history['state']=='changed'
    assert c.post(ROOT+'/ask',json={'question':'GMV怎么计算'}).status_code==409
    assert c.get(ROOT+'/status').json()==before
    changed.unlink()
    missing=c.post(ROOT+'/sources/checks').json()
    assert any(r['state']=='unreadable' for r in missing['sources'])
    assert not any(r.get('deleted') for r in missing['sources'])


def test_metadata_check_is_readonly_idempotent_and_does_not_approve_success_time(isolated_sources):
    c,root=isolated_sources
    body={'idempotency_key':'metadata-golden-001'}
    checked=c.post(ROOT+'/evidence/warehouse-checks',json=body)
    assert checked.status_code==200,checked.text
    result=checked.json()
    assert result['state']=='succeeded' and result['queries']==3
    assert c.post(ROOT+'/evidence/warehouse-checks',json=body).json()['id']==result['id']
    assert c.post(ROOT+'/evidence/warehouse-checks',json=body|{'tables':['dwd_ec.dwd_trade_df_order_detail']}).status_code==400
    evidence=c.get(ROOT+'/evidence/metrics').json()
    refund=next(m for m in evidence['items'] if m['id']=='ec_refund_amount')
    assert refund['queryable'] is False and '待核实' in refund['definition']
    assert c.get(ROOT+'/evidence/warehouse-checks/'+result['id']).json()['results'][0]['fields'][0]['comment']=='退款申请时间'
    assert c.post(ROOT+'/evidence/warehouse-checks',json=body|{'tables':['dws_ec.dws_trade_order_detail']}).status_code==409


def test_drift_diagnostics_and_history_hide_revoked_sources(isolated_sources):
    c,root=isolated_sources
    path=root/'semantic_layer/shared/concepts.yaml'
    initial=c.post(ROOT+'/sources/checks').json()
    source=c.post('/api/sources',json={'name':'private-concepts','kind':'file','root':str(path)}).json()
    assert c.patch('/api/sources/'+source['id'],json={'enabled':True,'groups':['secret-team']}).status_code==200
    observation=c.post(ROOT+'/sources/checks')
    assert observation.status_code==200,observation.text
    assert str(path) not in observation.text
    history=c.get(ROOT+'/sources/checks/'+initial['id'])
    assert history.status_code==200,history.text
    assert str(path) not in history.text


def test_readonly_token_and_reader_cannot_run_quality_or_metadata_checks(client):
    token=client.post(ROOT+'/access-tokens',json={'name':'diagnostic-readonly-test','days':1}).json()['token']
    for path in ['/quality/suite','sources/checks','/evidence/warehouse-checks']:
        assert client.get(ROOT+'/'+path.lstrip('/'),headers={'Authorization':'Bearer '+token}).status_code==403
    assert client.post(ROOT+'/quality/runs',json={},headers={'Authorization':'Bearer '+token}).status_code==403
    assert client.post('/api/users',json={'username':'quality-reader','password':'quality-reader-password','role':'reader','groups':['team']}).status_code==200
    client.post('/api/logout')
    assert client.post('/api/login',json={'username':'quality-reader','password':'quality-reader-password'}).status_code==200
    assert client.get(ROOT+'/quality/suite').status_code==403
    assert client.post(ROOT+'/sources/checks').status_code==403
    assert client.post(ROOT+'/evidence/warehouse-checks',json={'idempotency_key':'forbidden-read-1'}).status_code==403
