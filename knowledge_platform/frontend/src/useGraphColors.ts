import {useEffect, useMemo, useRef} from 'react';
import {theme, type GlobalToken} from 'antd';
import type {Graph, NodeData} from '@antv/g6';

// Canvas needs resolved colors. Redraw its styles in place to preserve pan, zoom and selection.
export function useGraphColors(nodeFills: (token: GlobalToken) => Record<string, string>, onError: (message: string) => void) {
 const instance = useRef<Graph | null>(null);
 const {token} = theme.useToken();
 const colors = useMemo(() => {
  const fills = nodeFills(token);
  const swatch = (kind: string) => Object.hasOwn(fills, kind) ? fills[kind] : token.colorBgContainer;
  return {
   swatch,
   node: {fill: (node: NodeData) => swatch(String(node.data?.kind)), stroke: token.colorTextSecondary, labelFill: token.colorText, labelFillOpacity: 1},
   edge: {stroke: token.colorTextSecondary, labelFill: token.colorTextSecondary, labelBackgroundFill: token.colorBgContainer, labelBackgroundOpacity: 1},
  };
 }, [token, nodeFills]);

 useEffect(() => {
  const graph = instance.current;
  if (!graph) return;
  const repaint = () => {
   const {node, edge} = graph.getOptions();
   graph.setNode({...node, style: {...node?.style, ...colors.node}});
   graph.setEdge({...edge, style: {...edge?.style, ...colors.edge}});
   void graph.draw().catch(() => {
    if (instance.current === graph) onError('图谱显示更新失败，请刷新后重试。');
   });
  };
  if (graph.rendered) repaint();
  else graph.once('afterrender', repaint);
  return () => { graph.off('afterrender', repaint); };
 }, [colors, onError]);
 return {instance, colors};
}
