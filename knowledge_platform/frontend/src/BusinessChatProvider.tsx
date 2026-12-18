import {createContext, useContext, useEffect, useRef, useState, useSyncExternalStore} from 'react';
import type {ReactNode} from 'react';
import {ConversationWorkspace} from './chatConversations';

const selectionPrefix = 'zhoss.chat.selected.';
const ChatContext = createContext<{workspace:ConversationWorkspace; endSession:()=>void} | null>(null);

export function clearOtherChatSelections(actorId?: string) {
  try {
    for (let i=sessionStorage.length-1; i>=0; i--) {
      const key = sessionStorage.key(i);
      if (key?.startsWith(selectionPrefix) && key !== selectionPrefix+actorId) sessionStorage.removeItem(key);
    }
  } catch { /* The workspace also works without browser storage. */ }
}

export function BusinessChatProvider({actorId, children}: {actorId:string; children:ReactNode}) {
  const [workspace] = useState(()=>new ConversationWorkspace(window.fetch.bind(window)));
  const endSession = useRef<()=>void>(()=>{});
  useEffect(()=>{
    const key = selectionPrefix + actorId;
    let preferred: string | null = null;
    try { preferred = sessionStorage.getItem(key); } catch { /* Tab storage can be unavailable. */ }
    const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('zhoss.chat.'+actorId) : null;
    let disposed = false, initialized = false, checking = false;
    const remember = () => {
      const {ready,selected} = workspace.getSnapshot();
      if (!ready || preferred === selected) return;
      preferred = selected;
      try {
        if (selected) sessionStorage.setItem(key,selected);
        else sessionStorage.removeItem(key);
      } catch { /* The session still works in memory. */ }
    };
    const forget = () => { try { sessionStorage.removeItem(key); } catch { /* Storage is optional. */ } };
    const invalidate = () => { disposed=true; forget(); workspace.dispose(); };
    endSession.current = () => { invalidate(); channel?.postMessage('logout'); };
    const unsubscribe = workspace.subscribe(remember);
    workspace.changed = () => { if (!disposed) channel?.postMessage('refresh'); };
    void workspace.start(preferred).then(()=>{initialized=true;});
    const refreshOnReturn = async () => {
      if (disposed || !initialized || checking || document.hidden) return;
      checking = true;
      try {
        const res = await fetch('/api/status',{cache:'no-store'});
        const status = await res.json();
        if (disposed) return;
        if (res.ok && status.user?.id !== actorId) {
          invalidate(); location.reload(); return;
        }
        await workspace.refresh();
      } catch { /* Reconcile again on the next focus or explicit refresh. */ }
      finally { checking=false; }
    };
    if (channel) channel.onmessage = ({data})=>{
      if (data === 'logout') { invalidate(); location.reload(); }
      else if (data === 'refresh' && initialized) void workspace.refresh();
    };
    const timer = window.setInterval(()=>{
      if (!document.hidden) void workspace.checkActivity();
    }, 2000);
    window.addEventListener('focus',refreshOnReturn);
    window.addEventListener('pageshow',refreshOnReturn);
    document.addEventListener('visibilitychange',refreshOnReturn);
    return () => {
      disposed = true;
      unsubscribe();
      workspace.dispose();
      endSession.current = ()=>{};
      channel?.close();
      window.clearInterval(timer);
      window.removeEventListener('focus',refreshOnReturn);
      window.removeEventListener('pageshow',refreshOnReturn);
      document.removeEventListener('visibilitychange',refreshOnReturn);
    };
  },[actorId,workspace]);
  return <ChatContext.Provider value={{workspace,endSession:()=>endSession.current()}}>{children}</ChatContext.Provider>;
}

export function useBusinessChat() {
  const context = useContext(ChatContext);
  if (!context) throw new Error('问业务需要当前登录工作空间。');
  const {workspace,endSession} = context;
  const state = useSyncExternalStore(workspace.subscribe,workspace.getSnapshot);
  return {workspace,state,endSession};
}
