"""Verified GMV suggestion and receipt continuation for the same-subject pilot."""
import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .chat_sql_preview import DATE, GLUE
from .metric_queries import MetricRequest
from .semantic_registry import digest
from .semantic_retrieval import ALIASES
from .kb.service import Problem

DATE_TERM = DATE + r'|昨天|今天'
SNAPSHOT_LABEL = r'(?:快照(?:分区|日期)?|分区)'
SNAPSHOT = re.compile(SNAPSHOT_LABEL + r'\s*(?:[：:]\s*)?(?:(?:为|是|用|改为|改成|调整为)\s*)?'
                      + r'(?:[：:]\s*)?(' + DATE_TERM + ')')
DATE_GLUE = re.compile(
    r'业务日期|业务日|起止|开始|结束|快照|分区|日期|改为|改成|昨天|今天|补充|调整为|那|呢|从|到|至|和|是|为|用|[，,。？?！!：:、\s]'
)


def is_date_reply(question):
    return bool(re.search(DATE_TERM, question) and not DATE_GLUE.sub('', re.sub(DATE, '', question)))


DATA_GLUE = re.compile(
    r'业务起止|改为|改成|调整为|按日期|按日|按天|每日|每天|查一下|查一查|查一看|查询|看一下|查下|查数|查|一下|看看|看下|看|多少钱|多少|'
    r'帮忙|麻烦|可否|是否|请问|下|一共|总计|分别|趋势|有|给|我|用|呢|吧|[～~–—！!]', re.I
)


def unsupported_conditions(question):
    text = question.casefold()
    for alias in sorted(ALIASES['ec_gmv'], key=len, reverse=True):
        text = text.replace(alias, ' ')
    return bool(GLUE.sub('', DATA_GLUE.sub('', re.sub(DATE, ' ', text))))


def receipt_dates(question):
    snapshots = SNAPSHOT.findall(question)
    terms = re.findall(DATE_TERM, SNAPSHOT.sub('', question))
    if len(snapshots) > 1 or len(terms) > 2:
        raise ValueError('ambiguous date bounds')
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    relative = {'今天': today, '昨天': today - timedelta(days=1)}

    def resolve(term):
        return relative[term] if term in relative else date.fromisoformat(term)

    return [resolve(term) for term in terms], resolve(snapshots[0]) if snapshots else None


def gmv_suggestion(answers, value, actor, prior=None, date_reply=None):
    if (value.get('intent') != 'data' or (value.get('refund_assessment') or {}).get('query_blocked')
            or not any(f['record_id'] == 'ec_gmv' and f['maturity'] == 'confirmed' for f in value['facts'])):
        return None
    if prior is None:
        question = value['question']
        prior = answers.query_suggestion(question, actor, value['release_id'], validate_plan=False)
        if prior['request']['metric_ids'] != ['ec_gmv'] or prior['blocked_metric_ids']:
            return None
        request = {**prior['request'], 'start': None, 'end': None, 'partition': None}
    else:
        # Old relative dates already have a value from the previous turn.
        question = date_reply
        request = dict(prior['request'])

    missing = [item for item in prior['missing']
               if item in {'net_metric_contract', 'category_mapping', 'unsupported_conditions'}]
    if date_reply is None and unsupported_conditions(question):
        missing.append('unsupported_conditions')
    try:
        days, snapshot = receipt_dates(question)
        if days:
            request.update(start=days[0].isoformat(), end=days[-1].isoformat())
        if snapshot:
            request['partition'] = snapshot.isoformat()
        elif re.search(SNAPSHOT_LABEL, question):
            request['partition'] = None
    except ValueError:
        if re.search(SNAPSHOT_LABEL, question):
            request['partition'] = None
        if re.search(DATE_TERM, SNAPSHOT.sub('', question)):
            request.update(start=None, end=None)
        missing.append('valid_date')
    requires_evidence = bool(missing and missing != ['valid_date'])
    missing.extend(k for k in ('start', 'end', 'partition') if not request[k])
    status = 'needs_evidence' if requires_evidence else 'needs_clarification' if missing else 'ready'
    if status == 'ready':
        try:
            answers.metrics.preview(MetricRequest(**request), actor)
        except (Problem, ValueError, OverflowError) as exc:
            status = 'needs_clarification'
            missing.append(str(exc) if isinstance(exc, Problem) else 'valid_date')
    return {**prior, 'status': status, 'request': request, 'missing': missing}


