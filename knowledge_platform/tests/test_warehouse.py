"""Connection contract: delegate HiveServer2 transport selection to PyHive."""
from unittest.mock import Mock, patch

from kgsp.warehouse import SparkWarehouse


def test_none_auth_uses_standard_pyhive_connection_without_manual_sasl(tmp_path):
    config = tmp_path / 'config.yaml'
    config.write_text('''connection:\n  sources:\n    ec:\n      host: "warehouse.example"\n      port: 10009\n      username: "tester"\n      database: "default"\n      auth: "NONE"\n''')
    connection = Mock()
    with patch('pyhive.hive.Connection', return_value=connection) as factory:
        result = SparkWarehouse(config).connect()
    assert result is connection
    kwargs = factory.call_args.kwargs
    assert kwargs['host'] == 'warehouse.example'
    assert kwargs['port'] == 10009
    assert kwargs['username'] == 'tester'
    assert kwargs['auth'] == 'NONE'
    assert 'thrift_transport' not in kwargs

