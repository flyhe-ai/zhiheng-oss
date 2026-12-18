import React from 'react';
import type {ReactNode} from 'react';
import {kindLabels, type Kind} from './MetricWorkbenchModel';
import './ecommerce.css';

export type MetricFamilyCard = {
  id: string; label: string; kind: Kind; formula: string; grain: string; unit: string;
  edition?: string; upstreams: {id: string; label: string; canOpen: boolean}[];
};

export const familyKindOrder: Kind[] = ['atomic', 'derived', 'composite', 'unclassified'];

export function MetricFamilyCards({label, cards, selectedId, onSelect, onOpen, trialFor, showTitle = true}: {
  label: string; cards: MetricFamilyCard[]; selectedId: string; showTitle?: boolean;
  onSelect: (id: string) => void; onOpen: (id: string) => void; trialFor: (id: string) => ReactNode;
}) {
  return <section className="ec-family" aria-label={label}>{showTitle && <h2>{label}</h2>}
    {familyKindOrder.map(kind => {
      const group = cards.filter(card => card.kind === kind);
      if (!group.length) return null;
      return <section key={kind} className="ec-family-group" aria-label={kindLabels[kind]}>
        <div className="ec-family-kind"><h3>{kindLabels[kind]}</h3><span>{group.length}</span></div>
        <div className="ec-family-list">{group.map(card => {
          const grain = card.grain === 'day' ? '按日' : card.grain === 'hour' ? '按小时' : card.grain;
          return <article key={card.id} data-metric-id={card.id} className={'ec-family-node' + (card.id === selectedId ? ' selected' : '')}>
            <div className="ec-node-title"><button type="button" aria-label={'选择' + card.label}
              aria-pressed={card.id === selectedId} onClick={() => onSelect(card.id)}>{card.label}</button>
              <span>{[grain, card.unit, card.edition].filter(Boolean).join(' · ')}</span></div>
            <div className="ec-node-controls">{trialFor(card.id)}</div>
            <p className="ec-node-formula"><span>公式</span> <code>{card.formula || '未登记'}</code></p>
            <div className="ec-node-origin"><span>上游 {card.upstreams.length ? card.upstreams.map((ref, index) =>
              <React.Fragment key={ref.id}>{index > 0 && '、'}{ref.canOpen
                ? <button type="button" aria-label={'查看上游' + ref.label} onClick={() => onOpen(ref.id)}>{ref.label}</button>
                : <code>{ref.label}</code>}</React.Fragment>) : kind === 'atomic' ? '无' : '未登记'}</span><code>{card.id}</code></div>
          </article>;
        })}</div>
      </section>;
    })}
  </section>;
}
