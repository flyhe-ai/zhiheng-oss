"""Ontology public read contract: business types are distinct from metrics/instances."""
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app

@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace', run_workers=False), headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup', json={'username':'ontology-reviewer','password':'test-ontology-password'})
        yield c

def test_business_ontology_keeps_objects_properties_relations_and_actions_distinct(client):
    response = client.get('/api/ontology/model')
    assert response.status_code == 200
    model = response.json()
    types = {x['id']: x for x in model['types']}
    assert set(types) == {'order','payment','refund','aftersale','shop','funder'}
    assert model['instances'] == [] and model['instance_status'] == 'not_connected'
    refund = types['refund']
    assert refund['physical']['primary_key'] == 'id'
    assert any(p['field']=='refund_time' and '申请' in p['label'] for p in refund['properties'])
    assert any(p['id']=='success_time' and p['mapping_status']=='unmapped' for p in refund['properties'])
    relation = next(r for r in model['relations'] if r['id']=='aftersale_refund')
    assert relation['cardinality'] == '0..N' and relation['status']=='pending'
    assert '最新' in types['aftersale']['mapping_note']
    assert all(x['evidence'] for x in model['types'] + model['relations'] + model['actions'])
    assert all(e['sha256'] and e['excerpt'] for t in model['types'] for e in t['evidence'])
    actions = {a['id']: a for a in model['actions']}
    assert actions['valid_orders']['target_metric']=='ec_valid_order_cnt'
    assert actions['valid_orders']['effect']=='navigate_only'
    assert actions['warehouse_development']['availability']=='planned'
    assert all(a['effect'] != 'warehouse_write' for a in model['actions'])
    assert model['origin'] == 'local_evidence'

def test_ontology_requires_login_and_business_domain(client):
    client.post('/api/users', json={'username':'outside','password':'test-outside-password','role':'reader','groups':['outside']})
    client.post('/api/logout')
    assert client.get('/api/ontology/model').status_code == 401
    client.post('/api/login', json={'username':'outside','password':'test-outside-password'})
    assert client.get('/api/ontology/model').status_code == 403


def test_reader_can_inspect_model_but_cannot_execute_metric_action(client):
    client.post('/api/users', json={'username':'reader','password':'test-reader-password','role':'reader','groups':['team']})
    client.post('/api/logout')
    client.post('/api/login', json={'username':'reader','password':'test-reader-password'})
    assert client.get('/api/ontology/model').status_code == 200
    assert client.post('/api/ecommerce/query', json={'metric_id':'ec_valid_order_cnt','start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}).status_code == 403


def test_model_changes_version_and_rejects_missing_or_broken_sources(tmp_path):
    import shutil
    import yaml
    from kgsp.store import ROOT
    model_path = 'knowledge_platform/ontology/ecommerce.yaml'
    source = yaml.safe_load((ROOT / model_path).read_text())
    root = tmp_path / 'sources'
    for path in [model_path, *[s['path'] for s in source['sources'].values()]]:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, target)
    with TestClient(create_app(tmp_path/'workspace', run_workers=False, ecommerce_root=root), headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup', json={'username':'reviewer','password':'test-reviewer-password'})
        before = c.get('/api/ontology/model').json()['content_hash']
        evidence_path = root / source['sources']['decisions']['path']
        evidence_path.write_text(evidence_path.read_text()+'\n# source changed\n')
        assert c.get('/api/ontology/model').json()['content_hash'] != before
        entity_file = root / source['sources']['entities']['path']
        entities = yaml.safe_load(entity_file.read_text())
        order = next(e for e in entities['entities'] if e['name']=='ec_order')
        order['attributes'].append({'name':'external_reference','field':'external_reference','label':'外部业务引用'})
        entity_file.write_text(yaml.safe_dump(entities,allow_unicode=True))
        updated = c.get('/api/ontology/model').json()
        order_asset = next(e for e in updated['fine_catalog'] if e['id']=='ec_order')
        assert any(p['field']=='external_reference' for p in order_asset['properties'])
        assert updated['content_hash'] != before
        source['relations'][0]['target']='nonexistent'
        (root / model_path).write_text(yaml.safe_dump(source, allow_unicode=True))
        assert c.get('/api/ontology/model').status_code == 409
        source['relations'][0]['target']='shop'
        (root / model_path).write_text(yaml.safe_dump(source, allow_unicode=True))
        source['property_enums'][0]['field']='not_registered'
        (root / model_path).write_text(yaml.safe_dump(source, allow_unicode=True))
        assert c.get('/api/ontology/model').status_code == 409
        source['property_enums'][0]['field']='order_status'
        (root / model_path).write_text(yaml.safe_dump(source, allow_unicode=True))
        evidence_path.unlink()
        assert c.get('/api/ontology/model').status_code == 409


def test_disabled_reference_source_is_not_exposed(client):
    sources = client.get('/api/sources').json()
    source = sources[0]
    response = client.patch('/api/sources/'+source['id'], json={'enabled':False,'groups':['team']})
    assert response.status_code == 200
    assert client.get('/api/ontology/model').status_code == 409

def test_fine_grained_catalog_exposes_entities_concepts_dimensions_metrics_and_typed_links(client):
    model = client.get('/api/ontology/model').json()
    counts = model['fine_counts']
    assert counts == {'entity':36,'concept':36,'dimension':100,'metric':81,'business':9}
    catalog = {x['id']:x for x in model['fine_catalog']}
    assert catalog['ec_order']['asset_type'] == 'entity'
    assert catalog['valid_order']['asset_type'] == 'concept'
    assert catalog['order.pay_time']['physical']['field'] == 'pay_time'
    assert catalog['ec_valid_order_cnt']['asset_type'] == 'metric'
    assert any(r['source']=='valid_order' and r['target']=='ec_order' and r['kind']=='concept_applies_to' for r in model['fine_relations'])
    assert any(r['source']=='ec_valid_order_cnt' and r['target']=='ec_order' and r['kind']=='metric_measures' for r in model['fine_relations'])
    assert any(r['source']=='ec_valid_order_cnt' and r['target']=='valid_order' and r['kind']=='metric_uses_concept' for r in model['fine_relations'])
    assert all(x['evidence'] for x in model['fine_catalog'])


def test_detailed_relations_do_not_invent_joins_dimensions_or_cross_domain_assets(client):
    model = client.get('/api/ontology/model').json()
    catalog = {x['id']:x for x in model['fine_catalog']}
    assert 'fin_user' not in catalog and 'user.risk_level' not in catalog
    assert not any(r['kind']=='metric_uses_dimension' for r in model['fine_relations'])
    relation = next(r for r in model['fine_relations'] if r['id']=='ec_order_to_ec_order_sku')
    assert relation['join']=={'left':'order_no','right':'order_no'}
    assert relation['cardinality']=='one_to_many'
    assert relation['status']=='source_declared'
    assert all(e['excerpt'] for e in relation['evidence'])
    properties = {p['field']:p for p in catalog['ec_order']['properties']}
    assert properties['order_status']['enum_values'][0] == {'value':'11','label':'待付款'}
    assert properties['order_status']['data_type'] is None
    assert 'enum_values' not in {p['field']:p for p in catalog['ec_refund']['properties']}['refund_status']
    assert catalog['ec_after_sales']['definition']['grain']=='latest_after_sales_record_per_order'
    assert catalog['role:demo_channel_root']['physical'] is None
    assert catalog['role:supply_root']['physical'] is None
    assert '示例渠道 Root Order' in catalog['role:demo_channel_root']['evidence'][0]['excerpt']
    assert 'order_sku_no' in {p['field'] for p in catalog['ec_order_sku']['properties']}
