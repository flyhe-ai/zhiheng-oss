"""Business chat history backed by validated semantic answer receipts."""
import json
import time
import uuid
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field
from .chat_conversations import ConversationDirectory, OPEN_LIMIT, install_conversation_routes, no_store, question_title
from .semantic_registry import digest
from .kb.service import Problem


PILOT_FAILURE_MESSAGES = {
    'upstream_rate_limited': '后台 Agent 当前请求已满，请稍后再试。',
    'upstream_incomplete': '后台 Agent 连接中断，本轮未完成。',
    'client_disconnected': '问答连接已中断，本轮未完成。',
    'cancelled': '本轮问答已取消。',
}


def no_evidence():
    return {'status':'not_found','answer':'当前没有可核验的工具证据，请补充业务对象或来源。',
            'release_id':None,'facts':[],'citations':[]}


class HistoryTurn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    conversation_id: str = Field(min_length=8, max_length=200)
    request_id: str = Field(min_length=8, max_length=100)
    question: str = Field(min_length=2, max_length=3000)
    answer_id: str = Field(min_length=1, max_length=100)
    conversation_version: int | None = Field(None, strict=True, ge=1)


class ChatHistory(ConversationDirectory):
    def __init__(self, store, answers, principals=None):
        self.store, self.answers = store, answers
        self.principals = principals
        self.validate_harness_suggestion = None
        self.restore_harness_receipt = None
        self.restore_chat_run = None
        with store.transaction() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_chat_history_current(
                actor_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS kp_chat_history_turns(
                actor_id TEXT NOT NULL, conversation_id TEXT NOT NULL, request_id TEXT NOT NULL,
                question TEXT NOT NULL, verified_question TEXT NOT NULL, answer_id TEXT NOT NULL,
                harness INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(actor_id, conversation_id, request_id))''')
            names = {row['name'] for row in db.execute('PRAGMA table_info(kp_chat_history_turns)')}
            for column in ('harness_session_hash', 'harness_upstream_id', 'harness_suggestion', 'failure_code'):
                if column not in names:
                    db.execute(f'ALTER TABLE kp_chat_history_turns ADD COLUMN {column} TEXT')
            if principals is not None and 'p4_evidence_chain' not in names:
                db.execute('ALTER TABLE kp_chat_history_turns ADD COLUMN p4_evidence_chain TEXT')

            self.init_directory(db)

    def bound_actor(self, actor_id, session_hash, turn_ref=None):
        denied = '隔离会话的主体授权已失效。'
        if not self.store.one('SELECT 1 FROM sessions WHERE user_id=? AND token_hash=? AND expires>?',
                              (actor_id, session_hash, time.time())):
            raise Problem(denied, 403)
        try:
            actor = (self.principals.check_turn(turn_ref) if turn_ref is not None
                     else self.principals.actor(actor_id, session_hash))
            if actor['id'] == actor_id:
                return actor
        except Exception:
            pass
        raise Problem(denied, 403)

    def verify_chain(self, actor, chain):
        """Reread every locally attested answer with the effective business ACL."""
        last = None
        try:
            for answer_id, fingerprint in chain:
                last = self.answers().get(answer_id, actor)
                if last['id'] != answer_id or digest(last) != fingerprint:
                    raise ValueError
        except Exception:
            raise Problem('回答依据或访问权限已变化，请重新提问。', 409) from None
        return last

    def isolated_answer_reader(self, answer_id, actor, session_hash):
        """Apply the original login and evidence chain to direct reads of chat receipts."""
        rows = self.store.rows('''SELECT harness_session_hash,p4_evidence_chain FROM kp_chat_history_turns
            WHERE actor_id=? AND answer_id=? AND p4_evidence_chain IS NOT NULL''', (actor['id'], answer_id))
        if not rows:
            return actor
        if actor.get('credential_kind') == 'cookie':
            for row in rows:
                if row['harness_session_hash'] == session_hash:
                    current = self.bound_actor(actor['id'], session_hash)
                    value = self.saved_evidence(current, row['p4_evidence_chain'], answer_id)
                    if value:
                        return current
        raise Problem('回答不存在或无权读取。', 404)

    def saved_evidence(self, actor, encoded_chain, answer_id):
        try:
            chain = json.loads(encoded_chain)
            if not isinstance(chain, list):
                raise ValueError
        except (ValueError, TypeError):
            raise Problem('历史回答的证据链不可核验。', 409) from None
        answer = self.verify_chain(actor, chain)
        if (answer['id'] if answer else '') != answer_id:
            raise Problem('历史回答的证据链不可核验。', 409)
        return answer

    def record_pilot_failure(self, turn, code):
        """Only the originating ordinary pilot reservation can publish a terminal."""
        if code not in PILOT_FAILURE_MESSAGES:
            raise ValueError('未知的问答终态。')
        with self.store.transaction() as db:
            db.execute('''INSERT INTO kp_chat_history_turns
                (actor_id,conversation_id,request_id,question,verified_question,answer_id,harness,harness_session_hash,failure_code)
                SELECT r.actor_id,r.conversation_id,r.request_id,?,'','',1,r.session_hash,?
                FROM kp_chat_turn_requests r JOIN kp_chat_conversations c USING(actor_id,conversation_id)
                WHERE r.actor_id=? AND r.conversation_id=? AND r.request_id=? AND r.kind=?
                    AND r.session_hash=? AND r.request_hash=? AND r.version=? AND c.version=r.version AND c.state='open'
                ON CONFLICT(actor_id,conversation_id,request_id) DO NOTHING''',
                (turn.question, code, turn.owner_id, turn.conversation_id, turn.request_id,
                 'pilot' if self.principals is None else 'p4', turn.session_hash,
                 turn.request_hash, turn.conversation_version))
            if self.principals is not None:
                db.execute("""UPDATE kp_chat_history_turns SET p4_evidence_chain='[]'
                    WHERE actor_id=? AND conversation_id=? AND request_id=? AND failure_code=? AND harness_session_hash=?""",
                    (turn.owner_id,turn.conversation_id,turn.request_id,code,turn.session_hash))

    def assert_answer(self, actor, conversation_id, answer_id):
        self.check_current(actor['id'], conversation_id)
        row = self.store.one('''SELECT 1 FROM kp_chat_history_turns
            WHERE actor_id=? AND conversation_id=? AND answer_id=?''',
            (actor['id'], conversation_id, answer_id))
        if not row:
            raise Problem('追问只能引用当前会话中已经核验的回答。', 409)

    def _check_legacy_import(self, db, row, request_id):
        actor_id, key = row['actor_id'], row['conversation_id']
        if not row['legacy'] or row['version'] != 1 or db.execute('''SELECT 1 FROM kp_chat_conversations
                WHERE actor_id=? AND (legacy=0 OR (state='open' AND conversation_id!=?)) LIMIT 1''',
                (actor_id,key)).fetchone():
            raise Problem('此回答未登记为本会话的来源轮。', 409)
        if self._reconcile(db, self._active(db,actor_id,key)):
            raise Problem('当前会话已有一轮在处理，请等待结束。', 409)
        # A standalone answer cannot fill an in-doubt server dispatch, even if
        # its question matches. Older databases may not have every journal.
        journals = ('kp_chat_turn_claims','kp_chat_turn_requests','kp_harness_receipt_turns')
        present = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?,?)", journals)}
        for table in journals:
            if table in present and db.execute(
                    f'SELECT 1 FROM {table} WHERE actor_id=? AND conversation_id=? AND request_id=?',
                    (actor_id,key,request_id)).fetchone():
                raise Problem('此请求已有登记，请查看原会话中的已核验记录。', 409)

    def append(self, actor, body, verified_question=None, harness=False, source=None, *, legacy_import=False, chain=None):
        checked_question = verified_question if verified_question is not None else body.question
        answer = self.answers().get(body.answer_id, actor) if body.answer_id or not harness else None
        if answer is not None and answer.get('question') != checked_question:
            raise Problem('回答与问题不匹配。', 409)
        owner = actor['id']
        with self.store.transaction() as db:
            row = self._writable(db, owner, body.conversation_id, getattr(body,'conversation_version',None),
                                 allow_legacy=True)
            old = db.execute('SELECT question,verified_question,answer_id,harness FROM kp_chat_history_turns WHERE actor_id=? AND conversation_id=? AND request_id=?', (owner,body.conversation_id,body.request_id)).fetchone()
            values = (body.question, checked_question, body.answer_id, int(harness))
            if old and tuple(old) != values:
                raise Problem('同一请求标识已用于不同内容。', 409)
            if not old:
                if legacy_import:
                    self._check_legacy_import(db, row, body.request_id)
                first = not db.execute('''SELECT 1 FROM kp_chat_history_turns
                    WHERE actor_id=? AND conversation_id=? AND failure_code IS NULL LIMIT 1''', (owner,body.conversation_id)).fetchone()
                db.execute('''INSERT INTO kp_chat_history_turns
                    (actor_id,conversation_id,request_id,question,verified_question,answer_id,harness,
                     harness_session_hash,harness_upstream_id,harness_suggestion) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                    (owner,body.conversation_id,body.request_id,*values,*(source or (None,None,None))))
                if chain is not None:
                    db.execute('''UPDATE kp_chat_history_turns SET p4_evidence_chain=?
                        WHERE actor_id=? AND conversation_id=? AND request_id=?''',
                        (json.dumps(chain),owner,body.conversation_id,body.request_id))
                db.execute('''UPDATE kp_chat_conversations SET title=?,updated_at=?
                    WHERE actor_id=? AND conversation_id=?''', (question_title(body.question) if first and chain is None else row['title'],
                    time.time(),owner,body.conversation_id))
        return {'ok': True}

    def get(self, actor, session_hash=None):
        with self.store.connect() as db:
            db.execute('BEGIN')
            row = db.execute('''SELECT c.conversation_id FROM kp_chat_history_current p
                JOIN kp_chat_conversations c USING(actor_id,conversation_id)
                WHERE p.actor_id=? AND c.state='open' ''', (actor['id'],)).fetchone()
            if not row:
                return {'conversation_id':None, 'messages':[]}
            key = row['conversation_id']
            rows = self._turns(db, actor['id'], key)
        return {'conversation_id':key, 'messages':self._messages(actor, session_hash, key, rows)}

    @staticmethod
    def _turns(db, actor_id, key):
        return db.execute('''SELECT * FROM kp_chat_history_turns WHERE actor_id=? AND conversation_id=?
            ORDER BY rowid''', (actor_id,key)).fetchall()

    def detail(self, actor, session_hash, key):
        with self.store.connect() as db:
            db.execute('BEGIN')
            row = self._row(db, actor['id'], key)
            if row is None:
                raise Problem('会话不存在或无权访问。', 404)
            metadata = {**self._public(db,row), 'open_count':self._open_count(db,actor['id']), 'limit':OPEN_LIMIT}
            rows = self._turns(db, actor['id'], key)
        return {**metadata, 'messages':self._messages(actor,session_hash,key,rows)}

    def _messages(self, actor, session_hash, conversation_id, rows):
        if self.principals is not None:
            return self._isolated_messages(actor['id'], session_hash, rows)
        messages = []
        for item in rows:
            if 'p4_evidence_chain' in item.keys() and item['p4_evidence_chain'] is not None:
                continue
            message = {'id':item['request_id'], 'question':item['question']}
            if item['failure_code'] is not None:
                error = PILOT_FAILURE_MESSAGES.get(item['failure_code'])
                if error and session_hash and session_hash == item['harness_session_hash']:
                    messages.append({**message, 'error':error})
                continue
            if not item['answer_id'] and item['harness']:
                messages.append({**message,'response':no_evidence(),'harness':True});continue
            try:
                answer = self.answers().get(item['answer_id'], actor)
                if answer.get('question') != item['verified_question']:
                    raise ValueError('question changed')
                message['response'] = {k:answer[k] for k in ('id','answer','facts','citations','release_id','generation','status','sql_preview','query_suggestion','refund_assessment') if k in answer}
                if item['harness']:
                    message['harness'] = True
                    message['response'].pop('query_suggestion', None)
                    if item['harness_suggestion']:
                        suggestion = json.loads(item['harness_suggestion'])
                        if self.validate_harness_suggestion:
                            self.validate_harness_suggestion(suggestion, answer, actor)
                        message['response']['query_suggestion'] = suggestion
                        if self.restore_harness_receipt and session_hash == item['harness_session_hash']:
                            message.update(self.restore_harness_receipt(
                                actor, session_hash, conversation_id, item['request_id']))
                elif self.restore_chat_run and session_hash:
                    attachment = self.restore_chat_run(actor, session_hash, conversation_id, item['request_id'])
                    if attachment.get('run'):
                        message.update(run=attachment['run'], executionStarted=True)
            except Exception:
                message.pop('response', None)
                message['error'] = '回答依据或访问权限已失效，请重新提问。'
            messages.append(message)
        return messages

    def _isolated_messages(self, owner, session_hash, rows):
        from .harness_gateway import public_grounding
        messages = []
        for row in rows:
            if row['harness_session_hash'] != session_hash:
                continue
            actor = self.bound_actor(owner, session_hash)
            try:
                answer = self.saved_evidence(actor, row['p4_evidence_chain'], row['answer_id'])
                if not answer or answer['question'] != row['verified_question']:
                    continue
            except (Problem, ValueError, TypeError):
                # The question itself can incorporate a revoked source or topic.
                continue
            messages.append({'id':row['request_id'], 'question':row['question'],
                             'response':public_grounding(answer), 'harness':True})
        self.bound_actor(owner, session_hash)
        return messages

    def clear_if_current(self, actor_id, expected_conversation_id=None):
        conversation_id = str(uuid.uuid4())
        with self.store.transaction() as db:
            row = db.execute('''SELECT c.* FROM kp_chat_history_current p JOIN kp_chat_conversations c
                USING(actor_id,conversation_id) WHERE p.actor_id=? AND c.state='open' ''', (actor_id,)).fetchone()
            if not expected_conversation_id and row and db.execute('''SELECT 1 FROM kp_chat_conversations
                    WHERE actor_id=? AND conversation_id!=? LIMIT 1''', (actor_id,row['conversation_id'])).fetchone():
                raise Problem('有多个历史会话，请先指定要替换的会话。', 409)
            if row and row['version'] != 1:
                # An ID alone cannot distinguish a stale tab from a newly reopened lifetime.
                raise Problem('会话已重新打开，请在会话目录中操作。', 409)
            if expected_conversation_id and (
                    (row and row['conversation_id'] != expected_conversation_id)
                    or (not row and db.execute('SELECT 1 FROM kp_chat_conversations WHERE actor_id=? LIMIT 1',
                                               (actor_id,)).fetchone())):
                raise Problem('会话已更新，请刷新后重试。', 409)
            if row:
                self._transition(db, row, 'closed', row['version'])
            self._create(db, actor_id, conversation_id, legacy=True)
            db.execute('INSERT INTO kp_chat_history_current VALUES (?,?) ON CONFLICT(actor_id) DO UPDATE SET conversation_id=excluded.conversation_id', (actor_id,conversation_id))
        return {'conversation_id':conversation_id, 'messages':[]}

    def source_suggestion(self, actor_id, turn):
        row = self.store.one('''SELECT harness_suggestion FROM kp_chat_history_turns
            WHERE actor_id=? AND conversation_id=? AND request_id=? AND harness_session_hash=?''',
            (actor_id, turn.conversation_id, turn.request_id, turn.session_hash))
        return json.loads(row['harness_suggestion']) if row and row['harness_suggestion'] else None

    def previous_context(self, actor, conversation_id, session_hash):
        self.check_current(actor['id'], conversation_id)
        row = self.store.one('''SELECT * FROM kp_chat_history_turns
            WHERE actor_id=? AND conversation_id=? AND failure_code IS NULL ORDER BY rowid DESC LIMIT 1''',
            (actor['id'], conversation_id))
        if not row or row.get('p4_evidence_chain') is not None:
            return None
        try:
            answer = self.answers().get(row['answer_id'], actor) if row['answer_id'] else None
        except Problem:
            answer = None
        suggestion = row['harness_suggestion'] if row['harness_session_hash'] == session_hash else None
        return {
            'question': (answer.get('context_question') or row['verified_question']) if answer else '',
            'answer_id': row['answer_id'] if answer else None,
            'suggestion': json.loads(suggestion) if answer and suggestion else None,
        }


def install_chat_history(app, user, store, principals=None):
    from .kb.auth import digest as token_digest
    history = ChatHistory(store, lambda: app.state.semantic_answers, principals)
    app.state.chat_history = history
    def cookie_actor(request):
        actor = user(request)
        if actor.get('credential_kind') != 'cookie' or not request.cookies.get('zhoss_session'):
            raise Problem('聊天仅接受当前知衡登录会话。', 403)
        if principals is not None:
            session_hash = token_digest(request.cookies['zhoss_session'])
            return history.bound_actor(actor['id'], session_hash)
        return actor
    install_conversation_routes(app, history, cookie_actor)
    @app.get('/api/chat/history')
    async def get_history(request: Request):
        actor = cookie_actor(request)
        return no_store(history.get(actor, token_digest(request.cookies['zhoss_session'])))
    @app.delete('/api/chat/history')
    async def delete_history(request: Request, conversation_id: str | None = None):
        actor = cookie_actor(request)
        return no_store(history.clear_if_current(actor['id'], conversation_id))
    @app.post('/api/chat/history/turn')
    async def append_history(body: HistoryTurn, request: Request):
        return no_store(history.append(cookie_actor(request), body, legacy_import=True))
    return history
