export type ChatMode = 'business' | 'knowledge';
type Json = Record<string, any>;
export type ChatMessage={
  id:string,question:string,response?:Json,error?:string,harness?:boolean,
  plan?:Json,run?:Json,executionStarted?:boolean,receiptSummary?:string,receiptError?:string
};
type Request = (path:string,method?:string,body?:Json)=>Promise<Json>;
export function chatInitialPage(hash:string): 'chat'|'semantic' {
  return ['#workbench', '#metric-governance', '#governed-metrics', '#metric-examples', '#metric-sources',
    '#semantic-management', '#ontology-releases', '#sources'].includes(hash.split('?')[0]) ? 'semantic' : 'chat';
}
export async function searchKnowledge(request:Request,question:string) {
  const text=question.trim();
  if(text.length<2||text.length>3000)throw new Error('请填写完整问题，最多 3000 字。');
  return request('/api/knowledge?q='+encodeURIComponent(text),'GET');
}
export async function previewChatQuery(request:Request,suggestion:Json) {
  if(suggestion?.status!=='ready'||!suggestion.request)throw new Error('请先补齐日期、快照和已确认指标。');
  return request('/api/semantic/v1/metrics/preview','POST',suggestion.request);
}
function versionField(version?:number) {
  if(version===undefined)return {};
  if(!Number.isSafeInteger(version)||version<1)throw new Error('会话版本无效，请重新加载会话。');
  return {conversation_version:version};
}
export function chatQueryApprovalRequest(request:Json,plan:Json|null,conversationId:string,version?:number,source?:ChatMessage) {
  if(!plan?.plan_hash||!plan.binding?.release_id||plan.binding.release_id!==request.release_id)
    throw new Error('请重新预览当前版本的查询计划。');
  if(!conversationId||conversationId.length>200)throw new Error('当前对话标识无效，请刷新对话后重试。');
  const origin=source?.id && source.response?.id
    ? (source.harness ? {source_request_id:source.id} : {local_source_request_id:source.id}) : {};
  return {...request,release_id:plan.binding.release_id,plan_hash:plan.plan_hash,conversation_id:conversationId,...versionField(version),...origin};
}
export function chatQueryRequest(request:Json,plan:Json|null,key:string) {
  if(!plan?.plan_hash||!plan.binding?.release_id||plan.binding.release_id!==request.release_id)
    throw new Error('请重新预览当前版本的查询计划。');
  return {...request,release_id:plan.binding.release_id,expected_plan_hash:plan.plan_hash,idempotency_key:key};
}

export async function chatExecutionKey(sourceRequestId:string,planHash:string,conversationId?:string):Promise<string> {
  const parts=conversationId ? [conversationId,sourceRequestId,planHash] : [sourceRequestId,planHash];
  const material=new TextEncoder().encode(JSON.stringify(parts));
  const digest=await crypto.subtle.digest('SHA-256',material);
  return 'chat-'+Array.from(new Uint8Array(digest),byte=>byte.toString(16).padStart(2,'0')).join('');
}
export function chatFactSummary(text:string):string {
  const start=text.indexOf('：{');
  if(start<0)return text;
  const label=text.slice(0,start);
  try {
    const data=JSON.parse(text.slice(start+1));
    const parts=[data.description||data.definition||data.constraint||data.label||label];
    if(data.grain)parts.push('粒度：'+data.grain);
    if(Array.isArray(data.attributes)&&data.attributes.length)parts.push('属性：'+data.attributes.slice(0,6).map((v:Json)=>v.label||v.name||v.field).filter(Boolean).join('、')+(data.attributes.length>6?'等':''));
    if(data.physical_preferred?.table)parts.push('映射：'+data.physical_preferred.table);
    return parts.join(' · ');
  } catch { return label+'：结构化定义，展开原始事实查看。'; }
}
export function chatResultRows(rows:Json[]):Json[] {
  return rows.map(row=>({business_date:row.business_date,...row.dimensions,...row.metrics}));
}

