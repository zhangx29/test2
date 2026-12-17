"""Extract the five SA-CVA input feeds from the database to <FEED>_yyyymmdd.csv.

The queries are in ``sacva/config/extract.yaml``; any DB-API connection with named binds works (python-oracledb in
production, see :mod:`sacva.oracle`). Values are written as the database returns them: text untouched (CPTY_CD
keeps leading zeros), NULL as an empty field, dates as yyyy-mm-dd, floats at full precision.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

FEEDS: tuple[str, ...] = ("CVA_LD_SENS", "CVA_LD_HEDGE_SENS", "CVA_LD_MKT_FX", "CVA_CALC_RF", "CPTY_UEN")
_MONTHS = {m: i for i, m in enumerate(
    ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), start=1)}


class ExtractError(Exception):
    """A run that cannot go ahead: bad arguments, settings, connection, or an empty or missing feed."""


@dataclass(frozen=True)
class RunIds:
    calc_run_id: str
    data_run_id: str


def resolve_run_ids(calc_run_id: str | int | None = None, data_run_id: str | int | None = None,
                    suffix: str = "008") -> RunIds:
    """Calc run ID = data run ID + 3-digit suffix; either one gives the other."""
    calc = None if calc_run_id is None else str(calc_run_id).strip()
    data = None if data_run_id is None else str(data_run_id).strip()
    for label, v in (("calc run ID", calc), ("data run ID", data), ("calc suffix", suffix)):
        if v is not None and not v.isdigit():
            raise ExtractError(f"{label} must be digits, got {v!r}")
    if len(suffix) != 3:
        raise ExtractError(f"calc suffix must be 3 digits, got {suffix!r}")
    if calc is None and data is None:
        raise ExtractError("give a calc run ID or a data run ID")
    if calc is None:
        return RunIds(data + suffix, data)
    if len(calc) <= 3:
        raise ExtractError(f"calc run ID {calc} is too short: expected the data run ID followed by 3 digits")
    if data is not None and calc[:-3] != data:
        raise ExtractError(f"calc run ID {calc} does not belong to data run ID {data}")
    return RunIds(calc, calc[:-3])


def parse_bus_dt(text: str) -> date:
    """2026-11-30, 20261130 or 30-nov-2026."""
    t = str(text).strip()
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", t):
            return date(*map(int, m.groups()))
        if m := re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t):
            return date(*map(int, m.groups()))
        if (m := re.fullmatch(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", t)) and m[2].upper() in _MONTHS:
            return date(int(m[3]), _MONTHS[m[2].upper()], int(m[1]))
    except ValueError as e:
        raise ExtractError(f"invalid business date {text!r}: {e}") from None
    raise ExtractError(f"business date {text!r} not understood: use 2026-11-30, 20261130 or 30-nov-2026")


def load_extract_config(path: str | Path | None = None) -> dict[str, Any]:
    if path is None:
        text = resources.files("sacva.config").joinpath("extract.yaml").read_text(encoding="utf-8")
    else:
        text = Path(path).read_text(encoding="utf-8")
    cfg = yaml.safe_load(text)
    missing = [f for f in FEEDS if f not in cfg.get("queries", {})]
    if missing:
        raise ExtractError(f"extract config {path or 'extract.yaml'} has no query for {', '.join(missing)}")
    return cfg


def feed_path(folder: Path, feed: str, bus_dt: date) -> Path:
    return Path(folder) / f"{feed}_{bus_dt:%Y%m%d}.csv"


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d") if v.time() == datetime.min.time() else v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        return repr(v)
    return str(v)


def _binds(names: list[str], bus_dt: date, ids: RunIds, cfg: dict[str, Any]) -> dict[str, Any]:
    allv = dict(bus_dt=bus_dt, data_run_id=int(ids.data_run_id), calc_run_id=int(ids.calc_run_id),
                fx_src=cfg.get("fx_src", "WSS"))
    unknown = [n for n in names if n not in allv]
    if unknown:
        raise ExtractError(f"unknown bind variable(s) in extract config: {', '.join(unknown)}")
    return {n: allv[n] for n in names}


def extract_all(conn: Any, bus_dt: date, ids: RunIds, folder: Path, cfg: dict[str, Any]) -> dict[str, int]:
    """Run each feed's query and stream it to <folder>/<FEED>_yyyymmdd.csv; {feed: rows}.

    A feed is written to <name>.part and renamed only once complete, so a failed or empty pull never leaves a CSV
    that a later --skip-extract would take as whole (an older complete file of the same name is removed). Zero rows
    and database errors raise ExtractError naming the feed; feeds already written stay."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for feed in FEEDS:
        q = cfg["queries"][feed]
        path = feed_path(folder, feed, bus_dt)
        part = path.with_name(path.name + ".part")
        binds = _binds(list(q.get("binds", [])), bus_dt, ids, cfg)
        path.unlink(missing_ok=True)
        n = 0
        try:
            cur = conn.cursor()
            try:
                cur.arraysize = int(cfg.get("arraysize", 10000))
                cur.execute(q["sql"], binds)
                with open(part, "w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow([d[0] for d in cur.description])
                    while batch := cur.fetchmany(cur.arraysize):
                        w.writerows([_cell(v) for v in row] for row in batch)
                        n += len(batch)
            finally:
                cur.close()
        except Exception as e:  # noqa: BLE001  driver errors vary (ORA-00942, ORA-03113, DPY-...)
            part.unlink(missing_ok=True)
            raise ExtractError(f"{feed}: {type(e).__name__}: {e}") from e
        if n == 0:
            part.unlink()
            raise ExtractError(f"{feed}: query returned no rows for BUS_DT {bus_dt:%Y-%m-%d}, data run "
                               f"{ids.data_run_id}, calc run {ids.calc_run_id}")
        part.replace(path)
        counts[feed] = n
    return counts
