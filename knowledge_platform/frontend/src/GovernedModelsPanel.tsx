import React, { useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  ConfigProvider,
  Descriptions,
  Divider,
  Form,
  Input,
  Modal,
  Radio,
  Row,
  Select,
  Space,
  Spin,
  Table,
  Tag,
} from 'antd';
import {
  buildDefinition,
  candidateForm,
  definitionGaps,
  formValuesFromDefinition,
} from './governedOntologyForm';
import { request } from './GovernanceExtensions';
import RepositoryOntology from './RepositoryOntology';
import {CatalogSourceReview} from './CatalogSourceReview';
import { isApprovedEntityHead, repositoryBindingMatches, revisionEvidenceBlock, runRepositoryDraftAction } from './repositoryOntologyDraft';
import { readLiveSnapshot, revisionLiveLabel, type LiveSnapshot } from './liveRevisionState';
import { EntityReleaseFlow } from './EntityReleaseFlow';
import { SemanticReleaseFlow } from './SemanticReleaseFlow';
import { warehouseActionTemplates } from './warehouseActionTemplates';
import {filterRevisions} from './reviewListFilters';
import './governed-ontology.css';

type Json = Record<string, any>;
const base = '/api/semantic/v1';
const kinds: Json = {
  entity: '业务对象',
  property: '属性',
  identity: '身份',
  relation: '关系',
  lifecycle: '生命周期',
  rule: '业务规则',
  action: '动作',
  metric: '指标',
  dimension: '维度',
};

const definitionLabels: Json = {
  description: '业务说明',
  subject: '所属对象',
  field: '来源字段',
  table: '来源表',
  data_type: '数据类型',
  nullable: '允许为空',
  identity: '身份字段',
  scope: '适用范围',
  source: '起点对象',
  target: '终点对象',
  temporal: '时间适用范围',
  states: '业务状态',
  transitions: '状态变化',
  inputs: '输入',
  outputs: '输出',
  preconditions: '执行前提',
  execution_level: '执行权限',
  constraint: '业务约束',
  unit: '计量单位',
  grain: '统计粒度',
  time: '统计时间',
  null_policy: 'NULL 处理规则',
  actions: '动作定义',
  attribute_groups: '属性分组',
  business_rules_to_review: '待审核业务规则',
  identity_scope: '身份适用范围',
  physical_table: '对应物理表',
  relationship_candidates: '候选关系',
  review_checklist: '审核清单',
  source_table: '来源表',
  identity_note: '身份说明',
  source_file: '来源文件',
  source_branch: '来源分支',
  source_commit: '来源提交',
  source_sha256: '来源文件摘要',
  source_status: '来源状态',
  dt_role: '分区字段含义',
  order_sku_no_role: '订单商品编码用途',
  relationship: '关系名称',
  relation: '关系名称',
  aftersale: '售后属性',
  amounts: '金额属性',
  discounts: '优惠属性',
  fulfillment: '履约属性',
  logistics: '物流属性',
  order_item: '订单商品属性',
  source_keys: '起点关联键',
  target_keys: '终点关联键',
  cardinality: '关系基数',
  state: '核验状态',
  keys: '身份键',
};

function readableValue(key: string, value: any): React.ReactNode {
  if (Array.isArray(value)) {
    if (!value.length) return key === 'actions'
      ? '本修订未内嵌动作定义。'
      : '未填写';
    if (key === 'relationship_candidates') return <ol className="revision-list">{value.map((item, i) => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) return <li key={i}>{readableValue('', item)}</li>;
      const { relation, relationship, source_keys, target_keys, cardinality, state, ...extra } = item;
      return <li key={i}><strong>{relation || relationship || '未登记关系名称'}</strong>
        <dl className="revision-fields">{Object.entries({source_keys, target_keys, cardinality, state, ...extra}).map(([k,v]) =>
          <React.Fragment key={k}><dt>{definitionLabels[k] || k}</dt><dd>{v == null ? '未登记' : readableValue(k,v)}</dd></React.Fragment>)}</dl></li>;
    })}</ol>;
    if (key === 'keys' && value.every(v => v && typeof v.source === 'string' && typeof v.target === 'string'))
      return value.map(v => `${v.source} → ${v.target}`).join('；');
    if (key === 'transitions' && value.every(v => v && typeof v.from === 'string' && typeof v.to === 'string' && typeof v.event === 'string'))
      return value.map(v => `${v.from} → ${v.to}（${v.event}）`).join('；');
    if (['business_rules_to_review','review_checklist','attribute_groups','actions'].includes(key) || value.some(v => v && typeof v === 'object'))
      return <ol className="revision-list">{value.map((v,i) => <li key={i}>{readableValue('',v)}</li>)}</ol>;
    return value.map(v => v == null ? '未填写' : String(v)).join('、');
  }
  if (value && typeof value === 'object')
    return (
      <dl className="revision-fields">
        {Object.entries(value).map(([name, type]) => (
          <React.Fragment key={name}>
            <dt>{definitionLabels[name] || name}</dt>
            <dd>{readableValue(name, type)}</dd>
          </React.Fragment>
        ))}
      </dl>
    );
  if (key === 'nullable') return value ? '是' : '否';
  const labels: Json = {
    one_to_one: '一对一',
    one_to_many: '一对多',
    many_to_one: '多对一',
    many_to_many: '多对多',
    many_to_many_or_allocation: '多对多或分摊（候选）',
    same_snapshot: '同一快照',
    current_version: '当前版本',
    event_time: '事件时间',
    effective_period: '有效时间段',
    read_only: '只读',
    plan_only: '只生成方案',
    external_approval: '需要外部审批',
    preserve: '保留 NULL',
    ignore: '忽略 NULL',
    zero: '按 0 处理',
  };
  if (value == null || value === '') return '未填写';
  if (typeof value === 'boolean') return value ? '是' : '否';
  return Object.prototype.hasOwnProperty.call(labels, value) ? labels[value] : String(value);
}

