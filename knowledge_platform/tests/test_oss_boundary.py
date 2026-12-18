"""Candidate isolation, using fabricated credentials only."""
from pathlib import Path
import pytest
from kgsp import model_service
from kgsp.kb.service import Problem
from kgsp.warehouse import SparkWarehouse
from kgsp.harness_gateway import HarnessConfig
from kgsp.source_connectors import validate_config
from kgsp.semantic_projection import SemanticProjector
from kgsp.store import initialize


def test_gateway_disabled_by_default(monkeypatch):
    monkeypatch.setattr(model_service, "GATEWAY", "")
    api = model_service.ModelService(allow_local=False)
    assert not api.status()["configured"]
    with pytest.raises(Problem):
        api.configure("https://model.example.invalid/v1","test","synthetic-mock-secret")


def test_plain_http_rejected():
    with pytest.raises(Problem):
        validate_config("metabase", {"base_url":"http://metabase.example.invalid"})


def test_private_variables_ignored(monkeypatch, tmp_path):
    monkeypatch.delenv("ZHOSS_WAREHOUSE_CONFIG", raising=False)
    monkeypatch.delenv("ZHOSS_LIBRECHAT_API_KEY", raising=False)
    monkeypatch.setenv("DW_AGENT_CONFIG", str(tmp_path/"fake.yaml"))
    monkeypatch.setenv("KGSP_LIBRECHAT_API_KEY", "synthetic-fixture-only")
    assert SparkWarehouse().config_path != tmp_path/"fake.yaml"
    assert not HarnessConfig.from_env().api_key


def test_graph_disabled_without_opt_in(monkeypatch,tmp_path):
    monkeypatch.delenv("ZHOSS_ENABLE_LOCAL_GRAPH", raising=False)
    with pytest.raises(Problem,match="默认关闭"):
        SemanticProjector(initialize(tmp_path/"ws")).request("project")
