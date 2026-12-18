"""Read immutable activation events without exposing audit notes or inaccessible revisions."""
import json

from .semantic_registry import document_evidence
from .kb.service import Problem


def release_history(registry, actor, before=None, limit=20):
    def access_context():
        fields = ('id','role','groups','credential_kind','token_id','scopes','policy')
        return json.dumps({key:actor.get(key) for key in fields}, sort_keys=True)

    registry.authorize(actor)
    initial_access = access_context()
    store = registry.store
    policy_sql = 'SELECT id,kind,root,enabled,groups_json FROM sources ORDER BY id'
    policy = store.rows(policy_sql)
    sql = "SELECT id,target,detail,created FROM audit WHERE action='semantic.activated'"
    params = []
    if before is not None:
        sql += ' AND id < ?'
        params.append(before)
    rows = store.rows(sql + ' ORDER BY id DESC LIMIT ?', (*params, limit + 1))
    revisions = {}

    def historical_revision(key, ancestors):
        if key in revisions:
            return revisions[key]
        if key in ancestors:
            raise Problem('修订依赖存在循环。', 409)
        # Old approved revisions remain valid audit subjects after the head changes.
        # Recheck the exact historical revision's sources and pinned dependencies.
        value = registry.governed.get(key, actor)
        if value['state'] != 'approved':
            raise Problem('无法读取已发布修订。', 409)
        registry._document_guard(document_evidence(value['evidence']), actor)
        for dependency in value['dependency_revisions'].values():
            historical_revision(dependency, ancestors | {key})
        revisions[key] = value
        return value

    items = []
    for row in rows[:limit]:
        try:
            detail = json.loads(row['detail'])
        except (ValueError, TypeError):
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        generation = detail.get('generation')
        item = {'id':row['id'], 'created':row['created'], 'release_id':row['target'],
                'generation':generation if type(generation) is int and generation > 0 else None,
                'operation':'unknown'}
        scoped = any(field in detail for field in ('revision_id','operation','semantic_id'))
        if scoped:
            rid = detail.get('revision_id')
            if isinstance(rid, str) and detail.get('operation') in ('online','offline','update'):
                try:
                    revision = historical_revision(rid, set())
                    if revision['semantic_id'] == detail.get('semantic_id'):
                        item.update(operation=detail['operation'], revision_id=rid,
                                    semantic_id=revision['semantic_id'], name=revision['name'])
                except Problem:
                    pass  # Preserve the activation receipt, keep inaccessible fields out.
        elif item['generation'] is not None and 'previous' in detail:
            item['operation'] = 'release'
        items.append(item)

    registry.authorize(actor)
    if initial_access != access_context():
        raise Problem('读取期间访问权限发生变化，请刷新后重试。', 409)
    if policy != store.rows(policy_sql):
        raise Problem('读取期间来源配置发生变化，请刷新后重试。', 409)
    return {'items':items, 'next_before':rows[limit - 1]['id'] if len(rows) > limit else None}
