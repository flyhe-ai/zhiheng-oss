"""Synthetic transport exercises the real parser, without model calls or credentials."""
import httpx
import pytest
from kgsp.model_service import ModelService
from kgsp.kb.service import Problem

KEY='private-fixture-12345'
CFG={'base_url':'https://fixture.invalid','model':'fixture','api_key':KEY}

@pytest.mark.parametrize('case,expected',[
    (401,'HTTP 401'),(429,'HTTP 429'),(503,'HTTP 503'),('connect_timeout','连接模型网关超时'),
    ('read_timeout','读写超时'),('connect','未能建立'),('interrupted','通信中断'),('envelope','网关响应不是有效 JSON'),
    ('shape','缺少有效的消息正文'),('truncated','长度上限'),('content','正文不是有效 JSON'),('secret_id','HTTP 401')])
def test_gateway_errors_are_specific_and_redacted(monkeypatch,case,expected):
    calls=[]
    def post(self,*args,**kwargs):
        calls.append(1)
        errors={'connect_timeout':httpx.ConnectTimeout,'read_timeout':httpx.ReadTimeout,'connect':httpx.ConnectError,'interrupted':httpx.ReadError}
        if case in errors:raise errors[case](KEY)
        headers={'X-Request-ID':KEY if case=='secret_id' else 'req-fixture42'}
        if isinstance(case,int) or case=='secret_id':return httpx.Response(case if isinstance(case,int) else 401,text=KEY,headers=headers)
        if case=='envelope':return httpx.Response(200,text=KEY,headers=headers)
        choice={'finish_reason':'length' if case=='truncated' else 'stop','message':{'content':KEY}}
        return httpx.Response(200,json={'choices':[] if case=='shape' else [choice]},headers=headers)
    monkeypatch.setattr(httpx.Client,'post',post)
    with pytest.raises(Problem) as exc:ModelService(credential_backend=False).complete('synthetic',{},CFG)
    text=str(exc.value)
    assert exc.value.status==502 and expected in text and KEY not in text and calls==[1]
    if case in (401,429,503,'envelope','shape','content','truncated'):assert 'req-fixture42' in text
