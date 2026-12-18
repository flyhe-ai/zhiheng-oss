"""Execute an already validated draft and a separate compiler baseline read-only."""
from datetime import date
from decimal import Decimal, InvalidOperation
import json
import time

from .ecommerce_worker import result_receipt
from .kb.auth import principal
from .kb.service import Problem, audit
from .warehouse import WarehouseError


def normalized(rows,request):
    if not isinstance(rows,list) or len(rows)>31:raise ValueError()
    result={}
    for row in rows:
        day=str(row['business_date'])
        if day!=date.fromisoformat(day).isoformat() or not request['start']<=day<=request['end'] or day in result:
            raise ValueError()
        value=row['value']
        if isinstance(value,(float,bool)):raise ValueError()
        amount=Decimal(str(value)) if value is not None else None
        if amount is not None and not amount.is_finite():raise ValueError()
        result[day]=amount
    return result


def reconcile(service,warehouse,key,actor,content_hash,expected_started=None):
    run=service.get(key,actor)
    service.ec.authorize(actor,execute=True)
    if run['state']!='validated' or not run.get('validation',{}).get('passed'):
        raise Problem('须先通过独立样例验证，再进行真实数仓对账。',409)
    service.current(run,actor)
    if content_hash(run)!=run['validation_hash']:
        raise Problem('已验证的开发内容发生变化，必须重新验证。',409)
    baseline=service.ec.preview(dict(run['request'],metric_id='ec_gmv',expected_hash=run['context']['baseline_hash']),actor)
    receipt={'status':'running','passed':False,'scope':'real_warehouse','engine':'Spark / Kyuubi',
             'started':time.time(),'finished':None,'candidate_sql':run['plan']['sql'],
             'baseline_sql':baseline['sql'],'validation_hash':run['validation_hash'],
             'source_hash':run['context']['baseline_hash'],
             'request':{k:run['request'][k] for k in ['start','end','partition']},
             'query_attempts':0,'rows':[],
             'note':'同一快照的两次只读查询；结果不发送模型，不构成业务批准或正式发布。'}
    with service.store.transaction() as db:
        row=db.execute('SELECT payload FROM kp_development_runs WHERE id=?',(key,)).fetchone()
        latest=json.loads(row['payload'])
        previous=latest.get('warehouse_validation')
        if previous:
            if previous['status']=='passed' and previous['validation_hash']==content_hash(latest):return latest
            if not (expected_started is not None and previous['status']=='failed'
                    and previous.get('error_code')=='connection_failed'
                    and previous['started']==expected_started):
                raise Problem('仅可显式重试页面所示的连接失败；请刷新核查回执，不会自动重放。',409)
        elif expected_started is not None:
            raise Problem('没有可重试的连接失败回执。',409)
        if latest['state']!='validated' or content_hash(latest)!=run['validation_hash']:
            raise Problem('开发状态已变化。',409)
        run=latest
        if previous:
            run.setdefault('warehouse_validation_history',[]).append(previous)
        receipt['attempt']=len(run.get('warehouse_validation_history',[]))+1
        run['warehouse_validation']=receipt
        db.execute('UPDATE kp_development_runs SET payload=? WHERE id=?',(json.dumps(run,ensure_ascii=False),key))
        audit(db,actor['username'],'development.warehouse_retried' if previous else 'development.warehouse_started',
              key,{'validation_hash':run['validation_hash'],'attempt':receipt['attempt']})

    def guard():
        fresh=principal(service.store.one('SELECT * FROM users WHERE id=?',(actor['id'],)))
        service.ec.authorize(fresh,execute=True)
        service.current(run,fresh)
        return False

    def execute(sql):
        guard();receipt['query_attempts']+=1;service._save(run)
        rows=warehouse.execute(sql,guard)
        run['warehouse_queries']+=1
        guard()
        return rows

    try:
        candidate=execute(receipt['candidate_sql'])
        reference=execute(receipt['baseline_sql'])
        # The compiler baseline also detects invalid source amounts and source NULLs.
        source=result_receipt(reference,baseline)
        actual=normalized(candidate,run['request']);expected=normalized(reference,run['request'])
        receipt['rows']=[{'business_date':day,
            'actual':None if actual.get(day) is None else str(actual[day]),
            'expected':None if expected.get(day) is None else str(expected[day]),
            'actual_present':day in actual,'expected_present':day in expected,
            'passed':day in actual and day in expected and actual[day]==expected[day]}
            for day in sorted(actual.keys()|expected.keys())]
        receipt['data_state']=source['data_state']
        receipt['warnings']=source['warnings']
        receipt['passed']=bool(expected) and all(row['passed'] for row in receipt['rows'])
        receipt['status']='passed' if receipt['passed'] else 'no_data' if not actual and not expected else 'different'
        receipt['baseline_diagnostics']=source['rows']
    except WarehouseError as exc:
        receipt.update(status='outcome_unknown' if exc.state=='outcome_unknown' else 'failed',
                       error_code=exc.code,error=str(exc))
    except Problem:
        receipt.update(status='failed',error_code='source_or_permission_changed',error='来源或授权已变化，真实对账结果不可使用。')
    except (ValueError,TypeError,KeyError,InvalidOperation):
        receipt.update(status='failed',error_code='invalid_result',error='真实数仓结果的日期、金额精度或结构不符合契约。')
    except Exception:
        receipt.update(status='outcome_unknown',error_code='unexpected_remote_error',error='数仓执行未能确认完成；不会自动重试。')
    receipt['finished']=time.time()
    run['events'].append({'stage':'warehouse','message':'真实数仓对账：'+receipt['status']})
    service._save(run)
    return run
