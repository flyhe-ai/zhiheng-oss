"""Authenticated Zhiheng-to-LibreChat streaming gateway.

Only fixed server configuration is allowed to select the Saved Agent. Client
payloads never contain provider credentials, Agent IDs, or provider response IDs.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from threading import RLock
from typing import Callable
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .harness_stream import read_turn
from .harness_receipt import ReceiptContinuation, gmv_suggestion, is_date_reply, selected_fact_ids, validate_suggestion
from .chat_history import PILOT_FAILURE_MESSAGES, no_evidence
from .chat_turn_requests import ChatTurnRequests, unconfirmed_turn
from .semantic_registry import digest
from .kb.service import Problem

IDLE_SECONDS = 30 * 60
UPSTREAM_TIMEOUT_SECONDS = 90


def public_grounding(value):
    fields = ("id", "release_id", "generation", "status", "answer", "facts", "citations", "refund_assessment")
    return {key: value[key] for key in fields if key in value}


def followup_topic(question, prior):
    if prior and re.fullmatch(
            r'(?:那|它|这个指标|该指标|具体|请问|请告诉我|请说明|请问一下|再说说|再说明)?[，, ]*(?:来自|来源|对应|依赖|取自|用的|哪张表|哪个字段|口径|怎么关联|依据|证据|为什么这样|如何过滤).{0,60}',
            question) and not any(alias in question.casefold() for alias in ('gmv','退款','订单量','成交额')):
        return prior.split('；追问：', 1)[0][:350] + '；追问：' + question
    return question


class TurnBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: str = Field(min_length=8, max_length=200)
    conversation_version: int | None = Field(default=None, ge=1, strict=True)
    request_id: str = Field(min_length=8, max_length=100)
    question: str = Field(min_length=2, max_length=3000)
    receipt_run_id: str | None = Field(default=None, min_length=8, max_length=100)
    source_request_id: str | None = Field(default=None, min_length=8, max_length=100)

    @model_validator(mode="after")
    def paired_receipt(self):
        if bool(self.receipt_run_id) != bool(self.source_request_id):
            raise ValueError("回执解释需同时提供回执标识与原查数请求标识。")
        return self

    @field_validator("question")
    @classmethod
    def question_has_content(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError("请填写至少 2 个字符的问题。")
        return value


class CancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: str = Field(min_length=8, max_length=200)
    conversation_version: int | None = Field(default=None, ge=1, strict=True)


@dataclass(frozen=True)
class HarnessConfig:
    base_url: str
    agent_id: str
    api_key: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        return cls(
            os.environ.get("ZHOSS_LIBRECHAT_BASE_URL", "").rstrip("/"),
            os.environ.get("ZHOSS_LIBRECHAT_AGENT_ID", ""),
            os.environ.get("ZHOSS_LIBRECHAT_API_KEY", ""),
        )

    def validate(self, *, require_key=True):
        try:
            parsed = urlsplit(self.base_url)
        except ValueError:
            parsed = None
        if (not parsed or parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment
                or not self.agent_id.strip() or (require_key and not self.api_key.strip())):
            raise Problem("后台 Agent 尚未配置，当前不能使用新聊天通道。", 503)


@dataclass
class Turn:
    owner_id: str
    session_hash: str
    conversation_id: str
    request_id: str
    request_hash: str
    conversation_version: int
    previous_response_id: str | None
    created: float
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    events: list[dict] = field(default_factory=list)
    answer: list[str] = field(default_factory=list)
    state: str = "running"
    cancel_requested: bool = False
    cancel_reason: str | None = None
    producer: asyncio.Task | None = None
    pilot: bool = False
    question: str = ""
    topic: str = ""
    previous_answer_id: str | None = None
    previous_suggestion: dict | None = None
    receipt_body: TurnBody | None = None
    receipt: dict | None = None
    release_claim: Callable[[], None] | None = None
    updated: float = field(default_factory=time.monotonic)
    turn_ref: str | None = field(default=None, repr=False)
    key_hash: str | None = field(default=None, repr=False)
    evidence_chain: tuple = ()

    @property
    def conversation_key(self):
        return self.owner_id, self.session_hash, self.conversation_id, self.conversation_version


class LibreChatHarnessGateway:
    def __init__(self, config: HarnessConfig | dict | None = None, transport=None, session_is_valid=None, principals=None):
        self.principals = principals
        if principals is not None and config is None:
            raise ValueError("隔离会话需要显式配置本轮 Saved Agent 地址与标识。")
        self.environment_config = config is None
        self.pilot_authorized = lambda actor_id, session_hash: False
        self.pilot_grounding = lambda output, turn, question: None
        self.history_previous = None
        self.receipts = None
        self.config = HarnessConfig.from_env() if config is None else (
            HarnessConfig(**config) if isinstance(config, dict) else config)
        self.transport = transport
        self.session_is_valid = session_is_valid or (lambda actor_id, session_hash: True)
        # A local HTTP Agent is reached on this host even when the desktop uses
        # an outbound proxy. Preserve proxy and CA settings for remote endpoints.
        try:
            endpoint = urlsplit(self.config.base_url)
            local_http = endpoint.scheme == "http" and endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
        except ValueError:
            local_http = False  # validate() reports the invalid configuration at the request boundary.
        if principals is not None and transport is None and not local_http:
            raise ValueError("隔离会话的 Saved Agent 必须使用本机 HTTP 地址。")
        self.client = httpx.AsyncClient(
            transport=transport,
            trust_env=not local_http,
            timeout=httpx.Timeout(UPSTREAM_TIMEOUT_SECONDS, connect=5, write=10, pool=5),
        )
        self.conversations: dict[tuple, dict] = {}
        self.requests: dict[tuple, Turn] = {}
        self.active: dict[tuple, Turn] = {}
        self._lock = RLock()

    async def aclose(self):
        await self.client.aclose()

    @staticmethod
    def request_hash(body):
        # Lifecycle is checked separately. Preserve hashes of existing P3 receipts.
        value = body.model_dump(exclude_none=True, exclude={"conversation_version"})
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def _owner_key(actor, session_token, conversation_id, version):
        session_hash = hashlib.sha256(session_token.encode()).hexdigest()
        return (actor["id"], session_hash, conversation_id, version), session_hash

    def _prune(self):
        cutoff = time.monotonic() - IDLE_SECONDS
        for key, value in list(self.conversations.items()):
            if value["updated"] < cutoff:
                self.conversations.pop(key, None)
        for key, turn in list(self.requests.items()):
            if turn.state != "running" and turn.updated < cutoff:
                self.requests.pop(key, None)

    @staticmethod
    def replay_grounding(turn, grounding):
        turn.state = "completed"
        turn.events = [
            {"type": "start", "request_id": turn.request_id, "sequence": 0},
            {"type": "delta", "request_id": turn.request_id, "sequence": 1, "text": grounding["answer"]},
            {"type": "completed", "request_id": turn.request_id, "sequence": 2,
             "grounding": grounding, "answer": grounding["answer"]},
        ]
        return turn, True

    def begin(self, actor, session_token, body: TurnBody, version, pilot=False):
        with self._lock:
            self.config.validate(require_key=self.principals is None)
            if not session_token:
                raise Problem("请先登录工作空间。", 401)
            self._prune()
            conversation_key, session_hash = self._owner_key(actor, session_token, body.conversation_id, version)
            request_key = (*conversation_key, body.request_id)
            request_hash = self.request_hash(body)
            previous = self.requests.get(request_key)
            if body.receipt_run_id:
                if previous and previous.request_hash != request_hash:
                    raise Problem("同一请求标识已用于不同内容，请新开一轮。", 409)
                receipt = self.receipts.verify(actor["id"], session_hash, body)
                if conversation_key in self.active:
                    raise Problem("当前对话已有一轮在处理，请等待或停止后再试。", 409)
                self.turn_requests.reserve(actor["id"], body, version, "receipt", request_hash,
                                           session_hash=session_hash)
                ids = self.receipts.claim(actor["id"], session_hash, body, request_hash, receipt)
                turn = Turn(actor["id"], session_hash, body.conversation_id, body.request_id,
                            request_hash, version, receipt["upstream_id"], time.monotonic(),
                            pilot=True, receipt_body=body, receipt=receipt)
                if ids is not None:
                    grounding = self.receipts.grounding(receipt, body.source_request_id, ids)
                    return self.replay_grounding(turn, grounding)
                self.requests[request_key] = turn
                self.active[conversation_key] = turn
                self._emit(turn, "start")
                return turn, False
            if previous:
                if previous.request_hash != request_hash:
                    raise Problem("同一请求标识已用于不同内容，请新开一轮。", 409)
                if previous.state == "running":
                    raise Problem("本轮仍在处理中，请等待或停止后再试。", 409)
                return previous, True
            if conversation_key in self.active:
                raise Problem("当前对话已有一轮在处理，请等待或停止后再试。", 409)
            # The isolated gateway revalidates the whole chain just before dispatch.
            context = self.conversations.get(conversation_key) if self.principals is None else None
            # The remote response map is intentionally volatile. After a page
            # refresh/restart, rebuild only the verified semantic context; never
            # reuse a provider response ID from another session or process.
            persisted = None
            if pilot and self.history_previous:
                persisted = self.history_previous(actor, body.conversation_id, session_hash)
                if persisted and (not context or context.get("answer_id") != persisted.get("answer_id")):
                    context = {"response_id": None, "answer_id": persisted["answer_id"], "topic": persisted["question"]}
            previous_response_id = context["response_id"] if context else None
            now = time.monotonic()
            turn = Turn(actor["id"], session_hash, body.conversation_id, body.request_id,
                        request_hash, version, previous_response_id, now)
            turn.pilot = pilot
            turn.question = body.question
            turn.previous_answer_id = (context or {}).get("answer_id")
            turn.topic = body.question.strip()
            if pilot and persisted and persisted['suggestion'] and is_date_reply(turn.topic):
                turn.previous_suggestion = persisted['suggestion']
                turn.topic = persisted['question'].split('；追问：', 1)[0][:350] + '；追问：' + turn.topic
            elif pilot and context:
                turn.topic = followup_topic(turn.topic, context.get('topic'))
            kind = "p4" if self.principals is not None else "pilot" if pilot else "agent"
            first = self.turn_requests.reserve(actor["id"], body, version, kind,
                                               request_hash, session_hash=session_hash)
            if not first:
                if pilot:
                    return self.restore_pilot_turn(actor, turn)
                raise unconfirmed_turn()
            self.requests[request_key] = turn
            self.active[conversation_key] = turn
            self._emit(turn, "start")
            return turn, False

    def _emit(self, turn: Turn, kind: str, **values):
        with self._lock:
            return self._emit_locked(turn, kind, **values)

    def _emit_locked(self, turn: Turn, kind: str, **values):
        terminal = kind in {"completed", "error", "cancelled"}
        if turn.state != "running":
            return
        if terminal and turn.cancel_requested and kind != "cancelled":
            kind = "cancelled"
            values = {}
        if terminal and turn.pilot and not turn.receipt_body:
            code = values.get("code") if kind == "error" else None
            if kind == "cancelled":
                code = "cancelled" if self.turn_requests.stop_requested(turn) else turn.cancel_reason
                if code == "client_disconnected":
                    kind = "error"
                    values = {"code":code, "message":PILOT_FAILURE_MESSAGES[code]}
            if code in PILOT_FAILURE_MESSAGES:
                self.record_pilot_failure(turn, code)
        turn.updated = time.monotonic()
        event = {"type": kind, "request_id": turn.request_id, "sequence": len(turn.events), **values}
        turn.events.append(event)
        if kind == "delta":
            turn.answer.append(values.get("text", ""))
        if terminal:
            turn.state = kind
            if kind == "completed":
                if not turn.receipt_body and (self.principals is None or turn.evidence_chain):
                    self.conversations[turn.conversation_key] = {
                        "response_id": values["_response_id"], "updated": turn.updated,
                        "answer_id": (values.get("grounding") or {}).get("id"),
                        "topic": turn.topic if values.get("grounding", {}).get("facts") else "",
                    }
                    if self.principals is not None:
                        self.conversations[turn.conversation_key].update(chain=turn.evidence_chain, key_hash=turn.key_hash)
                event["answer"] = "".join(turn.answer)
                event.pop("_response_id", None)
            if self.principals is not None and (kind != "completed" or not turn.evidence_chain):
                self.conversations.pop(turn.conversation_key, None)
            if self.active.get(turn.conversation_key) is turn:
                del self.active[turn.conversation_key]
        turn.queue.put_nowait(event)
        if terminal and turn.release_claim and self.principals is None:
            turn.release_claim()
            turn.release_claim = None

    async def _watch_session(self, turn: Turn):
        while turn.state == "running" and not turn.cancel_requested:
            await asyncio.sleep(0.25)
            if (not self.session_is_valid(turn.owner_id, turn.session_hash)
                    or (turn.pilot and not self.pilot_authorized(turn.owner_id, turn.session_hash))
                    or self.turn_requests.stop_requested(turn)):
                self.cancel_turn(turn)
                return

    def _end_ref(self, turn):
        if turn.turn_ref is not None:
            ref, turn.turn_ref = turn.turn_ref, None
            self.principals.end(ref)

    def _begin_ref(self, turn):
        key, turn.turn_ref = self.principals.begin(turn)
        if (not isinstance(key, str) or not key.strip() or not isinstance(turn.turn_ref, str)
                or not turn.turn_ref or not turn.turn_ref.isprintable() or turn.turn_ref.strip() != turn.turn_ref):
            raise Problem("隔离会话缺少有效的主体绑定。", 403)
        turn.key_hash = hashlib.sha256(key.encode()).hexdigest()
        return key

    def _isolated_dispatch(self, turn):
        actor = self.history.bound_actor(turn.owner_id, turn.session_hash)
        context = self.conversations.get(turn.conversation_key)
        if context:
            try:
                if not self.history.verify_chain(actor, context['chain']):
                    raise Problem("续聊依据已失效。", 409)
            except Problem:
                self.conversations.pop(turn.conversation_key, None)
                context = None
        if context:
            turn.previous_response_id = context['response_id']
            turn.topic = followup_topic(turn.question, context['topic'])
            turn.evidence_chain = context['chain']
        key = self._begin_ref(turn)
        actor = self.history.bound_actor(turn.owner_id, turn.session_hash, turn.turn_ref)
        if context:
            try:
                if context['key_hash'] != turn.key_hash:
                    raise Problem("上游登录已变化。", 409)
                self.history.verify_chain(actor, turn.evidence_chain)
            except Problem:
                # begin() may have registered the exact expanded question. Discard
                # that registration too before starting the new conversation chain.
                self._end_ref(turn)
                self.conversations.pop(turn.conversation_key, None)
                turn.previous_response_id, turn.evidence_chain, turn.topic = None, (), turn.question
                key = self._begin_ref(turn)
                self.history.bound_actor(turn.owner_id, turn.session_hash, turn.turn_ref)
        return key

    def _isolated_grounding(self, output, turn):
        from .harness_grounding import verified_answer
        actor = self.history.bound_actor(turn.owner_id, turn.session_hash, turn.turn_ref)
        self.history.verify_chain(actor, turn.evidence_chain)
        # Only one attested tool result may enter the next remote response chain.
        # A second or unpaired tool could have exposed other evidence to the Agent.
        if self._matches_ref(output, turn.turn_ref):
            value = verified_answer(output, self.ask_tool, self.history.answers(), actor, turn.topic)
            if value is not None:
                turn.evidence_chain += ((value['id'], digest(value)),)
                return public_grounding(value)
        turn.evidence_chain = ()
        return no_evidence()

    @staticmethod
    def _matches_ref(output, turn_ref):
        if not isinstance(output, list) or not all(isinstance(item, dict) for item in output):
            return False
        tools = [item for item in output if item.get('type') not in {'message', 'reasoning'}]
        if len(tools) != 2 or {item.get('type') for item in tools} != {'function_call', 'function_call_output'}:
            return False
        args = next(item.get('arguments') for item in tools if item['type'] == 'function_call')
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return False
        return isinstance(args, dict) and args.get('turn_ref') == turn_ref

    async def produce(self, turn: Turn, question: str):
        watcher = asyncio.create_task(self._watch_session(turn))
        try:
            if turn.cancel_requested or self.turn_requests.stop_requested(turn):
                self._emit(turn, "cancelled")
                return
            if turn.pilot and not self.pilot_authorized(turn.owner_id, turn.session_hash):
                self._emit(turn, "error", code="unauthorized", message="试点权限已失效。")
                return
            payload = {
                "model": self.config.agent_id,
                "input": question.strip(),
                "stream": True,
                "store": True,
                "isTemporary": True,
            }
            if self.principals is not None:
                api_key = self._isolated_dispatch(turn)
                payload['input'] = (f'知衡问业务。仅调用 {self.ask_tool}。把下面 JSON 字符串的值逐字作为 question，'
                                    '把末行 P4_TURN_REF 的值作为独立的 turn_ref 参数，limit 取 1。当前问题：'
                                    + json.dumps(turn.topic, ensure_ascii=False) + '\nP4_TURN_REF=' + turn.turn_ref)
            else:
                api_key = self.config.api_key
            if turn.receipt_body:
                payload["input"] = self.receipts.input(turn.receipt)
                payload["previous_response_id"] = turn.previous_response_id
            elif turn.pilot and self.principals is None:
                # Keep the question bound to this turn; only a matching MCP receipt can be shown.
                payload['input'] = ('知衡问业务。请调用 ask_mcp_zhiheng，并把下面 JSON 字符串的值逐字作为 question。'
                                    'limit 取 1；可按需先查状态。不要用 get_release 读取全库。获得证据后简短回答。当前问题：'
                                    + json.dumps(turn.topic, ensure_ascii=False))
            if not turn.receipt_body and turn.previous_response_id and (
                    self.principals is not None or not turn.pilot or self.context_valid(turn.previous_answer_id, turn.owner_id)):
                payload["previous_response_id"] = turn.previous_response_id
            headers = {"Authorization": "Bearer " + api_key,
                       "Accept": "text/event-stream", "Content-Type": "application/json"}
            endpoint = self.config.base_url + "/api/agents/v1/responses"
            async with self.client.stream("POST", endpoint, json=payload, headers=headers) as response:
                if response.status_code == 429:
                    self._emit(turn, "error", code="upstream_rate_limited",
                               message=PILOT_FAILURE_MESSAGES["upstream_rate_limited"])
                    return
                if response.status_code != 200:
                    self._emit(turn, "error", code="upstream_unavailable",
                               message="后台 Agent 暂不可用，本轮未完成。")
                    return
                async for event in read_turn(response.aiter_lines()):
                    if turn.cancel_requested or (event["type"] != "delta" and self.turn_requests.stop_requested(turn)):
                        self._emit(turn, "cancelled")
                        return
                    if event["type"] == "delta":
                        if not turn.pilot:
                            self._emit(turn, "delta", text=event["text"])
                    elif event["type"] == "completed":
                        if turn.receipt_body:
                            self.complete_receipt(turn, event)
                        elif turn.pilot:
                            if not self.pilot_authorized(turn.owner_id, turn.session_hash):
                                self._emit(turn, "error", code="unauthorized", message="试点权限已失效。")
                                return
                            if self.principals is not None:
                                grounding = self._isolated_grounding(event.get("output"), turn)
                            else:
                                grounding = self.pilot_grounding(event.get("output"), turn, question)
                            if grounding is None:
                                grounding = no_evidence()
                            answer = grounding["answer"]
                            self.save_history(turn, question, grounding, event["upstream_id"])
                            self._emit(turn, "delta", text=answer)
                            self._emit(turn, "completed", _response_id=event["upstream_id"], grounding=grounding)
                        else:
                            self._emit(turn, "completed", _response_id=event["upstream_id"])
                    else:
                        messages = {
                            "upstream_failed": "后台 Agent 未能完成本轮回答。",
                            "upstream_incomplete": PILOT_FAILURE_MESSAGES["upstream_incomplete"],
                            "invalid_upstream_event": "后台 Agent 返回格式异常，本轮未完成。",
                        }
                        code = event.get("code", "upstream_failed")
                        self._emit(turn, "error", code=code,
                                   message=messages.get(code, "后台 Agent 未能完成本轮回答。"))
        except asyncio.CancelledError:
            self._emit(turn, "cancelled")
        except httpx.TimeoutException:
            self._emit(turn, "error", code="upstream_timeout",
                       message="后台 Agent 响应超时，本轮未完成。")
        except httpx.RequestError as exc:
            if turn.pilot and not turn.receipt_body and isinstance(exc, (httpx.ReadError, httpx.RemoteProtocolError)):
                self._emit(turn, "error", code="upstream_incomplete", message=PILOT_FAILURE_MESSAGES["upstream_incomplete"])
            else:
                self._emit(turn, "error", code="upstream_unavailable", message="后台 Agent 暂不可用，本轮未完成。")
        except Problem as exc:
            if self.principals is not None:
                self._emit(turn, "error", code="unauthorized" if exc.status == 403 else "evidence_changed",
                           message="当前授权或回答依据已变化，请重新提问。")
            else:
                self._emit(turn, "error", code="upstream_failed", message="后台 Agent 未能完成本轮回答。")
        except Exception:
            self._emit(turn, "error", code="upstream_failed",
                       message="后台 Agent 未能完成本轮回答。")
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass

    def complete_receipt(self, turn, event):
        ids = None if event.get("tool_observed") else selected_fact_ids(event.get("output"))
        if ids is None:
            self._emit(turn, "error", code="invalid_receipt_agent_output",
                       message="Agent 未返回可核验的回执解释。请查看原查询回执。")
            return
        body = turn.receipt_body
        with self._lock:
            if turn.cancel_requested:
                self._emit(turn, "cancelled")
                return
            try:
                receipt = self.receipts.verify(turn.owner_id, turn.session_hash, body)
                if receipt["binding"] != turn.receipt["binding"]:
                    raise Problem("回执绑定已变化。", 409)
                grounding = self.receipts.grounding(receipt, body.source_request_id, ids)
                self.receipts.complete(body.receipt_run_id, receipt["binding"], ids)
            except Problem:
                self._emit(turn, "error", code="receipt_binding_changed",
                           message="查询回执或访问权限已变化。请查看原查询回执。")
                return
            self._emit(turn, "delta", text=grounding["answer"])
            self._emit(turn, "completed", _response_id=event["upstream_id"], grounding=grounding)

    @staticmethod
    def _frame(event):
        return "data: " + json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n\n"

    def _delivery_event(self, event, turn, *, live):
        if self.principals is None or event['type'] not in {'delta', 'completed'}:
            return event
        try:
            grounding = self.verify_delivery(turn, live=live)
            if event['type'] == 'delta':
                return {**event, 'text':grounding['answer']}
            return {**event, 'grounding':grounding, 'answer':grounding['answer']}
        except Problem:
            # Never drain a buffered delta or terminal grounding after revocation.
            return {'type':'error', 'request_id':turn.request_id, 'sequence':event['sequence'],
                    'code':'authorization_changed', 'message':'当前授权或回答依据已变化，请重新提问。'}
    def verify_delivery(self, turn, *, live):
        try:
            if live and turn.turn_ref is None:
                raise Problem("本轮主体绑定已失效。", 403)
            ref = turn.turn_ref if live else None
            actor = self.history.bound_actor(turn.owner_id, turn.session_hash, ref)
            value = self.history.verify_chain(actor, turn.evidence_chain)
            grounding = public_grounding(value) if value else no_evidence()
            if turn.state == 'completed' and turn.events[-1].get('grounding') != grounding:
                raise Problem("已保存的回答与当前依据不符。", 409)
            if self.history.bound_actor(turn.owner_id, turn.session_hash, ref) != actor:
                raise Problem("本轮主体授权已变化。", 403)
            return grounding
        except Problem:
            with self._lock:
                context = self.conversations.get(turn.conversation_key)
                if context and context['chain'][:len(turn.evidence_chain)] == turn.evidence_chain:
                    self.conversations.pop(turn.conversation_key, None)
            raise

    async def replay(self, events, turn=None):
        for event in events:
            if turn is not None:
                event = self._delivery_event(event, turn, live=False)
            yield self._frame(event)
            if event['type'] == 'error':
                return

    async def stream(self, turn: Turn, question: str):
        turn.producer = asyncio.create_task(self.produce(turn, question))
        # A task cancelled before its coroutine starts never enters produce's
        # exception handler; the SSE reader still needs a terminal event.
        turn.producer.add_done_callback(lambda task: self._emit(turn, "cancelled") if task.cancelled() else None)
        try:
            while True:
                event = await turn.queue.get()
                event = self._delivery_event(event, turn, live=True)
                yield self._frame(event)
                if event["type"] in {"completed", "error", "cancelled"}:
                    break
        except asyncio.CancelledError:
            self.cancel_turn(turn, reason="client_disconnected")
            raise
        finally:
            if turn.producer and not turn.producer.done():
                self.cancel_turn(turn, reason="client_disconnected")
                try:
                    await turn.producer
                except asyncio.CancelledError:
                    pass

    def cancel_turn(self, turn: Turn, *, reason=None):
        with self._lock:
            if turn.state != "running":
                return turn.state
            if not turn.cancel_requested:
                turn.cancel_reason = reason
            turn.cancel_requested = True
            if turn.producer and not turn.producer.done():
                loop = turn.producer.get_loop()
                loop.call_soon_threadsafe(turn.producer.cancel)
            elif turn.producer is None:
                self._emit(turn, "cancelled")
            return "cancellation_requested"

    def cancel(self, actor, session_token, conversation_id, request_id, version):
        if not session_token:
            raise Problem("请先登录工作空间。", 401)
        conversation_key, session_hash = self._owner_key(actor, session_token, conversation_id, version)
        with self._lock:
            turn = self.requests.get((*conversation_key, request_id))
        if not turn:
            if self.turn_requests.request_stop(actor["id"], session_hash, conversation_id, version, request_id):
                return {"state": "cancellation_requested"}
            raise Problem("请求不存在或无权取消。", 404)
        return {"state": self.cancel_turn(turn, reason="cancelled")}

    def cancel_session(self, actor_id, session_token):
        if not session_token:
            return 0
        session_hash = hashlib.sha256(session_token.encode()).hexdigest()
        with self._lock:
            turns = [turn for turn in self.active.values()
                     if turn.owner_id == actor_id and turn.session_hash == session_hash]
        for turn in turns:
            self.cancel_turn(turn)
        return len(turns)


def install_harness_gateway(app, user, store, config=None, transport=None, principals=None):
    def session_is_valid(actor_id, session_hash):
        return bool(store.one("SELECT 1 FROM sessions WHERE token_hash=? AND user_id=? AND expires>?",
                              (session_hash, actor_id, time.time())))

    from .chat_history import install_chat_history
    history = install_chat_history(app, user, store, principals)
    app.state.metric_queries.chat_history = history
    history.restore_chat_run = app.state.metric_queries.restore_chat_run
    gateway = LibreChatHarnessGateway(config, transport, session_is_valid, principals)
    gateway.history = history
    gateway.ask_tool = 'ask_mcp_zhiheng'
    gateway.record_pilot_failure = history.record_pilot_failure
    app.state.harness_gateway = gateway
    gateway.turn_requests = app.state.chat_turn_requests = ChatTurnRequests(store)

    def pilot_authorized(actor_id, session_hash):
        if principals is not None:
            try:
                return session_is_valid(actor_id, session_hash) and principals.authorized(actor_id, session_hash)
            except Exception:
                return False
        if os.environ.get("ZHOSS_LIBRECHAT_BUSINESS_PILOT") != "1":
            return False
        try:
            if float(os.environ.get("ZHOSS_LIBRECHAT_KEY_EXPIRES", "inf")) <= time.time():
                return False
        except ValueError:
            return False
        if not session_is_valid(actor_id, session_hash):
            return False
        token_id = os.environ.get("ZHOSS_LIBRECHAT_MCP_TOKEN_ID", "")
        if not token_id:
            return False
        try:
            actor = app.state.semantic_access.actor_for_token(token_id)
            return (actor["id"] == actor_id and actor["role"] == "admin"
                    and "team" in actor["groups"] and actor["scopes"] == ["semantic:read"]
                    and actor["policy"] is None)
        except (Problem, ValueError, TypeError, KeyError):
            return False

    gateway.pilot_authorized = pilot_authorized
    gateway.receipts = ReceiptContinuation(store, app.state.metric_queries, history, pilot_authorized)
    if principals is None:
        app.state.metric_queries.harness_approval_source = gateway.receipts.approval_source
        history.restore_harness_receipt = gateway.receipts.restore
        history.validate_harness_suggestion = lambda suggestion, value, actor: validate_suggestion(
            app.state.metric_queries, suggestion, value, actor)

    def pilot_grounding(output, turn, question):
        from .harness_grounding import verified_answer
        try:
            actor = app.state.semantic_access.actor_for_token(os.environ.get("ZHOSS_LIBRECHAT_MCP_TOKEN_ID", ""))
            if actor["id"] != turn.owner_id:
                return None
            value = verified_answer(output, os.environ.get("ZHOSS_LIBRECHAT_MCP_ASK_TOOL_NAME", ""), app.state.semantic_answers, actor, turn.topic)
            if value is None:
                return None
            grounding = public_grounding(value)
            # The MCP credential verifies the answer but intentionally has no metric
            # preview scope. Rebuild the suggestion using the same owner's cookie scope.
            if (question == turn.topic or turn.previous_suggestion) and value.get("intent") == "data":
                cookie_actor = app.state.metric_queries.actor({"id": turn.owner_id, "credential_kind": "cookie"})
                suggestion = gmv_suggestion(
                    app.state.semantic_answers, value, cookie_actor, prior=turn.previous_suggestion,
                    date_reply=question if turn.previous_suggestion else None)
                if suggestion is not None:
                    grounding["query_suggestion"] = suggestion
            return grounding
        except Exception:
            return None

    def context_valid(answer_id, owner_id):
        if not answer_id:
            return False
        actor=app.state.semantic_access.actor_for_token(os.environ.get('ZHOSS_LIBRECHAT_MCP_TOKEN_ID',''))
        if actor['id']!=owner_id:
            raise Problem('试点权限已失效。',403)
        app.state.semantic_answers.get(answer_id,actor)  # release, sources and ACL must still match
        return True

    def save_history(turn, question, grounding, upstream_id):
        from types import SimpleNamespace
        body=SimpleNamespace(conversation_id=turn.conversation_id,conversation_version=turn.conversation_version,request_id=turn.request_id,
                             question=question,answer_id=grounding.get('id') or '')
        if principals is not None:
            actor = history.bound_actor(turn.owner_id, turn.session_hash, turn.turn_ref)
            history.verify_chain(actor, turn.evidence_chain)
            # Audit may correlate a completed no-evidence response. Only the
            # separately attested in-memory chain is eligible for continuation.
            history.append(actor, body, verified_question=turn.topic, harness=True,
                           source=(turn.session_hash, upstream_id, None),
                           chain=turn.evidence_chain)
            return
        actor = app.state.semantic_access.actor_for_token(os.environ.get("ZHOSS_LIBRECHAT_MCP_TOKEN_ID", ""))
        if actor["id"] != turn.owner_id or not pilot_authorized(turn.owner_id, turn.session_hash):
            raise Problem("试点权限已失效。", 403)
        suggestion = grounding.get('query_suggestion')
        source = (turn.session_hash, upstream_id, json.dumps(suggestion)) if suggestion else None
        history.append(actor,body,verified_question=turn.topic,harness=True,source=source)

    gateway.save_history = save_history
    def restore_pilot_turn(actor, turn):
        row = store.one('''SELECT * FROM kp_chat_history_turns
            WHERE actor_id=? AND conversation_id=? AND request_id=? AND harness=1''',
            (actor['id'], turn.conversation_id, turn.request_id))
        if not row:
            raise unconfirmed_turn()
        if principals is not None:
            if row['harness_session_hash'] != turn.session_hash or row['p4_evidence_chain'] is None:
                raise unconfirmed_turn()
            actor = history.bound_actor(turn.owner_id, turn.session_hash)
            try:
                turn.evidence_chain = tuple(json.loads(row['p4_evidence_chain']))
            except (TypeError, ValueError):
                raise unconfirmed_turn() from None
            current = history.verify_chain(actor, turn.evidence_chain)
            if row['answer_id'] and (not current or current['id'] != row['answer_id']):
                raise unconfirmed_turn()
        elif 'p4_evidence_chain' in row and row['p4_evidence_chain'] is not None:
            raise unconfirmed_turn()
        if row['question'] != turn.question:
            raise Problem('本轮问题与已保存的记录不一致。', 409)
        if row['failure_code'] is not None:
            code = row['failure_code']
            if code not in PILOT_FAILURE_MESSAGES or row['harness_session_hash'] != turn.session_hash:
                raise unconfirmed_turn()
            turn.state = "cancelled" if code == "cancelled" else "error"
            terminal = {"type":turn.state, "request_id":turn.request_id, "sequence":1}
            if turn.state == "error":
                terminal.update(code=code, message=PILOT_FAILURE_MESSAGES[code])
            turn.events = [{"type":"start", "request_id":turn.request_id, "sequence":0}, terminal]
            return turn, True
        if not row['answer_id']:
            return gateway.replay_grounding(turn, no_evidence())
        value = app.state.semantic_answers.get(row['answer_id'], actor)
        if value['question'] != row['verified_question']:
            raise Problem('回答证据已失效，请重新提问。', 409)
        grounding = public_grounding(value)
        suggestion = history.source_suggestion(actor['id'], turn) if principals is None else None
        if suggestion:
            grounding['query_suggestion'] = suggestion
        return gateway.replay_grounding(turn, grounding)

    gateway.restore_pilot_turn = restore_pilot_turn
    def history_previous(actor, conversation_id, session_hash):
        current = app.state.semantic_access.actor_for_token(os.environ.get('ZHOSS_LIBRECHAT_MCP_TOKEN_ID', ''))
        if current['id'] != actor['id']:
            raise Problem('试点权限已失效。', 403)
        return history.previous_context(current, conversation_id, session_hash)

    gateway.history_previous = history_previous if principals is None else None
    gateway.context_valid = context_valid
    gateway.pilot_grounding = pilot_grounding

    def allowed_pilot(actor, session_token):
        if actor.get("credential_kind") != "cookie" or not session_token:
            return False
        return pilot_authorized(actor["id"], hashlib.sha256(session_token.encode()).hexdigest())

    @app.get("/api/chat/capabilities")
    async def chat_capabilities(request: Request):
        actor = user(request)
        return {"business_harness": allowed_pilot(actor, request.cookies.get("zhoss_session"))}

    def completed_receipt_replay(actor, session_token, body):
        owner = actor["id"]
        saved = store.one('''SELECT session_hash,request_id,request_hash,binding,selected_ids
            FROM kp_harness_receipt_turns WHERE actor_id=? AND conversation_id=? AND run_id=?
            AND selected_ids IS NOT NULL''', (owner, body.conversation_id, body.receipt_run_id))
        if not saved:
            return None
        session_hash = hashlib.sha256(session_token.encode()).hexdigest()
        request_hash = gateway.request_hash(body)
        if (saved["session_hash"], saved["request_id"], saved["request_hash"]) != (session_hash, body.request_id, request_hash):
            raise Problem("该查询回执已绑定另一解释请求。", 409)
        receipt = gateway.receipts.verify(owner, session_hash, body)
        if saved["binding"] != receipt["binding"]:
            raise Problem("回执绑定已变化。", 409)
        # One read snapshot validates the current lifecycle and any genuine
        # inflight work. Delivering stored selections never occupies the chat.
        row = store.one('''SELECT c.state AS chat_state,c.version AS chat_version,
            COALESCE(r.version,1) AS receipt_version,COALESCE(s.version,1) AS source_version,a.*
            FROM kp_chat_conversations c LEFT JOIN kp_chat_turn_requests r
            ON r.actor_id=c.actor_id AND r.conversation_id=c.conversation_id AND r.request_id=?
            LEFT JOIN kp_chat_turn_requests s
            ON s.actor_id=c.actor_id AND s.conversation_id=c.conversation_id AND s.request_id=?
            LEFT JOIN kp_chat_turn_claims a
            ON a.actor_id=c.actor_id AND a.conversation_id=c.conversation_id AND a.state='active'
            WHERE c.actor_id=? AND c.conversation_id=?''',
            (body.request_id, body.source_request_id, owner, body.conversation_id))
        if not row:
            raise Problem("会话不存在或无权访问。", 404)
        version = row["chat_version"]
        if (row["chat_state"] != "open" or version != row["receipt_version"] or version != row["source_version"]
                or (body.conversation_version is not None and version != body.conversation_version)):
            raise Problem("会话状态已更新，请在会话详情查看原回执。", 409)
        if row["owner"] and history._lease_alive(row):
            raise Problem("当前会话已有一轮在处理，请等待结束。", 409)
        grounding = gateway.receipts.grounding(receipt, body.source_request_id, json.loads(saved["selected_ids"]))
        turn = Turn(owner, session_hash, body.conversation_id, body.request_id, request_hash,
                    version, None, time.monotonic(), pilot=True)
        return gateway.replay_grounding(turn, grounding)[0]

    async def claimed_turn(body: TurnBody, request: Request):
        actor = user(request)
        session_token = request.cookies.get("zhoss_session")
        if actor.get("credential_kind") != "cookie":
            raise Problem("聊天仅接受当前知衡登录会话。", 403)
        pilot = principals is not None or os.environ.get("ZHOSS_LIBRECHAT_BUSINESS_PILOT") == "1"
        if principals is not None and body.receipt_run_id:
            raise Problem("隔离会话仅支持有证据的语义问答。", 403)
        if (pilot or body.receipt_run_id) and not allowed_pilot(actor, session_token):
            raise Problem("当前会话无权使用业务试点。", 403)
        if not pilot and gateway.environment_config and any((gateway.config.base_url, gateway.config.agent_id, gateway.config.api_key)):
            raise Problem("业务试点尚未启用。", 403)
        gateway.config.validate(require_key=principals is None)
        if body.receipt_run_id:
            completed = completed_receipt_replay(actor, session_token, body)
            if completed is not None:
                yield actor, body, pilot, completed, True
                return
        version = history.claim_turn(actor["id"], body.conversation_id, body.request_id, body.conversation_version,
                                     allow_legacy=body.conversation_version is None and not body.receipt_run_id)
        released = False

        def release():
            nonlocal released
            with gateway._lock:
                if not released:
                    history.release_turn(actor["id"], body.conversation_id, body.request_id)
                    released = True

        turn = None
        try:
            turn, replay = gateway.begin(actor, session_token, body, version, pilot=pilot)
            if not replay:
                turn.release_claim = release
            elif body.receipt_run_id:
                # Completion may have committed between the read and claim.
                release()
            yield actor, body, pilot, turn, replay
        finally:
            try:
                if turn is not None and not replay and turn.state == "running":
                    gateway.cancel_turn(turn)
                    if turn.producer is not None:
                        try:
                            await turn.producer
                        except asyncio.CancelledError:
                            pass
            finally:
                try:
                    if principals is not None and turn is not None and not replay:
                        gateway._end_ref(turn)
                finally:
                    release()

    @app.post("/api/chat/turn")
    async def chat_turn(claim=Depends(claimed_turn, scope="request")):
        actor, body, pilot, turn, replay = claim
        if turn.pilot != pilot:
            raise Problem("试点状态已变化，请新开一轮。", 409)
        if replay and principals is not None:
            gateway.verify_delivery(turn, live=False)
        elif replay and pilot and not body.receipt_run_id:
            terminal = turn.events[-1] if turn.events else {}
            grounding = terminal.get("grounding", {})
            if grounding.get("id"):
                try:
                    current = app.state.semantic_answers.get(grounding["id"], actor)
                    if any(current.get(k) != v for k, v in grounding.items() if k != "query_suggestion"):
                        raise ValueError("changed")
                    suggestion = grounding.get("query_suggestion")
                    if suggestion:
                        stored = history.source_suggestion(actor["id"], turn)
                        if stored != suggestion:
                            raise ValueError("changed")
                        validate_suggestion(app.state.metric_queries, suggestion, current, actor)
                except Exception:
                    raise Problem("回答证据已失效，请重新提问。", 409)
        if replay and principals is not None:
            source = gateway.replay(list(turn.events), turn)
        else:
            source = gateway.replay(list(turn.events)) if replay else gateway.stream(turn, body.question)
        return StreamingResponse(source, media_type="text/event-stream", headers={
            "Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no",
        })

    @app.post("/api/chat/turn/{request_id}/cancel")
    async def cancel_chat_turn(request_id: str, body: CancelBody, request: Request):
        actor = user(request)
        if actor.get("credential_kind") != "cookie":
            raise Problem("聊天仅接受当前知衡登录会话。", 403)
        row = store.one("SELECT state,version FROM kp_chat_conversations WHERE actor_id=? AND conversation_id=?",
                        (actor["id"], body.conversation_id))
        if not row:
            raise Problem("请求不存在或无权取消。", 404)
        if row["state"] != "open" or (body.conversation_version is not None and row["version"] != body.conversation_version):
            raise Problem("会话状态已更新，请刷新后重试。", 409)
        return gateway.cancel(actor, request.cookies.get("zhoss_session"), body.conversation_id, request_id, row["version"])

    return gateway