def validate_suggestion(metrics, suggestion, value, actor):
    request = suggestion['request']
    catalog = metrics.catalog(actor)
    gmv = next((item for item in catalog['items'] if item['id'] == 'ec_gmv'), None)
    if (value.get('query_executed') is not False or value['release_id'] != catalog['release_id']
            or value['generation'] != catalog['generation'] or request['release_id'] != value['release_id']
            or not any(f['record_id'] == 'ec_gmv' and f['maturity'] == 'confirmed' for f in value['facts'])
            or request['metric_ids'] != ['ec_gmv'] or suggestion['blocked_metric_ids']
            or not gmv or not set(request['dimension_ids']) <= set(gmv['dimensions'])):
        raise Problem('原查数建议的指标、权限或语义版本已失效。',409)
    if suggestion['status'] == 'ready':
        metrics.preview(MetricRequest(**request), actor)
    return suggestion


def suggestion_matches_plan(suggestion, plan):
    if not suggestion or suggestion['status'] != 'ready':
        return False
    request = MetricRequest(**suggestion['request'])
    return (
        request.metric_ids == ['ec_gmv']
        and request.release_id == plan['binding']['release_id']
        and request.model_dump(include=set(plan['request'])) == plan['request']
    )


FACT_LABELS = {
    'result': '查询结果状态和分组数',
    'definition': 'GMV 业务口径',
    'sources': '数据来源、业务日期与快照分区',
    'execution': '查询耗时',
}


