"""Explicit topic changes with source/review cursors, reversible history and exact retries."""
from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .metric_governance import digest
from .metric_topics import ROOT, ROLES, _revision, _source_names
from .metric_topics_classify import LOOKUP, SEARCH_ALIASES, SPECIAL, dynamic_id, normalized
from .kb.service import Problem, audit, encoded


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Revision = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]


class TopicChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['rename', 'merge', 'split']
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    expected_revision: Revision
    idempotency_key: Text
    name: Text | None = None
    target_id: Text | None = None
    target_revision: Revision | None = None
    topic_name: Text | None = None
    item_ids: list[Text] = Field(default_factory=list, max_length=10000)

    @model_validator(mode='after')
    def check_action(self):
        actual = {f for f in ('name', 'target_id', 'target_revision', 'topic_name', 'item_ids') if getattr(self, f)}
        expected = {'rename': {'name'}, 'merge': {'target_id', 'target_revision'},
                    'split': {'topic_name', 'item_ids'}}[self.action]
        if actual != expected or len(set(self.item_ids)) != len(self.item_ids):
            raise ValueError('请按所选操作填写唯一的名称、目标和候选清单。')
        return self


def _remember(db, key, name, redirect=None, aliases=()):
    db.execute('''INSERT INTO kp_mw_topic_labels(topic_id,name,redirect,version) VALUES(?,?,?,1)
        ON CONFLICT(topic_id) DO UPDATE SET name=excluded.name,redirect=excluded.redirect,version=version+1''',
               (key, name, redirect))
    db.executemany('INSERT OR IGNORE INTO kp_mw_topic_aliases(topic_id,name) VALUES(?,?)',
                   [(key, alias) for alias in aliases if alias != name])


def _members(key, groups, settings, expected, *, whole):
    rows = groups.get(key, [])
    visible = [r for r in rows if r['visible']]
    if not visible:
        raise Problem('主题不存在或无权访问。', 404)
    if whole and len(visible) != len(rows):
        raise Problem('整体调整需要该主题所有当前来源的权限。', 403)
    if _revision(key, visible[0]['topic_name'], visible, settings) != expected:
        raise Problem('主题成员、来源版本或审核结论已变化，请刷新后核对。', 409)
    return visible


def _free_name(name, own_id, groups, settings):
    word = normalized(name)
    if word in {*SPECIAL, *(normalized(n) for n in SPECIAL.values())}:
        raise Problem('请输入业务主题名称。', 422)
    potential = LOOKUP.get(word) or dynamic_id(name)
    if ((potential in groups or potential in settings or word in LOOKUP) and potential != own_id
            or any(k != own_id and normalized(rows[0]['topic_name']) == word for k, rows in groups.items())
            or any(k != own_id and any(normalized(n) == word for n in (t['name'], *t['aliases']))
                   for k, t in settings.items())):
        raise Problem('主题名称已被使用，请核对归属或选择其他名称。', 409)


def change(service, actor, key, body):
    payload = body.model_dump(exclude_none=True)
    request_hash = digest([key, payload])
    with service.store.transaction() as db:
        current = service.governance._reviewer(db, actor, require_session=True)
        current['credential_kind'] = actor['credential_kind']
        groups, settings = service._inventory(db, current, include_hidden=True)
        receipt = db.execute('SELECT payload_hash,receipt FROM kp_mw_topic_changes WHERE actor_id=? AND request_key=?',
                             (current['id'], body.idempotency_key)).fetchone()
        if receipt:
            if request_hash != receipt['payload_hash']:
                raise Problem('该请求标识已用于不同的主题操作。', 409)
            saved = json.loads(receipt['receipt'])
            visible_ids = {r['id'] for rows in groups.values() for r in rows if r['visible']}
            if (not set(saved['items']).issubset(visible_ids) or
                    not set(saved.get('source_ids', ())).issubset(_source_names(db, current))):
                raise Problem('操作涉及的来源已不可见。', 404)
            return saved['result']
        if key in SPECIAL and (body.action != 'split' or key != 'unassigned'):
            raise Problem('该系统分组不支持所选操作。', 422)

        rows = _members(key, groups, settings, body.expected_revision, whole=body.action != 'split')
        source_name = rows[0]['topic_name']
        participants = rows
        preflight = []
        if body.action == 'rename':
            target, name = key, body.name
            _free_name(name, key, groups, settings)
            if source_name == name:
                raise Problem('该主题已经使用此名称。', 409)
            preflight = rows
        elif body.action == 'merge':
            target = body.target_id
            if target == key or target in SPECIAL:
                raise Problem('请选择另一个业务主题。', 422)
            destination = _members(target, groups, settings, body.target_revision, whole=True)
            participants = rows + destination
            preflight = destination
            name = destination[0]['topic_name']
        else:
            name = body.topic_name
            _free_name(name, None, groups, settings)
            wanted = set(body.item_ids)
            selected = [r for r in rows if r['id'] in wanted]
            if len(selected) != len(wanted) or len(selected) == len(rows):
                raise Problem('拆分须选择原主题中可见的部分候选。', 409)
            rows = participants = selected
            target = dynamic_id(name)

        # decide_in rechecks each moved candidate. Check the remaining affected members here.
        for row in preflight:
            item = service.governance._item(db, row['id'], current)
            service.governance._check_publish_source(db, service.governance._public(item))

        if body.action == 'rename':
            _remember(db, key, name, aliases=[source_name])
            db.executemany('UPDATE kp_mw_topic_assignments SET topic_name=? WHERE item_id=? AND topic_id=?',
                           [(name, r['id'], key) for r in rows])
        else:
            reviews = service.reviews
            if not reviews:
                raise Problem('候选审核服务尚未安装。', 503)
            # The destination was resolved against this write transaction's complete inventory.
            dest = {'topic_id': target} if body.action == 'merge' else {'topic_name': name}
            form = (dest.get('topic_id'), dest.get('topic_name', ''))
            token = service.batch_destination.set((db, form, (target, name)))
            try:
                for row in rows:
                    reviews.decide_in(db, current, row['id'], {
                        'action': 'move', **dest, 'reason': body.reason, 'expected_hash': row['content_hash'],
                        'expected_version': row['review_version'],
                        'idempotency_key': 'topic-' + digest([body.idempotency_key, current['id'], row['id']])})
            finally:
                service.batch_destination.reset(token)
            aliases = ([source_name, *SEARCH_ALIASES.get(key, ()), *settings.get(key, {}).get('aliases', ())]
                       if body.action == 'merge' else [])
            _remember(db, target, name, aliases=aliases)
            if body.action == 'merge':
                _remember(db, key, source_name, redirect=target)

        result = {'action': body.action, 'source_topic_id': key, 'topic': {'id': target, 'name': name},
                  'affected': len(rows)}
        record = {'result': result, 'items': [r['id'] for r in participants],
                  'source_ids': list(dict.fromkeys(r['source_id'] for r in participants))}
        db.execute('INSERT INTO kp_mw_topic_changes(actor_id,request_key,payload_hash,receipt) VALUES(?,?,?,?)',
                   (current['id'], body.idempotency_key, request_hash, encoded(record)))
        audit(db, current['username'], 'metric_workbench.topic_' + body.action, key,
              {**payload, **result, 'previous_name': source_name,
               'sources': [[r['id'], r['content_hash'], r['review_version']] for r in participants]})
        return result


def install_topic_changes(app, service, user):
    @app.post(ROOT + '/topics/{topic_id}/changes')
    def update(topic_id: str, body: TopicChange, request: Request):
        return change(service, user(request, ROLES), topic_id, body)
