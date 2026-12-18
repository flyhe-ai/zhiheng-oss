import React, {useState} from 'react';
import type {FormEvent} from 'react';
import {candidatePath, decisionBody, decisionLabels, emptyFilters, initialDraft, kindLabels,
  listPath, specialTopics, workbenchRoot} from './MetricWorkbenchModel';
import type {CandidateDetail, Candidates, Decision, DecisionDraft, DecisionReceipt, Kind, RevisionRef, Standard,
  TopicRef} from './MetricWorkbenchModel';
import {errorText, useWorkbenchRead, useWorkbenchWrite} from './MetricWorkbenchApi';
import {Pager, ReadState, TopicPicker, WriteControls} from './MetricWorkbenchShared';

type FormEvents = {onSaved: () => void; reload: () => void; onDenied: (message: string) => void; cancel: () => void};

export function canAdoptSource(item: CandidateDetail) {
  return !(item.topic_id in specialTopics) && !!item.formula && !!item.evidence
    && (!Array.isArray(item.evidence) || item.evidence.length > 0);
}

function DependencyChoices({standards, selected, onChange}: {
  standards: Standard[]; selected: RevisionRef[]; onChange: (references: RevisionRef[]) => void;
}) {
  const [query, setQuery] = useState('');
  const search = query.trim().toLocaleLowerCase();
  const options = standards.filter(row => [row.name, row.topic_name, row.topic_id, row.id]
    .some(value => value?.toLocaleLowerCase().includes(search)));
  return <fieldset className="mw-choices"><legend>已确认的计算上游（可跨主题）</legend>
    <label>查找上游指标<input type="search" value={query} onChange={event => setQuery(event.target.value)}/></label>
    {options.map(row => <label className="mw-check" key={row.id}>
      <input type="checkbox" checked={selected.some(ref => ref.id === row.id && ref.version === row.version)}
        onChange={event => onChange(event.target.checked
          ? [...selected.filter(ref => ref.id !== row.id), {id: row.id, version: row.version}]
          : selected.filter(ref => ref.id !== row.id))}/>{row.name} · {row.topic_name || row.topic_id} · v{row.version}
    </label>)}
    {!options.length && <p className="mw-muted">没有匹配的上游指标。</p>}
    {selected.length > 0 && <p className="mw-muted">已选 {selected.length} 项</p>}
  </fieldset>;
}

