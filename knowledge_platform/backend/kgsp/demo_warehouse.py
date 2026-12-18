"""In-memory GMV fixture. Accept only an exact recompilation of a reviewed trial."""
from datetime import date, timedelta

from . import gmv_family
from .ecommerce import Ecommerce, SOURCE_CONTRACTS
from .warehouse import WarehouseError


class DemoWarehouse:
    def status(self):
        return dict(source="demo", engine="DuckDB", configured=True, demo=True,
                    network_tested=False, driver_available=True,
                    message="本机合成订单，仅支持 GMV 系列试算。未连接企业数仓。")

    def execute(self, sql, cancelled):
        raise WarehouseError("demo_scope", "演示库仅支持 GMV 系列的受控试算。")

    def execute_governed(self, sql, tables, cancelled):
        return self.execute(sql, cancelled)

    def describe(self, table):
        raise WarehouseError("demo_scope", "演示库不提供外部元数据。")

    describe_metadata = describe

    def execute_trial(self, plan, cancelled):
        import duckdb

        request = plan["request"]
        metric = request["metric_id"]
        start, end, partition = (date.fromisoformat(request[field]) for field in ("start", "end", "partition"))
        if metric == gmv_family.BASE and start <= end <= partition and (end-start).days < 31:
            fields = ("table", "measure", "partition_column", "event_time", "aggregation", "filters")
            item = dict(zip(fields, SOURCE_CONTRACTS[metric]), id=metric)
            expected = Ecommerce._metric_sql(item, start, end, partition)
        elif metric in gmv_family.TRIAL_METRICS:
            expected = gmv_family.compile_family_sql(metric, start, end, partition)
        else:
            raise WarehouseError("demo_scope", "请选择 GMV 系列试算。")
        if plan.get("sql") != expected or plan.get("data_source") != "demo":
            raise WarehouseError("invalid_sql", "试算计划与本地模板不匹配。")
        if cancelled():
            raise WarehouseError("cancelled", "已取消。", "cancelled")
        with duckdb.connect(":memory:", config={"enable_external_access": "false", "threads": 2,
                                                "memory_limit": "128MB"}) as conn:
            conn.execute("CREATE SCHEMA dws_ec")
            conn.execute("""CREATE TABLE dws_ec.dws_trade_order_detail
                (order_time TIMESTAMP, order_amt DECIMAL(18,2), order_create_type INTEGER, data_dt VARCHAR)""")
            rows = []
            for offset in range(min(31, partition.toordinal())):
                day = (partition - timedelta(days=offset)).isoformat()
                for hour, amount, kind in [(9, "80.00", 0), (15, "45.50" if offset == 0 else "20.00", 1),
                                             (17, "900.00", 10)]:
                    rows.append((f"{day} {hour:02d}:00:00", amount, kind, partition.isoformat()))
            conn.executemany("INSERT INTO dws_ec.dws_trade_order_detail VALUES (?, ?, ?, ?)", rows)
            cursor = conn.execute(expected)
            fields = [column[0] for column in cursor.description]
            return [dict(zip(fields, row)) for row in cursor.fetchall()]
