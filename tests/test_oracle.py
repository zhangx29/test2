import sys
import types

import pytest

from sacva import oracle
from sacva.extract import ExtractError
from sacva.oracle import OracleSettings, connect, oracle_settings

SETTINGS = OracleSettings("db01:1521/CCRP", "zx")


def test_settings_from_yaml(tmp_path):
    p = tmp_path / "oracle.yaml"
    p.write_text("host: db01\nservice_name: CCRP\nuser: zx\n")
    assert oracle_settings(p, env={}) == SETTINGS


def test_settings_dsn_and_port(tmp_path):
    p = tmp_path / "oracle.yaml"
    p.write_text("host: db01\nport: 1600\nservice_name: CCRP\nuser: zx\n")
    assert oracle_settings(p, env={}).dsn == "db01:1600/CCRP"
    p.write_text("dsn: db02:1521/OTHER\nuser: zx\n")
    assert oracle_settings(p, env={}).dsn == "db02:1521/OTHER"


def test_env_overrides_yaml(tmp_path):
    p = tmp_path / "oracle.yaml"
    p.write_text("host: db01\nservice_name: CCRP\nuser: zx\n")
    env = {"SACVA_ORACLE_DSN": "db09:1521/PROD", "SACVA_ORACLE_USER": "svc"}
    assert oracle_settings(p, env=env) == OracleSettings("db09:1521/PROD", "svc")
    assert oracle_settings(tmp_path / "absent.yaml", env=env) == OracleSettings("db09:1521/PROD", "svc")


def test_missing_settings_message(tmp_path):
    with pytest.raises(ExtractError, match="SACVA_ORACLE_DSN") as e:
        oracle_settings(tmp_path / "none.yaml", env={})
    assert "none.yaml" in str(e.value)
    with pytest.raises(ExtractError, match="SACVA_ORACLE_USER"):
        oracle_settings(tmp_path / "none.yaml", env={"SACVA_ORACLE_DSN": "db01:1521/CCRP"})


def test_settings_str_has_no_password():
    assert str(SETTINGS) == "zx@db01:1521/CCRP"


@pytest.fixture
def fake_oracledb(monkeypatch):
    calls = []
    mod = types.ModuleType("oracledb")

    def _connect(**kw):
        calls.append(kw)
        return "conn"
    mod.connect = _connect
    monkeypatch.setitem(sys.modules, "oracledb", mod)
    return mod, calls


def test_connect_password_from_env(fake_oracledb, monkeypatch):
    _, calls = fake_oracledb
    monkeypatch.setenv("SACVA_ORACLE_PASSWORD", "envpw")
    monkeypatch.setattr(oracle.getpass, "getpass", lambda prompt: pytest.fail("should not prompt"))
    assert connect(SETTINGS) == "conn"
    assert calls == [dict(user="zx", password="envpw", dsn="db01:1521/CCRP")]


def test_connect_password_prompt(fake_oracledb, monkeypatch):
    _, calls = fake_oracledb
    monkeypatch.delenv("SACVA_ORACLE_PASSWORD", raising=False)
    prompts = []
    monkeypatch.setattr(oracle.getpass, "getpass", lambda prompt: prompts.append(prompt) or "typed")
    connect(SETTINGS)
    assert calls[0]["password"] == "typed" and "zx@db01:1521/CCRP" in prompts[0]


def test_connect_error_hides_password(fake_oracledb):
    mod, _ = fake_oracledb

    def _fail(**kw):
        raise Exception(f"ORA-01017: invalid username/password; logon denied ({kw['password']})")
    mod.connect = _fail
    with pytest.raises(ExtractError) as e:
        connect(SETTINGS, password="s3cret")
    assert "s3cret" not in str(e.value) and "ORA-01017" in str(e.value) and "zx@db01:1521/CCRP" in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_oracledb_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "oracledb", None)
    with pytest.raises(ExtractError, match="pip install oracledb"):
        connect(SETTINGS, password="x")


def test_connect_fetches_lobs_as_text(fake_oracledb):
    mod, _ = fake_oracledb
    mod.defaults = types.SimpleNamespace(fetch_lobs=True)
    connect(SETTINGS, password="x")
    assert mod.defaults.fetch_lobs is False
