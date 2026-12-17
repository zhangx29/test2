"""Oracle connection for `sacva run`: python-oracledb in thin mode (no Oracle client install).

Settings (copy them from the SQL Developer connection) in ``~/.sacva/oracle.yaml``::

    host: dbhost.example
    port: 1521             # optional, default 1521
    service_name: CCRP
    user: myuser

or ``dsn: host:port/service`` instead of host / port / service_name. Env ``SACVA_ORACLE_DSN`` and
``SACVA_ORACLE_USER`` override the file. The password is never stored: env ``SACVA_ORACLE_PASSWORD``, otherwise a
prompt.
"""
from __future__ import annotations

import getpass
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from .extract import ExtractError

DEFAULT_SETTINGS = Path.home() / ".sacva" / "oracle.yaml"


@dataclass(frozen=True)
class OracleSettings:
    dsn: str
    user: str

    def __str__(self) -> str:
        return f"{self.user}@{self.dsn}"


def oracle_settings(path: str | Path | None = None, env: Mapping[str, str] | None = None) -> OracleSettings:
    path = Path(path) if path else DEFAULT_SETTINGS
    env = os.environ if env is None else env
    cfg: dict[str, Any] = {}
    if path.exists():
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    dsn = cfg.get("dsn") or (f"{cfg['host']}:{cfg.get('port', 1521)}/{cfg['service_name']}"
                             if cfg.get("host") and cfg.get("service_name") else "")
    dsn = env.get("SACVA_ORACLE_DSN") or dsn
    user = env.get("SACVA_ORACLE_USER") or cfg.get("user") or ""
    if not dsn:
        raise ExtractError(f"no Oracle connection: set host and service_name (or dsn) in {path}, "
                           "or env SACVA_ORACLE_DSN=host:port/service")
    if not user:
        raise ExtractError(f"no Oracle user: set user in {path}, or env SACVA_ORACLE_USER")
    return OracleSettings(str(dsn), str(user))


def connect(settings: OracleSettings, password: str | None = None) -> Any:
    try:
        import oracledb
    except ImportError:
        raise ExtractError("python-oracledb is not installed: pip install oracledb") from None
    if hasattr(oracledb, "defaults"):
        oracledb.defaults.fetch_lobs = False   # CLOB / BLOB as str / bytes, not LOB objects written as their repr
    pw = password or os.environ.get("SACVA_ORACLE_PASSWORD") or getpass.getpass(f"Oracle password for {settings}: ")
    try:
        return oracledb.connect(user=settings.user, password=pw, dsn=settings.dsn)
    except Exception as e:  # noqa: BLE001  driver errors vary; re-raised without the password
        msg = str(e).replace(pw, "***") if pw else str(e)
        raise ExtractError(f"cannot connect to Oracle as {settings}: {msg}") from None
