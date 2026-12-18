"""Pinned Apache Ossie converter boundary. Governance extensions are mandatory."""
import hashlib
import json
import sys
from pathlib import Path
import yaml

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'knowledge_platform/backend'))
from kgsp.vendor.auto_ontology.schemas import AutoOntologyModelDocument
from ossie_nvidia_auto_ontology import convert_auto_ontology_to_ossie,convert_ossie_to_auto_ontology,convert_auto_ontology_to_ossie_ontology


def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True)


def exchange(payload):
    cols=[{'id':'orders.'+c['name'],'name':c['name'],'type':c['type'],
           'description':c.get('comment','')} for c in payload['interchange_columns']]
    doc={'data_layer':{'databases':[{'id':'ec','dialect':'spark','schemas':[{
        'id':'dws_ec','name':'dws_ec','database_name':'ec','tables':[{
        'id':'orders','name':'dws_trade_order_detail','columns':cols}]}]}]},
        'semantic_layer':{'terms':[{'id':'order_item','name':'OrderItem','represents':['orders'],
            'columns_attributes':[{'id':'attr_'+c['name'],'name':c['name'],'column_id':c['id']} for c in cols]}],
            'sql_attributes':{'manual':[{'id':'ec_gmv','name':'GMV',
                'sql':'SELECT SUM(OrderItem.order_amt) AS GMV FROM ec.dws_ec.dws_trade_order_detail AS OrderItem WHERE OrderItem.order_create_type <> 10',
                'term_id':'order_item','sql_column_is':['orders.order_amt']}]}}}
    doc=AutoOntologyModelDocument.model_validate(doc).model_dump()
    native=yaml.safe_dump(doc,allow_unicode=True)
    semantic=yaml.safe_load(convert_auto_ontology_to_ossie(native))
    h=hashlib.sha256(encoded(payload).encode()).hexdigest()
    semantic.setdefault('custom_extensions',[]).append({'vendor_name':'ZHIHENG_GOVERNANCE_V1',
        'data':encoded({'content_hash':h,'release':payload,'requires_governance_consumer':True})})
    raw=yaml.safe_dump(semantic,allow_unicode=True,sort_keys=False)
    restored=AutoOntologyModelDocument.model_validate(yaml.safe_load(convert_ossie_to_auto_ontology(raw))).model_dump()
    if restored!=doc:raise ValueError('Native Auto Ontology/Ossie roundtrip changed the supported model')
    extensions=yaml.safe_load(raw)['custom_extensions']
    governance=[json.loads(e['data']) for e in extensions if e.get('vendor_name')=='ZHIHENG_GOVERNANCE_V1']
    if len(governance)!=1 or governance[0]['release']!=payload or governance[0]['content_hash']!=h:
        raise ValueError('Governance/maturity/evidence/permission/rule loss')
    ontology,mapping=convert_auto_ontology_to_ossie_ontology(native,
        semantic_model_iri='./semantic_model.yaml',ontology_iri='./ontology.yaml')
    return {'semantic_model.yaml':raw,'ontology.yaml':ontology,'mapping.yaml':mapping,
        'loss_report':{'converter':'apache-ossie-nvidia-auto-ontology',
            'commit':'cb4b46b97bcdb9f2685ef2f7023b9134a4426da2','native_roundtrip':True,
            'governance_roundtrip':True,'content_hash':h,'critical_losses':[],
            'native_scope':'单表GMV与四字段；完整业务模型通过强制治理扩展保留',
            'requires_extensions':['NVIDIA_AUTO_ONTOLOGY','ZHIHENG_GOVERNANCE_V1'],
            'standalone_generic_execution':False,
            'ontology_mapping_count':len(yaml.safe_load(mapping).get('concept_mappings',[])),
            'limitations':['通用Ossie字段表达式不能代替原SQL过滤/时间/分区规则',
                '权限、证据、成熟度、动作及其余参考模型依赖治理扩展；丢弃扩展须拒绝导入和执行']}}


if __name__=='__main__':
    payload=json.load(sys.stdin)
    print(json.dumps(exchange(payload),ensure_ascii=False))
