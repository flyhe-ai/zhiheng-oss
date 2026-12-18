"""The account-owned directory of Zhiheng business chats."""
import base64
import binascii
from . import local_lock as fcntl
from .local_lock import process_alive
import json
import math
import os
import sqlite3
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from .kb.auth import digest as token_digest
from .kb.service import Problem


OPEN_LIMIT = 10
PAGE_SIZE = 10
UNTITLED = '新会话'
PUBLIC_FIELDS = ('conversation_id', 'title', 'state', 'version', 'created_at', 'updated_at', 'closed_at')


class Operation(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    operation_id: str = Field(min_length=1, max_length=200)


class Transition(Operation):
    expected_version: int = Field(strict=True, ge=1)


def no_store(value, status=200):
    return JSONResponse(value, status_code=status, headers={'Cache-Control':'no-store'})


class DirectoryRoute(APIRoute):
    """Keep lifecycle errors local to the new API and safe for an authenticated client."""
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def respond(request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                fields = {err['loc'][-1] for err in exc.errors() if err.get('loc')}
                if 'expected_version' in fields:
                    message = '会话版本应为大于等于 1 的整数。'
                elif 'operation_id' in fields:
                    message = '请提供有效的操作标识。'
                else:
                    message = '会话请求参数无效。'
                return no_store({'detail':message}, 422)
            except Problem as exc:
                return no_store({'detail':str(exc)}, exc.status)
            except sqlite3.OperationalError:
                return no_store({'detail':'会话存储暂不可用，请稍后重试。'}, 503)
        return respond


def _position(cursor, actor_id, state):
    try:
        if len(cursor) > 1024:
            raise ValueError
        data = json.loads(base64.b64decode(cursor, altchars=b'-_', validate=True))
        owner, kind, stamp, key = data
        if (owner != actor_id or kind != state or not isinstance(stamp, (int, float))
                or not math.isfinite(stamp) or not isinstance(key, str) or not 1 <= len(key) <= 200):
            raise ValueError
        return stamp, key
    except (ValueError, TypeError, OverflowError, binascii.Error):
        raise Problem('会话列表游标无效，请重新加载。', 400) from None


def question_title(question):
    return ' '.join(question.split())[:40] or UNTITLED


class ConversationDirectory:
    def init_directory(self, db):
        db.execute('''CREATE TABLE IF NOT EXISTS kp_chat_conversations(
            actor_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('open','closed')), version INTEGER NOT NULL,
            title TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL,
            legacy INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(actor_id,conversation_id))''')
        for order in ('updated_at','closed_at'):
            db.execute(f'''CREATE INDEX IF NOT EXISTS kp_chat_conversations_{order}
                ON kp_chat_conversations(actor_id,state,{order} DESC,conversation_id DESC)''')
        db.execute('''CREATE TABLE IF NOT EXISTS kp_chat_conversation_operations(
            actor_id TEXT NOT NULL, operation_id TEXT NOT NULL, signature TEXT NOT NULL,
            result TEXT NOT NULL, PRIMARY KEY(actor_id,operation_id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS kp_chat_turn_claims(
            actor_id TEXT NOT NULL, conversation_id TEXT NOT NULL, request_id TEXT NOT NULL,
            version INTEGER NOT NULL, owner TEXT, worker_pid INTEGER, updated_at REAL NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('active','interrupted')),
            PRIMARY KEY(actor_id,conversation_id,request_id))''')
        db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS kp_chat_one_active_turn
            ON kp_chat_turn_claims(actor_id,conversation_id) WHERE state='active' ''')
        self._held = {}
        for claim in db.execute("SELECT * FROM kp_chat_turn_claims WHERE state='active'").fetchall():
            self._reconcile(db, claim)
        self._migrate_history(db)

    @staticmethod
    def _migrate_history(db):
        now = time.time()
        current = db.execute('''SELECT p.actor_id,p.conversation_id FROM kp_chat_history_current p
            JOIN users u ON u.id=p.actor_id LEFT JOIN kp_chat_conversations c USING(actor_id,conversation_id)
            WHERE c.conversation_id IS NULL AND length(p.conversation_id) BETWEEN 1 AND 200''').fetchall()
        candidates = [(row['actor_id'],row['conversation_id'],'open',now,now) for row in current]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kp_semantic_answers'").fetchone():
            # A missing pointer needs independent proof of the owner and original question.
            # Preserve unverified rows in place, outside the directory.
            orphans = db.execute('''SELECT t.actor_id,t.conversation_id,MIN(a.created),MAX(a.created)
                FROM kp_chat_history_turns t JOIN users u ON u.id=t.actor_id
                LEFT JOIN kp_chat_conversations c USING(actor_id,conversation_id)
                LEFT JOIN kp_chat_history_current p USING(actor_id,conversation_id)
                LEFT JOIN kp_semantic_answers a ON a.id=t.answer_id AND a.actor_id=t.actor_id AND a.state='succeeded'
                    AND (CASE WHEN json_valid(a.payload) THEN json_extract(a.payload,'$.question') END)=t.verified_question
                WHERE c.conversation_id IS NULL AND p.conversation_id IS NULL
                    AND length(t.conversation_id) BETWEEN 1 AND 200
                GROUP BY t.actor_id,t.conversation_id
                HAVING COUNT(a.id)>0 AND COUNT(*)=SUM(CASE WHEN a.id IS NOT NULL
                    OR (t.harness=1 AND t.answer_id='') THEN 1 ELSE 0 END)''').fetchall()
            candidates.extend((actor,key,'closed',first,last) for actor,key,first,last in orphans)
        for actor_id, key, state, created, updated in candidates:
            first_turn = db.execute('''SELECT question FROM kp_chat_history_turns WHERE actor_id=?
                AND conversation_id=? ORDER BY rowid LIMIT 1''', (actor_id,key)).fetchone()
            title = question_title(first_turn['question']) if first_turn else UNTITLED
            db.execute('''INSERT INTO kp_chat_conversations
                (actor_id,conversation_id,state,version,title,created_at,updated_at,closed_at,legacy)
                VALUES (?,?,?,1,?,?,?,?,1)''', (actor_id,key,state,title,created,updated,updated if state=='closed' else None))

    @staticmethod
    def _row(db, actor_id, key):
        return db.execute('SELECT * FROM kp_chat_conversations WHERE actor_id=? AND conversation_id=?',
                          (actor_id, key)).fetchone()

    @staticmethod
    def _open_count(db, actor_id):
        return db.execute("SELECT COUNT(*) FROM kp_chat_conversations WHERE actor_id=? AND state='open'",
                          (actor_id,)).fetchone()[0]

    @staticmethod
    def _legacy_first_write(db, actor_id, key):
        if db.execute('SELECT 1 FROM kp_chat_conversations WHERE actor_id=? OR conversation_id=? LIMIT 1',
                      (actor_id,key)).fetchone():
            return False
        # Quarantined legacy turns must never become visible by supplying their old ID.
        return not db.execute('SELECT 1 FROM kp_chat_history_turns WHERE conversation_id=? LIMIT 1',
                              (key,)).fetchone()

    def _check_room(self, db, actor_id):
        if os.environ.get('ZHOSS_CHAT_ALLOW_NEW_CONVERSATIONS', '1') == '0':
            raise Problem('新会话和重开暂时暂停，现有历史仍可查看。', 503)
        if self._open_count(db, actor_id) >= OPEN_LIMIT:
            raise Problem('已打开 10 个会话，请先关闭一个。', 409)

    @staticmethod
    def _refresh_default(db, actor_id):
        # This pointer is only the old client's default, never an ownership check.
        db.execute('''DELETE FROM kp_chat_history_current WHERE actor_id=? AND NOT EXISTS (
            SELECT 1 FROM kp_chat_conversations c WHERE c.actor_id=kp_chat_history_current.actor_id
            AND c.conversation_id=kp_chat_history_current.conversation_id AND c.state='open')''', (actor_id,))
        db.execute('''INSERT OR IGNORE INTO kp_chat_history_current(actor_id,conversation_id)
            SELECT actor_id,conversation_id FROM kp_chat_conversations WHERE actor_id=? AND state='open'
            ORDER BY updated_at DESC,conversation_id DESC LIMIT 1''', (actor_id,))

    def _create(self, db, actor_id, key, *, legacy=False):
        self._check_room(db, actor_id)
        now = time.time()
        db.execute('''INSERT INTO kp_chat_conversations
            (actor_id,conversation_id,state,version,title,created_at,updated_at,legacy)
            VALUES (?,?,'open',1,?,?,?,?)''', (actor_id,key,UNTITLED,now,now,int(legacy)))
        self._refresh_default(db, actor_id)
        return self._row(db, actor_id, key)

    def _writable(self, db, actor_id, key, version=None, *, allow_legacy=False):
        row = self._row(db, actor_id, key)
        if row is None and allow_legacy and version is None and self._legacy_first_write(db,actor_id,key):
            row = self._create(db, actor_id, key, legacy=True)
        if row is None:
            raise Problem('会话不存在或无权访问。', 404)
        if row['state'] != 'open' or (version is not None and version != row['version']):
            raise Problem('会话状态已更新，请刷新后重试。', 409)
        return row

    def check_current(self, actor_id, conversation_id):
        with self.store.connect() as db:
            row = self._row(db, actor_id, conversation_id)
            if row is None and self._legacy_first_write(db,actor_id,conversation_id):
                return  # Read-only preflight for a legacy client's first write.
            self._writable(db, actor_id, conversation_id)

    @staticmethod
    def _active(db, actor_id, key):
        return db.execute('''SELECT * FROM kp_chat_turn_claims WHERE actor_id=? AND conversation_id=?
            AND state='active' ''', (actor_id,key)).fetchone()

    def _lease_path(self, owner):
        # The token is local, server-generated metadata. Never interpret it as a path.
        return self.store.home / ('.chat-turn-' + uuid.UUID(hex=owner).hex + '.lock')

    def _lease_alive(self, claim):
        held = self._held.get((claim['actor_id'],claim['conversation_id'],claim['request_id']))
        if held and held[:2] == (os.getpid(),claim['owner']):
            return True
        try:
            if not process_alive(claim['worker_pid']):
                return False
            with self._lease_path(claim['owner']).open('rb+') as lease:
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        except (FileNotFoundError, ProcessLookupError):
            pass
        return False

    def _reconcile(self, db, claim):
        if claim is None or self._lease_alive(claim):
            return claim
        db.execute('''UPDATE kp_chat_turn_claims SET state='interrupted',owner=NULL,worker_pid=NULL,updated_at=?
            WHERE actor_id=? AND conversation_id=? AND request_id=? AND owner=?''',
            (time.time(),claim['actor_id'],claim['conversation_id'],claim['request_id'],claim['owner']))
        self._lease_path(claim['owner']).unlink(missing_ok=True)
        return None

    def claim_turn(self, actor_id, conversation_id, request_id, expected_version=None, *, allow_legacy=False):
        owner = uuid.uuid4().hex
        lease = None
        try:
            with self.store.transaction() as db:
                row = self._writable(db,actor_id,conversation_id,expected_version,allow_legacy=allow_legacy)
                if self._reconcile(db, self._active(db,actor_id,conversation_id)):
                    raise Problem('当前会话已有一轮在处理，请等待结束。', 409)
                if db.execute('''SELECT 1 FROM kp_chat_turn_claims
                        WHERE actor_id=? AND conversation_id=? AND request_id=? AND state='interrupted' ''',
                        (actor_id,conversation_id,request_id)).fetchone():
                    raise Problem('本轮工作进程已中断，结果待核，请查看原会话。', 409)
                # A process-lifetime OS lock survives slow requests and vanishes on a crash.
                # SQLite serializes ownership, quota and closure; it is never locked while streaming.
                fd = os.open(self._lease_path(owner), os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
                lease = os.fdopen(fd, 'rb+')
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                db.execute('''INSERT INTO kp_chat_turn_claims
                    (actor_id,conversation_id,request_id,version,owner,worker_pid,updated_at,state)
                    VALUES (?,?,?,?,?,?,?,'active')''',
                    (actor_id,conversation_id,request_id,row['version'],owner,os.getpid(),time.time()))
            self._held[(actor_id,conversation_id,request_id)] = (os.getpid(),owner,lease)
            return row['version']
        except BaseException:
            if lease is not None:
                lease.close()
                self._lease_path(owner).unlink(missing_ok=True)
            raise

    def release_turn(self, actor_id, conversation_id, request_id):
        held = self._held.pop((actor_id,conversation_id,request_id), None)
        if held is None:
            return
        pid, owner, lease = held
        if pid != os.getpid():
            lease.close()  # A forked process cannot release its parent's claim.
            return
        try:
            with self.store.transaction() as db:
                db.execute('DELETE FROM kp_chat_turn_claims WHERE actor_id=? AND conversation_id=? AND owner=?',
                           (actor_id,conversation_id,owner))
        finally:
            # A failed database release becomes recoverable as interrupted, even if
            # SQLite failed before opening the transaction.
            lease.close()
            self._lease_path(owner).unlink(missing_ok=True)

    def _require_idle(self, db, actor_id, key):
        if self._reconcile(db, self._active(db,actor_id,key)):
            raise Problem('会话正在处理回答，请等待结束后关闭。', 409)
        running = db.execute('''SELECT 1 FROM kp_metric_approvals a JOIN kp_metric_runs r
            ON r.id=a.run_id AND r.approval_id=a.id AND r.actor_id=a.actor_id
            WHERE a.actor_id=? AND a.conversation_id=? AND a.consumed IS NOT NULL
            AND r.state IN ('queued','running','cancel_requested') LIMIT 1''', (actor_id,key)).fetchone()
        if running:
            raise Problem('会话有正在处理的查询，请等待结束后关闭。', 409)

    def _public(self, db, row):
        actor_id, key = row['actor_id'], row['conversation_id']
        claim = self._active(db, actor_id, key)
        interrupted = db.execute('''SELECT request_id FROM kp_chat_turn_claims WHERE actor_id=?
            AND conversation_id=? AND state='interrupted' ORDER BY updated_at DESC,request_id DESC LIMIT 1''',
            (actor_id,key)).fetchone()
        active_id = None
        interrupted_id = interrupted['request_id'] if interrupted else None
        if claim:
            if self._lease_alive(claim):
                active_id = claim['request_id']
            else:
                interrupted_id = claim['request_id']
        return {**{field:row[field] for field in PUBLIC_FIELDS},
                'active_request_id':active_id, 'interrupted_request_id':interrupted_id}

    def list_conversations(self, actor_id, state, cursor=None):
        if state not in ('open','closed'):
            raise Problem('会话状态仅支持 open 或 closed。', 400)
        order = 'updated_at' if state == 'open' else 'closed_at'
        sql = 'SELECT * FROM kp_chat_conversations WHERE actor_id=? AND state=?'
        args = [actor_id,state]
        if cursor is not None:
            sql += f' AND ({order},conversation_id)<(?,?)'
            args.extend(_position(cursor, actor_id, state))
        with self.store.connect() as db:
            db.execute('BEGIN')
            rows = db.execute(sql + f' ORDER BY {order} DESC,conversation_id DESC LIMIT ?',
                              [*args, PAGE_SIZE + 1]).fetchall()
            next_cursor = None
            if len(rows) > PAGE_SIZE:
                last = rows[PAGE_SIZE - 1]
                position = [actor_id,state,last[order],last['conversation_id']]
                next_cursor = base64.urlsafe_b64encode(json.dumps(position).encode()).decode()
            return {'items':[self._public(db, row) for row in rows[:PAGE_SIZE]],
                    'open_count':self._open_count(db, actor_id), 'limit':OPEN_LIMIT, 'next_cursor':next_cursor}

    def _transition(self, db, row, state, expected_version):
        version = row['version']
        if row['state'] == state and expected_version in (version, version - 1):
            return row
        if expected_version != version:
            raise Problem('会话状态已更新，请刷新后重试。', 409)
        actor_id, key = row['actor_id'], row['conversation_id']
        if state == 'open':
            self._check_room(db, actor_id)
        else:
            self._require_idle(db, actor_id, key)
        now = time.time()
        db.execute('''UPDATE kp_chat_conversations SET state=?, version=version+1, updated_at=?, closed_at=?
            WHERE actor_id=? AND conversation_id=?''', (state,now,now if state=='closed' else None,actor_id,key))
        self._refresh_default(db, actor_id)
        return self._row(db, actor_id, key)

    def operate(self, actor_id, operation_id, action, key=None, expected_version=None):
        signature = json.dumps([action,key,expected_version])
        with self.store.transaction() as db:
            old = db.execute('''SELECT signature,result FROM kp_chat_conversation_operations
                WHERE actor_id=? AND operation_id=?''', (actor_id,operation_id)).fetchone()
            if old:
                if old['signature'] != signature:
                    raise Problem('同一操作标识已用于其他会话操作。', 409)
                return json.loads(old['result'])
            if action == 'create':
                row = self._create(db, actor_id, str(uuid.uuid4()))
            else:
                row = self._row(db, actor_id, key)
                if row is None:
                    raise Problem('会话不存在或无权访问。', 404)
                row = self._transition(db, row, 'closed' if action == 'close' else 'open', expected_version)
            result = {**self._public(db, row), 'open_count':self._open_count(db, actor_id), 'limit':OPEN_LIMIT}
            db.execute('INSERT INTO kp_chat_conversation_operations VALUES (?,?,?,?)',
                       (actor_id,operation_id,signature,json.dumps(result,ensure_ascii=False)))
        return result


def install_conversation_routes(app, history, cookie_actor):
    router = APIRouter(prefix='/api/chat/conversations', route_class=DirectoryRoute)

    @router.get('')
    def conversations(request: Request, state: str = 'open', cursor: str | None = None):
        return no_store(history.list_conversations(cookie_actor(request)['id'], state, cursor))

    @router.post('')
    def create(body: Operation, request: Request):
        return no_store(history.operate(cookie_actor(request)['id'], body.operation_id, 'create'))

    @router.get('/{key}')
    def detail(key: str, request: Request):
        actor = cookie_actor(request)
        return no_store(history.detail(actor, token_digest(request.cookies['zhoss_session']), key))

    @router.post('/{key}/close')
    def close(key: str, body: Transition, request: Request):
        return no_store(history.operate(cookie_actor(request)['id'], body.operation_id, 'close', key, body.expected_version))

    @router.post('/{key}/reopen')
    def reopen(key: str, body: Transition, request: Request):
        return no_store(history.operate(cookie_actor(request)['id'], body.operation_id, 'reopen', key, body.expected_version))

    app.include_router(router)
