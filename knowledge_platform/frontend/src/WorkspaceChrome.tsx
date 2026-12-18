import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Avatar, Button, Checkbox, Form, Input, Tooltip } from 'antd';
import {
  ApartmentOutlined, ArrowRightOutlined, AuditOutlined, BookOutlined, CloseOutlined,
  DatabaseOutlined, DownOutlined, HistoryOutlined, LogoutOutlined,
  MenuOutlined, MessageOutlined, PlusOutlined, ReloadOutlined, SettingOutlined,
} from '@ant-design/icons';
import { useWorkspaceAppearance } from './WorkspaceAppearance';
import {useBusinessChat} from './BusinessChatProvider';
import type {Conversation} from './chatConversations';

export const workspaceTools = [
  { key: 'semantic', title: '指标工作台', icon: <DatabaseOutlined /> },
  { key: 'ec_graph', title: '本体建模与治理', icon: <ApartmentOutlined /> },
  { key: 'knowledge', title: '文档知识', icon: <BookOutlined /> },
  { key: 'metrics', title: '历史指标', icon: <HistoryOutlined /> },
  { key: 'changes', title: '变更中心', icon: <AuditOutlined /> },
  { key: 'settings', title: '设置', icon: <SettingOutlined /> },
] as const;

export type ToolPage = (typeof workspaceTools)[number]['key'];
export type WorkspacePage = ToolPage | 'chat' | 'ec_catalog' | 'ec_query' | 'ec_evaluation' | 'home' | 'query' | 'ontology';

const extraTitles: Partial<Record<WorkspacePage, string>> = {
  chat: '问业务', ec_catalog: '来源指标目录', home: '我的工作', query: '指标查询', ontology: '关系图谱',
  ec_evaluation: '文档本体质量评测', ec_query: '指标试算',
};
const roles: Record<string, string> = {
  admin: '本机管理员', reviewer: '业务审核人', reader: '只读成员', agent: '维护 Agent',
};

function Brand() {
  return <div className="brand">
    <span className="brand-mark" aria-hidden="true">知</span>
    <div className="brand-title">知衡<small>知识与语义工作台</small></div>
  </div>;
}

function AppearanceSwitch() {
  const { mode, setMode, motion, setMotion } = useWorkspaceAppearance();
  return <div role="group" aria-label="外观" className="appearance-switch">
    <button type="button" aria-pressed={!motion && mode === 'light'} onClick={() => setMode('light')}>白色</button>
    <button type="button" aria-pressed={!motion && mode === 'dark'} onClick={() => setMode('dark')}>黑色</button>
    <button type="button" className="workspace-skin-switch" onClick={() => setMotion(!motion)}>
      {motion ? '恢复原界面' : '试用新外观'}
    </button>
  </div>;
}

function LocalStatus() {
  return <span className="top-mode"><i aria-hidden="true" />本地运行</span>;
}

interface FrameProps {
  page: WorkspacePage;
  username: string;
  role: string;
  refreshing: boolean;
  navOpen: boolean;
  onNavChange: (open: boolean) => void;
  onChat: () => void;
  onTool: (page: ToolPage) => void;
  onRefresh: () => void;
  onLogout: (endSession:()=>void) => void;
  children: ReactNode;
}

