"""Published semantic context compiled through the established bounded SQL engine."""
from .semantic_registry import digest
from .kb.service import Problem


class SemanticQueries:
    def __init__(self,registry,ecommerce):
        self.registry,self.ec=registry,ecommerce
        ecommerce.semantic=self

    def binding(self,actor,metric_id):
        row,payload,records,state=self.registry.active(actor)
        metric=next((r for r in records if r['id']==metric_id and r.get('metric')),None)
        if not metric:raise Problem('当前发布中没有可访问的指标定义。',404)
        return {'release_id':row['id'],'content_hash':row['content_hash'],'generation':state['generation'],
                'metric_id':metric_id,'metric_hash':metric['metric']['content_hash'],
                'queryable':metric['queryable'],'maturity':metric['maturity']}

    def guard(self,plan,actor):
        binding=plan.get('semantic_binding')
        if not binding:return
        current=self.binding(actor,binding['metric_id'])
        if current!=binding:raise Problem('查询的语义发布、权限或来源已变化；结果已阻断。',409)

    def preview(self,body,actor):
        self.registry.authorize(actor)
        binding=self.binding(actor,body.metric_id)
        if body.release_id and body.release_id!=binding['release_id']:raise Problem('请求版本已不是当前语义发布。',409)
        request={k:getattr(body,k) for k in ['metric_id','start','end','partition']}
        plan=self.ec.preview(request,actor)
        plan['semantic_binding']=binding
        plan['plan_hash']=digest({'binding':binding,'sql':plan['sql'],'request':request})
        return plan

    def enqueue(self,body,actor):
        self.ec.authorize(actor,execute=True)
        if actor.get('credential_kind')=='integration':raise Problem('集成令牌只允许读取语义，不允许执行数仓。',403)
        plan=self.preview(body,actor)
        if not body.expected_plan_hash or body.expected_plan_hash!=plan['plan_hash']:
            raise Problem('请先预览并携带当前发布的计划摘要。',409)
        if not plan['semantic_binding']['queryable']:raise Problem('当前指标尚未具备已确认的可执行定义。',409)
        queued=self.ec.enqueue({**plan['request'],'expected_hash':plan['content_hash']},actor)
        return queued|{'semantic_release':plan['semantic_binding']['release_id'],'plan_hash':plan['plan_hash']}

    def run(self,key,actor):
        value=self.ec.run(key,actor)
        if not value['plan'].get('semantic_binding'):raise Problem('该记录不是统一语义服务查询。',409)
        self.guard(value['plan'],actor)
        return value
