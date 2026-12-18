"""Recommend a topic for one selected output. A recommendation is not a review decision."""
from __future__ import annotations

import hashlib
import re
import unicodedata


SPECIAL = {'unassigned': '待归组', 'unidentified': '待识别来源', 'archived': '历史归档'}
NAMES = {'gmv': 'GMV', 'valid_orders': '有效单量', 'refund_amount': '退款金额', **SPECIAL}
ALIASES = {
    'gmv': ('电商 GMV', '商品成交额', '商品成交金额', '交易额(GMV)', '成交总额', 'gmv_cny'),
    'valid_orders': ('有效单', '有效单数', '有效订单数', '有效订单量', '有效交易订单数', '电商有效订单量',
                     'valid_order_cnt', 'valid_order_count', 'valid_orders'),
    'refund_amount': ('退款总额', '售后退款金额', '已完成退款金额', 'refund_amt', 'refund_amount'),
}
SEARCH_ALIASES = {'gmv': (*ALIASES['gmv'], '成交金额', '交易额'),
                  'valid_orders': ALIASES['valid_orders'], 'refund_amount': ALIASES['refund_amount']}
CODE_IDS = {'ec_gmv': 'gmv', 'ec_valid_order_cnt': 'valid_orders',
            'ec_after_sales_refund_amt': 'refund_amount', 'ec_refund_amount': 'refund_amount'}


def normalized(value):
    return ''.join(unicodedata.normalize('NFKC', str(value or '')).casefold().split())


LOOKUP = {normalized(label): key for key, name in NAMES.items() if key not in SPECIAL
          for label in (name, *ALIASES[key])}


def dynamic_id(name, domain=''):
    material = normalized(domain) + '\x00' + normalized(name)
    return 'topic_' + hashlib.sha256(material.encode()).hexdigest()[:24]


def family(label):
    word = normalized(label)
    # Keep ratios, attributions and calculations over GMV separate from a monetary output.
    word = re.sub(r'^(?:(?:实时|当日|今日|昨日|当月|本月|上月|上周|本年|同期|分小时))+', '', word)
    if re.fullmatch(r'(?:(?:year|month|day|today|yesterday|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)_)?gmv(?:_cny)?', word):
        return 'gmv'
    if re.fullmatch(r'(?:(?:商城|平台|售后|申请|已完成|成功|累计|退款流水))*退款(?:商品|处理中)?(?:金额|总额)(?:\(元\))?', word):
        return 'refund_amount'
    return LOOKUP.get(word)


def reference_family(formula):
    # A direct field reference or its sum preserves the measure. A denominator,
    # comparison or predicate referencing that field does not.
    expr = str(formula or '').strip().casefold()
    summed = re.fullmatch(r'sum\s*\(\s*([^()]+?)\s*\)', expr)
    if summed:
        expr = summed[1]
    column = re.fullmatch(r'(?:(?:[\w]+|[`"][^\s.`"]+[`"])\s*\.\s*)*[`"]?([\w]+)[`"]?', expr)
    return family(column[1]) if column else None


_GENERIC = re.compile(r'(?:聚合|指标|输出|字段|column|output|aggregation|metric)[_\s-]*\d*'
                      r'|num|cnt|amount|count|sum|value|total|orders|合计|总计|小计|横行合计|数量|金额|'
                      r'非常满意|满意|一般|不满意|非常不满意|未评价', re.I)
_DIMENSION = re.compile(r'(?:^|_)(?:id|no|code|name|date|dt|flag|status|country|channel|brand|rank)(?:_\d+)?$|'
                        r'(?:编号|订单号|流水号|名称|日期|标识|标签|省份|类目|状态|供应商)$', re.I)
_PRICE = {'per_customer_amount', 'average_order_value', 'aov', '每单平均支付金额'}


def automatic_topic(row):
    """row carries scalar classification, formula_hint, measure, card_name and domain."""
    if not row['intake_active']:
        return 'archived', SPECIAL['archived']
    code = row['origin'] == 'code_metric'
    measure = str(row.get('measure') or '').strip()
    formula = row.get('formula_hint') or ''
    if (not code and (row.get('classification') == 'report_needs_metric_review' or not measure)
            or not measure and not formula):
        return 'unidentified', SPECIAL['unidentified']

    # A code label describes one definition; the card title may describe dozens.
    label = row['name'].strip() if code else measure
    output_family = family(label)
    direct = reference_family(formula)
    known = CODE_IDS.get(row.get('metric_id')) if code else None
    explicit = {key for key in (known, output_family, direct) if key}
    if len(explicit) > 1:
        return 'unassigned', SPECIAL['unassigned']
    known = known or output_family
    if not known and (not code or label == measure):
        known = direct
    # A single named GMV report may expose the amount field under its original name.
    # Require a simple sum of an amount as independent evidence for that title.
    if (not known and not code and row['name'] == row.get('card_name')
            and family(row['name']) == 'gmv'
            and re.fullmatch(r'\s*sum\s*\(\s*(?:\w+\.)?[`"]?(?:order_(?:fee|amt)|pay_amount)[`"]?\s*\)\s*',
                             formula, re.I)):
        known = 'gmv'
    if known:
        # A monetary label on a count is ambiguous; an explicitly selected
        # amount field cannot substantiate an order count either.
        if (known in {'gmv', 'refund_amount'} and (re.match(r'\s*(?:count\s*\(|\["(?:count|distinct)")', formula, re.I)
                or re.search(r'订单[数量]|单量|(?:^|_)orders(?:$|_cnt|_count)', label, re.I))
                or known == 'valid_orders' and re.fullmatch(
                    r'\s*sum\s*\(\s*[\w.]*_(?:amt|amount|fee)\s*\)\s*', formula, re.I)):
            return 'unassigned', SPECIAL['unassigned']
        return known, NAMES[known]
    if normalized(label) in _PRICE:
        label = '客单价'
    if (not label or len(label) > 120 or _GENERIC.fullmatch(label) or _DIMENSION.search(label)
            or not re.search(r'[\w\u3400-\u9fff]', label) or label.isdecimal()
            or re.match(r'^(?:sum|avg|count|min|max|coalesce|case)\s*[ (]', label, re.I)):
        return 'unassigned', SPECIAL['unassigned']
    return dynamic_id(label, row.get('domain')), label
