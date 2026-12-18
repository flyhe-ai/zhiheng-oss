"""Acceptance tests use isolated state and the existing immutable historical archive."""
import json
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.executor import run_query, validate, check_definition
from kgsp.kb.auth import principal
from kgsp.kb.service import Knowledge
from kgsp.kb.worker import execute

@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path/'workspace',run_workers=False)

@pytest.fixture
def client(app):
    with TestClient(app,headers={'Origin':'http://testserver'}) as c:
        assert c.post('/api/setup',json={'username':'test-admin','password':'temporary-test-password'}).status_code==200
        yield c

def data(response,status=200):
    assert response.status_code==status,response.text
    return response.json()

def run(app,client,response):
    key=data(response)['id']
    assert app.state.worker.step()
    result=data(client.get('/api/runs/'+key))
    assert result['state']=='succeeded',result
    return result

def draft(client,metric='refund_amount',**changes):
    return data(client.post(f'/api/metrics/{metric}/drafts',json={'changes':changes or {'owner':'测试负责人'},'reason':'测试隔离工作空间的版本流程'}))

def approve(app,client,c):
    result=run(app,client,client.post('/api/changes/'+c['id']+'/validate'))
    assert result['result']['passed'],result
    return data(client.post('/api/changes/'+c['id']+'/decision',json={'expected_hash':c['content_hash']}))

def member(app,client,role='reader',groups=None):
    payload={'username':role,'password':'temporary-member-password','role':role}
    if groups is not None:payload['groups']=groups
    data(client.post('/api/users',json=payload))
    other=TestClient(app,headers={'Origin':'http://testserver'})
    data(other.post('/api/login',json={'username':role,'password':payload['password']}))
    return other

def test_synthetic_archive_reconciliation_and_decimal_values(app,client):
    result=run(app,client,client.post('/api/validation'))['result']
    assert result['count']==30 and result['passed_count']==30 and result['passed']
    assert result['totals']=={'paid_count':12,'refund_count':1,'paid_amount':'450.00','refund_amount':'15.00','net_amount':'435.00'}
    assert 'SELECT' in result['sql'] and result['source_manifest']


def test_actual_query_and_csv_receipt(app,client):
    r=run(app,client,client.post('/api/query',json={'metrics':['refund_amount'],'dimensions':[]}))
    assert r['result']['rows']==[{'refund_amount':'15.00'}]
    assert r['result']['matched_rows']==13 and r['versions']['refund_amount']
    export=client.get('/api/runs/'+r['id']+'/export')
    assert export.status_code==200 and '15.00' in export.text

def test_changed_formula_executes_and_fails_independent_baseline(app,client):
    c=draft(client,direction='支付成功')
    r=run(app,client,client.post('/api/changes/'+c['id']+'/validate'))
    assert not r['result']['passed']
    total=next(x for x in r['result']['checks'] if x['group']=='合计' and x['metric_id']=='refund_amount')
    assert total['actual']=='450.00' and total['expected']=='15.00'
    assert data(client.get('/api/changes/'+c['id']))['state']=='validation_failed'
    data(client.post('/api/changes/'+c['id']+'/decision',json={'expected_hash':c['content_hash']}),409)

def test_publish_changes_actual_model_version_and_keeps_history(app,client):
    before=data(client.get('/api/metrics/refund_amount'))
    c=approve(app,client,draft(client,owner='历史验证负责人'))
    after=data(client.post('/api/changes/'+c['id']+'/publish',json={'expected_hash':c['content_hash']}))
    assert after['number']==2 and after['id']!=before['id'] and after['definition']['owner']=='历史验证负责人'
    r=run(app,client,client.post('/api/query',json={'metrics':['refund_amount'],'dimensions':[]}))
    assert r['versions']['refund_amount']==after['id'] and r['result']['rows'][0]['refund_amount']=='15.00'
    assert len(data(client.get('/api/metrics/refund_amount'))['versions'])==2
    data(client.post('/api/changes/'+c['id']+'/publish',json={'expected_hash':c['content_hash']}),409)

def test_edited_approved_content_cannot_use_old_approval(app,client):
    c=approve(app,client,draft(client))
    edited=data(client.patch('/api/changes/'+c['id'],json={'changes':{'owner':'另一个负责人'},'expected_hash':c['content_hash']}))
    assert edited['state']=='draft' and edited['approved_hash'] is None and edited['validation'] is None
    data(client.post('/api/changes/'+c['id']+'/publish',json={'expected_hash':c['content_hash']}),409)
    data(client.patch('/api/changes/'+c['id'],json={'changes':{'owner':'第三人'},'expected_hash':c['content_hash']}),409)

def test_changed_dependency_vector_blocks_publish(app,client):
    first=approve(app,client,draft(client))
    second=approve(app,client,draft(client,metric='paid_amount'))
    data(client.post('/api/changes/'+second['id']+'/publish',json={'expected_hash':second['content_hash']}))
    data(client.post('/api/changes/'+first['id']+'/publish',json={'expected_hash':first['content_hash']}),409)

