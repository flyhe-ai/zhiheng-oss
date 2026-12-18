import type {MetricFamilyNode} from './metricCatalogView';

type Json = Record<string, any>;
export type TrialDates = {start:string; end?:string; partition:string};
export type CandidateTrialBinding = {id:string; content_hash:string; standard_id?:string; standard_version?:number};
export type TrialRequest = {metric_id:string; start:string; end:string; partition:string; candidate_binding?:CandidateTrialBinding};
export type TrialPreview = {plan:Json; submission:Json|null};

export async function ecommerceApi(path:string, method='GET', body?:Json) {
  const response=await fetch('/api/ecommerce'+path, {method, credentials:'same-origin',
    headers:body ? {'Content-Type':'application/json'} : undefined, body:body ? JSON.stringify(body) : undefined});
  const result=await response.json();
  if (!response.ok) throw new Error(typeof result.detail==='string' ? result.detail : '参数格式不正确，请检查输入。');
  return result;
}

export function trialRequest(id:string, window:MetricFamilyNode['window'], dates:TrialDates, binding?:CandidateTrialBinding):TrialRequest {
  return {metric_id:id, start:dates.start, end:window==='single_day' ? dates.start : dates.end ?? '', partition:dates.partition,
    ...(binding?{candidate_binding:binding}:{})};
}

export function sameTrialBinding(a?:CandidateTrialBinding,b?:CandidateTrialBinding) {
  return a?.id===b?.id && a?.content_hash===b?.content_hash && a?.standard_id===b?.standard_id && a?.standard_version===b?.standard_version;
}

export function readTrialBinding(params:URLSearchParams):CandidateTrialBinding|undefined|null {
  if (!['candidate_id','candidate_hash','standard_id','standard_version'].some(key=>params.has(key))) return undefined;
  const id=params.get('candidate_id'),hash=params.get('candidate_hash');
  if (!id || !hash || !/^[a-f0-9]{64}$/.test(hash)) return null;
  if (!params.has('standard_id') && !params.has('standard_version')) return {id,content_hash:hash};
  const standard=params.get('standard_id'), version=params.get('standard_version');
  if (!standard || !version || !/^[1-9]\d*$/.test(version) || !Number.isSafeInteger(Number(version))) return null;
  return {id,content_hash:hash,standard_id:standard,standard_version:Number(version)};
}

function sameRequest(expected:TrialRequest, actual?:TrialRequest) {
  return !!actual && expected.metric_id===actual.metric_id && expected.start===actual.start &&
    expected.end===actual.end && expected.partition===actual.partition && sameTrialBinding(expected.candidate_binding,actual.candidate_binding);
}

export function bindTrialPreview(request:TrialRequest, plan:Json, contentHash:string|undefined, hasFamily:boolean):TrialPreview {
  if (plan.metric_id!==request.metric_id || !sameRequest(request,plan.request) || !plan.content_hash ||
      (contentHash && plan.content_hash!==contentHash)) throw new Error('预览返回的指标、日期、快照或版本已变化，请刷新后重新预览。');
  if (!plan.can_trial || !plan.sql) return {plan, submission:null};
  if (!plan.plan_hash && (hasFamily || request.candidate_binding)) throw new Error('预览缺少计划摘要，请刷新后重新预览。');
  const submission:Json={...request, expected_hash:plan.content_hash};
  // The older endpoint rejects unknown fields. Only a hashed preview supports replay with an operation key.
  if (plan.plan_hash) {
    submission.expected_plan_hash=plan.plan_hash;
    submission.idempotency_key=Array.from(crypto.getRandomValues(new Uint8Array(16)), byte=>byte.toString(16).padStart(2,'0')).join('');
  }
  return {plan, submission};
}

export function verifyTrialReceipt(id:string, expectedPlan:Json, receipt:Json) {
  const plan=receipt?.plan;
  if (receipt?.id!==id || !plan || !expectedPlan.content_hash || !expectedPlan.metric_id ||
      expectedPlan.request?.metric_id!==expectedPlan.metric_id || plan.metric_id!==expectedPlan.metric_id ||
      !sameRequest(expectedPlan.request,plan.request) || plan.content_hash!==expectedPlan.content_hash ||
      (expectedPlan.plan_hash && plan.plan_hash!==expectedPlan.plan_hash)) {
    throw new Error('回执与所选试算的指标、日期、快照或版本不一致，请刷新后重查。');
  }
  return receipt;
}

export function displayHour(value:unknown) {
  return value==null ? 'NULL' : String(value).padStart(2,'0');
}

export function trialElapsed(run:Json) {
  const elapsed=run.result?.elapsed_ms ?? run.elapsed_ms ?? (run.started!=null && run.finished!=null ? (run.finished-run.started)*1000 : null);
  if (elapsed==null || !Number.isFinite(elapsed) || elapsed<0) return '—';
  return elapsed<1000 ? `${Math.round(elapsed)} 毫秒` : `${(elapsed/1000).toLocaleString('zh-CN',{maximumFractionDigits:3})} 秒`;
}

export const ecommerceDateTime=(value:number)=>value ? new Date(value*1000).toLocaleString('zh-CN',{hour12:false}) : '—';
