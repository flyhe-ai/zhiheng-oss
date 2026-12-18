"""Server-bound projections of single entities from the authorized ecommerce ontology."""
import hashlib
import re
from pathlib import Path
from threading import Lock

from .ontology import read_model
from .semantic_registry import EXCLUDED, digest
from .kb.service import Knowledge, Problem


# Sources admitted to the explicit ecommerce model projection. Changing the
# projection to use a new document is a reviewed integration change.
SOURCES = {
    'domain':'CONTEXT.md', 'archive':'semantic_platform/model.yaml',
    'vocabulary':'examples/demo/terms.md',
    'contract':'examples/demo/funds.md',
    'entities':'semantic_layer/shared/entities.yaml', 'relations':'semantic_layer/shared/relations.yaml',
    'decisions':'knowledge_platform/contracts/ecommerce-decisions.yaml',
    'plan':'knowledge_platform/contracts/ontology-v1.md', 'glossary':'glossary.yaml',
    'concepts':'semantic_layer/shared/concepts.yaml', 'dimensions':'semantic_layer/shared/dimensions.yaml',
    'scenario':'semantic_layer/scenarios/ecommerce_core/semantic.yaml',
}


class ReferenceEntities:
    def __init__(self, registry, authorize_model):
        self.registry = registry
        self.authorize_model = authorize_model
        self.root = Path(registry.ec.root).resolve()
        self.lock = Lock()
        self.model = None

    def _current(self, model):
        for relative, expected in model['source_manifest'].items():
            path = (self.root / relative).resolve()
            if not path.is_relative_to(self.root) or path != self.root / relative:
                return False
            try:
                if path.stat().st_size > 2_000_000 or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                    return False
            except OSError:
                return False
        return True

    def projection(self, asset_id, actor):
        if not re.fullmatch(r'ec_[a-z0-9_]{1,95}', asset_id):
            raise Problem('未找到可整理的电商实体。', 404)
        self.registry.authorize(actor)
        self.authorize_model(actor)  # same access to business sources as GET /api/ontology/model
        with self.lock:
            if self.model is None or not self._current(self.model):
                model = read_model(self.root, allowed_sources=SOURCES)
                if not self._current(model):
                    raise Problem('模型读取期间来源已变化，请刷新。', 409)
                self.model = model
            model = self.model

        # The reference tabs also include rules, edges and action evidence from
        # other files in the manifest. Apply all registered, overlapping policies.
        paths = [(self.root / relative).resolve() for relative in model['source_manifest']]
        policy_query='SELECT id,root,kind,enabled,groups_json FROM sources ORDER BY id'
        policies=self.registry.store.rows(policy_query)
        bindings=[]
        for source in policies:
            root = Path(source['root']).resolve()
            if any(path == root or source['kind'] in {'directory', 'git'} and path.is_relative_to(root) for path in paths):
                Knowledge(self.registry.store).source(source['id'], actor, enabled=True)
                bindings.append((source['id'],source['root'],source['kind']))
        if self.registry.store.rows(policy_query)!=policies:
            raise Problem('读取期间来源策略已变化，请重试。',409)
        entity = next((item for item in model['fine_catalog'] if item['id'] == asset_id and item['asset_type'] == 'entity'), None)
        if not entity:
            raise Problem('未找到可整理的电商实体。', 404)
        source = entity['definition']
        table = (entity.get('physical') or {}).get('table')
        if not isinstance(table,str) or not re.fullmatch(r'(?:dim|dwd|dws|ads)_ec\.[a-z0-9_]+',table) or table == EXCLUDED or table.endswith('_test'):
            raise Problem('来源表缺失或已排除，须核对映射后再整理。', 409)
        keys = [part.strip() for part in str(source.get('primary_key') or '').split('+')]
        if not all(re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*', key) for key in keys) or len(set(keys)) != len(keys):
            raise Problem('来源主键声明不足以建立明确的身份字段。', 409)
        model_hash = model['content_hash']
        definition = {
            'reference_asset_id':asset_id, 'reference_model_hash':model_hash,
            'description':entity.get('business_definition') or source.get('description') or entity['label'],
            'identity':keys, 'identity_scope':entity.get('identity') or '来源表内的主键声明，适用范围按原始数据粒度。',
            'grain':source.get('grain'), 'physical_table':table, 'physical_mapping':entity['physical'],
            'aliases':source.get('aliases', []), 'mapping_note':entity.get('mapping_note') or '',
        }
        ref = {
            'source_type':'catalog_entity', 'evidence_id':f'catalogev:{asset_id}:{model_hash}',
            'source_bindings_hash':digest(bindings), 'source_name':'电商本体来源模型', 'reference_asset_id':asset_id, 'revision_id':model_hash,
            'path':entity['evidence'][0]['path'], 'sha256':entity['evidence'][0]['sha256'],
            'locator':f'entities.{asset_id}', 'quote':f"{entity['label']} · {asset_id} · {table} · 主键声明 {source['primary_key']} · 粒度 {source.get('grain')}",
        }
        return entity['label'], definition, ref