def test_roles_and_empty_scope_fail_closed(app,client):
    reader=member(app,client)
    data(reader.get('/api/catalog'))
    data(reader.post('/api/metrics/refund_amount/drafts',json={'changes':{'owner':'x'},'reason':'x'}),403)
    agent=member(app,client,'agent')
    c=draft(agent)
    data(agent.post('/api/changes/'+c['id']+'/decision',json={'expected_hash':c['content_hash']}),403)
    data(agent.post('/api/changes/'+c['id']+'/publish',json={'expected_hash':c['content_hash']}),403)
    blocked=member(app,client,'reviewer',[])
    data(blocked.get('/api/catalog'),403)
    assert data(blocked.get('/api/knowledge'))['items']==[]

def test_origin_host_and_unauthenticated_guards(app,client):
    anon=TestClient(app)
    data(anon.get('/api/catalog'),401)
    data(client.post('/api/query',headers={'Origin':'https://outside.invalid'},json={'metrics':['refund_amount']}),403)
    data(client.get('/api/status',headers={'Host':'outside.invalid'}),403)
    assert "connect-src 'self'" in client.get('/').headers['content-security-policy']

def test_paused_source_blocks_results_download_content_and_publish(app,client):
    r=run(app,client,client.post('/api/query',json={'metrics':['refund_amount']}))
    c=approve(app,client,draft(client))
    ref=data(client.get('/api/metrics/refund_amount'))['evidence_refs'][0]
    data(client.patch('/api/sources/'+ref['source_id'],json={'enabled':False,'groups':['team']}))
    for path in ['/api/runs/'+r['id'],'/api/runs/'+r['id']+'/export','/api/metrics/refund_amount']:
        data(client.get(path),409)
    data(client.get(f"/api/knowledge/{ref['object_id']}/original/{ref['revision_id']}"),404)
    data(client.post('/api/changes/'+c['id']+'/publish',json={'expected_hash':c['content_hash']}),409)

def test_admin_cannot_read_after_scope_revocation(app,client):
    ref=data(client.get('/api/metrics/refund_amount'))['evidence_refs'][0]
    data(client.patch('/api/sources/'+ref['source_id'],json={'enabled':True,'groups':['restricted']}))
    assert client.get('/api/metrics/refund_amount').status_code in {403,404}
    data(client.get(f"/api/knowledge/{ref['object_id']}/versions/{ref['revision_id']}"),404)

def test_withdrawn_dependency_blocks_derived_query_and_receipt(app,client):
    r=run(app,client,client.post('/api/query',json={'metrics':['net_amount'],'dimensions':[]}))
    m=data(client.get('/api/metrics/refund_amount'))
    data(client.post('/api/metrics/refund_amount/withdraw',json={'expected_hash':m['content_hash']}))
    data(client.post('/api/query',json={'metrics':['net_amount']}),409)
    data(client.get('/api/runs/'+r['id']),409)

def test_bad_range_fails_job_without_fabricating_zero(app,client):
    r=data(client.post('/api/query',json={'metrics':['refund_amount'],'start':'2026-10-01'}))
    app.state.worker.step()
    failed=data(client.get('/api/runs/'+r['id']))
    assert failed['state']=='failed' and '日期超出' in failed['error'] and failed['result'] is None
    data(client.post('/api/query',json={'metrics':['refund_amount'],'sql':'DROP TABLE funds'}),422)
    data(client.post('/api/metrics/refund_amount/drafts',json={'changes':{'op':'filtered_count'},'reason':'invalid unit'}),400)

def test_cancelled_queue_not_executed_and_lease_recovers(app,client):
    r=data(client.post('/api/query',json={'metrics':['refund_amount']}))
    data(client.post('/api/runs/'+r['id']+'/cancel'))
    assert not app.state.worker.step()
    assert data(client.get('/api/runs/'+r['id']))['state']=='cancelled'
    second=data(client.post('/api/query',json={'metrics':['paid_count'],'dimensions':[]}))
    with app.state.store.transaction() as db:
        db.execute("UPDATE kp_runs SET state='running',attempts=1,lease_until=0 WHERE id=?",(second['id'],))
    assert app.state.worker.step()
    result=data(client.get('/api/runs/'+second['id']))
    assert result['state']=='succeeded' and result['attempts']==2

def test_exhausted_validation_job_releases_draft(app,client):
    c=draft(client)
    r=data(client.post('/api/changes/'+c['id']+'/validate'))
    with app.state.store.transaction() as db:
        db.execute("UPDATE kp_runs SET state='running',attempts=3,lease_until=0 WHERE id=?",(r['id'],))
    assert not app.state.worker.step()
    assert data(client.get('/api/changes/'+c['id']))['state']=='validation_failed'