export function submitBusinessTurn(fetcher:typeof fetch,conversationId:string,requestId:string,question:string,version?:number):Promise<Json> {
  return postChatTurn(fetcher,{conversation_id:conversationId,request_id:requestId,question:question.trim(),...versionField(version)});
}

export async function submitQueryReceipt(fetcher:typeof fetch,conversationId:string,sourceRequestId:string,runId:string,version?:number):Promise<Json> {
  const explanation=await postChatTurn(fetcher,{conversation_id:conversationId,request_id:'receipt-'+runId,
    question:'请根据本次 GMV 查询回执说明结果和口径。',receipt_run_id:runId,source_request_id:sourceRequestId,...versionField(version)});
  if(explanation.receipt_run_id!==runId||explanation.source_request_id!==sourceRequestId)
    throw new Error('返回的解读与当前查询回执不匹配。');
  return explanation;
}

type ChatTurnRequest={conversation_id:string,request_id:string,question:string,conversation_version?:number,receipt_run_id?:string,source_request_id?:string};
export class UnknownChatTurnOutcome extends Error {}

async function postChatTurn(fetcher:typeof fetch,body:ChatTurnRequest):Promise<Json> {
  const requestId=body.request_id;
  const response=await fetcher('/api/chat/turn',{method:'POST',headers:{'Content-Type':'application/json','Accept':'text/event-stream'},body:JSON.stringify(body)});
  if(!response.ok){
    const errorBody=await response.json().catch(()=>null);
    const message=typeof errorBody?.detail==='string' ? errorBody.detail : '业务问答暂不可用，请稍后重试。';
    if(response.status>=500)throw new UnknownChatTurnOutcome(message);
    throw new Error(message);
  }
  if(!response.body||!response.headers.get('content-type')?.toLowerCase().includes('text/event-stream'))
    throw new UnknownChatTurnOutcome('业务问答响应格式异常，请核对本轮记录。');
  const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',sequence=0,completed:Json|undefined;
  const invalid=()=>new Error('业务问答响应格式异常，请重试。');
  const process=(block:string)=>{
    const data=block.split(/\r?\n/).filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart());
    if(!data.length)return;
    let frame:Json;try{frame=JSON.parse(data.join('\n'))}catch{throw invalid()}
    if(!frame||completed||frame.request_id!==requestId||frame.sequence!==sequence||((sequence===0)!==(frame.type==='start')))throw invalid();
    sequence++;
    if(frame.type==='start'||frame.type==='delta')return;
    if(frame.type==='error'||frame.type==='cancelled')throw new Error(frame.type==='cancelled'?'本轮问答已取消。':(typeof frame.message==='string'?frame.message:'业务问答未完成。'));
    if(frame.type!=='completed'||typeof frame.answer!=='string'||!frame.grounding||!Array.isArray(frame.grounding.facts)||!Array.isArray(frame.grounding.citations))throw invalid();
    completed={...frame.grounding,answer:frame.answer};
  };
  try{
    while(true){
      const {value,done}=await reader.read();
      buffer+=decoder.decode(value,{stream:!done});
      let match:RegExpExecArray|null;
      while((match=/\r?\n\r?\n/.exec(buffer))){
        process(buffer.slice(0,match.index));
        buffer=buffer.slice(match.index+match[0].length);
      }
      if(buffer.length>2_000_000)throw invalid();
      if(done)break;
    }
    if(buffer.trim()||!completed)throw new UnknownChatTurnOutcome('业务问答未收到完整终态，请核对本轮记录。');
    return completed;
  }catch(error){
    await reader.cancel().catch(()=>{});
    throw error;
  }finally{reader.releaseLock()}
}

export async function businessHarnessAvailable(request:Request):Promise<boolean> {
  try{return (await request('/api/chat/capabilities','GET')).business_harness===true}catch{return false}
}

