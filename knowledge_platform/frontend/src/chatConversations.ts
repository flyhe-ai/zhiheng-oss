import {businessHarnessAvailable, chatRequestKind, sqlContextId, submitBusinessTurn, submitSqlDraft,
  usesBusinessHarness, restoreBusinessConversation, previewChatQuery, chatQueryApprovalRequest,
  chatExecutionKey, chatQueryRequest, submitQueryReceipt, UnknownChatTurnOutcome} from './chatWorkflow.ts';
import type {ChatMessage} from './chatWorkflow.ts';

type Json = Record<string, any>;
export interface Conversation {
  conversation_id: string;
  title: string;
  state: 'open' | 'closed';
  version: number;
  updated_at: number;
  active_request_id?: string | null;
  interrupted_request_id?: string | null;
}
interface Thread {
  version: number;
  draft: string;
  messages: ChatMessage[];
  history: 'idle' | 'loading' | 'ready' | 'failed';
  historyError: string;
  busy: string;
}
interface Operation {
  action: 'create' | 'close' | 'reopen';
  id: string;
  version?: number;
  key: string;
  fromHome: boolean;
}
interface Submission {
  id: string;
  version: number;
  requestId: string;
  question: string;
  route: 'sql' | 'harness' | 'business';
  previousId: string | null;
}
interface WorkspaceState {
  open: Conversation[];
  closed: Conversation[];
  closedVisible: boolean;
  closedLoading: boolean;
  cursor: string | null;
  ready: boolean;
  listError: string;
  notice: string;
  mutating: boolean;
  changingSelection: boolean;
  retryOperation: boolean;
  selected: string | null;
  threads: Record<string, Thread>;
  homeDraft: string;
  harness: boolean;
}
const base = '/api/chat/conversations';
const quota = '已打开 10 个会话，请先关闭一个。';
const waiting = '当前会话正在处理，请等待结束后再关闭。';
const running = (run: Json) => ['queued','running','cancel_requested'].includes(run.state);
const freshThread = (version: number, draft = ''): Thread => ({
  version, draft, messages: [], history: 'idle', historyError: '', busy: '',
});
const initial = (): WorkspaceState => ({
  open: [], closed: [], closedVisible: false, closedLoading: false, cursor: null,
  ready: false, listError: '', notice: '', mutating: false, changingSelection:false, retryOperation: false,
  selected: null, threads: {}, homeDraft: '', harness: false,
});
class RequestError extends Error {
  status: number;
  constructor(status: number, message: string) { super(message); this.status = status; }
}
function description(error: unknown) {
  return error instanceof Error && error.name !== 'TypeError' ? error.message : '网络连接中断，请重新核对会话。';
}
function metadata(row: Json): Conversation {
  if (!row || typeof row.conversation_id !== 'string' || !row.conversation_id ||
      !Number.isInteger(row.version) || row.version < 1 || !['open','closed'].includes(row.state)) {
    throw new Error('无法核对会话信息，请重新加载。');
  }
  return {
    conversation_id: row.conversation_id, title: row.title || '新会话',
    state: row.state, version: row.version, updated_at: row.updated_at,
    ...(row.active_request_id !== undefined && {active_request_id: row.active_request_id}),
    ...(row.interrupted_request_id !== undefined && {interrupted_request_id: row.interrupted_request_id}),
  };
}
function listItems(raw: Json, state: Conversation['state']) {
  if (!Array.isArray(raw.items) || raw.limit !== 10) throw new Error('无法读取会话列表。');
  const rows = raw.items.map(metadata);
  if (rows.some(row => row.state !== state)) throw new Error('会话列表状态不一致，请重新加载。');
  return rows;
}

// A login owns this instance. Switching the visible conversation never aborts its requests.
export class ConversationWorkspace {
  private state = initial();
  private listeners = new Set<() => void>();
  private lifetime = new AbortController();
  private listRead = 0;
  private latestList: Promise<void> = Promise.resolve();
  private closedRead = 0;
  private detailReads = new Map<string, number>();
  private selectionIntent = 0;
  private wanted: string | null = null;
  private checkingActivity = false;
  private pendingOperation: Operation | null = null;
  private retries = new Map<string, Submission>();
  private leases = new Map<string, symbol>();
  private fetcher: typeof fetch;
  changed: () => void = () => {};

