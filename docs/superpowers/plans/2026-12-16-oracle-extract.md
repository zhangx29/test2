# Automated input extraction and run (`sacva run`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `sacva run --bus-dt 2026-11-30 --calc-run-id 648008` pulls the five Oracle feeds to CSV, then runs prep,
capital and weights, and writes a run log.

**Architecture:** `sacva/extract.py` resolves run IDs, holds the queries (from `sacva/config/extract.yaml`) and streams
each query result from any DB-API connection to CSV. `sacva/oracle.py` resolves connection settings and opens a
`python-oracledb` thin-mode connection. `sacva/pipeline.py` chains extract → prep → capital → weights (→ grids)
by calling the existing library functions, and `sacva run` in `cli.py` wraps it. Tests use an in-memory SQLite
database with an attached `CCRDATA` schema as the stand-in for Oracle.

**Tech Stack:** Python ≥3.11, pandas, PyYAML, `oracledb` (optional extra), pytest, sqlite3 (tests only).

**Spec:** `docs/superpowers/specs/2026-12-16-oracle-extract-design.md`

## Global Constraints

- Output file names: `CVA_LD_SENS_yyyymmdd.csv`, `CVA_LD_HEDGE_SENS_yyyymmdd.csv`, `CVA_LD_MKT_FX_yyyymmdd.csv`,
  `CVA_CALC_RF_yyyymmdd.csv`, `CPTY_UEN_yyyymmdd.csv`; run folder `<out-root>/<yyyymmdd>_<calc_run_id>/`, out-root default `out`.
- Run IDs: from `--calc-run-id`, data run ID = calc run ID without its last 3 digits; from `--data-run-id`, calc run
  ID = data run ID + suffix, suffix default `"008"` (`--calc-suffix`).
- `FX_SRC` default `WSS`. `:bus_dt` is bound as a `datetime.date`, never a string literal.
- Credentials never in the repo, config files, logs or error messages. Settings file `~/.sacva/oracle.yaml`; env
  `SACVA_ORACLE_DSN`, `SACVA_ORACLE_USER`, `SACVA_ORACLE_PASSWORD`; password otherwise from `getpass`.
- `oracledb` is an optional dependency (`[project.optional-dependencies] oracle = ["oracledb>=2"]`), imported lazily;
  nothing else in the package may import it.
- A query returning zero rows stops the run with an error naming the file.
- Existing commands (`prep`, `capital`, `weights`, ...) keep working unchanged.

## Review Focus

- CPTY_CD / UEN that look numeric (`"001627"`) must keep leading zeros in the CSV → Task 1 `test_text_kept_verbatim`.
- Oracle NULLs must become empty fields (prep reads with `keep_default_na=False` and expects `""`), not `None` / `nan`
  → Task 1 `test_nulls_written_empty`.
- Oracle DATE values come back as `datetime` at midnight; they must be written `yyyy-mm-dd` → Task 1
  `test_dates_written_iso`.
- A calc run ID with 3 or fewer digits, or `--calc-run-id` and `--data-run-id` that disagree, must fail before any
  query runs → Task 1 `test_resolve_run_ids_errors`.
- `--skip-extract` on a folder missing one of the five CSVs must name the missing file, not fail inside prep → Task 3
  `test_skip_extract_missing_file`.

## Prerequisite