export function definitionItems(kind: string, definition: Json) {
  return Object.entries(definition || {})
    .filter(([key]) => key !== 'candidate_origin')
    .map(([key, value]) => ({
      key,
      label: (key === 'keys' && kind === 'relation' ? '关联键' : definitionLabels[key]) || key,
      children: readableValue(key, value),
    }));
}

const entitySections = [
  ['对象与身份', ['description','identity','identity_scope','identity_note','grain','physical_table','source_table']],
  ['属性', ['attribute_groups']], ['关系', ['relationship_candidates']], ['动作', ['actions']],
  ['业务规则与核验', ['business_rules_to_review','review_checklist']],
  ['来源与版本', ['source_file','source_branch','source_commit','source_sha256','source_status']],
] as const;
export function RevisionDefinition({kind, definition, actionPanel}: {kind:string; definition:Json; actionPanel?:React.ReactNode}) {
  const items = definitionItems(kind, definition);
  const render = (rows:typeof items) => <Descriptions className="revision-definition" size="small" bordered column={1} items={rows}/>;
  if (kind !== 'entity') return render(items);
  const byKey = new Map(items.map(row => [row.key, row]));
  const groups: {label:string; rows:typeof items}[] = entitySections.map(([label,keys]) => ({label, rows: keys.flatMap(key => {
    const row = byKey.get(key); if (!row) return []; byKey.delete(key); return [row];
  })}));
  groups.push({label:'其他定义',rows:[...byKey.values()]});
  return <div>{groups.filter(g => g.rows.length || (g.label === '动作' && actionPanel)).map(g => <section key={g.label}>
    <h3>{g.label}</h3>{g.rows.length > 0 && render(g.rows)}{g.label === '动作' && actionPanel}</section>)}</div>;
}

type PanelProps = {
  role: string;
  autoOpen?: boolean;
  onAutoOpen?: () => void;
  seed?: Json;
  onDismiss?: () => void;
  onOpenCandidates?: () => void;
  onOpenCatalog?: (semanticId:string) => void;
  onActivated?: () => void;
  focusRevision?: {id:string;seq:number};
  showFlow?: boolean;
};

export function GovernedModelsPanel(props: PanelProps) {
  return <RevisionPanel key={props.role} {...props}/>;
}

