"""Strict document extraction contract and server-owned consistency checks."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError

from .kb.service import Problem, checksum


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Citation(Strict):
    evidence_id: str=Field(min_length=1,max_length=100)
    quote: str=Field(min_length=3,max_length=2000)


class Item(Strict):
    id: str=Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,79}$')
    kind: Literal['entity','metric','property','relation','rule','action']
    name: str=Field(min_length=1,max_length=200)
    description: str=Field(min_length=1,max_length=3000)
    evidence: list[Citation]=Field(min_length=1,max_length=20)
    subject_id: str|None=None
    target_id: str|None=None
    predicate: str|None=Field(default=None,max_length=200)
    metric_id: str|None=Field(default=None,max_length=80)
    check_key: str|None=Field(default=None,max_length=80)
    value: StrictBool|StrictStr|None=None


class Extraction(Strict):
    items: list[Item]=Field(max_length=100)
    uncertainties: list[str]=Field(max_length=40)


def _gmv_scope_supported(item, by_id):
    """Conservative citation gate, not entity resolution or semantic proof."""
    owner=by_id.get(item.subject_id)
    if owner and owner.kind=='metric':
        label=re.sub(r'\s+','',owner.name).lower()
        if label not in {'gmv','电商gmv','ec_gmv'}:
            return False
    # A model-supplied metric_id is never an identity assertion by itself.
    evidence=list(item.evidence)+(list(owner.evidence) if owner else [])
    return any(re.search(r'(?i)(?<![a-z0-9_])(?:ec_)?gmv(?![a-z0-9_])',ref.quote) for ref in evidence)


def validate_extraction(raw,context):
    try: parsed=Extraction.model_validate(raw)
    except (ValidationError,ValueError,TypeError):
        raise Problem('模型输出不符合文档本体契约，整批未登记。',422) from None
    ids={i.id for i in parsed.items}
    if len(ids)!=len(parsed.items):raise Problem('候选标识重复，整批未登记。',422)
    entities={i.id for i in parsed.items if i.kind in {'entity','metric'}}
    by_id={i.id:i for i in parsed.items}
    blocks={b['evidence_id']:b for b in context['evidence']}
    baseline=context['baseline']
    expected={'amount_field':baseline['measure'],'event_time':baseline['event_time'],
              'type_filter':'order_create_type <> 10','unit':baseline['unit'],
              'paid_only':False,'refund_deducted':False,'freight_included':False,
              'aggregation':baseline['aggregation'],'null_policy':'preserve'}
    items=[]
    for item in parsed.items:
        if not item.name.strip() or not item.description.strip():raise Problem('候选名称或描述为空。',422)
        if item.kind in {'property','relation','rule','action'} and item.subject_id not in entities:
            raise Problem('属性、关系、规则或动作缺少有效归属对象，整批未登记。',422)
        if item.kind=='relation' and (item.target_id not in entities or not (item.predicate or '').strip()):
            raise Problem('关系端点或关系名称无效，整批未登记。',422)
        refs=[]
        for ref in item.evidence:
            block=blocks.get(ref.evidence_id)
            if not block or len(ref.quote.strip())<3 or ref.quote not in block['quote']:
                raise Problem('候选证据不存在或引文不在原文中，整批未登记。',422)
            refs.append(block|{'quote':ref.quote,'quote_sha256':checksum(ref.quote)})
        check={'status':'review','message':'引文已逐字校验；语义支持程度仍需审核。'}
        if item.kind=='rule':
            if item.metric_id=='ec_gmv' and not _gmv_scope_supported(item,by_id):
                check={'status':'unknown','message':'GMV 指标归属未被当前引文与对象范围支持；不能仅凭模型 metric_id 套用基线，禁止批准。'}
            elif item.metric_id=='ec_gmv' and item.check_key in expected and item.value is not None:
                value=expected[item.check_key]
                match=type(item.value) is type(value) and item.value==value
                check={'status':'match' if match else 'conflict','key':item.check_key,
                       'baseline':value,'candidate':item.value,'metric_id':'ec_gmv',
                       'baseline_hash':baseline['content_hash'],'baseline_evidence':baseline['evidence'],
                       'message':'结构化规则与当前基线一致；仍需核验原文含义。' if match else '与当前 GMV 口径冲突，禁止批准。'}
            else:check={'status':'unknown','message':'规则未落入受支持的基线检查项，禁止批准，需补充规则契约。'}
        payload=item.model_dump(exclude={'evidence'},exclude_none=True)
        items.append({'payload':payload,'refs':refs,'check':check})
    return items,parsed.uncertainties
