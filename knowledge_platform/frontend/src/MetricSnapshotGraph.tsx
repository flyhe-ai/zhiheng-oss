import {useEffect, useMemo, useRef, useState} from 'react';
import type {GlobalToken} from 'antd';
import {ExtensionCategory, Graph, Polyline, register, type GraphData, type IElementEvent, type PolylineStyleProps} from '@antv/g6';
import {useGraphColors} from './useGraphColors';
import './metric-snapshot-graph.css';

export type SnapshotTone = 'metric' | 'table' | 'field' | 'concept' | 'document' | 'candidate';
export type SnapshotNode = {id: string; label: string; kind: string; detail?: string; tone?: SnapshotTone};
export type SnapshotEdge = {source: string; target: string; label: string; detail?: string};
type GraphProps = {nodes: SnapshotNode[]; edges: SnapshotEdge[]; focusId?: string; mode?: string};
type Selection = {type: 'node' | 'edge'; id: string};

export type CatalogGraphData = {
  mode?: string;
  nodes: {id: string; label: string; kind: string; detail?: unknown}[];
  edges: {source: string; target: string; label: string; detail?: unknown; evidence?: unknown}[];
};

const catalogKinds: Record<SnapshotTone, string> = {
  metric: '指标', table: '来源表', field: '计算字段', concept: '过滤条件', document: '来源证据', candidate: '候选来源',
};

