"""Fixed trial templates derived from the checked ecommerce GMV definition."""
from datetime import date, datetime, timedelta
from textwrap import indent
from zoneinfo import ZoneInfo

from .kb.service import Problem


BASE = 'ec_gmv'
SELECTED_DAY = 'ec_gmv_selected_day'
DAILY = 'ec_gmv_daily'
HOURLY = 'ec_gmv_hourly'
DAY_CHANGE_RATE = 'ec_gmv_day_change_rate'
TRIAL_METRICS = frozenset((SELECTED_DAY, DAILY, HOURLY, DAY_CHANGE_RATE))

RATE_SCALE = 6
MISSING_PREVIOUS = '前一自然日无明细'
NULL_PREVIOUS = '前一自然日商品行金额全部为 NULL'
ZERO_PREVIOUS = '前一自然日 GMV 为零'
NULL_CURRENT = '本日商品行金额全部为 NULL'

_DAY = 'SUBSTRING(CAST(order_time AS STRING), 1, 10)'
_HOUR = 'SUBSTRING(CAST(order_time AS STRING), 12, 2)'
_AMOUNT = 'TRY_CAST(order_amt AS DECIMAL(38, 2))'


def family_nodes(base: dict) -> list[dict]:
    """Project the five catalog nodes without mutating the versioned base item."""
    if base['id'] != BASE:
        raise Problem('GMV 分层须绑定基础指标 ec_gmv。', 409)
    common = {'grain': 'day', 'unit': base['unit'], 'can_trial': base['can_trial']}
    derived = {**common, 'kind': 'derived', 'window': 'single_day'}
    return [
        {**common, 'id': BASE, 'label': base['label'], 'kind': 'atomic', 'window': 'range',
         'depends_on': [], 'description': base['definition'], 'formula': 'SUM(order_amt)'},
        {**derived, 'id': SELECTED_DAY, 'label': '单日GMV', 'depends_on': [BASE],
         'description': '汇总所选业务日符合基础 GMV 口径的商品行金额。',
         'formula': '所选下单日的电商 GMV'},
        {**derived, 'id': DAILY, 'label': 'GMV日分布', 'window': 'range', 'depends_on': [BASE],
         'description': '在同一快照内按下单日汇总，日期区间最多 31 天。',
         'formula': '按下单自然日分组汇总商品行金额'},
        {**derived, 'id': HOURLY, 'label': '分小时GMV', 'grain': 'hour', 'depends_on': [BASE],
         'description': '在所选业务日按下单小时汇总，有明细的小时各返回一行。',
         'formula': '按下单日、小时分组汇总商品行金额'},
        {**common, 'id': DAY_CHANGE_RATE, 'label': 'GMV日环比增长率', 'kind': 'composite',
         'window': 'single_day', 'unit': '%', 'depends_on': [SELECTED_DAY],
         'description': '在同一快照比较本日与前一自然日。来源行数和空金额行数按本日统计，前日两项单列。',
         'formula': '（本日单日 GMV − 前一自然日单日 GMV）÷ 前一自然日单日 GMV × 100%'},
    ]


def _grouped_amounts(start: date, end: date, partition: date, hourly: bool = False) -> str:
    hour_column = f'\n      ,{_HOUR} AS business_hour' if hourly else ''
    hour_group = f'\n        ,{_HOUR}' if hourly else ''
    return f"""SELECT {_DAY} AS business_date{hour_column}
      ,SUM({_AMOUNT}) AS value
      ,COUNT(*) AS source_rows
      ,SUM(CASE WHEN order_amt IS NULL THEN 1 ELSE 0 END) AS null_values
      ,SUM(CASE WHEN order_amt IS NOT NULL AND {_AMOUNT} IS NULL THEN 1 ELSE 0 END) AS invalid_values
FROM dws_ec.dws_trade_order_detail
WHERE data_dt = '{partition.isoformat()}'
  AND {_DAY} BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'
  AND (order_create_type <> 10)
GROUP BY {_DAY}{hour_group}"""


def _change_rate(day: date, partition: date) -> str:
    if day == date.min:
        raise Problem('所选日期缺少可表示的前一自然日。')
    # 先限定为相邻两天再取前值。缺前日时窗口不会越过断档，缺本日时外层返回零行。
    grouped = _grouped_amounts(day - timedelta(days=1), day, partition)
    # 前日金额的 1% 作分母，避免放大金额差。异号金额先求非正的比值，避免宽金额相减溢出。
    return f"""SELECT business_date
      ,CAST(
           CASE WHEN (current_value < 0) <> (previous_value < 0)
                THEN current_value / NULLIF(previous_value * 0.01, 0) - 100
                ELSE (current_value - previous_value) / NULLIF(previous_value * 0.01, 0)
           END AS DECIMAL(38, {RATE_SCALE})
       ) AS value
      ,source_rows
      ,null_values
      ,invalid_values + COALESCE(previous_invalid_values, 0) AS invalid_values
      ,current_value
      ,previous_value
      ,CASE
           WHEN previous_source_rows IS NULL THEN '{MISSING_PREVIOUS}'
           WHEN previous_null_values = previous_source_rows THEN '{NULL_PREVIOUS}'
           WHEN previous_value = 0 THEN '{ZERO_PREVIOUS}'
           WHEN null_values = source_rows THEN '{NULL_CURRENT}'
       END AS comparison_reason
      ,COALESCE(previous_source_rows, 0) AS previous_source_rows
      ,COALESCE(previous_null_values, 0) AS previous_null_values
FROM (
    SELECT business_date
          ,value AS current_value
          ,LAG(value) OVER (ORDER BY business_date) AS previous_value
          ,source_rows
          ,null_values
          ,invalid_values
          ,LAG(source_rows) OVER (ORDER BY business_date) AS previous_source_rows
          ,LAG(null_values) OVER (ORDER BY business_date) AS previous_null_values
          ,LAG(invalid_values) OVER (ORDER BY business_date) AS previous_invalid_values
    FROM (
{indent(grouped, ' ' * 8)}
    ) d
) g
WHERE business_date = '{day.isoformat()}'
LIMIT 1"""


def compile_family_sql(metric_id: str, start: date, end: date, partition: date) -> str:
    """Compile only the four additional nodes; callers validate the base source contract."""
    if metric_id not in TRIAL_METRICS:
        raise Problem('未登记的 GMV 分层试算模板。')
    if any(type(d) is not date for d in (start, end, partition)):
        raise Problem('GMV 模板需要业务起止日期和快照日期。')
    if not start <= end <= partition or (end - start).days >= 31:
        raise Problem('业务日期最多 31 天，开始不晚于结束，结束不晚于快照分区。')
    if partition >= datetime.now(ZoneInfo('Asia/Shanghai')).date():
        raise Problem('仅允许查询已结束日期的快照分区。')
    if metric_id != DAILY and start != end:
        raise Problem('该 GMV 指标只支持单个业务日。')
    if metric_id == DAY_CHANGE_RATE:
        return _change_rate(start, partition)
    hourly = metric_id == HOURLY
    grouped = _grouped_amounts(start, end, partition, hourly)
    order = 'business_date\n        ,business_hour' if hourly else 'business_date'
    limit = 24 if hourly else (end - start).days + 1
    return f'{grouped}\nORDER BY {order}\nLIMIT {limit}'
