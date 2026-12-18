import {useId, type KeyboardEvent, type ReactNode} from 'react';

export type DetailTab = {key:string; label:string; children:ReactNode};

export function ObjectDetailTabs({items,selected,onSelect}:{
  items:DetailTab[]; selected:string; onSelect:(value:string)=>void;
}) {
  const id=useId();
  const current=items.find(item=>item.key===selected)||items[0];
  if(!current)return null;
  function navigate(event:KeyboardEvent<HTMLButtonElement>, index:number) {
    let next:number;
    switch(event.key){
      case 'ArrowRight': next=(index+1)%items.length; break;
      case 'ArrowLeft': next=(index+items.length-1)%items.length; break;
      case 'Home': next=0; break;
      case 'End': next=items.length-1; break;
      default: return;
    }
    event.preventDefault();
    onSelect(items[next].key);
    document.getElementById(id+'-'+items[next].key)?.focus();
  }
  return <>
    <div className="object-detail-nav" role="tablist" aria-label="对象详情">
      {items.map((item,index)=><button key={item.key} id={id+'-'+item.key} role="tab"
        tabIndex={current.key===item.key?0:-1} aria-selected={current.key===item.key}
        aria-controls={current.key===item.key?id+'-panel':undefined}
        className={current.key===item.key?'selected':''} onKeyDown={e=>navigate(e,index)}
        onClick={()=>onSelect(item.key)}>{item.label}</button>)}
    </div>
    <div id={id+'-panel'} role="tabpanel" aria-labelledby={id+'-'+current.key}>{current.children}</div>
  </>;
}
