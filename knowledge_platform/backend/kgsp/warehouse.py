"""Read-only Spark boundary using the project's explicit ec connection only."""
from __future__ import annotations

import importlib.util
import os
import re
import time
from contextlib import suppress
from pathlib import Path

import yaml

from .store import ROOT


class WarehouseError(Exception):
    def __init__(self, code, message, state='failed'):
        super().__init__(message)
        self.code, self.state = code, state


class SparkWarehouse:
    def __init__(self, config_path=None):
        self.config_path = Path(config_path or os.environ.get('ZHOSS_WAREHOUSE_CONFIG', ROOT / 'config.yaml'))

    def config(self):
        try:
            config = yaml.safe_load(self.config_path.read_text())['connection']['sources']['ec']
            if not all(config.get(k) for k in ['host', 'port', 'username']):
                raise ValueError()
            if config.get('auth', 'NONE') not in {'NONE', 'NOSASL', 'LDAP', 'CUSTOM'}:
                raise ValueError()
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', config.get('database', 'default')):
                raise ValueError()
            return config
        except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
            raise WarehouseError('connection_not_configured', '电商连接配置不可用，请检查项目 config.yaml 的 connection.sources.ec。') from None

    def status(self):
        try:
            self.config()
            configured = True
        except WarehouseError:
            configured = False
        driver = all(importlib.util.find_spec(x) is not None for x in ['pyhive', 'thrift', 'thrift_sasl'])
        return {'source': 'ec', 'engine': 'Spark / Kyuubi', 'configured': configured,
                'driver_available': driver, 'network_tested': False,
                'message': '已发现项目电商配置；连接与表权限以实际试算为准。' if configured else '待配置电商连接。'}

    def connect(self):
        from pyhive import hive
        cfg = self.config()
        # Let PyHive select the transport for the configured HiveServer2/Kyuubi
        # auth mode.  The previous implementation wrapped every mode except
        # NOSASL in a hand-built SASL transport; with the actual EC endpoint's
        # auth=NONE this completed TCP but stalled during Thrift handshake.
        kwargs = {
            'host': cfg['host'],
            'port': int(cfg['port']),
            'username': cfg['username'],
            'database': cfg.get('database', 'default'),
            'auth': cfg.get('auth', 'NONE'),
            'configuration': {'spark.sql.session.timeZone': 'Asia/Shanghai'},
        }
        if cfg.get('password'):
            kwargs['password'] = cfg['password']
        return hive.Connection(**kwargs)

    @staticmethod
    def check_sql(sql):
        import sqlglot
        from sqlglot import exp
        statements = sqlglot.parse(sql, read='spark')
        allowed = {'dws_ec.dws_trade_order_detail'}
        if len(statements) != 1 or not isinstance(statements[0], exp.Select) or statements[0].find(exp.With):
            raise WarehouseError('invalid_sql', '只允许受限 SELECT，不接受自由 SQL 或 CTE。')
        tables = {f'{t.db}.{t.name}' for t in statements[0].find_all(exp.Table)}
        if len(tables) != 1 or not tables <= allowed or not statements[0].args.get('limit'):
            raise WarehouseError('invalid_sql', 'SQL 超出首批表范围或缺少结果上限。')

    def execute(self, sql, cancelled):
        self.check_sql(sql)
        return self._execute(sql, cancelled, max_rows=32)

    def execute_governed(self,sql,tables,cancelled):
        import sqlglot
        from sqlglot import exp
        from .source_connectors import TABLE,EXCLUDED
        if not tables or any(not TABLE.fullmatch(t) or t==EXCLUDED for t in tables):
            raise WarehouseError('invalid_table','指标来源超出授权范围。')
        trees=sqlglot.parse(sql,read='spark')
        if len(trees)!=1 or not isinstance(trees[0],exp.Select) or trees[0].find(exp.With):
            raise WarehouseError('invalid_sql','指标查询只允许受控SELECT。')
        actual={t.db+'.'+t.name for t in trees[0].find_all(exp.Table)}
        limit=trees[0].args.get('limit')
        if actual!=set(tables) or not limit or not limit.expression.is_int or not 1<=int(limit.expression.this)<=501:
            raise WarehouseError('invalid_sql','指标查询表或行数范围不符。')
        return self._execute(sql,cancelled,max_rows=501)

    def describe(self, table):
        """Operational preflight only; this method is never exposed to browser input."""
        if table not in {'dws_ec.dws_trade_order_detail', 'dwd_ec.dwd_trade_df_order_sku_detail', 'dwd_ec.dwd_trade_df_refund_flow_record'}:
            raise WarehouseError('invalid_table', '元数据表范围不允许。')
        return self._execute('DESCRIBE ' + table, lambda: False, max_rows=400)

    def describe_metadata(self, table):
        from .source_connectors import TABLE,EXCLUDED
        if not TABLE.fullmatch(table) or table==EXCLUDED:
            raise WarehouseError('invalid_table','元数据表范围不允许。')
        return self._execute('DESCRIBE '+table,lambda:False,max_rows=400)

    def _execute(self, sql, cancelled, max_rows):
        from TCLIService import ttypes
        conn = cursor = None
        submitted = False
        try:
            if cancelled():
                raise WarehouseError('cancelled', '试算已取消，尚未提交到数仓。', 'cancelled')
            conn = self.connect()
            cursor = conn.cursor()
            if cancelled():
                raise WarehouseError('cancelled', '试算已取消，尚未提交到数仓。', 'cancelled')
            submitted = True  # lost acknowledgement must not be called a confirmed failure
            cursor.execute(sql, async_=True)
            deadline = time.monotonic() + 60
            terminal = {ttypes.TOperationState.FINISHED_STATE, ttypes.TOperationState.CANCELED_STATE,
                        ttypes.TOperationState.ERROR_STATE, ttypes.TOperationState.CLOSED_STATE}
            while True:
                cancel = cancelled()
                if cancel or time.monotonic() > deadline:
                    try:
                        cursor.cancel()
                        state = cursor.poll().operationState
                        if state not in terminal:
                            raise RuntimeError()
                    except Exception:
                        raise WarehouseError('cancel_unconfirmed', '已请求停止，但未确认数仓任务终止；请核查数仓运行记录。', 'outcome_unknown') from None
                    raise WarehouseError('cancelled' if cancel else 'timeout',
                        '试算已取消，数仓操作已结束。' if cancel else '试算超过 60 秒，已确认数仓操作结束。', 'cancelled' if cancel else 'failed')
                status = cursor.poll()
                if status.operationState == ttypes.TOperationState.FINISHED_STATE:
                    break
                if status.operationState in terminal:
                    submitted = False
                    raise WarehouseError('warehouse_query_failed', '数仓拒绝或终止了查询，请核查表权限、字段与函数兼容性。')
                time.sleep(.2)
            columns = [c[0].split('.')[-1] for c in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchmany(max_rows)]
        except WarehouseError:
            raise
        except Exception:
            raise WarehouseError('remote_state_unknown' if submitted else 'connection_failed',
                '连接中断，数仓执行状态未知；请核查运行记录后再决定是否重试。' if submitted else '未能建立电商数仓会话，请检查网络、账号和连接配置。',
                'outcome_unknown' if submitted else 'failed') from None
        finally:
            with suppress(Exception):
                if cursor is not None:
                    cursor.close()
            with suppress(Exception):
                if conn is not None:
                    conn.close()
