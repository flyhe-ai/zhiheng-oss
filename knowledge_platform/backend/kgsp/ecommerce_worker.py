"""One bounded trial at a time; a lost remote operation is never auto-retried."""
import json
import threading
import time
from datetime import date
from decimal import Context, Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from . import gmv_family
from .kb.auth import principal
from .kb.service import Problem
from .warehouse import WarehouseError

_HOURS = frozenset(f'{hour:02d}' for hour in range(24))


def _receipt_count(row, field):
    value = row.get(field)
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    raise WarehouseError('invalid_result', f'{field} 须为非负整数。')


def _receipt_decimal(row, field, scale):
    if field not in row:
        raise WarehouseError('invalid_result', f'试算结果缺少 {field}。')
    raw = row[field]
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (Decimal, int, str)):
        raise WarehouseError('invalid_precision', f'{field} 须为精确十进制数。')
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise WarehouseError('invalid_values', f'{field} 不是十进制数。') from None
    if not value.is_finite():
        raise WarehouseError('invalid_values', f'{field} 须为有限数值。')
    try:
        fixed = value.quantize(Decimal(1).scaleb(-scale), context=Context(prec=38))
    except InvalidOperation:
        raise WarehouseError('invalid_precision', f'{field} 超出 DECIMAL(38, {scale}) 范围。') from None
    if fixed != value:
        raise WarehouseError('invalid_precision', f'{field} 超出 {scale} 位小数。')
    return fixed.copy_abs() if fixed.is_zero() else fixed


def _group_amount(row, field, prefix=''):
    source_rows = _receipt_count(row, prefix + 'source_rows')
    null_values = _receipt_count(row, prefix + 'null_values')
    if null_values > source_rows or (not prefix and source_rows == 0):
        raise WarehouseError('invalid_result', '来源行数与空金额行数不符。')
    amount = _receipt_decimal(row, field, 2)
    if (amount is None) != (source_rows == null_values):
        raise WarehouseError('invalid_result', f'{field} 与分组的非空金额行数不符。')
    return amount, source_rows, null_values


def _comparison_fields(row, current):
    previous, previous_rows, previous_nulls = _group_amount(row, 'previous_value', 'previous_')
    if previous_rows == 0:
        reason = gmv_family.MISSING_PREVIOUS
    elif previous is None:
        reason = gmv_family.NULL_PREVIOUS
    elif previous == 0:
        reason = gmv_family.ZERO_PREVIOUS
    elif current is None:
        reason = gmv_family.NULL_CURRENT
    else:
        reason = None
    value = _receipt_decimal(row, 'value', gmv_family.RATE_SCALE)
    if ('comparison_reason' not in row or row['comparison_reason'] != reason
            or (value is None) != (reason is not None)):
        raise WarehouseError('invalid_result', '环比数值或空值原因与本日、前日金额不符。')
    if reason is None:
        # 以两项 DECIMAL(38,2) 独立复算，避免 Python 默认 28 位精度截断金额。
        with localcontext(Context(prec=84, rounding=ROUND_HALF_UP)):
            actual_rate = (current - previous) * 100 / previous
            expected = actual_rate.quantize(Decimal(1).scaleb(-gmv_family.RATE_SCALE))
        if value != expected:
            raise WarehouseError('invalid_result', '环比百分比与两日 GMV 复算结果不符。')
    return {'value': format(value, 'f') if value is not None else None,
            'current_value': format(current, 'f') if current is not None else None,
            'previous_value': format(previous, 'f') if previous is not None else None,
            'comparison_reason': reason, 'previous_source_rows': previous_rows, 'previous_null_values': previous_nulls}


def _family_rows(rows, plan, metric_id):
    """source_rows counts item lines; null_values counts their raw NULL amounts.

    The rate reports these counts for its business date and previous_ counts for the prior date.
    Its SQL invalid_values covers both dates, so a failed cast on either side rejects the rate.
    """
    req = plan['request']
    hourly = metric_id == gmv_family.HOURLY
    comparison = metric_id == gmv_family.DAY_CHANGE_RATE
    if plan['unit'] != ('%' if comparison else '元'):
        raise WarehouseError('invalid_result', '试算返回单位与指标不符。')
    if hourly and len(rows) > 24:
        raise WarehouseError('too_many_rows', '分小时 GMV 最多返回 24 行。')
    seen, cleaned, null_count = set(), [], 0
    for row in rows:
        day = str(row.get('business_date', ''))
        try:
            canonical = date.fromisoformat(day).isoformat()
        except ValueError:
            canonical = None
        if canonical != day or not req['start'] <= day <= req['end']:
            raise WarehouseError('invalid_result', '试算返回的业务日期无效或超出请求范围。')
        hour = row.get('business_hour') if hourly else None
        if hourly and (not isinstance(hour, str) or hour not in _HOURS):
            raise WarehouseError('invalid_result', '下单小时须为 00 至 23 的两位字符串。')
        key = (day, hour)
        if key in seen:
            raise WarehouseError('invalid_result', '试算返回了重复的业务日期或小时分组。')
        seen.add(key)
        if _receipt_count(row, 'invalid_values'):
            raise WarehouseError('invalid_values', '发现不可转换的商品行金额，试算结果未发布。')
        amount, source_rows, null_values = _group_amount(row, 'current_value' if comparison else 'value')
        entry = {'business_date': day, 'source_rows': source_rows, 'null_values': null_values}
        if hourly:
            entry['business_hour'] = hour
        if comparison:
            entry.update(_comparison_fields(row, amount))
            null_count += entry['previous_null_values']
        else:
            entry['value'] = format(amount, 'f') if amount is not None else None
        cleaned.append(entry)
        null_count += null_values
    return cleaned, null_count


