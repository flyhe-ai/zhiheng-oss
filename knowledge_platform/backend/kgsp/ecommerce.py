"""Bounded ecommerce catalog and trial queries, separate from historical releases."""
from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from .yaml_source import read_yaml

from . import gmv_family
from .gmv_family_service import dependency_graph, family_view
from .store import ROOT
from .kb.service import Problem, audit, uid

SOURCE_FILES = {
    'metrics': 'semantic_layer/scenarios/ecommerce_core/semantic.yaml',
    'concepts': 'semantic_layer/shared/concepts.yaml',
    'approval': 'semantic_layer/scenarios/ecommerce_core/business_review_status.yaml',
    'glossary': 'glossary.yaml',
    'entities': 'semantic_layer/shared/entities.yaml',
    'decisions': 'knowledge_platform/contracts/ecommerce-decisions.yaml',
}

# SQL may only use these independently checked physical mappings.
SOURCE_CONTRACTS = {
    'ec_gmv': ('dws_ec.dws_trade_order_detail', 'order_amt', 'data_dt', 'order_time', 'sum', ['order_create_type <> 10']),
    'ec_valid_order_cnt': ('dwd_ec.dwd_trade_df_order_detail', 'new_order_no', 'dt', 'pay_time', 'count_distinct',
                           ['order_status IN (12, 13, 14, 21) AND pay_status = 3', 'order_create_type <> 10']),
}