def selected_fact_ids(output):
    if not isinstance(output, list) or not all(isinstance(item, dict) for item in output):
        return None
    # Reasoning can accompany the final message, but tools and extra messages
    # are not valid explanation results.
    messages = [item for item in output if item.get('type') != 'reasoning']
    if len(messages) != 1 or messages[0].get('type') != 'message' or messages[0].get('role') != 'assistant':
        return None
    content = messages[0].get('content')
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get('type') != 'output_text'):
        return None
    text = content[0].get('text')
    if not isinstance(text, str) or len(text) > 512:
        return None
    try:
        def unique_keys(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError('duplicate JSON properties')
            return obj
        value = json.loads(text, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        return None
    ids = value.get('fact_ids') if isinstance(value, dict) and set(value) == {'fact_ids'} else None
    if (isinstance(ids, list) and 1 <= len(ids) <= len(FACT_LABELS)
            and all(isinstance(key, str) and key in FACT_LABELS for key in ids)
            and len(set(ids)) == len(ids) and 'result' in ids):
        return ids
    return None


class ReceiptContinuation:
    def __init__(self, store, metrics, history, authorized):
        self.store, self.metrics, self.history = store, metrics, history
        self.authorized = authorized
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_harness_receipt_turns(
                run_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, session_hash TEXT NOT NULL,
                conversation_id TEXT NOT NULL, request_id TEXT NOT NULL, request_hash TEXT NOT NULL,
                binding TEXT NOT NULL, selected_ids TEXT,
                UNIQUE(actor_id,conversation_id,request_id))''')

    def source(self, actor, session_hash, conversation_id, request_id, plan):
        if not self.authorized(actor['id'], session_hash):
            raise Problem('试点权限已失效。',403)
        row = self.store.one('''SELECT t.* FROM kp_chat_history_turns t
            JOIN kp_chat_conversations c USING(actor_id,conversation_id)
            WHERE t.actor_id=? AND t.conversation_id=? AND t.request_id=?
              AND t.harness=1 AND t.harness_session_hash=?''',
            (actor['id'], conversation_id, request_id, session_hash))
        if not row or not row['answer_id'] or not row['harness_upstream_id'] or not row['harness_suggestion']:
            raise Problem('查询须绑定本登录会话中已核验的查数轮。',409)
        value = self.history.answers().get(row['answer_id'], actor)
        suggestion = json.loads(row['harness_suggestion'])
        checked = validate_suggestion(self.metrics, suggestion, value, actor)
        if (value['question'] != row['verified_question'] or not suggestion_matches_plan(checked, plan)
                or value['generation'] != plan['binding']['generation']):
            raise Problem('原查数建议与当前查询计划不匹配。',409)
        return row, value, digest([row['request_id'], row['answer_id'], row['harness_upstream_id'],
                                   checked, value['generation'], plan['plan_hash']])

    def approval_source(self, actor, session_hash, conversation_id, request_id, plan):
        return self.source(actor, session_hash, conversation_id, request_id, plan)[2]

    def verified_run(self, owner_id, session_hash, conversation_id, source_request_id, run_id):
        if not self.authorized(owner_id, session_hash):
            raise Problem('试点权限已失效。',403)
        actor = self.metrics.actor({'id': owner_id, 'credential_kind': 'cookie'})
        self.metrics.registry.ec.authorize(actor, execute=True)
        run = self.metrics.get(run_id, actor)
        plan = run['plan']
        approval = self.store.one('''SELECT a.* FROM kp_metric_runs r
            JOIN kp_metric_approvals a ON a.id=r.approval_id AND a.run_id=r.id
            WHERE r.id=? AND r.actor_id=? AND a.actor_id=r.actor_id AND a.plan_hash=r.plan_hash
              AND a.plan_hash=? AND a.consumed IS NOT NULL AND a.integration_token_id IS NULL''',
            (run_id, owner_id, plan['plan_hash']))
        if (not approval or approval['session_hash'] != session_hash or approval['conversation_id'] != conversation_id
                or approval['source_request_id'] != source_request_id or not approval['source_fingerprint']):
            raise Problem('查询回执与原批准、登录会话或来源轮不匹配。',409)
        row, value, fingerprint = self.source(actor, session_hash, conversation_id, source_request_id, plan)
        if (approval['source_fingerprint'] != fingerprint
                or digest({k: v for k, v in plan.items() if k != 'plan_hash'}) != plan['plan_hash']):
            raise Problem('查询回执依据已失效。',409)
        return {'run': run, 'source': value, 'upstream_id': row['harness_upstream_id'],
                'binding': digest([approval['id'], fingerprint, run])}

    @staticmethod
    def check_success(receipt):
        run = receipt['run']
        plan, result = run['plan'], run['result']
        if run['state'] != 'succeeded' or not isinstance(result, dict) or result.get('executed') is not True:
            raise Problem('查询回执尚无已核验的成功结果。',409)
        if (result.get('binding') != plan['binding'] or result.get('snapshot') != plan['request']['partition']
                or result.get('data_state') not in {'available','no_data'}
                or not isinstance(result.get('rows'), list) or bool(result['rows']) != (result['data_state']=='available')
                or run['finished'] is None):
            raise Problem('查询回执依据已失效。',409)

    def verify(self, owner_id, session_hash, body):
        receipt = self.verified_run(owner_id, session_hash, body.conversation_id,
                                    body.source_request_id, body.receipt_run_id)
        self.check_success(receipt)
        return receipt

    def restore(self, actor, session_hash, conversation_id, source_request_id):
        approval = self.store.one('''SELECT run_id FROM kp_metric_approvals WHERE actor_id=? AND session_hash=?
            AND conversation_id=? AND source_request_id=? AND consumed IS NOT NULL AND run_id IS NOT NULL''',
            (actor['id'], session_hash, conversation_id, source_request_id))
        if not approval:
            return {}
        try:
            receipt = self.verified_run(actor['id'], session_hash, conversation_id, source_request_id, approval['run_id'])
            run = receipt['run']
            if run['state'] == 'succeeded':
                self.check_success(receipt)
        except Problem:
            return {}
        fields = {'executionStarted': True, 'run': run}
        attempt = self.store.one('''SELECT binding,selected_ids FROM kp_harness_receipt_turns WHERE run_id=?
            AND actor_id=? AND session_hash=? AND conversation_id=?''',
            (run['id'], actor['id'], session_hash, conversation_id))
        if attempt:
            if run['state'] == 'succeeded' and attempt['binding'] == receipt['binding'] and attempt['selected_ids']:
                ids = json.loads(attempt['selected_ids'])
                fields['receiptSummary'] = self.grounding(receipt, source_request_id, ids)['answer']
            else:
                fields['receiptError'] = '本回执已请求 Agent 解释，暂无已核验的结果。请查看原查询回执。'
        return fields

    def existing(self, owner_id, body):
        return self.store.one('''SELECT run_id FROM kp_harness_receipt_turns
            WHERE actor_id=? AND conversation_id=? AND request_id=?''',
            (owner_id, body.conversation_id, body.request_id))

    def claim(self, owner_id, session_hash, body, request_hash, receipt):
        # Reserve before sending. A process loss, transport error or cancelled
        # attempt leaves the reservation intact, with no automatic resubmission.
        with self.store.transaction() as db:
            old = db.execute('SELECT * FROM kp_harness_receipt_turns WHERE run_id=?', (body.receipt_run_id,)).fetchone()
            if old:
                if (old['actor_id'], old['session_hash'], old['conversation_id'], old['request_id'],
                        old['request_hash'], old['binding']) != (
                        owner_id, session_hash, body.conversation_id, body.request_id, request_hash, receipt['binding']):
                    raise Problem('该查询回执已绑定另一解释请求。',409)
                if old['selected_ids'] is None:
                    raise Problem('本回执已请求 Agent 解释，尚无已核验的解释结果。请查看原查询回执。',409)
                return json.loads(old['selected_ids'])
            occupied = db.execute('''SELECT 1 FROM kp_chat_history_turns
                WHERE actor_id=? AND conversation_id=? AND request_id=?''',
                (owner_id, body.conversation_id, body.request_id)).fetchone()
            if occupied:
                raise Problem('同一请求标识已用于其他聊天内容。',409)
            db.execute('''INSERT INTO kp_harness_receipt_turns
                (run_id,actor_id,session_hash,conversation_id,request_id,request_hash,binding) VALUES (?,?,?,?,?,?,?)''',
                (body.receipt_run_id, owner_id, session_hash, body.conversation_id, body.request_id,
                 request_hash, receipt['binding']))
        return None

    def complete(self, run_id, binding, ids):
        with self.store.transaction() as db:
            updated = db.execute('''UPDATE kp_harness_receipt_turns SET selected_ids=?
                WHERE run_id=? AND binding=? AND selected_ids IS NULL''', (json.dumps(ids), run_id, binding))
            if updated.rowcount != 1:
                raise Problem('解释请求状态已变化。',409)

    @staticmethod
    def input(receipt):
        run = receipt['run']
        return json.dumps({
            'task': '只根据已验证回执选择说明章节。不要调用工具。只输出 JSON 对象 fact_ids（唯一的键）'
                    '，值为 fact_labels 中不重复的键，按适合的说明顺序排列，必须包含 result。禁止输出数值、推断或其他文本。',
            'receipt': {
                'data_state': run['result']['data_state'],
                'row_count': len(run['result']['rows']),
                'field_refs': ['business_date', *run['plan']['request']['dimension_ids'], 'ec_gmv'],
                'fact_labels': FACT_LABELS,
            },
        }, ensure_ascii=False)

    @staticmethod
    def grounding(receipt, source_request_id, ids):
        run, source = receipt['run'], receipt['source']
        request = run['plan']['request']
        definition = next(f for f in source['facts'] if f['record_id'] == 'ec_gmv' and f['maturity'] == 'confirmed')
        citation_ids = definition['citation_ids']
        texts = {
            'result': (f"查询成功，返回 {len(run['result']['rows'])} 个分组。GMV 金额见查询回执。"
                       if run['result']['rows'] else '查询成功，未返回数据。'),
            'definition': definition['text'],
            'sources': (f"数据来源 {run['plan']['queries'][0]['spec']['table']}，"
                        f"业务日期 {request['start']} 至 {request['end']}，快照分区 {request['partition']}。"),
            'execution': f"查询耗时 {max(0, run['finished'] - run['created']):.2f} 秒（含排队）。",
        }
        facts = [{'id': key, 'record_id': 'ec_gmv', 'maturity': 'confirmed',
                  'text': texts[key], 'citation_ids': citation_ids} for key in ids]
        return {'status': 'answered', 'receipt_run_id': run['id'], 'source_request_id': source_request_id,
                'release_id': source['release_id'], 'generation': source['generation'],
                'answer': '\n\n'.join(texts[key] for key in ids), 'facts': facts,
                'citations': [c for c in source['citations'] if c['id'] in citation_ids]}
