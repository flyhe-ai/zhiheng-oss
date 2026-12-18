"""Check the actual local SQL path without a model, network, or Spark."""
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.warehouse import WarehouseError

ORIGIN = {"Origin":"http://testserver"}


def test_demo_gmv_family_and_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHOSS_MODE", "demo")
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app, headers=ORIGIN) as c:
        assert c.get("/api/status").json()["requires_setup"]
        assert c.post("/api/setup", json={"username":"demo-owner","password":"temporary-test-password"}).is_success
        assert c.get("/api/ecommerce/connection").json()["demo"]
        dates = c.get("/api/ecommerce/catalog").json()["defaults"]
        for suffix in ("", "_selected_day", "_daily", "_hourly", "_day_change_rate"):
            query = dict(dates, metric_id="ec_gmv"+suffix)
            preview = c.post("/api/ecommerce/preview", json=query)
            assert preview.is_success, preview.text
            plan = preview.json()
            assert plan["data_source"] == "demo"
            with pytest.raises(WarehouseError):
                app.state.ecommerce_worker.warehouse.execute_trial(dict(plan, sql="SELECT 1"), lambda: False)
            body = dict(query, expected_hash=plan["content_hash"], expected_plan_hash=plan["plan_hash"],
                        idempotency_key="demo-test"+suffix)
            first = c.post("/api/ecommerce/query", json=body)
            assert first.is_success, first.text
            key = first.json()["id"]
            assert c.post("/api/ecommerce/query", json=body).json()["id"] == key
            assert app.state.ecommerce_worker.step()
            assert not app.state.ecommerce_worker.step()
            run = c.get("/api/ecommerce/runs/"+key).json()
            assert run["state"] == "succeeded", run.get("error")
            assert "DuckDB" in run["result"]["engine"]
            rows = run["result"]["rows"]
            assert len(rows) == (2 if suffix == "_hourly" else 1)
            if suffix == "_hourly":
                assert [r["value"] for r in rows] == ["80.00", "45.50"]
            elif suffix == "_day_change_rate":
                assert float(rows[0]["value"]) == 25.5
            else:
                assert rows[0]["value"] == "125.50"
        cookie = c.cookies
    with TestClient(create_app(tmp_path, run_workers=False), headers=ORIGIN, cookies=cookie) as c:
        assert c.get("/api/ecommerce/runs/"+key).json()["state"] == "succeeded"
    monkeypatch.setenv("ZHOSS_MODE","spark")
    with pytest.raises(ValueError, match="--home"):
        create_app(tmp_path, run_workers=False)


def test_governance_keeps_distinct_demo_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHOSS_MODE", "demo")
    monkeypatch.delenv("ZHOSS_SQL_PROJECT", raising=False)
    root = "/api/semantic/v1/metric-governance"
    with TestClient(create_app(tmp_path, run_workers=False), headers=ORIGIN) as c:
        assert c.post("/api/setup", json={"username": "local-reviewer", "password": "temporary-test-password"}).is_success
        for key in ("demo-import-first", "demo-import-again"):
            assert c.post(root+"/import", json={"include_recent_cards": False, "idempotency_key": key}).is_success
        matches = [item for item in c.get(root).json()["items"] if item["metric_id"] == "ec_gmv"]
        assert len(matches) == 2
        assert all(item["state"] == "pending_review" for item in matches)
        by_time = {item["lineage"]["event_time"]: item["lineage"] for item in matches}
        assert by_time["order_time"]["filters"] == ["order_create_type <> 10"]
        assert by_time["pay_time"]["filters"] == ["order_create_type <> 10", "pay_status = 3"]
        assert by_time["pay_time"]["execution_scope"] == "governance_only"
