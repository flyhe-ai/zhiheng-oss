"""Durable request identities shared by all conversation turn routes."""
from .semantic_registry import digest
from .kb.service import Problem


def unconfirmed_turn():
    return Problem('上次请求的结果未确认，请查看会话详情中的已核验记录。', 409)


class ChatTurnRequests:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_chat_turn_requests(
                actor_id TEXT NOT NULL, conversation_id TEXT NOT NULL, request_id TEXT NOT NULL,
                version INTEGER NOT NULL, kind TEXT NOT NULL, request_hash TEXT NOT NULL, session_hash TEXT,
                stop_requested INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(actor_id, conversation_id, request_id))''')

    def reserve(self, actor_id, body, version, kind, request_hash, *, session_hash=None, semantic_key=None):
        """Called while holding the history turn claim. True grants the first dispatch."""
        key = (actor_id, body.conversation_id, body.request_id)
        signature = (version, kind, request_hash, session_hash)
        conflict = '同一轮请求已绑定其他内容、登录会话或会话版本。'
        with self.store.transaction() as db:
            if kind == 'receipt':
                source = db.execute('''SELECT version FROM kp_chat_turn_requests
                    WHERE actor_id=? AND conversation_id=? AND request_id=?''',
                    (actor_id, body.conversation_id, body.source_request_id)).fetchone()
                # Sources migrated from the single-chat implementation belong
                # to the original lifecycle. Their verified receipts remain readable.
                if version != (source['version'] if source else 1):
                    raise Problem('会话已重开，请在原会话详情中查看已核验的查询回执。', 409)
            existing = db.execute('''SELECT version,kind,request_hash,session_hash FROM kp_chat_turn_requests
                WHERE actor_id=? AND conversation_id=? AND request_id=?''', key).fetchone()
            if existing:
                if tuple(existing) != signature:
                    raise Problem(conflict, 409)
                return False

            # Before this journal existed, durable semantic answers and P3 receipts
            # already owned request IDs. Only their original readers may replay them.
            receipt = db.execute('''SELECT run_id FROM kp_harness_receipt_turns
                WHERE actor_id=? AND conversation_id=? AND request_id=?''', key).fetchone()
            history = db.execute('''SELECT answer_id,harness,harness_session_hash FROM kp_chat_history_turns
                WHERE actor_id=? AND conversation_id=? AND request_id=?''', key).fetchone()
            if receipt and (kind != 'receipt' or receipt['run_id'] != body.receipt_run_id or version != 1):
                raise Problem(conflict, 409)
            old_keys = [digest([body.conversation_id, body.request_id, mode]) for mode in ('business', 'sql')]
            semantic = db.execute('''SELECT id,idempotency_key FROM kp_semantic_answers
                WHERE actor_id=? AND idempotency_key IN (?,?)''', (actor_id, *old_keys)).fetchall()
            if semantic:
                if (len(semantic) != 1 or semantic[0]['idempotency_key'] != semantic_key or version != 1
                        or (history and semantic[0]['id'] != history['answer_id'])):
                    raise Problem(conflict, 409)
                # The caller revalidates the answer, question and previous ID.
                # A mismatching first retry must not register its own hash.
                return False
            if history:
                if kind == 'pilot' and version == 1 and history['harness'] and history['harness_session_hash'] == session_hash:
                    return False
                raise unconfirmed_turn()
            db.execute('''INSERT INTO kp_chat_turn_requests
                (actor_id,conversation_id,request_id,version,kind,request_hash,session_hash)
                VALUES (?,?,?,?,?,?,?)''', (*key, *signature))
            return not receipt

    def request_stop(self, actor_id, session_hash, conversation_id, version, request_id):
        # The original HTTP stream may be on a different worker. Only its
        # current, active lease and originating login can receive the signal.
        with self.store.transaction() as db:
            changed = db.execute('''UPDATE kp_chat_turn_requests AS r SET stop_requested=1
                WHERE actor_id=? AND session_hash=? AND conversation_id=? AND version=? AND request_id=?
                AND EXISTS (SELECT 1 FROM kp_chat_turn_claims a JOIN kp_chat_conversations c USING(actor_id,conversation_id)
                    WHERE a.actor_id=r.actor_id AND a.conversation_id=r.conversation_id AND a.request_id=r.request_id
                    AND a.version=r.version AND a.state='active' AND c.version=r.version AND c.state='open')''',
                (actor_id, session_hash, conversation_id, version, request_id))
            return changed.rowcount == 1

    def stop_requested(self, turn):
        return bool(self.store.one('''SELECT 1 FROM kp_chat_turn_requests WHERE actor_id=? AND conversation_id=?
            AND request_id=? AND version=? AND session_hash=? AND stop_requested=1''',
            (turn.owner_id, turn.conversation_id, turn.request_id, turn.conversation_version, turn.session_hash)))
