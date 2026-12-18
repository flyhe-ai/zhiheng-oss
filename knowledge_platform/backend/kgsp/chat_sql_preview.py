"""Compile a non-executing SQL draft from the current authorized metric contract."""
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from .metric_queries import MetricRequest, compile_metric, integrity_sql
from .semantic_retrieval import ALIASES
from .kb.service import Problem

DATE = r'\d{4}-\d{2}-\d{2}'
SNAP = re.compile(r'(?:快照(?:分区|日期)?|分区)\s*(?:为|是|[：:])?\s*('+DATE+')')
# Consume only conversational glue. A qualifier outside this vocabulary is not
# discarded: a draft under a different filter or grain would be misleading.
GLUE = re.compile(r'业务日期|业务日|快照分区|快照日期|日期|快照|分区|开始|结束|电商|昨天|今天|从|到|至|改为|改成|生成|编写|写|给我|帮我|一下|一个|这个|该指标|请问|请|展示|显示|查看|预览|提供|输出|给出|对应|给个|查询|统计|计算|怎么算|怎么|如何|什么|口径|采用|来自|来源|哪张表|哪个字段|哪些|字段|依据|语句|代码|与|和|过滤规则|怎么|的|是|为|按一级类目|一级类目|按类目|类目|sql|模板|追问|[，。？?！!：:、；;,\.\s]',re.I)


def _dates(text):
    snapshots=SNAP.findall(text)
    business=SNAP.sub('',text)
    days=re.findall(DATE,business)
    for label,offset in [('昨天',1),('今天',0)]:
        if label in business:days.append((datetime.now(ZoneInfo('Asia/Shanghai')).date()-timedelta(days=offset)).isoformat())
    if len(snapshots)>1 or len(days)>2:raise ValueError
    return ([date.fromisoformat(d) for d in days], date.fromisoformat(snapshots[0]) if snapshots else None)


def sql_draft(value,previous,actor,metrics):
    catalog=metrics.catalog(actor)
    if catalog['release_id']!=value['release_id'] or catalog['generation']!=value['generation']:
        raise Problem('语义版本已变化，请重新提问。',409)
    known={m['id']:m for m in catalog['items']}
    context=value['context_question']
    normalized=context.casefold();requested=[]
    for key,m in known.items():
        aliases=[key,m['name'],*ALIASES.get(key,[])]
        if any(a.casefold() in context.casefold() for a in aliases):requested.append(key)
    # Longest aliases first (e.g. 电商GMV before GMV). Do not infer a metric
    # solely because an adjacent relation or a similarly named fact was recalled.
    aliases={a.casefold() for k in requested for a in (k,known[k]['name'],*ALIASES.get(k,[]))}
    for alias in sorted(aliases,key=len,reverse=True):normalized=normalized.replace(alias,' ')
    extra=GLUE.sub('',re.sub(DATE,' ',normalized))
    facts={f['record_id'] for f in value['facts'] if f['maturity']=='confirmed' and f['citation_ids']}
    dims=['category_l1'] if '类目' in context else []
    dates={k:None for k in ('start','end','partition')}
    request={'metric_ids':requested,'dimension_ids':dims,'filters':{},'release_id':value['release_id'],**dates}
    queries=[];status='needs_clarification';message='请说明要生成哪个已确认指标的 SQL，例如：生成电商 GMV 的 SQL。'
    try:
        if not requested or not set(requested)<=facts:raise Problem(message,400)
        if extra:raise Problem('暂不能把全部条件对应到已确认口径。请明确指标、维度及筛选条件，未生成 SQL。',400)
        if len(requested)>6:raise Problem('一次最多预览 6 个指标。',400)
        # An explicit new date overrides the prior range, an isolated snapshot only
        # changes the snapshot. Dates in the prior turn are never mistaken for new ones.
        for part in context.split('；追问：'):
            days,snapshot=_dates(part)
            if days:dates.update(start=days[0],end=days[-1])
            if snapshot:dates['partition']=snapshot
        start,end,part=[dates[k] for k in ('start','end','partition')]
        if start and (start>end or (end-start).days>=31 or (part and end>part) or end==date.max):raise ValueError
        request.update({k:v.isoformat() if v else None for k,v in dates.items()})
        # Authorize and validate the ordinary preview contract. Missing dates use
        # consistent compiler-only sample bounds; those values are never returned.
        anchor=start or part or date(2000,1,1)
        if anchor==date.max:raise ValueError
        complete={**request,'start':(start or anchor).isoformat(),'end':(end or anchor).isoformat(),'partition':(part or end or anchor).isoformat()}
        plan=metrics.preview(MetricRequest(**complete),actor)
        if plan['binding']['generation']!=value['generation']:raise Problem('语义版本已变化，请重新提问。',409)
        for q in plan['queries']:
            sql=compile_metric(q['spec'],request,date_template=True) if None in dates.values() else q['sql']
            queries.append({'metric_id':q['metric_id'],'spec':q['spec'],'sql':sql,'integrity_sql':integrity_sql(q['spec'],sql)})
        if None not in dates.values():status='ready';message='以下是按已确认口径编译的 SQL 预览，尚未执行。'
        else:
            missing='和'.join(label for k,label in [('start','业务日期'),('partition','快照分区')] if not dates[k]);message='待补充'+missing+'；占位符尚未绑定。业务区间包含结束日，:end_exclusive 表示结束日的次日零点。'
    except (ValueError,OverflowError):message='日期无效：请提供有效业务起止日（最多 31 天）以及不早于结束日的快照。'
    except Problem as exc:message=str(exc)
    selected=[f for f in value['facts'] if f['record_id'] in requested] if queries else []
    cited={ref for fact in selected for ref in fact['citation_ids']}
    return {'facts':selected,'citations':[c for c in value['citations'] if c['id'] in cited],
        'status':status,'intent':'sql_preview','answer':message,'query_executed':False,'query_suggestion':None,
        'sql_preview':{'queries':queries,'request':request,'parameterized':bool(queries and status!='ready')}}