export function DecisionForm({item, initialAction, onSaved, onDenied, reload, cancel}:
  Omit<FormEvents, 'onSaved'> & {item: CandidateDetail; initialAction: Decision | '';
    onSaved: (action: Decision | '', receipt: DecisionReceipt | null) => void}) {
  const [draft, setDraft] = useState<DecisionDraft>(() => ({...initialDraft(item), action: initialAction}));
  const [moveTo, setMoveTo] = useState<'existing' | 'new'>('existing');
  const [topic, setTopic] = useState<TopicRef | null>(null);
  const [validation, setValidation] = useState('');
  const write = useWorkbenchWrite<DecisionReceipt | null>(candidatePath(item.id) + '/decision',
    receipt => onSaved(draft.action, receipt), onDenied);
  const typed = draft.action === 'adopt' && (draft.kind === 'derived' || draft.kind === 'composite');
  const relation = draft.action === 'link' || draft.action === 'view';
  const usesStandards = draft.action === 'adopt' || relation;
  const standards = useWorkbenchRead<{items: Standard[]}>(usesStandards ? workbenchRoot + '/standards' : null);
  const all = standards.data?.items || [];
  const targets = draft.action === 'adopt' ? all.filter(row => row.sources[0]?.id === item.id)
    : all.filter(row => row.topic_id === item.topic_id);
  const eligible = canAdoptSource(item);
  function change<K extends keyof DecisionDraft>(key: K, value: DecisionDraft[K]) {
    setDraft(previous => ({...previous, [key]: value}));
    setValidation('');
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    try {
      const body = decisionBody(item, {...draft, topic_id: moveTo === 'existing' ? topic?.id || '' : '',
        topic_name: moveTo === 'new' ? draft.topic_name : ''});
      void write.submit(body);
    } catch (error) {setValidation(errorText(error));}
  }
  return <form className="mw-form" onSubmit={submit} aria-label="审核来源口径">
    <h3>审核来源口径</h3><p className="mw-muted">审核版本 {item.review_version} · 来源摘要 <code>{item.content_hash}</code></p>
    <fieldset disabled={write.state !== 'idle'}>
      <label>处理方式<select aria-label="处理方式" value={draft.action} required onChange={event => {
        const action = event.target.value as Decision;
        setDraft(previous => ({...previous, action, target: null})); setValidation('');
      }}>
        <option value="">请选择处理方式</option>
        {Object.entries(decisionLabels).map(([key, label]) => <option key={key} value={key}
          disabled={(!eligible && ['adopt', 'link', 'view'].includes(key)) ||
            (key === 'move' && ['archived', 'unidentified'].includes(item.topic_id))}>{label}</option>)}
      </select></label>
      {!eligible && <p className="mw-muted">采纳和关联需要明确的业务主题、已识别度量及来源证据。</p>}
      {usesStandards && (relation || targets.length > 0) && <label>{relation ? '目标指标及版本' : '采纳目标'}
        <select aria-label={relation ? '目标指标及版本' : '采纳目标'} required={relation} value={draft.target?.id || ''} onChange={event => {
          const row = targets.find(item => item.id === event.target.value);
          change('target', row ? {id: row.id, version: row.version} : null);
        }}><option value="">{relation ? '请选择已确认的指标' : '新建独立指标'}</option>
          {targets.map(row => <option key={row.id} value={row.id}>{row.name} · {row.topic_name || row.topic_id} · v{row.version}</option>)}
        </select></label>}
      {draft.action === 'adopt' && <>
        <label>指标名称<input required value={draft.name} onChange={event => change('name', event.target.value)}/></label>
        <label>适用场景<input required value={draft.usage} onChange={event => change('usage', event.target.value)}/></label>
        <label>业务定义<textarea required rows={2} value={draft.definition} onChange={event => change('definition', event.target.value)}/></label>
        <div className="mw-fields"><label>单位<input required value={draft.unit} onChange={event => change('unit', event.target.value)}/></label>
          <label>统计粒度<input required value={draft.grain} onChange={event => change('grain', event.target.value)}/></label>
          <label>指标类型<select aria-label="指标类型" value={draft.kind} onChange={event => change('kind', event.target.value as Kind)}>
            {Object.entries(kindLabels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select></label></div>
        <label>计算公式<textarea rows={2} required={typed} value={draft.formula} onChange={event => change('formula', event.target.value)}/></label>
        {typed && standards.data && <DependencyChoices standards={standards.data.items} selected={draft.dependencies}
          onChange={refs => change('dependencies', refs)}/>}
      </>}
      {relation && <>
        {standards.data && !targets.length && <p className="mw-muted">当前主题没有可关联的已治理指标。</p>}
        <label>适用场景<input value={draft.usage} onChange={event => change('usage', event.target.value)}/></label>
        {draft.action === 'view' && <label>分析维度或时间窗口<input required value={draft.dimension}
          onChange={event => change('dimension', event.target.value)}/></label>}
      </>}
      {usesStandards && <ReadState result={standards} label="已确认指标"/>}
      {draft.action === 'move' && <>
        <label>归组方式<select aria-label="归组方式" value={moveTo} onChange={event => setMoveTo(event.target.value as typeof moveTo)}>
          <option value="existing">移入已有主题</option><option value="new">新建主题并移入</option>
        </select></label>
        {moveTo === 'existing' ? <TopicPicker currentId={item.topic_id} value={topic} onPick={setTopic} allowUngrouped/>
          : <label>新主题名称<input required value={draft.topic_name} onChange={event => change('topic_name', event.target.value)}/></label>}
      </>}
      <label>审核理由<textarea required rows={3} value={draft.reason} onChange={event => change('reason', event.target.value)}
        placeholder="记录支持本次判断的证据、适用范围或待核实之处"/></label>
    </fieldset>
    {validation && <p role="alert">{validation}</p>}
    <WriteControls write={write} label="确认保存结论" refresh={reload} cancel={cancel}/>
  </form>;
}

function SplitItems({topic, selected, onChange}: {
  topic: TopicRef; selected: {id: string; name: string}[]; onChange: (items: {id: string; name: string}[]) => void;
}) {
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState('');
  const result = useWorkbenchRead<Candidates>(listPath(topic.id, {...emptyFilters, q: query}, page));
  return <fieldset className="mw-choices"><legend>移入新主题的来源口径</legend>
    <label>查找要拆分的来源<input type="search" value={query} onChange={event => {setQuery(event.target.value); setPage(1);}}/></label>
    <ReadState result={result} label="拆分候选"/>
    {result.data?.items.map(item => <label key={item.id} className="mw-check"><input type="checkbox"
      checked={selected.some(row => row.id === item.id)} onChange={event => onChange(event.target.checked
        ? [...selected, {id: item.id, name: item.name}] : selected.filter(row => row.id !== item.id))}/>
      {item.name} · {item.source_name}</label>)}
    {result.data && <Pager data={result.data} label="可选来源" onPage={setPage}/>}
    <p className="mw-muted">已选 {selected.length} 条{selected.length > 0 && ' · ' + selected.map(item => item.name).join('、')}</p>
  </fieldset>;
}

export function TopicChangeForm({topic, onSaved, onDenied, reload, cancel}: FormEvents & {topic: TopicRef}) {
  const [action, setAction] = useState(topic.id === 'unassigned' ? 'split' : 'rename');
  const [name, setName] = useState('');
  const [target, setTarget] = useState<TopicRef | null>(null);
  const [selected, setSelected] = useState<{id: string; name: string}[]>([]);
  const [reason, setReason] = useState('');
  const [validation, setValidation] = useState('');
  const write = useWorkbenchWrite(workbenchRoot + '/topics/' + encodeURIComponent(topic.id) + '/changes', onSaved, onDenied);
  function submit(event: FormEvent) {
    event.preventDefault();
    if (topic.revision == null || !reason.trim()) {setValidation('请核对主题版本并填写理由。'); return;}
    const base = {action, expected_revision: topic.revision, reason: reason.trim()};
    if (action === 'merge') {
      if (!target || target.revision == null) {setValidation('请选择有版本的目标主题。'); return;}
      void write.submit({...base, target_id: target.id, target_revision: target.revision});
    } else {
      if (!name.trim() || (action === 'split' && !selected.length)) {setValidation('请填写主题名称，拆分时还须勾选来源。'); return;}
      void write.submit(action === 'rename' ? {...base, name: name.trim()}
        : {...base, topic_name: name.trim(), item_ids: selected.map(row => row.id)});
    }
  }
  return <form className="mw-form" onSubmit={submit} aria-label="管理主题">
    <h3>管理主题 · {topic.name}</h3><p className="mw-muted">主题版本 <code>{topic.revision}</code></p>
    <fieldset disabled={write.state !== 'idle'}>
      <label>主题操作<select aria-label="主题操作" value={action} onChange={event => {setAction(event.target.value); setValidation('');}}>
        {topic.id !== 'unassigned' && <><option value="rename">修改名称</option><option value="merge">合并整个主题</option></>}
        <option value="split">拆分选定来源</option>
      </select></label>
      {action === 'merge' ? <>
        <p>确认后，本主题中的来源将移入所选目标主题。</p>
        <TopicPicker currentId={topic.id} value={target} onPick={setTarget}/>
      </> : <label>新主题名称<input required value={name} onChange={event => setName(event.target.value)}/></label>}
      {action === 'split' && <SplitItems topic={topic} selected={selected} onChange={setSelected}/>}
      <label>主题变更理由<textarea required value={reason} onChange={event => setReason(event.target.value)}/></label>
    </fieldset>
    {validation && <p role="alert">{validation}</p>}
    <WriteControls write={write} label="确认主题变更" refresh={reload} cancel={cancel}/>
  </form>;
}