export function WorkspaceFrame(props: FrameProps) {
  const { page, navOpen, onNavChange } = props;
  const {workspace,state,endSession} = useBusinessChat();
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width: 740px)').matches);
  const opener = useRef<HTMLButtonElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const navigation = useRef<HTMLElement>(null);
  const drawerOpen = compact && navOpen;
  const pageTitle = workspaceTools.find(link => link.key === page)?.title ?? extraTitles[page];
  const conversationTitle = page === 'chat' && state.open.find(row=>row.conversation_id === state.selected)?.title;
  const newChat = async () => {
    const row = await workspace.create();
    if (row && workspace.getSnapshot().selected === row.conversation_id) props.onChat();
  };
  const closeChat = async (id:string) => {
    const focused = document.activeElement;
    if (!await workspace.close(id)) return;
    requestAnimationFrame(()=>{
      if (focused?.isConnected || document.activeElement !== document.body) return;
      const next = navigation.current?.querySelector<HTMLButtonElement>('.conversation-choice[aria-current="true"]');
      (next || navigation.current?.querySelector<HTMLButtonElement>('.new-conversation'))?.focus();
    });
  };
  function conversationRow(row:Conversation) {
    const id = row.conversation_id, open = row.state === 'open';
    const date = new Date(row.updated_at * 1000);
    const time = Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
    const current = open && page === 'chat' && state.selected === id;
    const processing = open && workspace.isBusy(id);
    return <li key={id} data-conversation-id={id} className={'conversation-row'+(current?' selected':'')}>
      <button type="button" className="conversation-choice" aria-current={current || undefined}
        aria-label={(open ? '切换会话 ' : '重新打开 ')+row.title+' '+time}
        disabled={!open && state.mutating} title={row.title} onClick={async ()=>{
          if (open) {props.onChat(); await workspace.select(id);}
          else {
            const result = await workspace.reopen(id);
            if (result && workspace.getSnapshot().selected === id) props.onChat();
          }
        }}>
        <span className="conversation-title">{row.title}</span>
        <small>{open ? (processing ? '处理中' : time) : '重新打开 · '+time}</small>
      </button>
      {open && <button type="button" className="conversation-close" disabled={state.mutating}
        aria-label={'关闭会话 '+row.title+' '+time} title="关闭会话" onClick={()=>void closeChat(id)}>
        <CloseOutlined aria-hidden="true"/>
      </button>}
    </li>;
  }
  const feedback = state.notice && <div className="conversation-notice" role="status">{state.notice}
    {state.retryOperation && <button type="button" disabled={state.mutating} onClick={()=>void workspace.retryChange()}>重试上次操作</button>}
  </div>;

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 740px)');
    const changed = () => {
      setCompact(mq.matches);
      if (!mq.matches) onNavChange(false);
    };
    mq.addEventListener('change', changed);
    return () => mq.removeEventListener('change', changed);
  }, [onNavChange]);

  useEffect(() => {
    if (!drawerOpen) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onNavChange(false);
        return;
      }
      if (event.key !== 'Tab' || event.ctrlKey || event.metaKey || event.altKey || !navigation.current) return;
      const controls = Array.from(navigation.current.querySelectorAll<HTMLElement>('button:enabled, summary'))
        .filter(el => el.getClientRects().length > 0 && (el.matches('summary') || !el.closest('details:not([open])')));
      const first = controls[0], last = controls.at(-1);
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', onKey);
      opener.current?.focus({ preventScroll: true });
    };
  }, [drawerOpen, onNavChange]);

  return <div className="app-shell">
    <aside ref={navigation} id="workspace-navigation" className={'sidebar' + (drawerOpen ? ' expanded' : '')}
      aria-label="工作空间导航" role={drawerOpen ? 'dialog' : undefined}
      aria-modal={drawerOpen || undefined} inert={compact && !drawerOpen}>
      <div className="sidebar-heading">
        <Brand />
        <button ref={closeButton} type="button" className="close-navigation" aria-label="关闭导航"
          onClick={() => onNavChange(false)}><CloseOutlined /></button>
      </div>
      <Button className="new-conversation" icon={<PlusOutlined aria-hidden="true"/>} aria-label="新会话"
        disabled={!state.ready || state.mutating} onClick={()=>void newChat()}>新会话</Button>
      <nav className="chat-navigation" aria-label="一级导航">
        <button type="button" aria-current={page === 'chat' ? 'page' : undefined}
          className={page === 'chat' ? 'active' : ''} onClick={()=>{if (page !== 'chat') void workspace.refresh(); props.onChat();}}>
          <MessageOutlined aria-hidden="true" /><span>问业务</span>
        </button>
      </nav>
      <section className="conversation-switcher" aria-label="业务会话">
        <div className="conversation-label"><span>已打开</span><span aria-live="polite">{state.open.length}/10</span></div>
        <ul className="conversation-list" aria-label="已打开会话">{state.open.map(conversationRow)}</ul>
        <button type="button" className="conversation-history" aria-expanded={state.closedVisible}
          aria-controls="closed-chats" onClick={()=>void workspace.showClosed(!state.closedVisible)}>
          <HistoryOutlined aria-hidden="true"/>已关闭<DownOutlined aria-hidden="true"/>
        </button>
        <div id="closed-chats" hidden={!state.closedVisible}>
          <ul className="conversation-list" aria-label="已关闭会话">{state.closed.map(conversationRow)}</ul>
          {state.closedLoading && <p className="conversation-empty" role="status">正在读取历史…</p>}
          {!state.closed.length && !state.closedLoading && <p className="conversation-empty">暂无已关闭会话</p>}
          {state.cursor && <button type="button" className="conversation-more" disabled={state.closedLoading}
            onClick={()=>void workspace.readClosed(true)}>加载更多</button>}
        </div>
        {(!compact || drawerOpen) && feedback}
      </section>
      <details className="legacy-nav">
        <summary>工作台<DownOutlined aria-hidden="true" /></summary>
        <nav aria-label="工作台">
          {workspaceTools.map(link => <button key={link.key} type="button" aria-label={link.title}
            aria-current={page === link.key ? 'page' : undefined} className={page === link.key ? 'active' : ''}
            onClick={() => props.onTool(link.key)}>
            {link.icon}<span>{link.title}</span>
          </button>)}
        </nav>
      </details>
      <div className="sidebar-bottom">
        {drawerOpen && <div className="drawer-utilities"><LocalStatus /><AppearanceSwitch /></div>}
        <div className="user-block">
          <Avatar size={34} className="member-avatar">{props.username.slice(0, 1)}</Avatar>
          <span className="member-info"><strong>{props.username}</strong><small>{roles[props.role] || props.role}</small></span>
          <Tooltip title="退出"><Button type="text" shape="circle" aria-label="退出" icon={<LogoutOutlined />} onClick={()=>props.onLogout(endSession)} /></Tooltip>
        </div>
      </div>
    </aside>
    {drawerOpen && <div className="nav-mask" aria-hidden="true" onClick={() => onNavChange(false)} />}
    <div className="workspace-main" inert={drawerOpen}>
      <header className="topbar">
        <div className="workspace-crumb">
          <button ref={opener} type="button" className="mobile-menu" aria-label="打开导航"
            aria-expanded={drawerOpen} aria-controls="workspace-navigation" onClick={() => onNavChange(true)}><MenuOutlined /></button>
          <span className="crumb">工作空间</span><span className="crumb-divider" aria-hidden="true">/</span><b>{pageTitle}</b>
          {conversationTitle && <span className="crumb-conversation" title={conversationTitle}>{conversationTitle}</span>}
        </div>
        <div className="workspace-utilities">
          <LocalStatus />
          <Tooltip title="刷新当前数据"><Button type="text" shape="circle" aria-label="刷新" icon={<ReloadOutlined spin={props.refreshing} />} onClick={()=>{if (page === 'chat') void workspace.refresh(); else props.onRefresh();}} /></Tooltip>
          {!drawerOpen && <AppearanceSwitch />}
        </div>
      </header>
      <main className={'page-content' + (page === 'chat' ? ' chat-page-content' : '')}>{compact && !drawerOpen && feedback}{props.children}</main>
    </div>
  </div>;
}