The branch `hedging-scenarios-per-dollar-rw` has uncommitted `size_term` work in `sacva/cli.py`, `README.md` and
others. Commit it (user's go-ahead needed) before Task 3, which also edits `cli.py` and `README.md`, so the commits
stay separable.

---

### Task 1: Extraction core (`sacva/extract.py`, `sacva/config/extract.yaml`)

**Files:**
- Create: `sacva/extract.py`, `sacva/config/extract.yaml`
- Test: `tests/test_extract.py`

**Interfaces:**
- Produces:
  - `class ExtractError(Exception)`
  - `@dataclass(frozen=True) class RunIds: calc_run_id: str; data_run_id: str`
  - `resolve_run_ids(calc_run_id: str | int | None = None, data_run_id: str | int | None = None, suffix: str = "008") -> RunIds`
  - `parse_bus_dt(text: str) -> datetime.date` — accepts `2026-11-30`, `20261130`, `30-nov-2026` / `30-NOV-2026`; else `ExtractError`.
  - `load_extract_config(path: str | Path | None = None) -> dict` — bundled `extract.yaml` when `None`.
  - `FEEDS: tuple[str, ...] = ("CVA_LD_SENS", "CVA_LD_HEDGE_SENS", "CVA_LD_MKT_FX", "CVA_CALC_RF", "CPTY_UEN")`
  - `feed_path(folder: Path, feed: str, bus_dt: date) -> Path` → `folder / f"{feed}_{bus_dt:%Y%m%d}.csv"`
  - `extract_all(conn, bus_dt: date, ids: RunIds, folder: Path, cfg: dict) -> dict[str, int]` — feed → rows written, in `FEEDS` order.

`extract.yaml` layout (queries are the user's, with binds; `binds` lists which of `bus_dt, data_run_id, calc_run_id,
fx_src` each query takes so unused binds are not passed — Oracle rejects extra bind names):

```yaml
fx_src: WSS
arraysize: 10000
queries:
  CVA_LD_SENS:
    sql: SELECT * FROM CCRDATA.CVA_LD_SENS WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id
    binds: [bus_dt, data_run_id]
  CVA_LD_HEDGE_SENS:
    sql: SELECT * FROM CCRDATA.CVA_LD_HEDGE_SENS WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id
    binds: [bus_dt, data_run_id]
  CVA_LD_MKT_FX:
    sql: SELECT * FROM CCRDATA.CVA_LD_MKT_FX WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id AND FX_SRC = :fx_src
    binds: [bus_dt, data_run_id, fx_src]
  CVA_CALC_RF:
    sql: SELECT * FROM CCRDATA.CVA_CALC_RF WHERE BUS_DT = :bus_dt AND CALC_RUN_ID = :calc_run_id
    binds: [bus_dt, calc_run_id]
  CPTY_UEN:
    sql: SELECT DISTINCT CPTY_CD, UEN FROM CCRDATA.CVA_LD_TRADE WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id
    binds: [bus_dt, data_run_id]
```

Run IDs are bound as `int` (they are NUMBER columns).

Test helper (in `tests/test_extract.py`, reused by Task 3): `make_db(tables: dict[str, pd.DataFrame]) -> sqlite3.Connection`
— `sqlite3.connect(":memory:")`, `ATTACH DATABASE ':memory:' AS CCRDATA`, `df.to_sql(name, con, schema="CCRDATA", index=False)`
per table; registers `sqlite3.register_adapter(date, date.isoformat)` so the date bind matches ISO text.

- [ ] **Step 1: Write the failing tests**

```python
def test_resolve_run_ids():
    assert resolve_run_ids(calc_run_id=648008) == RunIds("648008", "648")
    assert resolve_run_ids(data_run_id="648") == RunIds("648008", "648")
    assert resolve_run_ids(data_run_id=648, suffix="012") == RunIds("648012", "648")
    assert resolve_run_ids(calc_run_id="648012", data_run_id="648") == RunIds("648012", "648")

def test_resolve_run_ids_errors():
    for kw in (dict(), dict(calc_run_id="648"), dict(calc_run_id="648008", data_run_id="649"),
               dict(calc_run_id="64a008")):
        with pytest.raises(ExtractError):
            resolve_run_ids(**kw)

def test_parse_bus_dt():
    for t in ("2026-11-30", "20261130", "30-nov-2026", "30-NOV-2026"):
        assert parse_bus_dt(t) == date(2026, 11, 30)
    with pytest.raises(ExtractError):
        parse_bus_dt("11/30/2026")

def test_extract_all_filters_and_names(tmp_path):
    # each table holds rows for 2026-11-30 / run 648 (/ calc 648008) plus decoys on another date and run;
    # MKT_FX also has a non-WSS row
    counts = extract_all(make_db(...), date(2026, 11, 30), RunIds("648008", "648"), tmp_path, load_extract_config())
    assert list(counts) == list(FEEDS) and all(n > 0 for n in counts.values())
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(f"{f}_20261130.csv" for f in FEEDS)
    fx = pd.read_csv(tmp_path / "CVA_LD_MKT_FX_20261130.csv", dtype=str)
    assert set(fx["FX_SRC"]) == {"WSS"} and set(fx["DATA_RUN_ID"]) == {"648"}

def test_text_kept_verbatim(tmp_path):     # CPTY_CD "001627", UEN "035070053" in CVA_LD_TRADE
    ...; uen = pd.read_csv(tmp_path / "CPTY_UEN_20261130.csv", dtype=str)
    assert "001627" in set(uen["CPTY_CD"]) and "035070053" in set(uen["UEN"])

def test_nulls_written_empty(tmp_path):    # a NULL QUALIFIER in CVA_LD_SENS
    text = (tmp_path / "CVA_LD_SENS_20261130.csv").read_text()
    assert "None" not in text and "nan" not in text
    assert pd.read_csv(..., dtype=str, keep_default_na=False)["QUALIFIER"].tolist().count("") == 1

def test_dates_written_iso(tmp_path):      # a fake connection whose cursor returns datetime(2026, 11, 30, 0, 0)
    assert pd.read_csv(..., dtype=str)["BUS_DT"].unique().tolist() == ["2026-11-30"]

def test_zero_rows_raises(tmp_path):       # CVA_CALC_RF has no rows for calc run 648008
    with pytest.raises(ExtractError, match="CVA_CALC_RF"):
        extract_all(...)
```

`test_dates_written_iso` uses a minimal fake DB-API connection (cursor with `description`, `execute`, `fetchmany`,
`arraysize`), since SQLite returns text for dates.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_extract.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'sacva.extract'`

- [ ] **Step 3: Implement `sacva/extract.py` and `sacva/config/extract.yaml`**

`extract_all` streams: `cursor.arraysize = cfg["arraysize"]`, header from `cursor.description`, `fetchmany` loop,
written with `csv.writer` (no pandas, so text is never re-typed). Cell formatting: `None` → `""`; `datetime` at
midnight → `%Y-%m-%d`, other `datetime` → `isoformat(sep=" ")`; `date` → isoformat; `float` → `repr`; everything else
`str`. On zero rows: delete the empty file and raise `ExtractError(f"{feed}: query returned no rows for BUS_DT ... run ...")`.
Files are written in `FEEDS` order; feeds already written stay on disk.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_extract.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add sacva/extract.py sacva/config/extract.yaml tests/test_extract.py
git commit -m "Extract the five SA-CVA input feeds from a DB-API connection to CSV"
```

---

### Task 2: Oracle connection (`sacva/oracle.py`, optional dependency)

**Files:**
- Create: `sacva/oracle.py`
- Modify: `pyproject.toml` (add `oracle = ["oracledb>=2"]` under `[project.optional-dependencies]`)
- Test: `tests/test_oracle.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class OracleSettings: dsn: str; user: str` (no password field; `__str__` → `user@dsn`)
  - `oracle_settings(path: str | Path | None = None, env: Mapping[str, str] | None = None) -> OracleSettings` — path
    default `~/.sacva/oracle.yaml`, missing file is fine. YAML keys: `dsn`, or `host`, `port` (default 1521),
    `service_name` → `host:port/service_name`; `user`. Env `SACVA_ORACLE_DSN` / `SACVA_ORACLE_USER` override the file.
    No DSN or no user → `ExtractError` naming the env var and the file path to set.
  - `connect(settings: OracleSettings, password: str | None = None)` — password: argument, else env
    `SACVA_ORACLE_PASSWORD`, else `getpass.getpass(f"Oracle password for {settings}: ")`. Imports `oracledb` inside the
    function; `ImportError` → `ExtractError("python-oracledb is not installed: pip install oracledb")`. Returns
    `oracledb.connect(user=..., password=..., dsn=...)`. A connection error is re-raised as `ExtractError` carrying
    `settings` and the driver message, never the password.

- [ ] **Step 1: Write the failing tests**

```python
def test_settings_from_yaml(tmp_path):
    p = tmp_path / "oracle.yaml"; p.write_text("host: db01\nservice_name: CCRP\nuser: zx\n")
    assert oracle_settings(p, env={}) == OracleSettings("db01:1521/CCRP", "zx")

def test_env_overrides_yaml(tmp_path): ...  # SACVA_ORACLE_DSN / SACVA_ORACLE_USER win

def test_missing_settings_message(tmp_path):
    with pytest.raises(ExtractError, match="SACVA_ORACLE_DSN"):
        oracle_settings(tmp_path / "none.yaml", env={})

def test_connect_password_sources(monkeypatch):
    # fake `oracledb` module in sys.modules recording connect kwargs
    # 1) env SACVA_ORACLE_PASSWORD used; 2) without it, getpass is called (monkeypatched) and its value used

def test_connect_error_hides_password(monkeypatch):
    # fake oracledb.connect raises Exception("ORA-01017: invalid username/password")
    with pytest.raises(ExtractError) as e:
        connect(OracleSettings("db01:1521/CCRP", "zx"), password="s3cret")
    assert "s3cret" not in str(e.value) and "ORA-01017" in str(e.value)

def test_oracledb_missing(monkeypatch):     # sys.modules["oracledb"] = None
    with pytest.raises(ExtractError, match="pip install oracledb"): connect(...)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_oracle.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'sacva.oracle'`

- [ ] **Step 3: Implement `sacva/oracle.py` and the `pyproject.toml` extra**

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_oracle.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add sacva/oracle.py tests/test_oracle.py pyproject.toml
git commit -m "Oracle connection settings and python-oracledb thin-mode connect"
```

---

### Task 3: Pipeline and `sacva run` (`sacva/pipeline.py`, CLI, README)

**Files:**
- Create: `sacva/pipeline.py`
- Modify: `sacva/cli.py` (new `run` subparser and dispatch), `README.md` (new section "Automated run: `sacva run`"
  before "Building the input: `sacva prep`", and `sacva/pipeline.py`, `extract.py`, `oracle.py` in the module list)
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes: Task 1 (`RunIds`, `parse_bus_dt`, `resolve_run_ids`, `load_extract_config`, `FEEDS`, `feed_path`,
  `extract_all`, `ExtractError`); Task 2 (`oracle_settings`, `connect`); existing `prep.read_table`,
  `prep.build_cva_calc_rf`, `prep.load_mapping`, `prep.write`, `cva_calc.read_input`, `cva_calc.calc_tables`,
  `engine.capital`, `report.write`, `report.summary_sheets`, `calibrate.calibrate`, `weights.sacva_weights`,
  `weights.write_weights`, `params.load_params`, `params.load_policy`.
- Produces:
  - `@dataclass class RunResult: folder: Path; row_counts: dict[str, int]; total_capital: float; files: list[Path]; log: Path`
  - `run(bus_dt: date, ids: RunIds, out_root: str | Path = "out", connect_fn: Callable[[], Any] | None = None,
    skip_extract: bool = False, method: str | None = None, policy_config: str | None = None, grids: bool = False,
    extract_config: str | None = None, mapping: str | None = None, params_path: str | None = None) -> RunResult`
    — `connect_fn` default: `lambda: connect(oracle_settings())`; it is not called when `skip_extract`.

Folder `out_root / f"{bus_dt:%Y%m%d}_{ids.calc_run_id}"` (created; existing files overwritten). Steps and outputs:

1. extract (unless `skip_extract`; then all five `feed_path`s must exist, else `ExtractError` listing the missing names;
   row counts are then read from the CSVs);
2. prep → `cva_calc_rf_yyyymmdd.csv` + `_recon`, `_recon_summary`, `_exceptions` (via `prep.write`);
3. capital → `cva_calc_yyyymmdd.xlsx` with the same sheets as `sacva capital --out` (CVA_CALC_RB, CVA_CALC_RT, and
   RECON_BREAKS / NAME_CONFLICTS when non-empty);
4. weights → `SACVAWeights.csv` + `SACVAWeights_detail.csv` as in `sacva weights`;
5. `grids` → `rw_grid.xlsx` as in `sacva calibrate`;
6. `run_log.txt`: start/end time, bus_dt, calc and data run IDs, `OracleSettings` string (user@dsn) or `skip-extract`,
   rows per feed, the prep recon summary table, exception count, number of counterparties named with the
   `cp_prefix` from the mapping (distinct CCS `NAME` on CVA rows of the prepped file starting with it), total
   capital, weights method, and the files written. The log is also written when a step fails, ending with the error.

CLI `sacva run`: `--bus-dt` (required), `--calc-run-id` / `--data-run-id` (one required), `--calc-suffix` (default
`008`), `--out-root` (default `out`), `--skip-extract`, `--method` (choices `METHODS`), `--policy-config`, `--grids`,
`--extract-config`, `--oracle-config` (settings file), `--mapping`, `--params`. Prints the recon summary, total capital
and the run folder; `ExtractError` → message on stderr and exit code 1 (no traceback).

- [ ] **Step 1: Write the failing tests**

Fixture: the bank feeds from `test_prep_weights._feeds()` (import `from test_prep_weights import _feeds`), loaded with
`make_db` from `test_extract` as tables `CVA_LD_SENS`, `CVA_LD_MKT_FX`, `CVA_CALC_RF` (with `CALC_RUN_ID="620008"`),
`CVA_LD_TRADE` (the uen frame plus `BUS_DT`, `DATA_RUN_ID`), and a small `CVA_LD_HEDGE_SENS`; all with
`BUS_DT="2026-11-30"`, `DATA_RUN_ID="620"`.

```python
def test_run_end_to_end(tmp_path, params, policy_cfg):
    r = run(date(2026, 11, 30), RunIds("620008", "620"), tmp_path, connect_fn=lambda: db)
    assert r.folder == tmp_path / "20261130_620008"
    # same numbers as running the library steps on the frames directly
    ref = build_cva_calc_rf(calc, ld, fx, uen, load_mapping(), params)
    expected_k = capital(normalised(ref.rf), params).total          # via read_input on the written ref file
    assert r.total_capital == pytest.approx(expected_k, rel=1e-10)
    w = pd.read_csv(r.folder / "SACVAWeights.csv", skiprows=[1])
    # equals write_weights(sacva_weights(...)) on the reference book
    log = r.log.read_text()
    assert "620008" in log and "CP:" in log and "1 counterparties without UEN" in log   # MTL01 is unmapped

def test_skip_extract_reuses_csvs(tmp_path): # first run, then delete outputs, run(skip_extract=True, connect_fn=boom)
    # boom raises if called; results identical

def test_skip_extract_missing_file(tmp_path):
    with pytest.raises(ExtractError, match="CPTY_UEN_20261130.csv"):
        run(..., skip_extract=True)

def test_zero_rows_stops_before_prep(tmp_path):  # CVA_CALC_RF empty for the run
    with pytest.raises(ExtractError):
        run(...)
    assert not (tmp_path / "20261130_620008" / "SACVAWeights.csv").exists()
    assert "CVA_CALC_RF" in (tmp_path / "20261130_620008" / "run_log.txt").read_text()

def test_cli_run_skip_extract(tmp_path, capsys):  # main(["run", "--bus-dt", "20261130", "--data-run-id", "620",
    # "--out-root", str(tmp_path), "--skip-extract"]) on a pre-filled folder returns 0 and prints total capital

def test_cli_run_error_exit(tmp_path, capsys):    # missing CSVs → returns 1, stderr names the file, no traceback
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_pipeline.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'sacva.pipeline'`

- [ ] **Step 3: Implement `sacva/pipeline.py`, the `run` subcommand in `sacva/cli.py`, and the README section**

The README section shows the one-line run, the settings file (`host`, `port`, `service_name`, `user` — "copy these
from the SQL Developer connection"), the password env var / prompt, `pip install -e .[oracle]`, the run folder
layout, `--skip-extract` and `--grids`, and where to edit the queries (`--extract-config`, copy of the bundled
`extract.yaml`).

- [ ] **Step 4: Run the full suite**

Run: `.venv/Scripts/python -m pytest -q`
Expected: all pass (94 existing + new)

- [ ] **Step 5: Commit**

```bash
git add sacva/pipeline.py sacva/cli.py tests/test_pipeline.py README.md
git commit -m "sacva run: extract the five feeds from Oracle, then prep, capital and weights in one command"
```
