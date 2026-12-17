# Automated input extraction and run: `sacva run`

Date: 2026-12-16. Status: draft for approval.

## Intent

Today the five input files are pulled by hand in SQL Developer and saved through Excel. The goal is to run the whole
calculation and calibration by giving only the business date and the run ID, while still writing the five CSVs so
each run leaves an auditable copy of its inputs.

## Goals

* `sacva run --bus-dt 2026-11-30 --calc-run-id 648008` pulls the five feeds from Oracle, writes them as CSVs, then
  runs prep, capital and weights.
* `--data-run-id 648` is accepted instead and means calc run `648` + `008` (suffix configurable, default `008`).
  With `--calc-run-id`, data run ID = calc run ID without its last three digits.
* The five CSVs keep their current names: `CVA_LD_SENS_yyyymmdd.csv`, `CVA_LD_HEDGE_SENS_yyyymmdd.csv`,
  `CVA_LD_MKT_FX_yyyymmdd.csv`, `CVA_CALC_RF_yyyymmdd.csv`, `CPTY_UEN_yyyymmdd.csv`.

## Non-goals (for now)

* Refining the CPTY_UEN query (the user's query is used as is; the run log reports the gap).
* Using CVA_LD_HEDGE_SENS in prep (it is extracted and saved only).
* Scheduling (Windows Task Scheduler etc.) and storing passwords anywhere.

## Anti-goals

* Producing capital or weights from an empty or partial pull without saying so.
* Credentials in the repo, in config files, or in logs.
* CSVs that differ from a manual SQL Developer export in a way that changes prep (e.g. CPTY_CD losing leading zeros).

## Approaches considered

* **python-oracledb, thin mode (chosen by the user).** No Oracle client install; one process; testable here with a
  stand-in database.
* ODBC via pyodbc: only worth it if an Oracle ODBC DSN already exists. Not the case.
* SQL*Plus / SQLcl spooling CSVs: fragile quoting, date formats and error handling; hard to test.

## Design

**Connection.** The user connects in SQL Developer with a username and password. Host, port and service name (as in
the SQL Developer connection) go in `~/.sacva/oracle.yaml` (outside the repo) or env `SACVA_ORACLE_DSN`
(`host:port/service`). User from `SACVA_ORACLE_USER` or the yaml; password from `SACVA_ORACLE_PASSWORD`, else a
`getpass` prompt. `oracledb` becomes an optional dependency (`pip install sacva[oracle]`).

**Queries** live in `sacva/config/extract.yaml` (overridable with `--extract-config`), one entry per file: the
user's SQL with bind variables instead of literals, e.g.

```sql
SELECT * FROM CCRDATA.CVA_LD_SENS WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id
SELECT * FROM CCRDATA.CVA_LD_MKT_FX WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id AND FX_SRC = :fx_src
SELECT * FROM CCRDATA.CVA_CALC_RF WHERE BUS_DT = :bus_dt AND CALC_RUN_ID = :calc_run_id
SELECT DISTINCT CPTY_CD, UEN FROM CCRDATA.CVA_LD_TRADE WHERE BUS_DT = :bus_dt AND DATA_RUN_ID = :data_run_id
```

`:bus_dt` is bound as a Python date, so the query no longer depends on the session's NLS date format. `fx_src`
defaults to `WSS`.

**Module `sacva/extract.py`.** Resolves the run IDs, runs each query on a DB-API connection, and writes each result
with its Oracle column names. Text columns are written as text (CPTY_CD, UEN keep leading zeros), dates as
`yyyy-mm-dd`, numbers at full precision. It takes any DB-API connection, so tests use a stand-in.

**Command `sacva run`** writes to `out/<yyyymmdd>_<calc_run_id>/` (`--out-root`, default `out`):

1. Extract the five CSVs. A query returning zero rows stops the run with an error naming the file.
2. Prep: `cva_calc_rf_yyyymmdd.csv` plus its recon / exceptions files.
3. Capital: `cva_calc_yyyymmdd.xlsx` (CVA_CALC_RB / RT).
4. Weights: `SACVAWeights.csv` and detail; `--method` and `--policy-config` as in `sacva weights`.
5. `run_log.txt`: arguments, run IDs, row count per file, prep recon ratios, the number of LD_SENS counterparties
   with no UEN (named `CP:<CPTY_CD>`), total capital, and the files written.

Options: `--skip-extract` reruns steps 2–5 on the CSVs already in the folder (e.g. after a manual fix);
`--grids` also runs `sacva calibrate` into `rw_grid.xlsx`.

## Testing

Unit tests with an in-memory SQLite stand-in (schema `CCRDATA` attached) loaded from the existing test data: run-ID
resolution, bind parameters, CSV fidelity (leading zeros, dates), zero-row failure, and an end-to-end `sacva run`
that reproduces the outputs of running prep / capital / weights by hand. The real Oracle connection is first
exercised by the user on the work machine.

## Left to the builder

File layout inside the run folder beyond the names above, log format details, and how the SQLite stand-in handles
Oracle-specific syntax (kept to plain SQL in the default queries).