export interface LoginValues { username: string; password: string; remember: boolean }

export function LoginScreen({ setup, busy, onSubmit }: {
  setup: boolean; busy: boolean; onSubmit: (values: LoginValues) => void;
}) {
  return <div className="auth-page">
    <AppearanceSwitch />
    <section className="auth-story" aria-label="知衡工作台">
      <Brand />
      <div className="auth-illustration" aria-hidden="true">
        <div className="folio folio-back" /><div className="folio folio-middle" />
        <div className="folio folio-front"><span /><i /><b /></div>
      </div>
      <div className="auth-copy"><h1>知识与语义<br />工作台</h1><p>查阅业务口径、核对证据与审核指标。</p></div>
    </section>
    <section className="auth-panel">
      <div className="auth-form">
        <h2>{setup ? '创建你的工作空间' : '欢迎回来'}</h2>
        <p>{setup ? '设置本机管理员账号，开始整理知识和业务指标。' : '登录你的知衡工作空间。'}</p>
        <Form<LoginValues> layout="vertical" initialValues={{ remember: true }} onFinish={onSubmit}>
          <Form.Item name="username" label="用户名" rules={[{ required: true }]}>
            <Input size="large" autoComplete="username" placeholder="你的工作账号" />
          </Form.Item>
          <Form.Item name="password" label="密码" rules={[{ required: true, min: 12, message: '请输入至少 12 个字符' }]}>
            <Input.Password size="large" autoComplete={setup ? 'new-password' : 'current-password'} placeholder="至少 12 个字符" />
          </Form.Item>
          <Form.Item name="remember" valuePropName="checked"><Checkbox>记住本机登录 30 天（不保存密码）</Checkbox></Form.Item>
          <Button type="primary" htmlType="submit" size="large" block loading={busy}>
            {setup ? '创建并进入工作台' : '登录工作台'}<ArrowRightOutlined />
          </Button>
        </Form>
        <small className="auth-note">启用资料自动提取后，会调用已配置的模型。</small>
      </div>
    </section>
  </div>;
}
