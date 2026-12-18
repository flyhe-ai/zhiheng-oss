"""TOB and Demopay lifecycle through a temporary registry and simulated SPG transport."""
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from chat_conversation_fixtures import use_candidate
from test_governed_models import evidence
from test_semantic_services import client, remote

API = '/api/semantic/v1'
REVISIONS = API + '/ontology/revisions'
LIVE = API + '/ontology/live-revisions'
TOB = 'biz:ec_tob_order_sku_snapshot'
DEMOPAY = 'biz:demopay_order'


@pytest.fixture(autouse=True)
def candidate_frontend(monkeypatch):
    # Mount the requested dist before the test client initializes its static routes.
    use_candidate(monkeypatch)


def post(client, path, body):
    response = client.post(path, json=body)
    assert response.status_code == 200, (path, response.text)
    return response.json()


def review_entity(client, sid, name, table, identity):
    revision = post(client, REVISIONS, {
        'semantic_id': sid, 'kind': 'entity', 'name': name,
        'definition': {'description': '隔离验收副本', 'physical_table': table, 'identity': identity},
        'evidence_ids': [evidence(client)],
    })
    return post(client, f"{REVISIONS}/{revision['id']}/approve", {
        'expected_hash': revision['content_hash'], 'reason': '核对测试对象与合成来源',
    })


def projected_release(client, reason):
    release = post(client, API + '/releases', {'reason': reason})
    url = API + '/releases/' + release['id']
    body = {'expected_hash': release['content_hash'], 'reason': reason}
    post(client, url + '/approve', body)
    projection = post(client, url + '/project', body)
    assert projection['projection']['verified'] is True
    return release


def switch(client, release, generation):
    status = post(client, f"{API}/releases/{release['id']}/activate", {
        'expected_hash': release['content_hash'], 'reason': '切换隔离验证版本',
        'expected_generation': generation,
    })
    assert (status['active_release'], status['generation']) == (release['id'], generation+1)


@pytest.fixture
def versions(client):
    baseline = projected_release(client, '隔离空基线（两个测试实体均未加入）')
    demopay = review_entity(client, DEMOPAY, '示例支付订单商品事件快照（远端 Master 修订）',
        'dwd_ec.dwd_trade_df_demopay_order_detail', ['parent_order_no','sku_id'])
    demopay_only = projected_release(client, '隔离单实体版本（仅含示例支付）')
    tob = review_entity(client, TOB, 'TOB 新商城订单商品日快照',
        'dwd_ec.dwd_trade_df_order_sku_detail_tob', ['tenant_id','order_sku_id','dt'])
    both = projected_release(client, '隔离双实体版本（TOB 与示例支付）')
    return baseline, demopay_only, both, {TOB: tob, DEMOPAY: demopay}


def test_dual_entity_release_cycle(client, versions):
    baseline, demopay_only, both, revisions = versions
    def check(release, generation, expected):
        response = client.get(LIVE)
        assert response.status_code == 200, response.text
        live = response.json()
        assert (live['active_release'], live['generation']) == (release['id'], generation)
        expected_bindings = {sid: (revisions[sid]['id'], revisions[sid]['content_hash']) for sid in expected}
        assert {r['semantic_id']: (r['revision_id'],r['content_hash']) for r in live['items']} == expected_bindings
        for item in live['items']:
            assert revisions[item['semantic_id']]['definition']['physical_table'] in item['search_terms']
        graph = client.get(API+'/graph', params={'search':'biz:', 'kind':'entity'}).json()
        assert (graph['release_id'],graph['generation']) == (release['id'],generation)
        assert {r['id']: (r['governed_revision'],r['governed_hash']) for r in graph['items']} == expected_bindings
    assert client.get(LIVE).json() == {'active_release':None, 'generation':0, 'items':[]}
    for generation, (release, expected) in enumerate([
        (baseline, []), (both, [TOB,DEMOPAY]), (baseline, []), (both, [TOB,DEMOPAY]),
        (demopay_only, [DEMOPAY]), (both, [TOB,DEMOPAY]),
    ], start=1):
        switch(client, release, generation-1)
        check(release, generation, expected)
    stale = client.post(f"{API}/releases/{baseline['id']}/activate",json={
        'expected_hash':baseline['content_hash'], 'reason':'尝试使用旧激活代数', 'expected_generation':2})
    assert stale.status_code==409
    check(both,6,[TOB,DEMOPAY])
    for revision in revisions.values():
        history=client.get(REVISIONS+'/'+revision['id']).json()
        assert history['state']=='approved' and history['content_hash']==revision['content_hash']


