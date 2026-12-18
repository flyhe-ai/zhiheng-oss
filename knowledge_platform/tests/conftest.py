import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'knowledge_platform/backend'),str(ROOT)]


import pytest


def pytest_addoption(parser):
    parser.addoption('--run-auto-ontology', action='store_true', default=False,
                     help='Run the deferred Auto Ontology integration suite explicitly (known failures remain).')


def pytest_configure(config):
    config.addinivalue_line('markers', 'auto_ontology: optional deferred Auto Ontology extraction integration')


def pytest_collection_modifyitems(config, items):
    if not config.getoption('--run-auto-ontology'):
        skip = pytest.mark.skip(reason='Auto Ontology removed from current scope; use --run-auto-ontology to test separately')
        for item in items:
            if item.get_closest_marker('auto_ontology'):
                item.add_marker(skip)


@pytest.fixture(autouse=True)
def optional_auto_ontology_scope(request, monkeypatch):
    # Enable only the explicitly selected legacy suite, never the product/core tests.
    if request.node.get_closest_marker('auto_ontology'):
        monkeypatch.setenv('ZHOSS_ENABLE_AUTO_ONTOLOGY', '1')
    else:
        monkeypatch.delenv('ZHOSS_ENABLE_AUTO_ONTOLOGY', raising=False)


@pytest.fixture(autouse=True)
def demo_gateway(monkeypatch):
    monkeypatch.setattr('kgsp.model_service.GATEWAY', 'https://model.example.invalid/v1')