function RevisionPanel({
  role,
  autoOpen = false,
  onAutoOpen,
  seed,
  onDismiss,
  onOpenCandidates,
  onOpenCatalog,
  onActivated,
  focusRevision,
  showFlow = false,
}: PanelProps) {
  const [rows, setRows] = useState<Json[]>([]),
    [releaseStatus, setReleaseStatus] = useState<LiveSnapshot | null>(null),
    [selected, setSelected] = useState<Json | null>(null),
    [docs, setDocs] = useState<Json[]>([]),
    [blocks, setBlocks] = useState<Json[]>([]),
    [candidates, setCandidates] = useState<Json[]>([]),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(''),
    [open, setOpen] = useState(false),
    [releaseOpen, setReleaseOpen] = useState(false),
    [entityRelease, setEntityRelease] = useState<Json|null>(null),
    [form] = Form.useForm();
  const canReview = ['admin', 'reviewer'].includes(role);
  const [candidateMode, setCandidateMode] = useState(false);
  const [repositoryDraft, setRepositoryDraft] = useState(false);
  const [repositoryDraftEntityId, setRepositoryDraftEntityId] = useState('');
  const [repositoryDraftBinding, setRepositoryDraftBinding] = useState<Json | null>(null);
  const [origin, setOrigin] = useState('');
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState('');
  const [reviewState, setReviewState] = useState('');
  const [liveState, setLiveState] = useState('');
  const [listPage, setListPage] = useState(1);
  const [listError, setListError] = useState('');
  const [liveError, setLiveError] = useState('');
  const detailRequest = useRef(0);
  const [detailId,setDetailId] = useState<string | null>(null);
  const [detailError,setDetailError] = useState('');
  const filteredRows = filterRevisions(rows, query, reviewState, liveState, releaseStatus);
  function clearFilters() {
    setQuery(''); setReviewState(''); setLiveState(''); setListPage(1);
  }
  const evidenceRequest = useRef(0),
    documentSearch = useRef(0);
  const chosenEvidence = Form.useWatch('evidence_ids', form) || [];
  async function findDocs(query = '') {
    const ticket = ++documentSearch.current;
    let result;
    try {
      result = await request('/api/knowledge?q=' + encodeURIComponent(query));
    } catch (e) {
      if (ticket === documentSearch.current) {
        setDocs([]);
        throw e;
      }
      return;
    }
    if (ticket === documentSearch.current)
      setDocs(
        result.items.filter(
          (d: Json) => d.source_enabled && !d.deleted && ['pending', 'published'].includes(d.latest_state)
        )
      );
  }
  function closeForm() {
    ++evidenceRequest.current;
    ++documentSearch.current;
    setError('');
    setOpen(false);
    setBlocks([]);
    onDismiss?.();
  }

  const kind = Form.useWatch('kind', form) || 'entity';
  const states = Form.useWatch('states', form) || [];
  const approved = rows.filter((row) => row.state === 'approved' && row.is_current_head);
  const options = (items: Json[]) =>
    items.map((item) => ({ value: item.semantic_id, label: item.name + ' · ' + item.semantic_id }));
  const dependencyOptions = options(approved);
  const subjectOptions = options(approved.filter((row) => row.kind === 'entity'));
  const selectedApprovedHead = selected ? approved.find((row) => row.semantic_id === selected.semantic_id) : undefined;
  const selectedIsApprovedHead = !!selected && isApprovedEntityHead(selected, selectedApprovedHead);
  const loadTicket=useRef(0);
  async function load() {
    const ticket=++loadTicket.current;
    setRows([]);
    setReleaseStatus(null);
    setListError('');
    setLiveError('');
    setLoading(true);
    const [list, live] = await Promise.allSettled([
      request(base + '/ontology/revisions'),
      request(base + '/ontology/live-revisions').then(readLiveSnapshot),
    ]);
    if (ticket !== loadTicket.current) return;
    if (list.status === 'fulfilled' && Array.isArray(list.value?.items)) setRows(list.value.items);
    else setListError(list.status === 'rejected' ? list.reason.message : '修订列表格式有误');
    if (live.status === 'fulfilled') setReleaseStatus(live.value);
    else setLiveError(live.reason.message);
    setLoading(false);
  }
  useEffect(() => {
    void load();
    return () => { ++loadTicket.current; ++detailRequest.current; };
  }, []);
  function closeDetail() {
    ++detailRequest.current;
    setDetailId(null);
    setDetailError('');
    setError('');
    setSelected(null);
  }
  async function openDetail(id:string, notice='') {
    const ticket = ++detailRequest.current;
    setDetailId(id);
    setDetailError('');
    setError('');
    setSelected(null);
    setEntityRelease(null);
    setReleaseOpen(false);
    try {
      const item = await request(base + '/ontology/revisions/' + encodeURIComponent(id));
      if (ticket !== detailRequest.current) return;
      if (item.id !== id) throw new Error('返回的修订与所选修订不一致。');
      setSelected(item);
      setError(notice);
    } catch (e) {
      if (ticket === detailRequest.current) setDetailError(e instanceof Error ? e.message : '修订详情读取失败');
    }
  }
  useEffect(() => {
    if (!focusRevision) return;
    setOpen(false);
    void openDetail(focusRevision.id);
    return () => { ++detailRequest.current; };
  }, [focusRevision?.id,focusRevision?.seq]);
  function updateReleaseState() {
    onActivated?.();
    void load();
  }
  async function work(name: string, fn: () => Promise<void>) {
    const ticket=detailRequest.current;
    setBusy(name);
    setError('');
    try {
      await fn();
    } catch (e: any) {
      if(ticket===detailRequest.current)setError(e.message);
    } finally {
      setBusy('');
    }
  }
  function entityActions(entity: Json) {
    if (entity.kind !== 'entity') return null;
    const templates = warehouseActionTemplates(entity);
    const linked = rows.filter(row => row.kind === 'action' && row.definition?.subject === entity.semantic_id &&
      row.dependency_revisions?.[entity.semantic_id] === entity.id);
    if (!templates.length && !linked.length) return null;
    return <>
      {linked.length > 0 && <><h4>关联此实体修订的动作</h4><ul>{linked.map(row =>
        <li key={row.id}><Button type="link" disabled={!!busy} onClick={() => void openDetail(row.id)}>{row.name}</Button>
          <Tag>{row.state === 'approved' ? '已审核' : '待审核'}</Tag>
          <Tag>{revisionLiveLabel(row,releaseStatus)}</Tag></li>)}</ul></>}
      {templates.length > 0 && <><h4>内置数仓方案模板</h4>
        <p>模板提供只生成方案的起点。创建动作时补充业务口径与证据，保存后进入审核。</p>
        {canReview && !selectedIsApprovedHead && <p>请打开此实体当前已审核的修订，再设计动作。</p>}
        <Descriptions className="revision-definition" size="small" bordered column={1} items={templates.map(template => ({
          key: template.type, label: template.title,
          children: <><div>{template.description}</div>{canReview &&
            <Button size="small" disabled={!selectedIsApprovedHead || !!busy}
              onClick={() => openForm(false, undefined, undefined, template.values)}>
              {template.type === 'report' ? '设计报表动作' : '设计 ' + template.title + '动作'}
            </Button>}</>
        }))}/></>}
    </>;
  }
  async function selectDoc(id: string) {
    const ticket = ++evidenceRequest.current;
    setError('');
    const doc = docs.find((d) => d.id === id);
    setBlocks([]);
    form.setFieldValue('evidence_ids', []);
    if (!doc) return;
    try {
      const data = await request(
        '/api/knowledge/' + id + '/versions/' + (doc.latest_revision || doc.active_revision)
      );
      if (ticket === evidenceRequest.current) setBlocks(data.blocks || []);
    } catch (e: any) {
      if (ticket === evidenceRequest.current) setError(e.message);
    }
  }
  async function openForm(withCandidates = false, revision?: Json, repositoryPrefill?: Json, actionValues?: Json) {
    if (!canReview) return;
    closeDetail();
    ++evidenceRequest.current;
    setDocs([]);
    form.resetFields();
    setBlocks([]);
    setCandidates([]);
    setCandidateMode(withCandidates);
    setRepositoryDraft(!!repositoryPrefill);
    setRepositoryDraftBinding(repositoryPrefill || null);
    setRepositoryDraftEntityId('');
    setOrigin('');
    setOpen(true);
    if (actionValues) form.setFieldsValue(actionValues);
    if (seed && !revision && !actionValues) {
      form.setFieldsValue(seed.values);
      setBlocks(seed.blocks || []);
      setOrigin(seed.origin || '');
    }
    if (revision) {
      const def = revision.definition;
      const fields = formValuesFromDefinition(revision.kind, def);
      const known = Object.keys(buildDefinition(revision.kind, fields));
      const extras = Object.fromEntries(
        Object.entries(def).filter(([key]) => !known.includes(key) && key !== 'candidate_origin')
      );
      form.setFieldsValue({
        ...fields,
        semantic_id: revision.semantic_id,
        name: revision.name,
        kind: revision.kind,
        extension: Object.keys(extras).length ? JSON.stringify(extras, null, 2) : undefined,
        evidence_ids: revision.evidence.map((e: Json) => e.evidence_id),
        depends_on: revision.depends_on.filter(
          (id: string) =>
            ![def.source, def.target, def.subject, ...(revision.kind === 'rule' ? def.inputs : [])].includes(
              id
            )
        ),
      });
      setBlocks(
        revision.evidence.map(revisionEvidenceBlock)
      );
      setOrigin(def.candidate_origin || '');
    }
    if (repositoryPrefill) {
      form.setFieldsValue(repositoryPrefill.values);
      setOrigin('');
      setBlocks([repositoryPrefill.evidence]);
      setRepositoryDraftEntityId(repositoryPrefill.entity.semantic_id);
    }
    await work('sources', async () => {
      const [, candidateResult] = await Promise.all([
        findDocs(seed?.search || ''),
        withCandidates ? request('/api/ontology/candidates') : Promise.resolve(null),
      ]);
      if (candidateResult)
        setCandidates(
          candidateResult.items.filter(
            (c: Json) =>
              c.state !== 'rejected' &&
              c.evidence_status !== 'stale' &&
              !['conflict', 'unknown'].includes(c.evidence?.check?.status) &&
              candidateForm(c).kind
          )
        );
    });
  }
  useEffect(() => {
    if (autoOpen && canReview) {
      void openForm();
      onAutoOpen?.();
    }
  }, [autoOpen]);
  function useCandidate(id: string) {
    const candidate = candidates.find((item) => item.id === id);
    if (!candidate || !canReview) return;
    ++evidenceRequest.current;
    form.resetFields();
    form.setFieldsValue(candidateForm(candidate));
    setOrigin(id);
    setError('');
    setBlocks(
      (candidate.evidence?.refs || [])
        .filter((r: Json) => r.evidence_id)
        .map((r: Json) => ({ id: r.evidence_id, locator: r.locator, text: r.quote }))
    );
  }
  function prepareRepositoryPropertyDraft(draft: Json) {
    if (!canReview) return;
    const head = approved.find((row) => row.semantic_id === draft.entity.semantic_id);
    if (!isApprovedEntityHead(draft.entity, head)) {
      setError('请选择所属对象当前已审核的修订，不能预填或保存属性草稿。');
      return;
    }
    void openForm(false, undefined, draft);
  }
  function subjectField(label = '所属对象') {
    return (
      <Form.Item name="subject" label={label} rules={[{ required: true, message: '请选择已审核的业务对象' }]}>
        <Select
          showSearch
          optionFilterProp="label"
          placeholder="选择已审核的业务对象"
          options={subjectOptions}
          disabled={repositoryDraft}
        />
      </Form.Item>
    );
  }
  function renderTypeFields() {
    switch (kind) {
      case 'entity':
        return (
          <Form.Item
            name="identity"
            label="唯一身份字段"
            rules={[{ required: true, message: '至少填写一个能识别该对象的字段' }]}
          >
            <Select mode="tags" placeholder="输入字段名，按回车添加" />
          </Form.Item>
        );
      case 'property':
        return (
          <>
            {subjectField()}
            <Form.Item name="table" label="来源表（可选）" rules={[{pattern:/^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$/,message:'填写表名或库名.表名'}]}><Input disabled={repositoryDraft} placeholder="例如 dwd_ec.dwd_trade_df_order_sku_detail"/></Form.Item>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="field" label="来源字段" rules={[{ required: true }]}>
                  <Input disabled={repositoryDraft} placeholder="例如 order_amt" />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="data_type" label="数据类型" rules={[{ required: true }]}>
                  <Input placeholder="例如 decimal(18,2)" />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item name="nullable" label="允许为空" rules={[{ required: true }]}>
              <Radio.Group
                options={[
                  { value: true, label: '允许' },
                  { value: false, label: '不允许' },
                ]}
              />
            </Form.Item>
          </>
        );
      case 'identity':
        return (
          <>
            {subjectField()}
            <Form.Item name="keys" label="身份键" rules={[{ required: true }]}>
              <Select mode="tags" placeholder="添加组成身份的字段" />
            </Form.Item>
            <Form.Item name="scope" label="身份适用范围" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: 'tenant', label: '租户内唯一' },
                  { value: 'global', label: '全局唯一' },
                  { value: 'business', label: '业务范围内唯一' },
                ]}
              />
            </Form.Item>
          </>
        );
      case 'relation':
        return (
          <>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="source" label="起点对象" rules={[{ required: true }]}>
                  <Select
                    showSearch
                    optionFilterProp="label"
                    placeholder="选择已审核对象"
                    options={subjectOptions}
                  />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="target" label="终点对象" rules={[{ required: true }]}>
                  <Select
                    showSearch
                    optionFilterProp="label"
                    placeholder="选择已审核对象"
                    options={subjectOptions}
                  />
                </Form.Item>
              </Col>
            </Row>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="cardinality" label="关系基数" rules={[{ required: true }]}>
                  <Select
                    options={[
                      { value: 'one_to_one', label: '一对一（1:1）' },
                      { value: 'one_to_many', label: '一对多（1:N）' },
                      { value: 'many_to_one', label: '多对一（N:1）' },
                      { value: 'many_to_many', label: '多对多（N:M）' },
                    ]}
                  />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="temporal" label="时间适用范围" rules={[{ required: true }]}>
                  <Select
                    options={[
                      { value: 'same_snapshot', label: '同一数据快照' },
                      { value: 'current_version', label: '当前有效版本' },
                      { value: 'event_time', label: '按事件时间关联' },
                      { value: 'effective_period', label: '按有效时间段关联' },
                    ]}
                  />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item label="关联键" required>
              <Form.List name="keys">
                {(fields, { add, remove }) => (
                  <>
                    <Space direction="vertical" style={{ width: '100%' }}>
                      {fields.map((field) => (
                        <Row key={field.key} gutter={12} align="middle" wrap={false}>
                          <Col flex="1">
                            <Form.Item
                              name={[field.name, 'source']}
                              rules={[{ required: true, message: '填写起点字段' }]}
                            >
                              <Input aria-label="起点关联字段" placeholder="起点字段" />
                            </Form.Item>
                          </Col>
                          <Col flex="1">
                            <Form.Item
                              name={[field.name, 'target']}
                              rules={[{ required: true, message: '填写终点字段' }]}
                            >
                              <Input aria-label="终点关联字段" placeholder="终点字段" />
                            </Form.Item>
                          </Col>
                          <Col>
                            <Button aria-label="删除关联键" onClick={() => remove(field.name)}>
                              移除
                            </Button>
                          </Col>
                        </Row>
                      ))}
                    </Space>
                    <Button onClick={() => add({ source: '', target: '' })}>添加一组关联键</Button>
                  </>
                )}
              </Form.List>
            </Form.Item>
          </>
        );
      case 'lifecycle':
        return (
          <>
            {subjectField()}
            <Form.Item name="states" label="可能的业务状态" rules={[{ required: true }]}>
              <Select mode="tags" placeholder="添加状态，例如待支付、已支付" />
            </Form.Item>
            <Form.Item label="状态转换" required>
              <Form.List name="transitions">
                {(fields, { add, remove }) => (
                  <>
                    <Space direction="vertical" style={{ width: '100%' }}>
                      {fields.map((field) => (
                        <Row key={field.key} gutter={12} align="middle">
                          <Col xs={24} md={7}>
                            <Form.Item name={[field.name, 'from']} rules={[{ required: true }]}>
                              <Select
                                placeholder="当前状态"
                                options={states.map((value: string) => ({ value, label: value }))}
                              />
                            </Form.Item>
                          </Col>
                          <Col xs={24} md={7}>
                            <Form.Item name={[field.name, 'to']} rules={[{ required: true }]}>
                              <Select
                                placeholder="转换后状态"
                                options={states.map((value: string) => ({ value, label: value }))}
                              />
                            </Form.Item>
                          </Col>
                          <Col xs={24} md={8}>
                            <Form.Item name={[field.name, 'event']} rules={[{ required: true }]}>
                              <Input placeholder="触发事件，例如支付成功" />
                            </Form.Item>
                          </Col>
                          <Col xs={24} md={2}>
                            <Button aria-label="删除状态转换" onClick={() => remove(field.name)}>
                              移除
                            </Button>
                          </Col>
                        </Row>
                      ))}
                    </Space>
                    <Button
                      disabled={states.length < 2}
                      onClick={() => add({ from: states[0], to: states[1], event: '' })}
                    >
                      添加状态转换
                    </Button>
                  </>
                )}
              </Form.List>
            </Form.Item>
          </>
        );
      case 'rule':
        return (
          <>
            <Form.Item name="inputs" label="适用对象" rules={[{ required: true }]}>
              <Select
                mode="multiple"
                showSearch
                optionFilterProp="label"
                placeholder="选择已审核的业务对象"
                options={dependencyOptions}
              />
            </Form.Item>
            <Form.Item name="constraint" label="业务约束" rules={[{ required: true }]}>
              <Input.TextArea rows={3} placeholder="写明规则内容及适用条件" />
            </Form.Item>
          </>
        );
      case 'action':
        return (
          <>
            {subjectField()}
            <Form.Item name="preconditions" label="执行前提">
              <Select mode="tags" placeholder="例如业务口径已审核" />
            </Form.Item>
            {(['inputs', 'outputs'] as const).map((key) => (
              <Form.Item key={key} label={key === 'inputs' ? '动作输入' : '动作输出'}>
                <Form.List name={key}>
                  {(fields, { add, remove }) => (
                    <>
                      <Space direction="vertical" style={{ width: '100%' }}>
                        {fields.map((field) => (
                          <Row key={field.key} gutter={12} align="middle">
                            <Col xs={24} md={10}>
                              <Form.Item name={[field.name, 'name']} rules={[{ required: true }]}>
                                <Input placeholder="字段名称" />
                              </Form.Item>
                            </Col>
                            <Col xs={24} md={10}>
                              <Form.Item name={[field.name, 'type']} rules={[{ required: true }]}>
                                <Input placeholder="字段类型" />
                              </Form.Item>
                            </Col>
                            <Col xs={24} md={4}>
                              <Button aria-label="删除动作字段" onClick={() => remove(field.name)}>
                                移除
                              </Button>
                            </Col>
                          </Row>
                        ))}
                      </Space>
                      <Button onClick={() => add({ name: '', type: '' })}>
                        添加{key === 'inputs' ? '输入' : '输出'}字段
                      </Button>
                    </>
                  )}
                </Form.List>
              </Form.Item>
            ))}
            <Form.Item name="execution_level" label="执行权限" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: 'read_only', label: '只读查询' },
                  { value: 'plan_only', label: '只生成方案' },
                  { value: 'external_approval', label: '需要额外审批' },
                ]}
              />
            </Form.Item>
          </>
        );
      case 'metric':
        return (
          <>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="unit" label="计量单位" rules={[{ required: true }]}>
                  <Input placeholder="元、笔、件" />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="time" label="统计时间" rules={[{ required: true }]}>
                  <Input placeholder="例如支付成功时间" />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item name="grain" label="统计粒度" rules={[{ required: true }]}>
              <Select mode="tags" placeholder="添加订单、租户、业务日期等粒度" />
            </Form.Item>
            <Form.Item name="null_policy" label="NULL 处理规则" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: 'preserve', label: '保留 NULL' },
                  { value: 'ignore', label: '按 SQL 聚合规则忽略 NULL' },
                  { value: 'zero', label: '明确按 0 处理' },
                ]}
              />
            </Form.Item>
          </>
        );
      case 'dimension':
        return (
          <>
            <Form.Item name="identity" label="维度身份字段" rules={[{ required: true }]}>
              <Select mode="tags" placeholder="添加维度稳定键" />
            </Form.Item>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="field" label="来源字段" rules={[{ required: true }]}>
                  <Input />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="data_type" label="数据类型" rules={[{ required: true }]}>
                  <Input placeholder="例如 string" />
                </Form.Item>
              </Col>
            </Row>
          </>
        );
      default:
        return null;
    }
  }
  async function createRevision(values: Json) {
    if (!canReview || busy) return;
    if (repositoryDraft) {
      if (!repositoryDraftBinding || !repositoryBindingMatches(repositoryDraftBinding, values)) {
        setError('属性类型、主体、物理表、字段或候选证据已变化；请重新从匹配候选打开草稿表单。');
        return;
      }
      try {
        const fresh = await request(base + '/ontology/revisions');
        setRows(fresh.items);
        const head = fresh.items.find((row: Json) =>
          row.semantic_id === repositoryDraftEntityId && row.kind === 'entity' && row.is_current_head);
        if (!head || !isApprovedEntityHead(repositoryDraftBinding.entity, head)) {
          setError('请选择所属对象当前已审核的修订，不能保存此属性草稿。');
          return;
        }
      } catch (e: any) {
        setError('无法回读父对象当前审核状态，已阻断保存：' + (e?.message || '请求失败'));
        return;
      }
    }
    const definition = buildDefinition(values.kind, values);
    const gaps = definitionGaps(values.kind, definition);
    if (values.extension) {
      try {
        const extra = JSON.parse(values.extension);
        if (
          !extra ||
          typeof extra !== 'object' ||
          Array.isArray(extra) ||
          Object.keys(extra).some((key) => key in definition || key === 'candidate_origin')
        )
          throw Error();
        Object.assign(definition, extra);
      } catch {
        setError('高级字段须为独立 JSON 对象，请检查格式或与表单重复的字段。');
        return;
      }
    }
    if (origin) Object.assign(definition, { candidate_origin: origin });
    if (gaps.length) {
      setError('请补齐：' + gaps.join('、'));
      return;
    }
    await work('create', async () => {
      let revision: Json | undefined;
      await runRepositoryDraftAction('save', async () => {
        revision = await request(base + '/ontology/revisions', 'POST', {
          semantic_id: values.semantic_id,
          kind: values.kind,
          name: values.name,
          definition,
          evidence_ids: values.evidence_ids,
          depends_on: values.depends_on || [],
        });
      });
      setDetailId(revision?.id || null);
      setSelected(revision || null);
      setOpen(false);
      await load();
    });
  }
  return (
    <div className="governed-ontology">
      {!seed && (
        <Card
          title="本体治理"
          extra={
            canReview && (
              <Space>
                <Button disabled={!!busy} onClick={() => openForm(true)}>
                  从候选预填
                </Button>
                <Button type="primary" disabled={!!busy} onClick={() => openForm()}>
                  手工整理本体
                </Button>
              </Space>
            )
          }
        >
          <p>
            管好候选、修订和发布状态。候选先核对证据，修订需审核，审核通过后，可逐条准备上线、更新或下线清单。
          </p>
          {showFlow && <div className="ontology-governance-flow" aria-label="本体治理流程">
            <div className="ontology-governance-step">
              <span className="ontology-governance-number">1</span>
              <div><b>整理候选</b><small>核对模型或文档提出的对象、关系和证据</small></div>
              <Button size="small" disabled={!onOpenCandidates} onClick={onOpenCandidates}>查看候选</Button>
            </div>
            <div className="ontology-governance-step">
              <span className="ontology-governance-number">2</span>
              <div><b>修订与审核</b><small>待审 {loading || listError ? '—' : rows.filter((row) => row.state === 'draft').length} · 已审 {loading || listError ? '—' : rows.filter((row) => row.state === 'approved').length}</small></div>
              {canReview && <Button size="small" disabled={!!busy} onClick={() => openForm()}>新增修订</Button>}
            </div>
            <div className="ontology-governance-step">
              <span className="ontology-governance-number">3</span>
              <div><b>版本发布</b><small>{releaseStatus?.active_release ? `当前版本 ${String(releaseStatus.active_release).slice(0, 16)}` : releaseStatus ? '尚无当前发布版本' : '上线状态未知'}</small></div>
              <Button size="small" type="primary" disabled={!canReview} onClick={() => setReleaseOpen(true)}>整版发布</Button>
            </div>
          </div>}
          {!open && !selected && error && (
            <Alert style={{ marginBottom: 12 }} type="error" showIcon title={error} />
          )}
          {listError && <Alert type="error" showIcon title="修订列表读取失败" description={listError}/>}
          {liveError && <Alert type="warning" showIcon title="上线状态读取失败" description={liveError}/>}
          <div className="governance-list-filters">
            <Input allowClear aria-label="搜索治理修订" placeholder="名称、稳定 ID 或修订 ID" value={query}
              onChange={event => {setQuery(event.target.value); setListPage(1)}}/>
            <Select aria-label="修订审核状态" value={reviewState} onChange={value => {setReviewState(value); setListPage(1)}}
              options={[{value:'',label:'全部审核状态'},{value:'draft',label:'待审核'},{value:'approved',label:'已审核'}]}/>
            <Select aria-label="修订上线状态" value={liveState} onChange={value => {setLiveState(value); setListPage(1)}}
              options={[{value:'',label:'全部上线状态'},...['已上线','其他修订已上线','当前可见版本未收录','当前未上线','上线状态未知'].map(value=>({value,label:value}))]}/>
            <Button disabled={!query && !reviewState && !liveState} onClick={clearFilters}>清空筛选</Button>
            <Button disabled={!!busy} loading={loading} onClick={() => void load()}>
              刷新治理状态
            </Button>
          </div>
          {!listError && <Table<Json>
            style={{ marginTop: 12 }}
            rowKey="id"
            dataSource={filteredRows}
            loading={loading}
            pagination={{ current: Math.min(listPage, Math.max(1, Math.ceil(filteredRows.length / 10))), onChange: setListPage, pageSize: 10, showSizeChanger: false }}
            locale={{ emptyText: loading ? '正在读取修订…' : rows.length ? '没有匹配的修订，可清空筛选。' : '当前没有可见修订。' }}
            columns={[
              { title: '业务名称', dataIndex: 'name', width: 170, ellipsis: true },
              { title: '类型', dataIndex: 'kind', width: 100, responsive: ['lg'], render: (value) => kinds[value] || value },
              { title: '稳定ID', dataIndex: 'semantic_id', width: 190, responsive: ['lg'], render: (value) => <code>{value}</code> },
              {
                title: '审核状态',
                dataIndex: 'state',
                width: 95,
                render: (value) => (
                  <Tag color={value === 'approved' ? 'green' : 'gold'}>
                    {value === 'approved' ? '已审核' : '待审核'}
                  </Tag>
                ),
              },
              { title: '上线状态', width: 115, render: (_,row) => revisionLiveLabel(row,releaseStatus) },
              { title: '必要依赖', dataIndex: 'depends_on', width: 180, responsive: ['xl'], ellipsis: true, render: (value) => value?.join('、') || '—' },
              {
                title: '操作',
                width: canReview ? 170 : 90,
                render: (_, row) => (
                  <Space size={0} wrap>
                    <Button type="link" size="small" disabled={!!busy} onClick={() => void openDetail(row.id)}>查看详情</Button>
                    {canReview && row.state==='approved' && <Button type="link" size="small" onClick={() => setEntityRelease(row)}>逐条发布</Button>}
                  </Space>
                ),
              },
            ]}
          />}
        </Card>
      )}
      <Modal
        className="governed-ontology-modal"
        title="手工整理本体"
        width={960}
        open={open}
        onCancel={closeForm}
        footer={null}
        destroyOnHidden
        maskClosable={!busy}
        closable={!busy}
      >
        {repositoryDraft && <Alert type="warning" showIcon title="未保存草稿 · 待人工核验" description="SQL 证据仅提供提交、文件和行号等元数据；请补齐业务说明、数据类型和 NULL 规则后，手工点击“保存为待审核”。" />}
        {error && <Alert type="error" showIcon title={error} />}
        {seed?.note && <Alert type="info" title={seed.note} />}
        {candidateMode && !busy && !candidates.length && (
          <Alert type="info" title="当前没有可预填的候选，可直接手工填写。" />
        )}
        {candidates.length > 0 && (
          <Form.Item style={{ marginTop: 16 }} label="可选：用已有解析候选预填">
            <Select
              value={origin || undefined}
              showSearch
              optionFilterProp="label"
              placeholder="选择候选，之后仍可手工修改"
              onChange={useCandidate}
              options={candidates.map((candidate) => ({
                value: candidate.id,
                label:
                  (candidate.payload?.name || candidate.payload?.label || candidate.semantic_id) +
                  ' · ' +
                  (kinds[candidate.kind] || candidate.kind),
              }))}
            />
          </Form.Item>
        )}
        {busy === 'sources' && candidateMode && (
          <Alert style={{ marginTop: 16 }} type="info" title="正在读取解析候选" />
        )}
        <ConfigProvider getPopupContainer={(trigger) => trigger?.parentElement || document.body}>
          <Form
            form={form}
            layout="vertical"
            disabled={busy === 'create'}
            initialValues={{ kind: 'entity' }}
            onValuesChange={(changed) => {
              if (changed.kind) {
                const current = form.getFieldsValue();
                form.resetFields();
                form.setFieldsValue({
                  kind: changed.kind,
                  name: current.name,
                  semantic_id: current.semantic_id,
                  description: current.description,
                  evidence_ids: current.evidence_ids,
                  document_id: current.document_id,
                });
                setOrigin('');
              }
            }}
            style={{ marginTop: 16 }}
            onFinish={createRevision}
          >
            <Form.Item
              name="semantic_id"
              label="稳定业务ID"
              rules={[
                {
                  required: true,
                  pattern: /^biz:[a-z][a-z0-9_.-]{1,100}$/,
                  message: '使用 biz: 加小写字母开头的英文标识，例如 biz:ec_order',
                },
              ]}
            >
              <Input placeholder="biz:ec_order" />
            </Form.Item>
            <Row gutter={16}>
              <Col xs={24} md={10}>
                <Form.Item name="kind" label="整理内容" rules={[{ required: true }]}>
                  <Select disabled={repositoryDraft} options={Object.entries(kinds).map(([value, label]) => ({ value, label }))} />
                </Form.Item>
              </Col>
              <Col xs={24} md={14}>
                <Form.Item
                  name="name"
                  label="业务名称"
                  rules={[{ required: true, message: '请填写业务名称' }]}
                >
                  <Input placeholder="例如订单、订单编号、订单包含商品行" />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item
              name="description"
              label="业务说明"
              rules={[{ required: true, min: 2, message: '请用业务语言说明含义' }]}
            >
              <Input.TextArea rows={2} placeholder="说明它代表什么、适用范围或使用条件" />
            </Form.Item>
            <Divider titlePlacement="start">本体定义</Divider>
            {['property', 'identity', 'relation', 'lifecycle', 'action'].includes(kind) &&
              !loading &&
              !subjectOptions.length && (
                <Alert type="info" title="请先登记并审核业务对象，再为其添加属性或关联。" />
              )}
            {renderTypeFields()}
            <Divider titlePlacement="start">来源证据与依赖</Divider>
            {!repositoryDraft && <Form.Item name="document_id" label="选择资料">
              <Select
                showSearch={{
                  filterOption: false,
                  onSearch: (q) => {
                    void findDocs(q).catch((e) => setError(e.message));
                  },
                }}
                placeholder="按文件名或来源搜索资料"
                options={docs.map((doc) => ({ value: doc.id, label: doc.name + ' · ' + doc.source_name }))}
                onChange={selectDoc}
              />
            </Form.Item>}
            <Form.Item
              name="evidence_ids"
              label="支持这条定义的来源证据"
              rules={[{ required: true, message: '至少选择一段可核对的来源证据' }]}
            >
              <Select
                mode="multiple"
                disabled={repositoryDraft}
                showSearch
                optionFilterProp="label"
                placeholder="选择一段或多段原文"
                options={blocks.map((block) => ({
                  value: block.id,
                  label: [block.locator, block.text?.slice(0, 120)].filter(Boolean).join(' · '),
                }))}
              />
            </Form.Item>
            {blocks
              .filter((b) => chosenEvidence.includes(b.id))
              .map((b) => b.metadata_only ? (
                <Alert key={b.id} type="info" showIcon title="SQL 文件依据" description={<><code>{b.id}</code><br/>{b.locator}<br/>代码提交 <code>{b.commit}</code><br/>可按提交、文件和行号核对字段定义。</>} />
              ) : (
                <details key={b.id}>
                  <summary>{b.locator} · 阅读所选原文</summary>
                  <pre className="fine-definition">{b.text}</pre>
                </details>
              ))}
            <Form.Item name="depends_on" label="其他必要依赖">
              <Select
                mode="multiple"
                showSearch
                optionFilterProp="label"
                placeholder="可选，选择已审核定义"
                options={dependencyOptions}
              />
            </Form.Item>
            <details>
              <summary>高级契约字段（可选）</summary>
              <Form.Item name="extension" label="其他契约字段">
                <Input.TextArea rows={3} placeholder="例如实例映射 instance 或指标查询 query 的 JSON 对象" />
              </Form.Item>
            </details>
            <Space wrap>
              <Button disabled={!!busy} onClick={closeForm}>
                取消
              </Button>
              <Button type="primary" htmlType="submit" disabled={!!busy} loading={busy === 'create'}>
                保存为待审核
              </Button>
            </Space>
          </Form>
        </ConfigProvider>
      </Modal>
      <Modal
        key={detailId || 'closed'}
        getContainer={false}
        title={selected?.name || '本体修订详情'}
        destroyOnHidden
        width={880}
        open={!!detailId}
        closable={!busy} maskClosable={!busy} keyboard={!busy}
        onCancel={() => {
          closeDetail();
          onDismiss?.();
        }}
        footer={null}
      >
        {detailError && <Alert type="error" showIcon title="修订详情读取失败" description={detailError}
          action={<Button aria-label="重试" onClick={() => detailId && void openDetail(detailId)}>重试</Button>}/>}
        {detailId && !selected && !detailError && <Spin aria-label="正在读取修订详情"/>}
        {selected && (
          <>
            {error && <Alert type="error" showIcon title={error} />}
            <Space wrap>
              <Tag>{kinds[selected.kind]}</Tag>
              <Tag color={selected.state === 'approved' ? 'green' : 'gold'}>
                {selected.state === 'approved' ? '已审核' : '待审核'}
              </Tag>
              <Tag>{revisionLiveLabel(selected,releaseStatus)}</Tag>
              <code>{selected.semantic_id}</code>
              <code aria-label="修订 ID">{selected.id}</code>
            </Space>
            {role==='admin' && selected.kind==='entity' && (selected.definition.physical_table || selected.definition.source_table) && <RepositoryOntology key={selected.id} revision={selected} approvedHead={selectedIsApprovedHead} onPreparePropertyDraft={prepareRepositoryPropertyDraft}/>}
            <RevisionDefinition kind={selected.kind} definition={selected.definition} actionPanel={entityActions(selected)}/>
            {selected.definition.reference_asset_id && <CatalogSourceReview key={selected.id} definition={selected.definition}/>}
            {canReview && !selected.definition.reference_asset_id && <Button onClick={() => openForm(false, selected)}>修订这条定义</Button>}
            {canReview && selected.state==='approved' && <Button type="primary" onClick={() => setEntityRelease(selected)}>管理此条上线与下线</Button>}
            {canReview && selected.state === 'approved' && <Button type="primary" onClick={() => setReleaseOpen(true)}>整版发布</Button>}
            {selected.approval && (
              <p>
                审核人 {selected.approval.actor} · {selected.approval.reason}
              </p>
            )}
            <p>必要依赖：{selected.depends_on?.join('、') || '无'}</p>
            <h3>来源证据</h3>
            {selected.definition.candidate_origin && <p>来源候选 <code>{selected.definition.candidate_origin}</code></p>}
            {(selected.evidence || []).map((evidence: Json) => evidence.source_type === 'git_sql' ? (
              <details key={evidence.evidence_id}>
                <summary>SQL 文件依据 · {revisionEvidenceBlock(evidence).locator}</summary>
                <p>代码提交 <code>{evidence.commit}</code> · {evidence.ref}</p>
                <p>文件 SHA-256 <code>{evidence.file_sha256}</code></p>
                <p>依据编号 <code>{evidence.evidence_id}</code></p>
              </details>
            ) : (
              <details key={evidence.evidence_id}>
                <summary>
                  {evidence.source_name} · {evidence.locator}
                </summary>
                <p>来源版本 <code>{evidence.revision_id}</code></p>
                <p>SHA-256 <code>{evidence.sha256}</code></p>
                <pre className="fine-definition">{evidence.quote}</pre>
              </details>
            ))}
            {selected.state === 'draft' && canReview && (
              <Form
                style={{ marginTop: 16 }}
                layout="vertical"
                onFinish={(values) =>
                  work('approve', async () => {
                    const ticket = detailRequest.current;
                    const path = base + '/ontology/revisions/' + encodeURIComponent(selected.id);
                    const current = await request(path);
                    if (ticket !== detailRequest.current) return;
                    if (current.id !== selected.id || current.content_hash !== selected.content_hash || current.state !== 'draft') {
                      await openDetail(selected.id, '此修订的状态已变化，请核对最新详情。');
                      await load();
                      return;
                    }
                    const result = await request(path + '/approve', 'POST', {
                      expected_hash: selected.content_hash, reason: values.reason,
                    });
                    if (ticket === detailRequest.current) setSelected(result);
                    await load();
                  })
                }
              >
                <Form.Item
                  name="reason"
                  label="审核结论与依据"
                  rules={[{ required: true, min: 5, message: '请说明判断和证据依据' }]}
                >
                  <Input.TextArea rows={2} />
                </Form.Item>
                <Button type="primary" htmlType="submit" loading={busy === 'approve'}>
                  审核此修订
                </Button>
              </Form>
            )}
          </>
        )}
      </Modal>
      {canReview && entityRelease?.state === 'approved' && <EntityReleaseFlow key={entityRelease.id} revision={entityRelease} onClose={()=>setEntityRelease(null)} onCatalog={onOpenCatalog?()=>{closeDetail();setEntityRelease(null);onOpenCatalog(entityRelease.semantic_id)}:undefined} onActivated={updateReleaseState}/>}
      {canReview && releaseOpen && <SemanticReleaseFlow key={selected?.id || 'list'} onActivated={updateReleaseState} open onClose={() => {setReleaseOpen(false);void load();}} role={role} focusedRevision={selected?.state === 'approved' ? selected : null} />}
    </div>
  );
}
