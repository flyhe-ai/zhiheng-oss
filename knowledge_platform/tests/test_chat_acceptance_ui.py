"""Opt-in browser acceptance against an isolated database and synthetic warehouse."""
import os
import threading

import pytest
from kgsp.app import create_app
from kgsp.semantic_projection import SemanticProjector
from kgsp.store import initialize
from chat_conversation_fixtures import EvidenceAgent, pilot_server, run_browser, serve, use_candidate
from test_semantic_services import ReadOnlyWarehouse, remote


class SyntheticWarehouse(ReadOnlyWarehouse):
    def execute_governed(self, sql, tables, cancelled):
        assert tables == ['dws_ec.dws_trade_order_detail']
        return self.execute(sql, cancelled)


