import importlib
import os
from unittest.mock import patch

import pytest


def test_shhh_secret_max_length_invalid_value():
    with patch.dict(os.environ, {"SHHH_SECRET_MAX_LENGTH": "invalid"}):
        from shhh import config
        importlib.reload(config)
        assert config.DefaultConfig.SHHH_SECRET_MAX_LENGTH == 250


def test_shhh_db_liveness_retry_count_invalid_value():
    with patch.dict(os.environ, {"SHHH_DB_LIVENESS_RETRY_COUNT": "invalid"}):
        from shhh import config
        importlib.reload(config)
        assert config.DefaultConfig.SHHH_DB_LIVENESS_RETRY_COUNT == 5


def test_shhh_db_liveness_sleep_interval_invalid_value():
    with patch.dict(os.environ,
                    {"SHHH_DB_LIVENESS_SLEEP_INTERVAL": "invalid"}):
        from shhh import config
        importlib.reload(config)
        assert config.DefaultConfig.SHHH_DB_LIVENESS_SLEEP_INTERVAL == 1


@pytest.mark.parametrize("value", ("invalid", "-1"))
def test_shhh_trusted_proxies_invalid_value(value):
    with patch.dict(os.environ, {"SHHH_TRUSTED_PROXIES": value}):
        from shhh import config
        importlib.reload(config)
        assert config.DefaultConfig.SHHH_TRUSTED_PROXIES == 0


def test_shhh_trusted_hosts():
    with patch.dict(os.environ,
                    {"SHHH_TRUSTED_HOSTS": "shhh.example.com, .example.org,"}):
        from shhh import config
        importlib.reload(config)
        assert config.DefaultConfig.TRUSTED_HOSTS == [
            "shhh.example.com", ".example.org"
        ]


def test_shhh_trusted_hosts_unset():
    with patch.dict(os.environ, {"SHHH_TRUSTED_HOSTS": ""}):
        from shhh import config
        importlib.reload(config)
        assert config.DefaultConfig.TRUSTED_HOSTS is None


def test_debug_only_enabled_in_development():
    from shhh import config
    from shhh.constants import EnvConfig
    from shhh.entrypoint import _get_config

    importlib.reload(config)
    for env in EnvConfig:
        debug = env in (EnvConfig.DEV_LOCAL, EnvConfig.DEV_DOCKER)
        assert _get_config(env).DEBUG is debug