export function isSqlDraftRequest(text:string,previous:Json|null):boolean {
  const t=text.trim();
  if(/(?:生成|给我|写|预览|展示|查看|看看|看下|提供|输出|给出|显示|出示|发我|给个|要|要看|对应|转成|转为|转成).*?sql|^sql[？?。!！\s]*$|sql\s*(?:怎么写|给我|语句|代码|模板|预览)/i.test(t))return true;
  return !!previous?.sql_preview && dateReply(t);
}
// Only a date-only reply inherits the previous tool. An explicit new question wins.
function dateReply(text:string) {
  return /\d{4}-\d{2}-\d{2}|昨天|今天/.test(text) && !text.replace(/\d{4}-\d{2}-\d{2}|业务日期|业务日|起止|开始|结束|快照|分区|日期|改为|改成|昨天|今天|补充|调整为|那|呢|从|到|至|和|是|为|用|[，,。？?：:\s]/g,'');
}
export function chatRequestKind(text:string,previous:Json|null=null):'sql'|'data'|'business' {
  if(isSqlDraftRequest(text,previous))return 'sql';
  if(previous?.query_suggestion && dateReply(text))return 'data';
  if(/怎么计算|怎么算|如何计算|口径|定义|什么意思|什么关系|哪张表|哪个字段|哪些字段|怎么查|如何查/.test(text) && !/(?:是|有|为)多少|多少钱/.test(text))return 'business';
  if(/多少|几(?:笔|单|个)|趋势|报表|上涨|下降|查(?:一下|一查|一看|询|下|数)|帮我查|统计一下|(?:^|请)统计|^(?:请)?查\s*\S/i.test(text))return 'data';
  if(/\d{4}-\d{2}-\d{2}|昨天|今天/.test(text) && /gmv|成交额|退款金额|订单量|订单数/i.test(text))return 'data';
  return 'business';
}

export function usesBusinessHarness(available:boolean,text:string,previous?:{harness?:boolean,response?:Json}):boolean {
  if(!available)return false;
  const kind=chatRequestKind(text,previous?.response);
  if(kind!=='data')return kind==='business';
  if(dateReply(text)){
    const metrics=previous?.response?.query_suggestion?.request?.metric_ids;
    return previous?.harness===true && Array.isArray(metrics) && metrics.length===1 && metrics[0]==='ec_gmv';
  }
  return /gmv|成交额|商品成交金额|交易总额/i.test(text) && !/退款|订单量|订单数|净成交|净\s*gmv/i.test(text);
}
export function submitSqlDraft(request:Request,text:string,previousId:string|null,conversationId:string,requestId:string,version?:number){
  return request('/api/chat/sql-preview','POST',{question:text,previous_id:previousId,conversation_id:conversationId,request_id:requestId,...versionField(version)});
}
export function restoreBusinessConversation(raw:Json){
  if(!Array.isArray(raw.messages))throw new Error('无法读取业务会话，请重新加载。');
  if(raw.conversation_id===null&&!raw.messages.length)return null;
  if(typeof raw.conversation_id!=='string'||raw.messages.some((m:Json)=>!m||typeof m.id!=='string'||typeof m.question!=='string'||(!m.response&&!m.error)))throw new Error('业务会话记录不完整，请重新加载。');
  const messages=(raw.messages as ChatMessage[]).map(message=>
    message.run ? {...message,plan:message.run.plan,executionStarted:true} : message);
  return {conversationId:raw.conversation_id,messages};
}

export function sqlContextId(messages:{question:string,response?:Json,error?:string}[]):string|null {
  for(let i=messages.length-1;i>=0;i--){
    const {question,response,error}=messages[i];
    if(error||!response?.id)return null;
    // Only skip the exact erroneous legacy reply; never fall back across a
    // different metric, unverified response, or an explicit new constraint.
    if(!response.sql_preview&&/^生成\s*sql[？?。！!\s]*$/i.test(question.trim())&&response.facts?.[0]?.record_id==='action:warehouse_development')continue;
    return response.id;
  }
  return null;
}
