"""An allowlisted adapter to BSL, not a free-form SQL or LLM execution service."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

import ibis
import sqlglot
import yaml
from boring_semantic_layer import to_semantic_table
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
MODEL_PATH = HERE / "model.yaml"


class ContractError(ValueError):
    """Invalid, changed, or unsupported evidence/query; fail closed."""


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_model() -> dict:
    return yaml.safe_load(MODEL_PATH.read_text(encoding="utf-8"))


def verify_sources() -> list[dict]:
    manifest = json.loads((HERE / "source_manifest.json").read_text(encoding="utf-8"))
    for item in manifest:
        if digest(ROOT / item["path"]) != item["sha256"]:
            raise ContractError(f"证据已变化，请重新核验后更新版本：{item['path']}")
    return manifest


def _required(row: dict, name: str) -> str:
    value = row.get(name)
    if value is None or not str(value).strip():
        raise ContractError(f"缺失必要字段：{name}")
    return str(value)


def _money(value) -> Decimal:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount >= Decimal('1e18'):
            raise InvalidOperation
        if amount != amount.quantize(Decimal('0.01')):
            raise InvalidOperation
        return amount.quantize(Decimal('0.01'))
    except (ValueError, InvalidOperation):
        raise ContractError("资金金额为空、非法、超范围或超过两位小数；禁止补零") from None


def normalize_rows(rows: list[dict], snapshot: str) -> list[dict]:
    """Only the required fields enter DuckDB. No person/order/transaction IDs leave this gate."""
    events, transactions, output = set(), set(), []
    for row in rows:
        if row.get("快照日期") != snapshot:
            raise ContractError("全量快照只能使用约定的单一分区")
        direction = _required(row, "资金方向")
        if direction not in ("支付成功", "退款成功"):
            raise ContractError("未知资金方向；不能猜测成功状态")
        client = _required(row, "调用方ID")
        event = (client, direction, _required(row, "资金事件ID"))
        transaction = (client, direction, _required(row, "资方ID"), _required(row, "资金流水号"))
        if event in events or transaction in transactions:
            raise ContractError("发现重复事件或同范围重复流水，阻止重复计款")
        events.add(event)
        transactions.add(transaction)
        try:
            timestamp = datetime.fromisoformat(_required(row, "资金成功时间"))
            timestamp = (timestamp.replace(tzinfo=ZoneInfo("Asia/Shanghai")) if timestamp.tzinfo is None
                         else timestamp.astimezone(ZoneInfo("Asia/Shanghai")))
        except ValueError:
            raise ContractError("资金成功时间无法解析") from None
        fund_date = timestamp.date()
        if fund_date > date.fromisoformat(snapshot):
            raise ContractError("业务日期晚于快照日期")
        platform_id, shop_id = _required(row, "平台ID"), _required(row, "店铺ID")
        output.append({
            "fund_date": fund_date,
            "client": client,
            "platform": f"{_required(row, '平台名称')} [{platform_id}]",
            "shop": f"{_required(row, '店铺名称')} [{client}/{platform_id}/{shop_id}]",
            "funder": f"{_required(row, '资方名称')} [{row['资方ID']}]",
            "direction": direction,
            "amount": _money(row.get("用户资金金额")),
        })
    if not output:
        raise ContractError("历史数据为空，不能完成验收")
    return output


def load_archive() -> tuple[dict, list[dict], dict]:
    verify_sources()
    model = load_model()
    archive = json.loads((ROOT / model["source"]).read_text(encoding="utf-8"))
    if archive.get("row_count") != len(archive["rows"]):
        raise ContractError("归档行数与记录数不一致")
    normalized = normalize_rows(archive["rows"], model["snapshot"])
    metadata = {"snapshot": model["snapshot"], "captured_at": archive["started_at"],
                "row_count": len(normalized), "date_min": min(r['fund_date'] for r in normalized),
                "date_max": max(r['fund_date'] for r in normalized), "scope": "historical_replay"}
    return model, normalized, metadata


def build_measure(specs: dict, name: str, stack: tuple = ()):
    """Compile the small typed model into BSL measures without eval/YAML expressions."""
    if name in stack or name not in specs:
        raise ContractError("指标依赖缺失或成环")
    spec = specs[name]
    direction = spec.get("direction")
    if spec["op"] in ("filtered_count", "filtered_sum") and direction not in ("支付成功", "退款成功"):
        raise ContractError("指标资金方向未登记")
    if spec["op"] == "filtered_count":
        return lambda t: (t.direction == direction).cast("int64").sum().fill_null(0)
    if spec["op"] == "filtered_sum":
        return lambda t: t.amount.sum(where=t.direction == direction).fill_null(0)
    if spec["op"] == "difference":
        left = build_measure(specs, spec["left"], stack + (name,))
        right = build_measure(specs, spec["right"], stack + (name,))
        return lambda t: left(t) - right(t)
    raise ContractError("不支持的指标计算方式")


@contextmanager
def semantic_connection(rows: list[dict], model: dict):
    con = ibis.duckdb.connect(":memory:", enable_external_access=False,
                             autoinstall_known_extensions=False, autoload_known_extensions=False,
                             threads=2, memory_limit="256MB")
    try:
        con.raw_sql("CREATE TABLE funds (fund_date DATE, client VARCHAR, platform VARCHAR, "
                    "shop VARCHAR, funder VARCHAR, direction VARCHAR, amount DECIMAL(20,2))")
        columns = ["fund_date", "client", "platform", "shop", "funder", "direction", "amount"]
        con.con.executemany("INSERT INTO funds VALUES (?, ?, ?, ?, ?, ?, ?)",
                            [[row[c] for c in columns] for row in rows])
        table = to_semantic_table(con.table("funds"), name=model["name"])
        table = table.with_dimensions(**{key: (lambda t, col=key: t[col]) for key in model["dimensions"]})
        table = table.with_measures(**{key: build_measure(model["metrics"], key) for key in model["metrics"]})
        yield con, table
    finally:
        con.disconnect()


def checked_sql(sql: str) -> str:
    statements = sqlglot.parse(sql, read="duckdb")
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise ContractError("查询必须是一条SELECT")
    tree = statements[0]
    if tree.find(exp.With) or any(t.name != "funds" for t in tree.find_all(exp.Table)):
        raise ContractError("仅允许本地已登记资金表且不使用WITH")
    # BSL emits wrapper stars. Expand them using the exact registered schema, not guessed columns.
    tree = qualify(tree, dialect="duckdb", schema={"funds": {
        "fund_date": "DATE", "client": "VARCHAR", "platform": "VARCHAR", "shop": "VARCHAR",
        "funder": "VARCHAR", "direction": "VARCHAR", "amount": "DECIMAL(20,2)"}},
        validate_qualify_columns=True)
    for select in tree.find_all(exp.Select):
        if any(e.is_star for e in select.expressions):
            raise ContractError("查询必须显式投影字段")
    # Render only the compiler output; there is no user-provided SQL input.
    return tree.sql(dialect="duckdb", pretty=True, leading_comma=True)


def query(metrics=None, dimensions=None, start=None, end=None, filters=None) -> dict:
    model, rows, metadata = load_archive()
    metrics = list(model["metrics"]) if metrics is None else list(metrics)
    dimensions = ["fund_date"] if dimensions is None else list(dimensions)
    if not metrics or len(set(metrics)) != len(metrics) or not set(metrics) <= model["metrics"].keys():
        raise ContractError("请选择已登记且不重复的指标")
    if len(set(dimensions)) != len(dimensions) or not set(dimensions) <= model["dimensions"].keys():
        raise ContractError("分组维度未登记或重复")
    start, end = str(start or metadata["date_min"]), str(end or metadata["date_max"])
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise ContractError("日期必须为YYYY-MM-DD") from None
    if start_date > end_date:
        raise ContractError("开始日期不能晚于结束日期")
    if start_date < metadata['date_min'] or end_date > metadata['date_max']:
        raise ContractError("日期超出历史样本覆盖范围，不补零冒充真实数据")
    filters = filters or {}
    if not set(filters) <= set(model['dimensions']) - {'fund_date'}:
        raise ContractError("筛选维度未登记")
    for key, values in filters.items():
        if not isinstance(values, list) or not set(values) <= {r[key] for r in rows}:
            raise ContractError("筛选值不在当前数据范围内")
    with semantic_connection(rows, model) as (con, table):
        table = table.filter(lambda t: (t.fund_date >= start_date) & (t.fund_date <= end_date))
        for key, values in filters.items():
            table = table.filter(lambda t, col=key, selected=values: t[col].isin(selected))
        result = table.group_by(*dimensions).aggregate(*metrics) if dimensions else table.aggregate(*metrics)
        sql = checked_sql(result.to_sql())
        # Execute the actual BSL-compiled statement and preserve decimals; no float money round-trip.
        cursor = con.con.execute(sql)
        columns = [c[0] for c in cursor.description]
        records = [dict(zip(columns, row)) for row in cursor.fetchall()]
        records.sort(key=lambda r: tuple(str(r[k]) for k in dimensions))
    return {"rows": records, "sql": sql, "request": {"metrics": metrics, "dimensions": dimensions,
            "start": start, "end": end, "filters": filters}, "metadata": metadata,
            "model_sha256": digest(MODEL_PATH), "production_ready": False}


def verify_archive() -> dict:
    """Compare independently saved daily report cells, never derive expected from this query."""
    model, _, metadata = load_archive()
    baseline = json.loads((ROOT / model["baseline"]).read_text(encoding="utf-8"))
    if baseline['row_count'] != len(baseline['rows']):
        raise ContractError("对账基准行数不一致")
    dims = ['fund_date', 'client', 'platform', 'shop', 'funder']
    actual = query(dimensions=dims)
    expected_by_key = {}
    for row in baseline['rows']:
        if row['快照日期'] != model['snapshot']:
            raise ContractError("基准快照不一致")
        key = (row['资金日期'], row['调用方ID'], f"{row['平台名称']} [{row['平台ID']}]",
               f"{row['店铺名称']} [{row['调用方ID']}/{row['平台ID']}/{row['店铺ID']}]",
               f"{row['资方名称']} [{row['资方ID']}]")
        if key in expected_by_key:
            raise ContractError("对账基准分组不唯一")
        expected_by_key[key] = row
    actual_by_key = {tuple(str(row[d]) for d in dims): row for row in actual['rows']}
    if actual_by_key.keys() != expected_by_key.keys():
        raise ContractError("历史明细复算与日报分组集合不一致")
    checks = []
    for key, expected in sorted(expected_by_key.items()):
        for name, spec in model['metrics'].items():
            want = Decimal(str(expected[spec['label']]))
            got = Decimal(str(actual_by_key[key][name]))
            checks.append({"资金日期": key[0], "分组": " / ".join(key[1:]), "指标": spec['label'],
                           "预期": str(want), "实际": str(got), "差额": str(got - want), "通过": want == got})
    total = query(dimensions=[])
    for name, spec in model['metrics'].items():
        want = sum(Decimal(str(row[spec['label']])) for row in baseline['rows'])
        got = Decimal(str(total['rows'][0][name]))
        checks.append({"资金日期": "合计", "分组": "全部", "指标": spec['label'],
                       "预期": str(want), "实际": str(got), "差额": str(got - want), "通过": want == got})
    return {"validated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            "scope": "historical_archive_replay_not_live_warehouse", "metadata": metadata,
            "total_checks": len(checks), "passed": sum(c['通过'] for c in checks), "checks": checks,
            "totals": total['rows'][0], "query_sql": actual['sql'], "sources": verify_sources(),
            "limitations": model['limitations'], "production_ready": False}


if __name__ == "__main__":
    report = verify_archive()
    destination = HERE / "validation.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + '\n', encoding="utf-8")
    print(json.dumps({"passed": report['passed'], "total": report['total_checks'],
                      "totals": report['totals'], "report": str(destination)}, ensure_ascii=False, default=str))
    raise SystemExit(0 if report['passed'] == report['total_checks'] else 1)