def test_new_document_is_pending_then_versioned_with_evidence(app,client,tmp_path):
    reader=member(app,client)
    source=tmp_path/'approved-sample.md';source.write_text('# Test only\n退款采用资金成功时间。')
    sid=data(client.post('/api/sources',json={'name':'测试资料','kind':'file','root':str(source)}))['id']
    k=Knowledge(app.state.store)
    execute(k,k.claim())
    change=next(p for p in data(client.get('/api/document-changes')) if p['source_id']==sid)
    assert len(data(reader.get('/api/knowledge'))['items'])==3
    assert data(reader.get('/api/knowledge',params={'q':'测试资料'}))['total']==0
    data(client.post('/api/document-changes/'+change['id']+'/decision',json={'expected_hash':change['payload_hash']}))
    assert [o['source_id'] for o in data(reader.get('/api/knowledge',params={'q':'测试资料 approved-sample'}))['items']]==[sid]
    obj=next(o for o in data(reader.get('/api/knowledge'))['items'] if o['source_id']==sid)
    original=data(reader.get(f"/api/knowledge/{obj['id']}/versions/{obj['active_revision']}"))
    assert '退款' in original['blocks'][0]['text']
    source.write_text('# Test only\n退款采用退款成功时间，售后不等同退款。')
    data(client.post('/api/sources/'+sid+'/scan'));execute(k,k.claim())
    pending=next(p for p in data(client.get('/api/document-changes')) if p['source_id']==sid)
    assert pending['payload']['diff']
    current=data(reader.get('/api/knowledge/'+obj['id']))
    assert current['selected_revision']==obj['active_revision'] and not current['has_pending']
    data(client.post('/api/document-changes/'+pending['id']+'/decision',json={'expected_hash':pending['payload_hash']}))
    updated=data(client.get('/api/knowledge/'+obj['id']))
    assert len(updated['revisions'])==2 and updated['selected_revision']!=obj['active_revision']

def test_persisted_workspace_survives_app_recreation(app,client):
    c=draft(client)
    again=create_app(app.state.store.home,run_workers=False)
    with TestClient(again,headers={'Origin':'http://testserver'}) as other:
        data(other.post('/api/login',json={'username':'test-admin','password':'temporary-test-password'}))
        assert data(other.get('/api/changes/'+c['id']))['content_hash']==c['content_hash']
        assert len(data(other.get('/api/catalog')))==5

def test_edit_during_validation_does_not_validate_new_content(app,client):
    c=draft(client)
    r=data(client.post('/api/changes/'+c['id']+'/validate'))
    changed=data(client.patch('/api/changes/'+c['id'],json={'changes':{'owner':'新版负责人'},'expected_hash':c['content_hash']}))
    assert app.state.worker.step()
    after=data(client.get('/api/changes/'+c['id']))
    assert after['state']=='draft' and after['validation_hash'] is None
    assert after['content_hash']==changed['content_hash']

def test_external_reference_change_blocks_query_without_writing_source(app,client,monkeypatch):
    monkeypatch.setattr('kgsp.platform.current_hash',lambda *args:'changed-external-file')
    data(client.post('/api/query',json={'metrics':['refund_amount']}),409)
    assert all(m['availability']=='blocked' for m in data(client.get('/api/catalog')))

def test_no_matching_data_not_zero_with_explicit_synthetic_gap(app,client,monkeypatch):
    # This is a synthetic branch test, not extra real-world validation coverage.
    from kgsp.executor import base
    model,rows,metadata=base.load_archive()
    limited=[r for r in rows if str(r['fund_date'])!='2026-10-10']
    monkeypatch.setattr(base,'load_archive',lambda:(model,limited,metadata))
    actor=principal(app.state.store.one('SELECT * FROM users LIMIT 1'))
    definitions,_,_=app.state.platform.definitions(actor)
    result=run_query(definitions,{'metrics':['refund_amount'],'dimensions':[],'start':'2026-10-10','end':'2026-10-10'})
    assert result['rows']==[] and result['data_state']=='no_data'

@pytest.mark.parametrize('kind',['docx','xlsx','pptx','pdf'])
def test_native_parser_supported_formats_use_synthetic_documents(kind):
    from io import BytesIO
    from kgsp.kb.parsers import parse
    buf=BytesIO()
    if kind=='docx':
        from docx import Document
        doc=Document();doc.add_paragraph('Synthetic refund definition');doc.save(buf)
    elif kind=='xlsx':
        from openpyxl import Workbook
        book=Workbook();book.active['A1']='Synthetic refund definition';book.save(buf)
    elif kind=='pptx':
        from pptx import Presentation
        deck=Presentation();slide=deck.slides.add_slide(deck.slide_layouts[0]);slide.shapes.title.text='Synthetic refund definition';deck.save(buf)
    else:
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
        writer=PdfWriter();page=writer.add_blank_page(width=300,height=200)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf 10 100 Td (Synthetic refund definition) Tj ET')
        page[NameObject('/Contents')]=writer._add_object(stream);writer.write(buf)
    blocks=parse('test.'+kind,buf.getvalue())
    assert any('Synthetic refund definition' in text for _,text in blocks)
