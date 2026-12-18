"""Static filter evidence from the selected aggregation of a frozen Metabase query."""
import json


def _literal(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _parts(clause):
    if not isinstance(clause, list) or not clause or not isinstance(clause[0], str):
        raise ValueError('无效 MBQL 子句')
    args = clause[1:]
    if args and isinstance(args[0], dict):
        args = args[1:]
    return clause[0].lower(), args


class MbqlFilters:
    def __init__(self, report, fields):
        self.report = report
        self.fields = {f['field_id']: '.'.join(str(x) for x in (f.get('table'), f.get('field')) if x)
                       for f in fields if isinstance(f, dict) and 'field_id' in f}

    def render(self, expr):
        if not isinstance(expr, list):
            return _literal(expr)
        op, args = _parts(expr)
        if op == 'field' and args:
            key = args[0]
            if type(key) not in {int, str}:
                raise ValueError('未识别字段引用')
            # Keep temporal bucketing, join aliases and other semantic field options.
            options = next((v for v in expr[1:] if isinstance(v, dict)), {})
            options = {k: v for k, v in options.items() if not k.startswith('lib/')}
            label = self.fields.get(key) or (f'字段 #{key}' if isinstance(key, int) else key)
            return label + (' ' + _literal(options) if options else '')
        if op in {'and', 'or'} and args:
            return '(' + (' ' + op.upper() + ' ').join(self.render(a) for a in args) + ')'
        if op == 'not' and len(args) == 1:
            return 'NOT (' + self.render(args[0]) + ')'
        if op in {'is-null', 'not-null', 'is-empty', 'not-empty'} and len(args) == 1:
            return self.render(args[0]) + ' ' + {
                'is-null': 'IS NULL', 'not-null': 'IS NOT NULL', 'is-empty': 'IS EMPTY', 'not-empty': 'IS NOT EMPTY'}[op]
        if op in {'=', '!=', '<', '>', '<=', '>='} and len(args) == 2 and None not in args:
            return self.render(args[0]) + ' ' + op + ' ' + self.render(args[1])
        if op == 'between' and len(args) == 3:
            return self.render(args[0]) + ' BETWEEN ' + self.render(args[1]) + ' AND ' + self.render(args[2])
        if op in {'=', '!=', 'contains', 'starts-with', 'ends-with', 'time-interval', 'relative-datetime',
                  'datetime', 'value', 'expression', 'aggregation', 'case', '+', '-', '*', '/'}:
            # Preserve Metabase semantics for multi-value equality, NULL and comparison options.
            return _literal(expr)
        raise ValueError('未支持的 MBQL 运算')

    def predicate(self, kind, scope, clause):
        try:
            text = self.render(clause)
            if not isinstance(clause, list):
                raise ValueError('无效 MBQL 谓词')
        except ValueError:
            self.report.gap(scope + ' 有未解析的 MBQL 条件。')
        else:
            if '{{' in text:
                self.report.add('parameter', scope, text)
                self.report.gap('参数的运行时取值未冻结。')
            else:
                self.report.add(kind, scope, text)

    def metric(self, clause, scope):
        op, args = _parts(clause)
        if op == 'aggregation-options' and args:
            self.metric(args[0], scope)
        elif op in {'count-where', 'sum-where', 'share'}:
            wanted = 2 if op == 'sum-where' else 1
            if len(args) != wanted:
                self.report.gap('条件聚合缺少可定位的谓词。')
                return
            self.predicate('metric', scope + ' · ' + op, args[-1])
        elif op == 'case':
            self.report.add('definition', scope + ' · 计算分支', _literal(clause))
        elif op in {'count', 'sum', 'avg', 'min', 'max', 'distinct', 'stddev', '+', '-', '*', '/'}:
            for arg in args:
                if isinstance(arg, list) and _parts(arg)[0] != 'field':
                    self.metric(arg, scope)
        else:
            self.report.gap('当前聚合或自定义表达式未完全解析。')

    def stages(self, query, measure, name, prefix='MBQL'):
        stages = query.get('stages') or [query.get('query', {})]
        if not isinstance(stages, list) or not stages:
            raise ValueError('无效查询阶段')
        aggregates = []
        aggregate_scope = prefix
        grouped = False
        for index, stage in enumerate(stages, 1):
            if not isinstance(stage, dict):
                raise ValueError('无效阶段')
            source = stage.get('source-table')
            label = f'{prefix} 阶段 {index}' + (f'（来源 {source}）' if source else '')
            if stage.get('source-card') or (isinstance(source, str) and source.startswith('card__')):
                self.report.gap(label + ' 引用了已保存问题，其上游条件未展开。')
            elif isinstance(stage.get('source-query'), dict):
                self.stages({'query': stage['source-query']}, None, None, prefix=label + ' 子查询')
            elif index == 1 and source is None:
                self.report.gap(label + ' 缺少可解析的来源。')
            for clause in stage.get('filters') or []:
                self.predicate('having' if grouped else 'where', label, clause)
            if stage.get('filter') is not None:
                self.predicate('having' if grouped else 'where', label, stage['filter'])
            for join in stage.get('joins') or []:
                if not isinstance(join, dict):
                    raise ValueError('无效关联')
                join_scope = label + ' · JOIN ' + str(join.get('alias') or join.get('source-table') or '')
                for clause in join.get('conditions') or []:
                    self.predicate('join', join_scope, clause)
                if join.get('condition') is not None:
                    self.predicate('join', join_scope, join['condition'])
                if not (join.get('conditions') or join.get('condition')) or join.get('source-query') or join.get('source-card'):
                    self.report.gap(join_scope + ' 的关联来源或约束未完全解析。')
            if stage.get('aggregation'):
                aggregates = stage['aggregation']
                aggregate_scope = label
                grouped = True
            if stage.get('expressions') or 'native' in stage:
                self.report.gap(label + ' 的自定义表达式或嵌套原生阶段未完全展开。')
        if measure is None and prefix != 'MBQL':
            return
        matches = [a for a in aggregates if a == measure]
        if len(matches) != 1 and name:
            matches = [a for a in aggregates if isinstance(a, list) and any(
                isinstance(v, dict) and name in (v.get('name'), v.get('display-name')) for v in a)]
        if len(matches) == 1:
            self.metric(matches[0], aggregate_scope)
        else:
            self.report.gap('未能唯一绑定当前 MBQL 度量。')
