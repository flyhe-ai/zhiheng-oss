"""P1 regression: a transport sentinel is not a successful Agent response."""
import json
import pytest
from kgsp.harness_stream import read_turn

async def lines(*items):
    for item in items:
        yield 'data: '+(item if isinstance(item,str) else json.dumps(item))
        yield ''

def read(*items):
    import asyncio
    async def consume():
        return [e async for e in read_turn(lines(*items))]
    return asyncio.run(consume())

@pytest.mark.parametrize('last', [('[DONE]',),()])
def test_transport_end_without_completion_is_an_error(last):
    events=read({'type':'response.created'},{'type':'response.in_progress'},*last)
    assert events==[{'type':'error','code':'upstream_incomplete'}]


def test_text_and_success_require_the_response_object():
    events=read({'type':'response.output_text.delta','delta':'word'},
        {'type':'response.completed','response':{'id':'resp_A','status':'completed'}},'[DONE]')
    assert events==[{'type':'delta','text':'word'},{'type':'completed','upstream_id':'resp_A'}]


@pytest.mark.parametrize('body,code', [
    ([{'type':'response.failed','error':{'message':'untrusted upstream detail'}}], 'upstream_failed'),
    (['{'], 'invalid_upstream_event'),
    ([{'type':'response.output_text.delta','delta':None}], 'invalid_upstream_event'),
    ([{'type':'response.completed','response':{'status':'failed','id':'resp_A'}}], 'invalid_upstream_event'),
    ([{'type':'response.completed','response':{'id':'resp_A','status':'completed'}},
      {'type':'response.failed'}], 'invalid_upstream_event'),
])
def test_invalid_or_contradictory_termination_never_reports_success(body,code):
    assert read(*body,'[DONE]')==[{'type':'error','code':code}]
