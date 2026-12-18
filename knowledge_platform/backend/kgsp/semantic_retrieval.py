"""Permission-first lexical/alias retrieval with explicit relationship expansion."""
import re
import time
from .semantic_registry import digest
from .kb.service import Problem, encoded

ALIASES={'ec_gmv':['gmv','成交额','商品成交金额','交易总额'],
         'ec_refund_amount':['退款金额','实际退款','成功退款','退款成功时间'],
         'ec_valid_order_cnt':['有效订单','有效订单量','有效订单数']}
STOP=['是什么','怎么','如何','为什么','请问','一下','帮我','告诉我','昨天','今天','统计','开发','需求','查询']


def tokens(text):
    text=text.casefold()
    for word in STOP:text=text.replace(word,' ')
    words=set(re.findall(r'[a-z_][a-z0-9_.]*',text))
    for part in re.findall(r'[\u4e00-\u9fff]+',text):
        words.update(part[i:i+2] for i in range(len(part)-1))
    return words


class SemanticRetrieval:
    def __init__(self,registry):self.registry=registry

    def retrieve(self,question,actor,release_id=None,limit=8):
        row,payload,records,state=self.registry.active(actor,release_id)
        query=tokens(question);scored=[]
        for record in records:
            if record['kind']=='relation':continue
            label=(record['name']+' '+record['id']).casefold()
            shared=query&tokens(label)
            base_score=4*len(shared)
            score=base_score
            for alias in ALIASES.get(record['id'],[]):
                if alias in question.casefold():score+=30
            if record['name'].casefold() in question.casefold():score+=15
            # Definitions refine an existing lexical hit; they cannot make an
            # unrelated request match merely because every record says “数据”.
            if score:score+=len(query&tokens(encoded(record['definition'])))
            # Definition text may refine a named/aliased hit, but cannot create
            # a hit on generic words such as “过滤” or “规则”.
            if base_score or any(alias in question.casefold() for alias in ALIASES.get(record['id'],[])) or record['name'].casefold() in question.casefold():
                if record['maturity']=='confirmed':score+=3
                scored.append((score,record))
        scored.sort(key=lambda value:(-value[0],value[1]['id']))
        if scored and scored[0][0]>=20:
            floor=scored[0][0]*0.35
            scored=[value for value in scored if value[0]>=floor]
        selected=[dict(record,score=score,matched_by='name_alias') for score,record in scored[:limit]]
        ids={r['id'] for r in selected};base_ids=set(ids);lookup={r['id']:r for r in records}
        links=[]
        for record in records:
            if record['kind']=='relation' and (record.get('source') in base_ids or record.get('target') in base_ids):
                links.append(record)
                for endpoint in record.get('depends_on',[]):
                    if len(selected)<limit and endpoint not in ids and endpoint in lookup:
                        selected.append(dict(lookup[endpoint],score=0,matched_by='relationship'));ids.add(endpoint)
                if len(links)>=8:break
        self.guard(row['id'],state['generation'],[*selected,*links],actor)
        return {'status':'found' if selected else 'not_found','question':question,'release_id':row['id'],
            'content_hash':row['content_hash'],'generation':state['generation'],'algorithm':'lexical_alias_relation_v1',
            'items':selected,'relationships':links,'checked_at':time.time(),
            'notice':'来源声明与参考关系不等于已验证 JOIN；未知或缺证据不自动补全。'}

    def guard(self,key,generation,items,actor):
        row,payload,records,state=self.registry.active(actor,key)
        if state['generation']!=generation:raise Problem('语义版本在处理期间切换，请重新提交。',409)
        lookup={r['id']:r for r in records}
        for item in items:
            if item['id'] not in lookup:raise Problem('回答所依赖的知识已失效或撤权，未返回旧内容。',409)
            expected={k:v for k,v in item.items() if k not in {'score','matched_by'}}
            if digest(expected)!=digest(lookup[item['id']]):raise Problem('语义内容在处理期间改变。',409)