  constructor(fetcher: typeof fetch) {
    this.fetcher = (url, options) => {
      this.lifetime.signal.throwIfAborted();
      return fetcher(url, {...options, signal: this.lifetime.signal});
    };
  }
  getSnapshot = () => this.state;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };
  private update(patch: Partial<WorkspaceState>) {
    if (this.lifetime.signal.aborted) return;
    this.state = {...this.state, ...patch};
    for (const listener of this.listeners) listener();
  }
  dispose() {
    this.lifetime.abort();
    this.state = initial();
    for (const listener of this.listeners) listener();
    this.listeners.clear();
    this.pendingOperation = null;
    this.retries.clear();
    this.leases.clear();
  }
  private request = async (url: string, method = 'GET', body?: Json): Promise<Json> => {
    const response = await this.fetcher(url, {method, cache:'no-store', credentials:'same-origin',
      headers:body ? {'Content-Type':'application/json'} : undefined,
      body:body ? JSON.stringify(body) : undefined});
    if (!response.ok) {
      const data = await response.json().catch(()=>null);
      throw new RequestError(response.status, typeof data?.detail === 'string' ? data.detail : '请求失败，请重新核对会话。');
    }
    return response.json();
  };
  current(): Thread {
    const id = this.state.selected;
    return (id && this.state.threads[id]) || freshThread(0, this.state.homeDraft);
  }
  private meta(id: string) { return this.state.open.find(row => row.conversation_id === id); }
  private patchThread(id: string, patch: Partial<Thread>) {
    const current = this.state.threads[id];
    if (current) this.update({threads: {...this.state.threads, [id]: {...current, ...patch}}});
  }
  setDraft(draft: string) {
    const id = this.state.selected;
    if (id) this.patchThread(id, {draft});
    else this.update({homeDraft:draft});
  }
  isBusy(id: string) {
    const thread = this.state.threads[id];
    return !!(thread?.busy || this.meta(id)?.active_request_id ||
      thread?.messages.some(msg => msg.run && running(msg.run)));
  }
  async start(preferred: string | null) {
    this.wanted = preferred;
    this.update({harness: await businessHarnessAvailable(this.request)});
    await this.readOpen(true);
  }
  async refresh() {
    await Promise.all([this.readOpen(true), this.state.closedVisible && this.readClosed(false)]);
  }
  async checkActivity() {
    if (this.checkingActivity) return;
    const rows = this.state.open.filter(row=>!this.state.threads[row.conversation_id]?.busy && this.isBusy(row.conversation_id));
    if (!rows.length) return;
    this.checkingActivity = true;
    try { await Promise.all(rows.map(row=>this.readDetail(row.conversation_id,false))); }
    finally { this.checkingActivity = false; }
  }
  private readOpen(detail: boolean) {
    this.latestList = this.reconcileOpen(++this.listRead,detail);
    return this.latestList;
  }
  private async reconcileOpen(serial: number, detail: boolean): Promise<void> {
    try {
      const open = listItems(await this.request(base + '?state=open'), 'open');
      if (this.lifetime.signal.aborted) return;
      if (serial !== this.listRead) return this.latestList;
      const before = this.state;
      const threads = {...before.threads};
      for (const row of open) {
        const id = row.conversation_id;
        if (threads[id]?.version !== row.version) threads[id] = freshThread(row.version, threads[id]?.draft);
        else if (row.active_request_id === undefined) row.active_request_id = this.meta(id)?.active_request_id;
      }
      for (const old of before.open) {
        const id = old.conversation_id;
        if (!open.some(row=>row.conversation_id === id)) {
          this.retries.delete(id);
          if (threads[id]?.draft) threads[id] = freshThread(0,threads[id].draft);
          else delete threads[id];
        }
      }
      const wanted = this.wanted;
      const selected = open.some(row=>row.conversation_id===wanted) ? wanted : open[0]?.conversation_id ?? null;
      this.wanted = selected;
      this.update({open, threads, selected, ready:true, listError:''});
      if (selected && (detail || selected !== before.selected || threads[selected].history === 'idle')) {
        await this.readDetail(selected);
      }
    } catch (e) {
      if (serial !== this.listRead) return this.latestList;
      this.update({listError:description(e),ready:false});
    }
  }
  private patchMessage(id: string, messageId: string, patch: Partial<ChatMessage>) {
    const thread = this.state.threads[id];
    if (thread) this.patchThread(id, {messages:thread.messages.map(m => m.id === messageId ? {...m,...patch} : m)});
  }
  private async action(id: string, name: string, work: (current: () => boolean) => Promise<void>, allowRead = false) {
    const meta = this.meta(id), thread = this.state.threads[id];
    if (!this.state.ready || !meta || !thread || thread.history !== 'ready' || thread.busy || (!allowRead && this.isBusy(id))) return;
    const token = Symbol();
    this.leases.set(id,token);
    this.detailReads.set(id,(this.detailReads.get(id) || 0) + 1);
    const current = () => !this.lifetime.signal.aborted && this.leases.get(id) === token && this.meta(id)?.version === meta.version;
    this.patchThread(id,{busy:name});
    try {
      await work(current);
    } finally {
      if (current()) this.patchThread(id,{busy:''});
      if (this.leases.get(id) === token) this.leases.delete(id);
    }
  }
  async send() {
    const before = this.state;
    const question = this.current().draft.trim();
    if (!before.ready || before.changingSelection || question.length < 2) return;
    const meta = before.selected ? this.meta(before.selected) : await this.create();
    if (!meta) return;
    const id = meta.conversation_id;
    const thread = this.state.threads[id];
    if (!thread || thread.history !== 'ready' || this.isBusy(id)) return;
    const previous = thread.messages.at(-1);
    const sql = chatRequestKind(question,previous?.response) === 'sql';
    const turn: Submission = {
      id, version:meta.version, requestId:crypto.randomUUID(), question,
      route:sql ? 'sql' : usesBusinessHarness(this.state.harness,question,previous) ? 'harness' : 'business',
      previousId:sql ? sqlContextId(thread.messages) : previous?.response?.id ?? null,
    };
    if (!before.selected && this.state.homeDraft === before.homeDraft) this.update({homeDraft:''});
    this.patchThread(id,{draft:'',messages:[...thread.messages,{id:turn.requestId, question}]});
    await this.submit(turn);
  }
  private async submit(turn: Submission) {
    const {id,version,requestId,question,previousId,route} = turn;
    await this.action(id,'send',async current => {
      try {
        let response: Json;
        if (route === 'sql') response = await submitSqlDraft(this.request,question,previousId,id,requestId,version);
        else if (route === 'harness') response = await submitBusinessTurn(this.fetcher,id,requestId,question,version);
        else response = await this.request('/api/chat/business-answer','POST',{
          question, previous_id:previousId, conversation_id:id, request_id:requestId, conversation_version:version,
        });
        if (current()) this.patchMessage(id,requestId,{response,harness:route === 'harness',error:undefined});
      } catch (e) {
        if (!current()) return;
        if (e instanceof TypeError || e instanceof SyntaxError || e instanceof UnknownChatTurnOutcome || e instanceof RequestError && e.status >= 500) {
          this.retries.set(id,turn);
        }
        this.patchMessage(id,requestId,{error:description(e)});
      }
    });
    if (this.lifetime.signal.aborted) return;
    this.changed();
    await this.readOpen(false);
  }
  canRetry(id: string, requestId: string) {
    const turn = this.retries.get(id);
    return turn?.requestId === requestId && turn.version === this.meta(id)?.version &&
      this.state.threads[id]?.messages.at(-1)?.id === requestId;
  }
  async retrySend(id: string, requestId: string) {
    const turn = this.retries.get(id);
    if (!turn || !this.canRetry(id,requestId) || this.isBusy(id)) return;
    await this.readDetail(id);
    if (!this.canRetry(id,requestId) || this.isBusy(id) || this.state.threads[id]?.history !== 'ready') return;
    this.retries.delete(id);
    if (this.state.threads[id].messages.find(m=>m.id===requestId)?.response) return;
    this.patchMessage(id,requestId,{error:undefined});
    await this.submit(turn);
  }
  private message(id: string, messageId: string) {
    return this.state.threads[id]?.messages.find(item=>item.id === messageId);
  }
  async preview(id: string, messageId: string) {
    const item = this.message(id,messageId);
    if (!item?.response?.query_suggestion || item.executionStarted) return;
    await this.action(id,'preview-'+messageId,async current=>{
      try {
        const plan = await previewChatQuery(this.request,item.response!.query_suggestion);
        if (current()) this.patchMessage(id,messageId,{plan,error:undefined});
      } catch (e) {
        if (current()) this.patchMessage(id,messageId,{error:description(e)});
      }
    });
  }
  dismiss(id: string, messageId: string) {
    if (!this.isBusy(id) && !this.message(id,messageId)?.executionStarted) {
      this.patchMessage(id,messageId,{plan:undefined,error:undefined});
    }
  }
  private async explain(meta: Conversation, item: ChatMessage, run: Json, current: () => boolean) {
    if (!item.harness || !this.state.harness || run.state !== 'succeeded' || item.receiptSummary || item.receiptError) return;
    try {
      const result = await submitQueryReceipt(this.fetcher,meta.conversation_id,item.id,run.id,meta.version);
      if (current()) this.patchMessage(meta.conversation_id,item.id,{receiptSummary:result.answer});
    } catch (e) {
      if (current()) this.patchMessage(meta.conversation_id,item.id,{receiptError:description(e)});
    }
  }
  async explainReceipt(id: string, messageId: string) {
    const meta = this.meta(id), item = this.message(id,messageId);
    if (meta && item?.run) await this.action(id,'explain-'+messageId,current=>this.explain(meta,item,item.run!,current));
  }
  async execute(id: string, messageId: string) {
    const meta = this.meta(id), item = this.message(id,messageId);
    const request = item?.response?.query_suggestion?.request, plan = item?.plan;
    if (!meta || !item || !request || !plan || item.executionStarted) return;
    await this.action(id,'query-'+messageId, async current => {
      this.patchMessage(id,messageId,{executionStarted:true,error:undefined});
      try {
        const approvalBody = chatQueryApprovalRequest(request,plan,id,meta.version,item);
        const key = await chatExecutionKey(messageId,plan.plan_hash,id);
        if (!current()) return;
        const approval = await this.request('/api/semantic/v1/metrics/approvals','POST',approvalBody);
        if (!current()) return;
        let run = await this.request('/api/semantic/v1/metrics/runs','POST',{
          ...chatQueryRequest(request,plan,key), approval_token:approval.approval_token, conversation_id:id,
        });
        if (!current()) return;
        this.patchMessage(id,messageId,{run});
        for (let i=0; i<120 && running(run); i++) {
          await new Promise(resolve=>setTimeout(resolve,750));
          if (!current()) return;
          run = await this.request('/api/semantic/v1/metrics/runs/'+encodeURIComponent(run.id));
          if (!current()) return;
          this.patchMessage(id,messageId,{run});
        }
        if (running(run)) this.patchMessage(id,messageId,{error:'查询仍在执行，可刷新原回执查看状态。'});
        else await this.explain(meta,item,run,current);
      } catch (e) {
        if (current()) this.patchMessage(id,messageId,{error:description(e)+' 请先核对原执行回执。'});
      }
    });
    if (!this.lifetime.signal.aborted) this.changed();
  }
  async refreshReceipt(id: string, messageId: string) {
    const item = this.message(id,messageId);
    if (!item?.run) return;
    await this.action(id,'receipt-'+messageId,async current=>{
      try {
        const run = await this.request('/api/semantic/v1/metrics/runs/'+encodeURIComponent(item.run!.id));
        if (current()) this.patchMessage(id,messageId,{run,error:undefined});
      } catch (e) {
        if (current()) this.patchMessage(id,messageId,{error:description(e)});
      }
    },true);
    await this.readDetail(id);
  }
  async select(id: string) {
    if (!this.meta(id)) return;
    ++this.selectionIntent;
    this.wanted = id;
    this.update({selected:id, notice:'', changingSelection:false});
    await this.readDetail(id);
  }
  async readDetail(id: string, indicateLoading = true) {
    const meta = this.meta(id), thread = this.state.threads[id];
    if (!meta || !thread || thread.busy) return;
    const serial = (this.detailReads.get(id) || 0) + 1;
    this.detailReads.set(id, serial);
    if (indicateLoading) this.patchThread(id, {history:'loading', historyError:''});
    const current = () => !this.lifetime.signal.aborted && this.detailReads.get(id) === serial &&
      this.meta(id)?.version === meta.version && !this.state.threads[id]?.busy;
    try {
      const raw = await this.request(base + '/' + encodeURIComponent(id));
      if (!current()) return;
      const row = metadata(raw);
      if (row.conversation_id !== id) throw new Error('返回的历史与当前会话不符。');
      if (row.state !== 'open' || row.version !== meta.version) {
        await this.readOpen(true);
        return;
      }
      const saved = restoreBusinessConversation(raw);
      if (!saved) throw new Error('会话历史缺少标识。');
      const local = this.state.threads[id].messages;
      const messages = saved.messages.map(message => {
        const old = local.find(item=>item.id===message.id);
        if (message.response && old?.response?.id && message.response.id === old.response.id && !message.run && !old.run &&
            JSON.stringify(message.response.query_suggestion) === JSON.stringify(old.response.query_suggestion)) {
          return {...message, plan:old.plan, executionStarted:old.executionStarted, error:old.error};
        }
        return message;
      });
      for (const old of local) {
        if (old.error && !old.response && !messages.some(m=>m.id===old.id)) messages.push(old);
      }
      this.update({open:this.state.open.map(item=>item.conversation_id === id ? row : item)});
      this.patchThread(id, {history:'ready', historyError:'', messages});
    } catch (e) {
      if (current()) this.patchThread(id, {history:'failed', historyError:description(e), messages:[]});
    }
  }
  async showClosed(visible: boolean) {
    this.update({closedVisible:visible});
    if (visible) await this.readClosed(false);
  }
  async readClosed(more: boolean) {
    const cursor = more ? this.state.cursor : null;
    if (more && (this.state.closedLoading || !cursor)) return;
    const serial = ++this.closedRead;
    this.update({closedLoading:true});
    try {
      const result = await this.request(base + '?state=closed' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''));
      if (serial !== this.closedRead) return;
      const rows = listItems(result,'closed');
      const merged = new Map((more ? this.state.closed : []).map(row=>[row.conversation_id,row]));
      for (const row of rows) merged.set(row.conversation_id,row);
      this.update({closed:[...merged.values()], cursor:result.next_cursor || null});
    } catch (e) {
      if (serial === this.closedRead) this.update({notice:description(e)});
    } finally {
      if (serial === this.closedRead) this.update({closedLoading:false});
    }
  }
  create() { return this.change('create',''); }
  close(id: string) { return this.change('close',id); }
  reopen(id: string) { return this.change('reopen',id); }
  retryChange() {
    const op = this.pendingOperation;
    return op ? this.change(op.action,op.id) : Promise.resolve(null);
  }
  private async change(action: Operation['action'], id: string): Promise<Conversation | null> {
    if (!this.state.ready || this.state.mutating) return null;
    let op = this.pendingOperation;
    if (op && (op.action !== action || op.id !== id)) {
      this.update({notice:'上次操作结果尚未确认，请先重试上次操作。'});
      return null;
    }
    if (!op) {
      if (action !== 'close' && this.state.open.length >= 10) { this.update({notice:quota}); return null; }
      if (action === 'close' && this.isBusy(id)) { this.update({notice:waiting}); return null; }
      const list = action === 'close' ? this.state.open : this.state.closed;
      const version = list.find(row=>row.conversation_id === id)?.version;
      if (action !== 'create' && !version) return null;
      op = {action, id, version, key:crypto.randomUUID(), fromHome: action === 'create' && !this.state.selected};
      this.pendingOperation = op;
    }
    const intent = this.selectionIntent;
    this.update({mutating:true, notice:'', retryOperation:false, changingSelection:action !== 'close' || id === this.state.selected});
    try {
      const route = action === 'create' ? base : base + '/' + encodeURIComponent(id) + '/' + action;
      const raw = await this.request(route, 'POST', {operation_id:op.key, expected_version:op.version});
      const row = metadata(raw);
      if (this.lifetime.signal.aborted) return null;
      if ((id && row.conversation_id !== id) || row.state !== (action === 'close' ? 'closed' : 'open')) {
        throw new Error('会话操作结果尚未确认。');
      }
      this.pendingOperation = null;
      // The list is authoritative, including when the server replays an old operation.
      if (intent === this.selectionIntent && action !== 'close') this.wanted = row.conversation_id;
      await this.readOpen(true);
      if (op.fromHome && this.meta(row.conversation_id) && this.state.homeDraft && !this.state.threads[row.conversation_id]?.draft) {
        this.patchThread(row.conversation_id,{draft:this.state.homeDraft});
        this.update({homeDraft:''});
      }
      if (this.state.closedVisible) await this.readClosed(false);
      this.changed();
      return this.meta(row.conversation_id) ?? (action === 'close' ? row : null);
    } catch (e) {
      if (e instanceof RequestError && e.status < 500) {
        this.pendingOperation = null;
        await this.refresh();
      }
      this.update({notice:description(e), retryOperation:!!this.pendingOperation});
      return null;
    } finally {
      this.update({mutating:false,changingSelection:false});
    }
  }
}