@pytest.mark.skipif(os.environ.get('ZHOSS_RUN_BROWSER') != '1', reason='explicit local browser check')
def test_switch_visible_entities_in_browser(client, versions):
    baseline, demopay_only, both, revisions = versions
    switch(client, baseline, 0)
    options={'baseline':baseline['id'],'demopay_only':demopay_only['id'],'both':both['id'],
             'entities':{sid:{k:r[k] for k in ('name','id','content_hash')} for sid,r in revisions.items()}}
    run_local_browser(client, 'ui-dual-entity-release.cjs', options)


def run_local_browser(client, script_name, options):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(client.app,host='127.0.0.1',port=port,
            lifespan='off',log_level='warning',access_log=False))
        thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
        thread.start()
        try:
            deadline=time.monotonic()+10
            while not server.started and time.monotonic()<deadline:
                time.sleep(.05)
            assert server.started
            script=Path(__file__).with_name(script_name)
            result=subprocess.run(['node',str(script),f'http://127.0.0.1:{port}',json.dumps(options)],
                capture_output=True,text=True,timeout=240)
            assert result.returncode==0,result.stdout+result.stderr
        finally:
            server.should_exit=True
            thread.join(10)


@pytest.mark.skipif(os.environ.get('ZHOSS_RUN_BROWSER') != '1', reason='explicit local browser check')
def test_demopay_detail_matches_order_layout(client):
    """Use the live revision format for six candidates without reading the user's workspace."""
    name = '示例支付订单商品事件快照（隔离验收）'
    definition = {
        'description': '隔离验收的订单商品行。远端 DDL 标为“开发草稿，未批准线上执行”，这条定义仅为待审核候选。',
        'source_status': '开发草稿，未批准线上执行',
        'business_rules_to_review': ['同一快照内复核订单商品行的唯一性。'],
        'review_checklist': ['核对资金事件关联后的金额放大。'],
        'physical_table': 'dwd_ec.dwd_trade_df_demopay_order_detail',
        'identity': ['parent_order_no', 'sku_id'],
        'attribute_groups': [
            '订单与商品：parent_order_no、sku_id',
            '支付成功事件：payment_event_id、payment_time',
            '敏感属性：registered_mobile 为敏感字段，禁止普通日志或样例导出',
        ],
        'relationship_candidates': [
            '父订单包含多个SKU商品行：由 parent_order_no 连接，SKU行身份为 parent_order_no + sku_id；不同SKU可共用一个父订单。',
            '订单与支付成功事件：按 client_id + platform_id + shop_id + parent_order_no 关联；payment_event_id 标识逐笔支付，基数需核验，不能假定一父单一支付。',
            '订单与退款成功事件：远端规则按 platform_id + parent_order_no 关联，不按子单或退款数组分摊；refund_event_id 标识逐笔退款，商品级归属不可从该键推断。',
            '订单与供应链子单：保留 supply_chain_sub_order_no 与子单快照；子单、商品及商品售后关联键应分别核验，不能把子单号与父单号混用。',
            '订单/商品与售后申请：商品售后与整单取消使用不同 apply_type 和关联键；售后事件可能展开多行，需核对是否造成同父单同SKU重复。',
            '示例支付订单与商城主订单：两个系统需保持独立身份；跨系统映射只能由已验证的业务键建立，当前未自动合并。',
        ],
    }
    revision = post(client, REVISIONS, {
        'semantic_id': DEMOPAY, 'kind': 'entity', 'name': name, 'definition': definition,
        'evidence_ids': [evidence(client)],
    })
    post(client, f"{REVISIONS}/{revision['id']}/approve", {
        'expected_hash': revision['content_hash'], 'reason': '核对测试定义',
    })
    switch(client, projected_release(client, '验证示例支付展示'), 0)
    before = client.get(LIVE).json()
    run_local_browser(client, 'ui-demopay-detail.cjs', {
        'name': name, 'id': revision['id'], 'candidates': definition['relationship_candidates'],
        'description': definition['description'],
    })
    assert client.get(LIVE).json() == before
