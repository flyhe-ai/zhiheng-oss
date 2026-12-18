"""Explicit, single-case model evaluations on synthetic documents only."""
import json
import time

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .document_extraction import validate_extraction
from .evaluation import evaluate_case, load_suite, suite_hash
from .evaluation_corpus import render_case
from .store import APP_ROOT
from .kb.service import Problem, audit, checksum, encoded, uid

GOLDEN = APP_ROOT / 'evaluation/golden/document_ontology_gold.json'


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    case_id: str = Field(min_length=1, max_length=80)
    expected_dataset_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    idempotency_key: str = Field(min_length=8, max_length=100)


class EvaluationRuns:
    def __init__(self, store, models, ecommerce):
        self.store, self.models, self.ec = store, models, ecommerce
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_evaluation_runs(
                id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                request_hash TEXT NOT NULL, run_json TEXT NOT NULL, created REAL NOT NULL,
                UNIQUE(actor_id, idempotency_key))''')
            for row in db.execute('SELECT id,run_json FROM kp_evaluation_runs').fetchall():
                run = json.loads(row['run_json'])
                if run['state'] == 'running':
                    run.update(state='failed', finished=time.time(), cost_status='unknown_provider_failure',
                               error='服务在评测中断开，远端调用和用量待核查；不会自动重放。')
                    run['report'] = evaluate_case(run['case_snapshot'], None)
                    db.execute('UPDATE kp_evaluation_runs SET run_json=? WHERE id=?', (encoded(run), row['id']))

    def authorize(self, actor):
        self.ec.authorize(actor)
        if actor['role'] not in {'admin', 'reviewer'}:
            raise Problem('仅管理员和审核人可以使用质量评测。', 403)

    def suite(self, actor):
        self.authorize(actor)
        suite = load_suite(GOLDEN)
        return suite | {'dataset_sha256': suite_hash(suite), 'model': self.models.status(),
                        'scope': '合成开发基准，拟定标注需人工复核；评分不批准任何业务定义。'}

    def get(self, key, actor):
        self.authorize(actor)
        row = self.store.one('SELECT actor_id,run_json FROM kp_evaluation_runs WHERE id=?', (key,))
        if not row or (row['actor_id'] != actor['id'] and actor['role'] != 'admin'):
            raise Problem('评测记录不存在或无权访问。', 404)
        return json.loads(row['run_json'])

    def list(self, actor):
        self.authorize(actor)
        rows = self.store.rows('SELECT actor_id,run_json FROM kp_evaluation_runs ORDER BY created DESC LIMIT 100')
        return {'items': [json.loads(r['run_json']) for r in rows
                          if r['actor_id'] == actor['id'] or actor['role'] == 'admin']}

    def create(self, body, actor):
        self.authorize(actor)
        suite = load_suite(GOLDEN)
        digest = suite_hash(suite)
        if digest != body.expected_dataset_hash:
            raise Problem('评测集版本已变化，请刷新后重试。', 409)
        case = next((c for c in suite['cases'] if c['id'] == body.case_id), None)
        if not case:
            raise Problem('评测样本不存在。', 404)
        request_hash = checksum(encoded({'case_id': body.case_id, 'dataset_sha256': digest}))
        with self.store.transaction() as db:
            previous = db.execute('SELECT id,request_hash FROM kp_evaluation_runs WHERE actor_id=? AND idempotency_key=?',
                                  (actor['id'], body.idempotency_key)).fetchone()
            if previous:
                if previous['request_hash'] != request_hash:
                    raise Problem('幂等键已用于其他评测样本。', 409)
                return self.get(previous['id'], actor)
            # One call at a time in this local service, including concurrent clicks.
            for row in db.execute('SELECT run_json FROM kp_evaluation_runs'):
                if json.loads(row['run_json'])['state'] == 'running':
                    raise Problem('已有模型评测运行中，请等待其回执。', 409)
            config = self.models.config()
            rendered = render_case(case)
            baseline = next(m for m in self.ec.catalog(actor)['items'] if m['id'] == 'ec_gmv')
            context = {'contract': 'document-ontology-v1', 'source_name': '合成评测材料：' + case['id'],
                       'evidence': rendered['evidence'], 'baseline': baseline}
            snapshot = dict(case, evidence=rendered['evidence'])
            run = {'id': 'eval_' + uid(), 'state': 'running', 'case_id': case['id'],
                   'format': case['format'], 'dataset_version': suite['dataset_version'],
                   'dataset_sha256': digest, 'document_sha256': rendered['document_sha256'],
                   'model': config['model'], 'created': time.time(), 'finished': None,
                   'elapsed_seconds': None, 'cost_status': 'pending', 'receipt': None,
                   'context': context, 'case_snapshot': snapshot, 'report': None, 'prediction': None,
                   'error': None, 'published': False, 'executable': False}
            db.execute('INSERT INTO kp_evaluation_runs VALUES (?,?,?,?,?,?)',
                       (run['id'], actor['id'], body.idempotency_key, request_hash, encoded(run), run['created']))
            audit(db, actor['username'], 'ontology_evaluation.started', run['id'], {'case_id': case['id']})
        started = time.monotonic()
        try:
            # The benchmark contract intentionally sends only the fixed case
            # context; its evaluation evidence is not the production span
            # selection protocol.
            prediction, receipt = self.models.extract_document(context, config, use_spans=False)
            report = evaluate_case(snapshot, prediction)
            try:
                checked, _ = validate_extraction(prediction, context)
                report['contract_valid'] = True
                report['consistency_checks'] = [{'id': i['payload']['id'], 'check': i['check']} for i in checked]
            except Problem:
                report['contract_valid'] = False
                report['consistency_checks'] = []
            run.update(state='succeeded', prediction=prediction, report=report, receipt=receipt,
                       cost_status='tokens_only_price_unavailable')
        except Exception as exc:
            run.update(state='failed', report=evaluate_case(snapshot, None),
                       error=str(exc) if isinstance(exc, Problem) else '评测调用失败，请核查远端状态；未自动重试。',
                       cost_status='unknown_provider_failure')
        run.update(finished=time.time(), elapsed_seconds=round(time.monotonic() - started, 3))
        with self.store.transaction() as db:
            db.execute('UPDATE kp_evaluation_runs SET run_json=? WHERE id=?', (encoded(run), run['id']))
            audit(db, actor['username'], 'ontology_evaluation.finished', run['id'], {'state': run['state']})
        # Permissions may have changed while the provider was running.
        current = self.store.one('SELECT * FROM users WHERE id=?', (actor['id'],))
        from .kb.auth import principal
        if not current:
            raise Problem('身份已失效。', 403)
        return self.get(run['id'], principal(current))


def install_evaluation(app, store, ecommerce, models, user):
    runs = EvaluationRuns(store, models, ecommerce)

    @app.get('/api/ontology/evaluation/suite')
    def suite(request: Request):
        return runs.suite(user(request))

    @app.get('/api/ontology/evaluation/runs')
    def run_list(request: Request):
        return runs.list(user(request))

    @app.get('/api/ontology/evaluation/runs/{key}')
    def run_detail(key: str, request: Request):
        return runs.get(key, user(request))

    @app.post('/api/ontology/evaluation/runs')
    def run_create(body: EvaluationRequest, request: Request):
        return runs.create(body, user(request))