function catalogDetail(value: unknown) {
  if (value == null) return '';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

export function CatalogDependencyGraph({data, focusId, eventTime}: {
  data: CatalogGraphData; focusId?: string; eventTime?: string;
}) {
  const nodes = useMemo(() => data.nodes.map(node => {
    const tone = Object.hasOwn(catalogKinds, node.kind) ? node.kind as SnapshotTone : 'document';
    return {
      id: node.id, label: node.label, tone,
      kind: tone === 'field' && node.label === eventTime ? '业务时间' : catalogKinds[tone],
      detail: catalogDetail(node.detail),
    };
  }), [data, eventTime]);
  const edges = useMemo(() => data.edges.map(edge => ({
    source: edge.source, target: edge.target, label: edge.label, detail: catalogDetail(edge.detail ?? edge.evidence),
  })), [data]);
  return <MetricSnapshotGraph nodes={nodes} edges={edges} focusId={focusId} mode={data.mode}/>;
}

function dependencyNodeFills(token: GlobalToken) {
  return {metric: token.purple2, table: token.cyan2, field: token.geekblue2, concept: token.blue2,
    document: token.colorFillAlter, candidate: token.gold2};
}

class DependencyPolyline extends Polyline {
  protected override getControlPoints(attributes: Required<PolylineStyleProps>) {
    // G6 attaches the ends. Keep only Dagre bends that have not been covered by a dragged node.
    const bounds = [this.sourceNode, this.targetNode].map(node => node.getShape('key').getBounds());
    return super.getControlPoints(attributes).slice(1, -1).filter(([x, y]) =>
      bounds.every(({min, max}) => x < min[0] || x > max[0] || y < min[1] || y > max[1]));
  }
}
register(ExtensionCategory.EDGE, 'metric-dependency-polyline', DependencyPolyline);

function DependencyCanvas({data, label, onSelect}: {data: GraphData; label: string; onSelect: (choice: Selection) => void}) {
  const host = useRef<HTMLDivElement>(null);
  const [rendering, setRendering] = useState(true);
  const [error, setError] = useState('');
  const {instance, colors} = useGraphColors(dependencyNodeFills, setError);
  const latestColors = useRef(colors);
  latestColors.current = colors;

  useEffect(() => {
    const element = host.current;
    if (!element) return;
    setError('');
    setRendering(true);
    // An old async render can finish after a metric switch. Give each graph its own mount.
    const mount = element.appendChild(document.createElement('div'));
    let active = true;
    let settled = false;
    const palette = latestColors.current;
    const graph = new Graph({
      container: mount, width: Math.max(1, element.clientWidth), height: Math.max(1, element.clientHeight),
      autoFit: 'view', padding: 30, animation: false, data,
      layout: {type: 'dagre', rankdir: 'LR', nodesep: 26, ranksep: 65},
      node: {type: 'rect', style: {...palette.node, size: [180, 58], radius: 9, lineWidth: 1,
        labelText: node => String(node.data?.label ?? ''), labelFontSize: 12, labelPlacement: 'center',
        labelWordWrap: true, labelMaxWidth: 160, labelMaxLines: 2}},
      edge: {type: 'metric-dependency-polyline', style: {...palette.edge, endArrow: true,
        labelText: edge => String(edge.data?.label ?? ''), labelFontSize: 11, labelBackground: true}},
      behaviors: ['drag-canvas', 'zoom-canvas', 'drag-element'],
    });
    instance.current = graph;
    graph.on('node:click', (event: IElementEvent) => onSelect({type: 'node', id: event.target.id}));
    graph.on('edge:click', (event: IElementEvent) => onSelect({type: 'edge', id: event.target.id}));
    const showError = () => {if (active) setError('图形暂时无法显示，可展开全部关系查看。');};
    void graph.render().catch(showError).finally(() => {
      settled = true;
      if (active) setRendering(false);
      else if (!graph.destroyed) graph.destroy();
    });
    const observer = new ResizeObserver(() => {
      if (!active || !element.clientWidth || !element.clientHeight) return;
      const [width, height] = graph.getSize();
      if (width === element.clientWidth && height === element.clientHeight) return;
      graph.setSize(element.clientWidth, element.clientHeight);
      if (graph.rendered) void graph.fitView({}, false).catch(showError);
    });
    observer.observe(element);
    return () => {
      active = false;
      observer.disconnect();
      instance.current = null;
      mount.remove();
      if (settled && !graph.destroyed) graph.destroy();
    };
  }, [data, onSelect, instance]);

  return <>{error && <p className="mw-muted" role="alert">{error}</p>}
    <div className="ec-graph snapshot-canvas" ref={host} role="img" aria-busy={rendering} aria-label={label + '指标依赖图'}/>
  </>;
}

export function MetricSnapshotGraph({nodes, edges, focusId, mode}: GraphProps) {
  const [choice, setChoice] = useState<Selection | null>(null);
  const {index, links, data} = useMemo(() => {
    const index = new Map(nodes.map(node => [node.id, node]));
    const links = edges.filter(edge => index.has(edge.source) && index.has(edge.target))
      .map((edge, position) => ({...edge, id: 'relation/' + position}));
    const data: GraphData = {
      nodes: [...index.values()].map(node => ({id: node.id, data: {label: node.label, kind: node.tone ?? 'document'}})),
      edges: links.map(edge => ({id: edge.id, source: edge.source, target: edge.target, data: {label: edge.label}})),
    };
    return {index, links, data};
  }, [nodes, edges]);
  const focus = index.get(focusId || '') ?? nodes[0];
  if (!focus) return <p className="mw-muted">此版本未留存可展示的依赖与证据。</p>;
  const node = choice?.type === 'node' ? index.get(choice.id) : undefined;
  const link = choice?.type === 'edge' ? links.find(edge => edge.id === choice.id) : undefined;
  const endpoints = (edge: SnapshotEdge) => index.get(edge.source)!.label + ' → ' + index.get(edge.target)!.label;

  return <div className="snapshot-graph" role="group" aria-label="版本依赖关系">
    <p className="snapshot-hint">{mode && <>{mode}。</>}点击节点或连线查看详情，可缩放与拖动。</p>
    <DependencyCanvas data={data} label={focus.label} onSelect={setChoice}/>
    {(node || link) && <section className="snapshot-inspection" role="status">
      <div><strong>{node ? node.kind + ' · ' + node.label : link?.label}</strong>
        <button type="button" onClick={() => setChoice(null)}>收起详情</button></div>
      {link && <p>{endpoints(link)}</p>}{(node?.detail || link?.detail) && <pre>{node?.detail || link?.detail}</pre>}
    </section>}
    <details className="snapshot-relations"><summary>全部关系 · {links.length}</summary>
      <h4>节点</h4><ul>{[...index.values()].map(item => <li key={item.id}>
        <button type="button" aria-label={item.kind + ' ' + item.label} aria-pressed={node?.id === item.id}
          onClick={() => setChoice({type: 'node', id: item.id})}><small>{item.kind}</small> <span>{item.label}</span></button>
      </li>)}</ul>
      {links.length > 0 && <><h4>连线</h4><ul>{links.map(edge => <li key={edge.id}>
        <button type="button" aria-pressed={link?.id === edge.id} onClick={() => setChoice({type: 'edge', id: edge.id})}>
          {endpoints(edge)} <small>{edge.label}</small></button>
      </li>)}</ul></>}
    </details>
    {!links.length && <p className="mw-muted">此版本未登记关联关系。</p>}
  </div>;
}
