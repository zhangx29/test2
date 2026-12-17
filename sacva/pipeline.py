"""`sacva run`: extract the five feeds, then prep, capital and weights (and optionally the RW grids) in one folder.

Folder <out_root>/<yyyymmdd>_<calc_run_id>/:

* CVA_LD_SENS / CVA_LD_HEDGE_SENS / CVA_LD_MKT_FX / CVA_CALC_RF / CPTY_UEN _yyyymmdd.csv   the extracted feeds
* cva_calc_rf_cpty_yyyymmdd.csv (+ _recon, ...): sacva prep; not cva_calc_rf_yyyymmdd.csv, which is the
  CVA_CALC_RF feed itself on a case-insensitive (Windows) file system
* cva_calc_yyyymmdd.xlsx                                                                    sacva capital
* SACVAWeights.csv, SACVAWeights_detail.csv                                                 sacva weights
* rw_grid.xlsx (with grids=True)                                                            sacva calibrate
* run_log.txt                                                                               also on failure
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from . import prep, report
from .calibrate import calibrate
from .cva_calc import calc_tables, read_input
from .engine import capital
from .extract import FEEDS, ExtractError, RunIds, extract_all, feed_path, load_extract_config
from .params import load_params, load_policy
from .weights import sacva_weights, write_weights


@dataclass
class RunResult:
    folder: Path
    row_counts: dict[str, int] = field(default_factory=dict)
    total_capital: float = float("nan")
    files: list[Path] = field(default_factory=list)
    log: Path | None = None
    recon_summary: pd.DataFrame | None = None


def run(bus_dt: date, ids: RunIds, out_root: str | Path = "out", connect_fn: Callable[[], Any] | None = None,
        skip_extract: bool = False, method: str | None = None, policy_config: str | None = None,
        grids: bool = False, extract_config: str | None = None, mapping: str | None = None,
        params_path: str | None = None, oracle_config: str | None = None) -> RunResult:
    """``connect_fn`` returns a DB-API connection; default: Oracle with the settings of ``oracle_config``
    (see :mod:`sacva.oracle`). It is not called with ``skip_extract``."""
    ymd = f"{bus_dt:%Y%m%d}"
    folder = Path(out_root) / f"{ymd}_{ids.calc_run_id}"
    folder.mkdir(parents=True, exist_ok=True)
    r = RunResult(folder=folder, log=folder / "run_log.txt")
    lines = [f"sacva run started {datetime.now():%Y-%m-%d %H:%M:%S}",
             f"bus_dt: {bus_dt:%Y-%m-%d}", f"calc run ID: {ids.calc_run_id}", f"data run ID: {ids.data_run_id}",
             f"folder: {folder}"]
    try:
        params = load_params(params_path)
        paths = {f: feed_path(folder, f, bus_dt) for f in FEEDS}
        if skip_extract:
            missing = [p.name for p in paths.values() if not p.exists()]
            if missing:
                raise ExtractError(f"--skip-extract: missing in {folder}: {', '.join(missing)}")
            lines.append("source: skip-extract (CSVs already in the folder)")
            feeds = {f: prep.read_table(p) for f, p in paths.items()}
            r.row_counts = {f: len(df) for f, df in feeds.items()}
            empty = [paths[f].name for f, n in r.row_counts.items() if n == 0]
            if empty:
                raise ExtractError(f"--skip-extract: no data rows in {', '.join(empty)}")
        else:
            cfg = load_extract_config(extract_config)
            if connect_fn is None:
                from .oracle import connect, oracle_settings
                settings = oracle_settings(oracle_config)
                lines.append(f"source: Oracle {settings}")
                connect_fn = lambda: connect(settings)  # noqa: E731
            else:
                lines.append("source: connection supplied by caller")
            conn = connect_fn()
            try:
                r.row_counts = extract_all(conn, bus_dt, ids, folder, cfg)
            finally:
                close = getattr(conn, "close", None)
                if close:
                    close()
            feeds = {f: prep.read_table(p) for f, p in paths.items()}
        r.files += list(paths.values())
        lines += ["", "rows per feed:"] + [f"  {paths[f].name}: {n:,}" for f, n in r.row_counts.items()]

        mp = prep.load_mapping(mapping)
        res = prep.build_cva_calc_rf(feeds["CVA_CALC_RF"], feeds["CVA_LD_SENS"], feeds["CVA_LD_MKT_FX"],
                                     feeds["CPTY_UEN"], mp, params)
        prep_paths = prep.write(res, folder / f"cva_calc_rf_cpty_{ymd}.csv")
        r.files += prep_paths
        r.recon_summary = res.recon_summary
        prefix = mp.get("cp_prefix", "CP:")
        rf = res.rf
        ccs_cva = rf[(rf["SK_CVA"] != 0) & (rf["RISK_TYPE"] == "CCS")]
        n_unmapped = ccs_cva.loc[ccs_cva["NAME"].str.startswith(prefix), "NAME"].nunique()
        lines += ["", "prep recon (RATIO should be 1):",
                  res.recon_summary.to_string(index=False, float_format="{:,.4f}".format),
                  f"prep exceptions: {len(res.exceptions)} (see {prep_paths[3].name})",
                  f"counterparties without UEN (named {prefix}<CPTY_CD>): {n_unmapped}"]

        inp = read_input(prep_paths[0], params)
        cap = capital(inp.book, params)
        tables = calc_tables(cap, inp)
        sheets = dict(tables)
        if not inp.recon_breaks.empty:
            sheets["RECON_BREAKS"] = inp.recon_breaks
        if not inp.name_conflicts.empty:
            sheets["NAME_CONFLICTS"] = inp.name_conflicts
        r.files.append(report.write(sheets, folder / f"cva_calc_{ymd}.xlsx"))
        r.total_capital = float(cap.total)
        lines += ["", f"total SA-CVA capital: {r.total_capital:,.2f}",
                  f"recon breaks: {len(inp.recon_breaks)}, name conflicts: {len(inp.name_conflicts)}"]

        pcfg = load_policy(policy_config)
        w = sacva_weights(inp.book, params, pcfg, method=method)
        wpath = write_weights(w["weights"], folder / "SACVAWeights.csv")
        detail = wpath.with_name(f"{wpath.stem}_detail.csv")
        w["detail"].to_csv(detail, index=False)
        r.files += [wpath, detail]
        lines.append(f"weights method: {w['method']}")

        if grids:
            cal = calibrate(inp.book, params, pcfg)
            r.files.append(report.write(report.summary_sheets(cal, params, pcfg, inp, tables), folder / "rw_grid.xlsx"))
        lines += ["", "files written:"] + [f"  {p.name}" for p in r.files] + ["", "OK"]
        return r
    except Exception as e:
        lines += ["", f"FAILED: {type(e).__name__}: {e}"]
        raise
    finally:
        lines.append(f"sacva run ended {datetime.now():%Y-%m-%d %H:%M:%S}")
        r.log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r.files.append(r.log)