def checked_source(item):
    actual = tuple(item[k] for k in ('table', 'measure', 'partition_column', 'event_time', 'aggregation', 'filters'))
    if actual != SOURCE_CONTRACTS.get(item['id']):
        raise Problem('来源定义超出已核查的查询模板，需更新契约并重新审核。', 409)
    return actual


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Ecommerce:
    def __init__(self, store, root=ROOT):
        self.demo = False
        self.store = store
        self.root = Path(root)
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_ec_runs (
                id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, plan TEXT NOT NULL,
                state TEXT NOT NULL, created REAL NOT NULL, started REAL, finished REAL,
                heartbeat REAL, result TEXT, error TEXT, error_code TEXT)''')
            db.execute('''CREATE TABLE IF NOT EXISTS kp_ec_run_requests (
                 actor_id TEXT NOT NULL
                ,request_key TEXT NOT NULL
                ,plan_hash TEXT NOT NULL
                ,run_id TEXT NOT NULL UNIQUE REFERENCES kp_ec_runs(id)
                ,PRIMARY KEY(actor_id, request_key))''')

    @staticmethod
    def authorize(actor, execute=False):
        if 'team' not in actor['groups']:
            raise Problem('当前账号未获电商试点业务域授权。', 403)
        if execute and (actor['role'] not in {'admin', 'reviewer'} or actor.get('credential_kind') in {'integration','api_key'}):
            raise Problem('未发布指标仅允许审核人只读试算。', 403)

    def catalog(self, actor):
        self.authorize(actor)
        sources, hashes = {}, {}
        try:
            for name, path in SOURCE_FILES.items():
                raw = (self.root / path).read_bytes()
                sources[name] = read_yaml(raw)
                hashes[path] = hashlib.sha256(raw).hexdigest()
            definitions = {m['name']: m for m in sources['metrics']['metrics']}
            approved = {x['confirmation_item'] for x in sources['approval']['approved_confirmation_items']}
            pending = {x['confirmation_item'] for x in sources['approval']['pending_confirmation_items']}
            concepts = {x['name']: x for x in sources['concepts']['concepts']}
            items = []
            for key in ['ec_gmv', 'ec_valid_order_cnt', 'ec_after_sales_refund_amt']:
                m = definitions[key]
                approval_key = '确认指标口径：' + m['label']
                state = 'conflict' if approval_key in approved & pending else 'approved' if approval_key in approved else 'pending' if approval_key in pending else 'not_recorded'
                filters = [concepts[f['concept']]['condition'] if 'concept' in f else f['condition'] for f in m['filters']]
                physical = m['physical_preferred']
                refund = key == 'ec_after_sales_refund_amt'
                glossary_key = m['source_ref'].split('.')[-1]
                definition = sources['glossary'].get('metrics', {}).get(glossary_key, {})
                evidence = [
                    {'path': SOURCE_FILES['metrics'], 'locator': key, 'sha256': hashes[SOURCE_FILES['metrics']]},
                    {'path': SOURCE_FILES['glossary'], 'locator': m['source_ref'], 'sha256': hashes[SOURCE_FILES['glossary']]},
                    {'path': SOURCE_FILES['approval'], 'locator': approval_key, 'sha256': hashes[SOURCE_FILES['approval']]},
                ]
                for f in m['filters']:
                    if 'concept' in f:
                        evidence.append({'path': SOURCE_FILES['concepts'], 'locator': f['concept'], 'sha256': hashes[SOURCE_FILES['concepts']]})
                item = {
                    'id': 'ec_refund_amount' if refund else key,
                    'label': '退款金额' if refund else m['label'],
                    'definition': definition.get('description') or ('有效订单按归一订单号去重。' if key == 'ec_valid_order_cnt' else m['label']),
                    'unit': '笔' if key == 'ec_valid_order_cnt' else '元',
                    'entity': m['entity'], 'aggregation': m['aggregation'], 'measure': m['measure'],
                    'table': physical['table'], 'partition_column': physical['partition_col'],
                    'event_time': m['time_semantics']['event_time'], 'filters': filters,
                    'business_status': 'needs_definition' if refund else state,
                    'source_business_status': state, 'published': False,
                    'can_trial': not refund and state != 'conflict',
                    'reviewer': '助手（用户授权；尚待逐项核验）',
                    'technical_status': 'awaiting_validation',
                    'evidence': evidence, 'source_sql': m['verification']['source_sql'],
                    'limitations': ['只读试算不是正式发布结果。', '只取一个快照分区，业务日期独立过滤。'],
                    'alternatives': [],
                }
                if refund:
                    decision = sources['decisions']['refund_amount']
                    if decision['scope_status'] != 'approved' or decision['success_time_status'] != 'pending_evidence':
                        raise ValueError('Refund decision requires a new execution contract')
                    flow = definitions['ec_refund_order_cnt']
                    item.update({'definition': decision['definition'] + '；成功时间依据尚待核实。',
                        'table': decision['candidate_table'], 'measure': decision['candidate_measure'],
                        'entity': 'ec_refund', 'partition_column': 'dt', 'aggregation': 'sum',
                        'event_time': '待核实（refund_time 为申请时间）', 'business_status': 'pending_time',
                        'source_business_status': 'not_recorded', 'scope_status': 'approved',
                        'filters': [f['condition'] for f in flow['filters']],
                        'source_sql': flow['verification']['source_sql']})
                    item['evidence'] = [
                        {'path': SOURCE_FILES['decisions'], 'locator': 'refund_amount', 'sha256': hashes[SOURCE_FILES['decisions']]},
                        {'path': SOURCE_FILES['entities'], 'locator': 'ec_refund', 'sha256': hashes[SOURCE_FILES['entities']]},
                        {'path': SOURCE_FILES['metrics'], 'locator': 'ec_refund_order_cnt（沿用成功且有效过滤；不等于金额指标已批准）', 'sha256': hashes[SOURCE_FILES['metrics']]},
                    ]
                    item['limitations'] = ['用户已选择成功退款流水金额；成功时间和渠道覆盖尚待核实，暂不执行日趋势试算。', '不把申请、通知或更新时间当作退款成功时间。', '候选来源为 示例渠道 退款流水；尚未验证全部电商退款渠道覆盖。']
                    item['alternatives'] = [
                        {'label': '成功退款流水金额（已选）', 'selection': '已选择', 'id': 'refund_flow_candidate', 'table': item['table'], 'field': 'refund_amt', 'grain': '每条成功且有效的退款流水', 'time': 'refund_time 为申请时间；成功时间待核实'},
                        {'label': '售后退款金额（不采用）', 'selection': '不采用', 'id': key, 'table': physical['table'], 'field': 'real_refund_amount', 'grain': '每个订单最新一条售后记录', 'time': 'approval_time（审核完成时间）'},
                    ]
                elif key == 'ec_gmv':
                    item['limitations'] += ['按商品行金额汇总、不含运费；不自动扣退款，也不自动限定已支付订单。', '历史已确认的 order_create_type <> 10 沿用，不扩大排除范围。']
                else:
                    item['limitations'] += ['指标业务确认仍待完成；归一订单号跨租户唯一性及支付时间需核验。']
                if item['table']=='dwd_ec.dwd_trade_df_order_detail':
                    item.update(can_trial=False,technical_status='excluded_source')
                    item['limitations'].append('当前来源表已排除；须先核实 DWD/DWS 替代来源的订单身份、去重粒度与时间，再迁移并审核。')
                items.append(item)
        except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
            raise Problem('电商语义来源不可读或格式发生变化，请核查本地来源。', 409) from None
        version = digest(hashes)
        for item in items:
            item['content_hash'] = digest({'item': item, 'sources': hashes, 'compiler': 'ec-v1'})
        yesterday = (datetime.now(ZoneInfo('Asia/Shanghai')).date() - timedelta(days=1)).isoformat()
        return {'items': items, 'source_hash': version, 'scope': 'ecommerce_trial',
                'defaults': {'start': yesterday, 'end': yesterday, 'partition': yesterday},
                'timezone': 'Asia/Shanghai', 'source_manifest': hashes}

    def discover_gmv(self, actor):
        baseline = next(item for item in self.catalog(actor)['items'] if item['id'] == 'ec_gmv')
        source_path = self.root / SOURCE_FILES['metrics']
        concept_path = self.root / SOURCE_FILES['concepts']
        try:
            source = source_path.read_bytes()
            metrics = read_yaml(source)['metrics']
            concept_source = concept_path.read_bytes()
            concepts = {item['name']: item['condition'] for item in read_yaml(concept_source)['concepts']}
            baseline_grain = next(item['grain'] for item in metrics if item['name'] == 'ec_gmv')
        except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
            raise Problem('本地 GMV 来源不可读或格式发生变化。', 409) from None
        items = []
        for metric in metrics:
            names = [metric.get('label', ''), *metric.get('aliases', [])]
            if metric.get('name') == 'ec_gmv' or not any('gmv' in name.casefold() for name in names):
                continue
            physical = metric.get('physical_preferred') or {}
            filters = [concepts.get(value['concept'], '未解析概念：' + value['concept']) if 'concept' in value
                       else value.get('condition', '') for value in metric.get('filters', [])]
            values = {'table': physical.get('table'), 'measure': metric.get('measure'),
                      'event_time': metric.get('time_semantics', {}).get('event_time'),
                      'grain': metric.get('grain'), 'filters': filters}
            baseline_values = dict(baseline, grain=baseline_grain)
            differences = [key for key, value in values.items() if value != baseline_values.get(key)]
            items.append({'id': metric['name'], 'label': metric['label'], 'aliases': metric.get('aliases', []),
                          'entity': metric.get('entity'), **values, 'differences': differences,
                          'scope_relation': 'related_variant_not_same_metric', 'published': False,
                          'evidence': {'path': SOURCE_FILES['metrics'], 'locator': metric['name'],
                                       'sha256': hashlib.sha256(source).hexdigest()},
                          'filter_evidence': [{'path': SOURCE_FILES['concepts'], 'locator': value['concept'],
                                               'sha256': hashlib.sha256(concept_source).hexdigest()}
                                              for value in metric.get('filters', []) if 'concept' in value]})
        return {'baseline': {'id': baseline['id'], 'label': baseline['label'],
                             'table': baseline['table'], 'measure': baseline['measure'],
                             'event_time': baseline['event_time'], 'grain': baseline_grain,
                             'filters': baseline['filters'], 'content_hash': baseline['content_hash'],
                             'evidence': baseline['evidence']},
                'items': items, 'model_calls': 0, 'warehouse_queries': 0,
                'scope': '只读盘点本地语义文件；不同名称的 GMV 变体不是同名口径冲突，未连接 Metabase'}

    def _binding(self, item, actor):
        semantic = getattr(self, 'semantic', None)
        if semantic is None:
            return None, 0
        state = semantic.registry.status(actor)
        if not state['active_release']:
            return None, state['generation']
        binding = semantic.binding(actor, item['id'])
        current = semantic.registry.status(actor)
        release = (state['active_release'], state['generation'])
        if (binding['metric_id'] != item['id'] or binding['metric_hash'] != item['content_hash']
                or (binding['release_id'], binding['generation']) != release
                or (current['active_release'], current['generation']) != release):
            raise Problem('生效的语义发布或指标来源已变化，请重新核对。', 409)
        return binding, current['generation']

    def _family(self, catalog, actor):
        base = next(m for m in catalog['items'] if m['id'] == 'ec_gmv')
        binding, generation = self._binding(base, actor)
        if base['can_trial']:
            checked_source(base)
        family, items = family_view(base, binding)
        return family, items, binding, generation

    def family_catalog(self, actor):
        catalog = self.catalog(actor)
        family, items, _, _ = self._family(catalog, actor)
        return {**catalog, 'metric_family': family, 'items': [*catalog['items'], *items.values()]}

    @staticmethod
    def _dates(request):
        try:
            start, end, partition = (date.fromisoformat(request[k]) for k in ['start', 'end', 'partition'])
            if any(request[k] != value.isoformat() for k, value in zip(['start', 'end', 'partition'], [start, end, partition])):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise Problem('日期须为 YYYY-MM-DD。') from None
        if start > end or (end - start).days >= 31 or end > partition:
            raise Problem('业务日期最多 31 天，开始不晚于结束，结束不晚于快照分区。')
        if partition >= datetime.now(ZoneInfo('Asia/Shanghai')).date():
            raise Problem('仅允许查询已结束日期的快照分区。')
        return start, end, partition

    def preview(self, request, actor):
        catalog = self.catalog(actor)
        metric_id = request['metric_id']
        is_family_trial = metric_id in gmv_family.TRIAL_METRICS
        if is_family_trial:
            _, items, binding, generation = self._family(catalog, actor)
            item = items[metric_id]
        else:
            item = next((m for m in catalog['items'] if m['id'] == metric_id), None)
            if item is None:
                raise Problem('未登记的首批电商指标。', 404)
            binding, generation = self._binding(item, actor)
        if request.get('expected_hash') and request['expected_hash'] != item['content_hash']:
            raise Problem('来源或定义已变化，请重新预览。', 409)
        start, end, partition = self._dates(request)
        plan = {**item, 'metric_id': item['id'], 'scope': 'trial', 'sql': None,
                'request': {k: request[k] for k in ['metric_id', 'start', 'end', 'partition']},
                'source_manifest': catalog['source_manifest'], 'timezone': catalog['timezone']}
        if self.demo:
            plan['data_source'] = 'demo'
            if metric_id != 'ec_gmv' and not is_family_trial:
                plan['can_trial'] = False
        if request.get('candidate_binding') is not None:
            from .metric_workbench_trials import validate_candidate_trial
            plan['request']['candidate_binding'] = validate_candidate_trial(
                self.metric_governance, self.metric_reviews, actor, metric_id, request['candidate_binding'], catalog)
        if binding is not None:
            plan['semantic_binding'] = binding
            plan['can_trial'] = plan['can_trial'] and binding['queryable']
        if plan['can_trial']:
            if is_family_trial:
                plan['sql'] = gmv_family.compile_family_sql(metric_id, start, end, partition)
            else:
                plan['sql'] = self._metric_sql(item, start, end, partition)
        plan['plan_hash'] = digest({**({'source': 'demo'} if self.demo else {}), 'request': plan['request'], 'content_hash': item['content_hash'],
                                    'binding': binding, 'generation': generation, 'sql': plan['sql'],
                                    'timezone': plan['timezone'], 'can_trial': plan['can_trial']})
        if request.get('expected_plan_hash') is not None and request['expected_plan_hash'] != plan['plan_hash']:
            raise Problem('试算参数、公式或语义发布已变化，请重新预览。', 409)
        return plan

    @staticmethod
    def _metric_sql(item, start, end, partition):
        table, measure, part, event, _, filters = checked_source(item)
        day = f'SUBSTRING(CAST({event} AS STRING), 1, 10)'
        value = 'SUM(CAST(order_amt AS DECIMAL(38, 2)))' if item['id'] == 'ec_gmv' else 'COUNT(DISTINCT new_order_no)'
        invalid = 'SUM(CASE WHEN order_amt IS NOT NULL AND TRY_CAST(order_amt AS DECIMAL(38, 2)) IS NULL THEN 1 ELSE 0 END)' if item['id'] == 'ec_gmv' else "SUM(CASE WHEN new_order_no IS NOT NULL AND TRIM(new_order_no) = '' THEN 1 ELSE 0 END)"
        # TRY_CAST retains source NULLs and lets the adapter reject malformed values.
        value = value.replace('CAST(order_amt', 'TRY_CAST(order_amt')
        where = '\n  AND '.join(['(' + f + ')' for f in filters])
        return (
            f'SELECT {day} AS business_date\n'
            f'      ,{value} AS value\n'
            f'      ,COUNT(*) AS source_rows\n'
            f'      ,SUM(CASE WHEN {measure} IS NULL THEN 1 ELSE 0 END) AS null_values\n'
            f'      ,{invalid} AS invalid_values\n'
            f'FROM {table}\n'
            f"WHERE {part} = '{partition.isoformat()}'\n"
            f"  AND {day} BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'\n"
            f'  AND {where}\n'
            f'GROUP BY {day}\nORDER BY business_date\nLIMIT 32'
        )

    def enqueue(self, request, actor):
        self.authorize(actor, execute=True)
        if not request.get('expected_hash'):
            raise Problem('请先预览，并携带当前内容哈希。')
        idempotency_key = request.get('idempotency_key')
        if idempotency_key is not None and (not isinstance(idempotency_key, str)
                or not idempotency_key.strip() or len(idempotency_key) > 128):
            raise Problem('幂等键须为 1 至 128 个字符且不能全为空白。')
        with self.store.transaction() as db:
            # BEGIN IMMEDIATE holds the release, user grants and idempotency key stable until enqueue commits.
            plan = self.preview(request, actor)
            self.authorize(actor, execute=True)
            if 'candidate_binding' in plan['request'] and not request.get('expected_plan_hash'):
                raise Problem('请先预览当前候选版本，并携带对应试算计划哈希。', 409)
            if plan['metric_id'] in gmv_family.TRIAL_METRICS and not request.get('expected_plan_hash'):
                raise Problem('请先预览该 GMV 指标，并携带计划哈希。', 409)
            if not plan['can_trial'] or not plan['sql']:
                raise Problem('该指标当前不能执行试算，请核对定义及生效发布。', 409)
            if idempotency_key is not None:
                old = db.execute('''SELECT r.id
                                          ,r.state
                                          ,k.plan_hash
                                    FROM kp_ec_run_requests k
                                    JOIN kp_ec_runs r ON r.id = k.run_id
                                    WHERE k.actor_id = ? AND k.request_key = ?''',
                    (actor['id'], idempotency_key)).fetchone()
                if old:
                    if old['plan_hash'] != plan['plan_hash']:
                        raise Problem('幂等键已用于其他试算计划。', 409)
                    return {'id': old['id'], 'state': old['state']}
            if db.execute("SELECT COUNT(*) FROM kp_ec_runs WHERE state IN ('queued','running','cancel_requested')").fetchone()[0] >= 5:
                raise Problem('电商试算队列已满，请稍后重试。', 429)
            key = uid()
            db.execute('INSERT INTO kp_ec_runs(id,actor_id,plan,state,created) VALUES (?,?,?,?,?)',
                       (key, actor['id'], json.dumps(plan, ensure_ascii=False), 'queued', time.time()))
            if idempotency_key is not None:
                db.execute('INSERT INTO kp_ec_run_requests(actor_id,request_key,plan_hash,run_id) VALUES (?,?,?,?)',
                           (actor['id'], idempotency_key, plan['plan_hash'], key))
            audit(db, actor['username'], 'ecommerce.trial_queued', key, {'metric_id': plan['id'], 'hash': plan['content_hash']})
        return {'id': key, 'state': 'queued'}

    def graph(self, metric_id, actor):
        catalog = self.catalog(actor)
        if metric_id in gmv_family.TRIAL_METRICS:
            _, items, _, _ = self._family(catalog, actor)
            base = next(m for m in catalog['items'] if m['id'] == 'ec_gmv')
            return dependency_graph(self._source_graph(base), items, metric_id)
        item = next((m for m in catalog['items'] if m['id'] == metric_id), None)
        if not item:
            raise Problem('指标不存在。', 404)
        return self._source_graph(item)

    @staticmethod
    def _source_graph(item):
        metric_id = item['id']
        nodes = [{'id': metric_id, 'label': item['label'], 'kind': 'metric', 'detail': item['definition']}]
        edges = []

        def add(key, label, kind, detail, source, predicate):
            nodes.append({'id': key, 'label': label, 'kind': kind, 'detail': detail})
            edges.append({'id': source + '->' + key, 'source': source, 'target': key,
                          'label': predicate, 'status': 'reference', 'evidence': item['evidence']})

        if item['alternatives']:
            for alternative in item['alternatives']:
                add(alternative['id'], alternative['label'], 'candidate', alternative, metric_id, alternative['selection'])
                add(alternative['table'], alternative['table'], 'table', alternative['grain'], alternative['id'], '候选来源')
        else:
            add(item['table'], item['table'], 'table', {'partition': item['partition_column'], 'snapshot': '单一快照分区'}, metric_id, '基于表')
            add(item['table'] + '.' + item['measure'], item['measure'], 'field', {'aggregation': item['aggregation'], 'unit': item['unit']}, item['table'], '计算字段')
            add('time:' + item['id'], item['event_time'], 'field', '业务日期字段；与快照分区分别选择', item['table'], '业务时间')
            for i, condition in enumerate(item['filters']):
                add('filter:' + item['id'] + ':' + str(i), condition, 'concept', condition, metric_id, '适用条件')
        add('evidence:' + metric_id, '口径与来源证据', 'document', item['evidence'], metric_id, '依据')
        return {'nodes': nodes, 'edges': edges, 'content_hash': item['content_hash'],
                'provenance': 'local_semantic_sources', 'mode': '指标依赖参考图；不是业务实例或 SPG 实时回读'}

    def check_plan(self, plan, actor, *, execute=False):
        self.authorize(actor, execute=execute)
        plan_hash = plan.get('plan_hash') or plan['request'].get('expected_plan_hash')
        if plan['request'].get('candidate_binding') and not plan_hash:
            raise Problem('来源版本试算缺少原预览的计划哈希。', 409)
        if plan['request']['metric_id'] in gmv_family.TRIAL_METRICS and not plan_hash:
            raise Problem('GMV 分层试算缺少已确认的计划哈希。', 409)
        current = self.preview({**plan['request'], 'expected_hash': plan['content_hash'],
                                'expected_plan_hash': plan_hash}, actor)
        self.authorize(actor, execute=execute)
        # Historical local base receipts had neither hash nor release. Re-read their checked SQL and sources.
        # Executions, versioned trials and historical receipts with a release always pin the release.
        binding = plan.get('semantic_binding')
        pin_release = execute or plan_hash is not None or binding is not None
        if (not current['can_trial'] or current['sql'] != plan['sql']
                or (pin_release and current.get('semantic_binding') != binding)):
            raise Problem('试算依据、权限或语义发布已变化，请重新预览。', 409)
        return current

    def run(self, key, actor):
        self.authorize(actor)
        row = self.store.one('SELECT * FROM kp_ec_runs WHERE id=?', (key,))
        if not row or (row['actor_id'] != actor['id'] and actor['role'] not in {'admin', 'reviewer'}):
            raise Problem('试算记录不存在或无权访问。', 404)
        plan = json.loads(row['plan'])
        current = self.check_plan(plan, actor, execute=plan['request']['metric_id'] in gmv_family.TRIAL_METRICS)
        if row['actor_id'] != actor['id'] and actor['role'] not in {'admin', 'reviewer'}:
            raise Problem('试算记录不存在或无权访问。', 404)
        return {k: row[k] for k in ['id', 'state', 'created', 'started', 'finished', 'error', 'error_code']} | {
            'plan': {**plan, 'request': current['request']},
            'result': json.loads(row['result']) if row['result'] is not None else None,
        }

    def runs(self, actor):
        self.authorize(actor)
        result = []
        for row in self.store.rows('SELECT id FROM kp_ec_runs WHERE actor_id=? ORDER BY created DESC LIMIT 20', (actor['id'],)):
            try:
                result.append(self.run(row['id'], actor))
            except Problem as e:
                if e.status in {403, 404}:
                    continue
                if e.status != 409:
                    raise
                result.append({'id': row['id'], 'state': 'stale', 'error': '来源发生变化，旧回执已阻断。'})
        return result

    def cancel(self, key, actor):
        self.authorize(actor, execute=True)
        row = self.store.one('SELECT actor_id FROM kp_ec_runs WHERE id=?', (key,))
        if not row or (row['actor_id'] != actor['id'] and actor['role'] not in {'admin', 'reviewer'}):
            raise Problem('试算记录不存在或无权访问。', 404)
        # A changed/unavailable source must block results, never the stop control.
        with self.store.transaction() as db:
            row = db.execute('SELECT state FROM kp_ec_runs WHERE id=?', (key,)).fetchone()
            state = 'cancelled' if row['state'] == 'queued' else 'cancel_requested' if row['state'] == 'running' else row['state']
            db.execute('UPDATE kp_ec_runs SET state=?,finished=CASE WHEN ?=\'cancelled\' THEN ? ELSE finished END WHERE id=?',
                       (state, state, time.time(), key))
            audit(db, actor['username'], 'ecommerce.cancel_requested', key)
        return {'id': key, 'state': state}