def _legacy_rows(rows, plan):
    seen, cleaned, null_count = set(), [], 0
    for row in rows:
        day = str(row['business_date'])
        if day in seen or not plan['request']['start'] <= day <= plan['request']['end']:
            raise WarehouseError('invalid_result', '结果日期重复或超出请求范围。')
        seen.add(day)
        if int(row['invalid_values']) > 0:
            raise WarehouseError('invalid_values', '发现不可转换金额或空订单标识，试算结果未发布。')
        value = row['value']
        if value is not None:
            if isinstance(value, float):
                raise WarehouseError('invalid_precision', '数仓返回浮点金额或计数，需核对字段类型。')
            value = str(value) if plan['unit'] == '元' else int(value)
            if not Decimal(str(value)).is_finite():
                raise WarehouseError('invalid_values', '数仓返回无效数值。')
        null_count += int(row['null_values'])
        cleaned.append({'business_date': day, 'value': value, 'source_rows': int(row['source_rows']), 'null_values': int(row['null_values'])})
    return cleaned, null_count


def result_receipt(rows, plan):
    if len(rows) > 31:
        raise WarehouseError('too_many_rows', '结果超出日期窗口行数限制。')
    metric_id = plan['request'].get('metric_id', plan.get('metric_id'))
    if metric_id in gmv_family.TRIAL_METRICS:
        cleaned, null_count = _family_rows(rows, plan, metric_id)
    else:
        cleaned, null_count = _legacy_rows(rows, plan)
    return {'rows': cleaned, 'scope': 'trial', 'data_state': 'available' if cleaned else 'no_data',
            'unit': plan['unit'], 'warnings': (['存在空值，保留 NULL 语义；结果需核验。'] if null_count else []) +
            ([] if cleaned else ['所选快照及业务日期没有数据；未补零、未自动回退分区。']),
            'engine': 'DuckDB · 合成数据' if plan.get('data_source') == 'demo' else 'Spark / Kyuubi', 'timezone': plan['timezone'], 'published': False}


class EcommerceWorker:
    def __init__(self, service, warehouse):
        self.service, self.store, self.warehouse = service, service.store, warehouse
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def step(self):
        with self.store.transaction() as db:
            db.execute("UPDATE kp_ec_runs SET state='outcome_unknown',error='服务中断，未确认远端任务状态；不会自动重试。',error_code='worker_interrupted',finished=? WHERE state IN ('running','cancel_requested') AND heartbeat<?", (time.time(), time.time() - 120))
            row = db.execute("SELECT * FROM kp_ec_runs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if not row:
                return False
            row = dict(row)
            db.execute("UPDATE kp_ec_runs SET state='running',started=?,heartbeat=? WHERE id=?", (time.time(), time.time(), row['id']))
        plan = json.loads(row['plan'])

        def cancelled():
            with self.store.transaction() as db:
                db.execute('UPDATE kp_ec_runs SET heartbeat=? WHERE id=?', (time.time(), row['id']))
                state = db.execute('SELECT state FROM kp_ec_runs WHERE id=?', (row['id'],)).fetchone()[0]
            return self.stop.is_set() or state != 'running'

        try:
            actor = principal(self.store.one('SELECT * FROM users WHERE id=?', (row['actor_id'],)))
            self.service.check_plan(plan, actor, execute=True)
            rows = (self.warehouse.execute_trial(plan, cancelled) if plan.get('data_source') == 'demo'
                    else self.warehouse.execute(plan['sql'], cancelled))
            with self.store.transaction() as db:
                actor = principal(db.execute('SELECT * FROM users WHERE id=?', (row['actor_id'],)).fetchone())
                self.service.check_plan(plan, actor, execute=True)
                result = result_receipt(rows, plan)
                state = db.execute('SELECT state FROM kp_ec_runs WHERE id=?', (row['id'],)).fetchone()[0]
                if state == 'cancel_requested':
                    db.execute("UPDATE kp_ec_runs SET state='cancelled',error='查询已结束，取消请求后未发布结果。',finished=? WHERE id=?", (time.time(), row['id']))
                elif state == 'running':
                    db.execute("UPDATE kp_ec_runs SET state='succeeded',result=?,finished=? WHERE id=?", (json.dumps(result, ensure_ascii=False), time.time(), row['id']))
        except Exception as exc:
            if isinstance(exc, WarehouseError):
                state, code, message = exc.state, exc.code, str(exc)
            elif isinstance(exc, Problem):
                state, code, message = 'failed', 'source_or_permission_changed', str(exc)
            else:
                state, code, message = 'failed', 'invalid_result', '试算结果无法核验，请检查结果类型与运行状态。'
            with self.store.transaction() as db:
                db.execute('UPDATE kp_ec_runs SET state=?,error=?,error_code=?,finished=? WHERE id=? AND state IN (\'running\',\'cancel_requested\')', (state, message, code, time.time(), row['id']))
        return True

    def loop(self):
        while not self.stop.is_set():
            try:
                if self.step():
                    continue
            except Exception:
                pass
            self.stop.wait(.5)
