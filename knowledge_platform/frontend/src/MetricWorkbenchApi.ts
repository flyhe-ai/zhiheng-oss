import {useCallback, useEffect, useMemo, useRef, useState} from 'react';

class WorkbenchError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(url: string, options: RequestInit): Promise<T> {
  const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store', ...options});
  if (response.ok) return response.json();
  const fallback = [401, 403, 404].includes(response.status) ? '该记录当前不可见，请核对登录状态或访问权限。'
    : '请求失败（HTTP ' + response.status + '）。';
  const error = await response.json().catch(() => null);
  const detail = error?.detail;
  const message = typeof detail === 'string' ? detail
    : Array.isArray(detail) ? detail.map(issue => issue?.msg).filter(Boolean).join('；') : detail?.message;
  throw new WorkbenchError(response.status, message || fallback);
}

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

type ReadState<T> = {key: object; data: T | null; error: string};
export function useWorkbenchRead<T>(url: string | null, revision = 0) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<ReadState<T> | null>(null);
  const key = useMemo(() => ({url, revision, attempt}), [url, revision, attempt]);
  const retry = useCallback(() => setAttempt(previous => previous + 1), []);
  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    void request<T>(url, {signal: controller.signal}).then(data => {
      if (!controller.signal.aborted) setResult({key, data, error: ''});
    }).catch(error => {
      if (!controller.signal.aborted) setResult({key, data: null, error: errorText(error)});
    });
    return () => controller.abort();
  }, [url, key]);
  // A changed request (including a retry) must never expose the last identity/version.
  const current = url && result?.key === key ? result : null;
  return {data: current?.data ?? null, error: current?.error || '', loading: !!url && !current, retry};
}

type WriteState = 'idle' | 'sending' | 'uncertain' | 'stale' | 'denied';
export function useWorkbenchWrite<Receipt = unknown>(url: string, onSaved: (receipt: Receipt) => void, onDenied: (message: string) => void) {
  const [state, setState] = useState<WriteState>('idle');
  const [error, setError] = useState('');
  const lock = useRef(false);
  const alive = useRef(true);
  const attempt = useRef<{payload: string; key: string} | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  async function submit(body: Record<string, unknown>) {
    if (lock.current || state === 'stale' || state === 'denied') return;
    const payload = JSON.stringify(body);
    if (state === 'uncertain' && attempt.current?.payload !== payload) return;
    lock.current = true;
    setError('');
    setState('sending');
    let receipt: Receipt;
    try {
      if (attempt.current?.payload !== payload) {
        const key = crypto.randomUUID?.() ?? Array.from(crypto.getRandomValues(new Uint8Array(16)),
          byte => byte.toString(16).padStart(2, '0')).join('');
        attempt.current = {payload, key};
      }
      receipt = await request<Receipt>(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...body, idempotency_key: attempt.current.key})});
    } catch (failure) {
      if (!alive.current) return;
      lock.current = false;
      const status = failure instanceof WorkbenchError ? failure.status : 0;
      if ([401, 403, 404].includes(status)) {
        setState('denied');
        setError(errorText(failure));
        onDenied(errorText(failure));
      } else if (status === 409 || status === 412) {
        setState('stale');
        setError(errorText(failure) + ' 请重新读取版本，再确认本次操作。');
      } else if (!status || status >= 500) {
        setState('uncertain');
        setError('尚未取得保存回执。可用原请求重试，也可重新读取记录。' + errorText(failure));
      } else {
        setState('idle');
        setError(errorText(failure));
      }
      return;
    }
    if (alive.current) onSaved(receipt);
  }
  return {state, error, submit};
}
export type WorkbenchWrite = ReturnType<typeof useWorkbenchWrite>;
