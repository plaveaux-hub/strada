"""Tests for packages.core.config.settings."""

import os
import pytest
from packages.core.config.settings import StradaConfig, get_config, reset_config


@pytest.fixture(autouse=True)
def clean_config():
    reset_config()
    yield
    reset_config()


class TestStradaConfig:
    def test_defaults(self):
        cfg = StradaConfig()
        assert cfg.host == "127.0.0.1"
        assert cfg.port == 8000
        assert cfg.db_filename == "strada.db"
        assert cfg.multi_tenant is False
        assert cfg.tenant_id == "default"
        from packages.core import __version__
        assert cfg.version == __version__

    def test_db_url_auto_generated(self):
        cfg = StradaConfig()
        assert "sqlite:///" in cfg.db_url
        assert "strada.db" in cfg.db_url

    def test_db_url_override(self):
        cfg = StradaConfig(db_url="postgresql://localhost/strada")
        assert cfg.db_url == "postgresql://localhost/strada"

    def test_owl_path(self):
        cfg = StradaConfig()
        assert cfg.owl_path.endswith("dom-v2_1-complete.owl")

    def test_base_dir_resolved(self):
        cfg = StradaConfig()
        assert os.path.isabs(cfg.base_dir)


class TestGetConfig:
    def test_returns_config(self):
        cfg = get_config()
        assert isinstance(cfg, StradaConfig)

    def test_singleton(self):
        c1 = get_config()
        c2 = get_config()
        assert c1 is c2

    def test_reset_creates_new_instance(self):
        c1 = get_config()
        reset_config()
        c2 = get_config()
        assert c1 is not c2
