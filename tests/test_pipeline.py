from datetime import date

import pandas as pd
import pytest

from sacva import prep
from sacva.cli import main
from sacva.cva_calc import read_input
from sacva.engine import capital
from sacva.extract import FEEDS, ExtractError, RunIds, feed_path
from sacva.params import load_policy
from sacva.pipeline import run
from sacva.weights import sacva_weights, write_weights
from test_extract import make_db
from test_prep_weights import _feeds

BUS_DT = date(2026, 11, 30)
IDS = RunIds("620008", "620")


def bank_tables(**override):
    """The example book split into the bank feeds (as in test_prep_weights), dated 2026-11-30, run 620 / 620008."""
    _, calc, ld, fx, uen = _feeds()
    day = dict(BUS_DT="2026-11-30")
    t = {
        "CVA_LD_SENS": ld.assign(**day, DATA_RUN_ID="620"),
        "CVA_LD_HEDGE_SENS": pd.DataFrame(dict(**day, DATA_RUN_ID=["620"], INTERNAL_ENTITY=["BMO"],
                                               SENSITIVITY_AMOUNT=["1.5"])),
        "CVA_LD_MKT_FX": fx.assign(**day, DATA_RUN_ID="620"),
        "CVA_CALC_RF": calc.assign(**day, CALC_RUN_ID="620008"),
        "CVA_LD_TRADE": uen.assign(**day, DATA_RUN_ID="620"),
    }
    t.update(override)
    return t


@pytest.fixture(scope="module")
def reference(tmp_path_factory, params):
    """Prep, capital and weights run by hand on the same feeds."""
    t = bank_tables()
    res = prep.build_cva_calc_rf(t["CVA_CALC_RF"], t["CVA_LD_SENS"], t["CVA_LD_MKT_FX"],
                                 t["CVA_LD_TRADE"][["CPTY_CD", "UEN"]], prep.load_mapping(), params)
    d = tmp_path_factory.mktemp("ref")
    rf_path = prep.write(res, d / "cva_calc_rf.csv")[0]
    book = read_input(rf_path, params).book
    w = sacva_weights(book, params, load_policy())
    return dict(total=capital(book, params).total, weights=write_weights(w["weights"], d / "SACVAWeights.csv"))


@pytest.fixture(scope="module")
def first_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("out")
    return run(BUS_DT, IDS, root, connect_fn=lambda: make_db(bank_tables()))


def test_run_end_to_end(first_run, reference):
    r = first_run
    assert r.folder.name == "20261130_620008"
    assert r.total_capital == pytest.approx(reference["total"], rel=1e-10)
    assert (r.folder / "SACVAWeights.csv").read_text() == reference["weights"].read_text()
    for name in ([f"{f}_20261130.csv" for f in FEEDS]
                 + ["cva_calc_rf_cpty_20261130.csv", "cva_calc_rf_cpty_20261130_recon_summary.csv", "cva_calc_20261130.xlsx",
                    "SACVAWeights.csv", "SACVAWeights_detail.csv", "run_log.txt"]):
        assert (r.folder / name).exists(), name
    assert not (r.folder / "rw_grid.xlsx").exists()
    assert r.row_counts["CVA_LD_HEDGE_SENS"] == 1 and r.row_counts["CPTY_UEN"] == len(bank_tables()["CVA_LD_TRADE"])
    assert set(r.files) >= {r.folder / "SACVAWeights.csv", r.log}


def test_extracted_feeds_not_overwritten(first_run):
    """Windows file names are case-insensitive: the prep output must not land on CVA_CALC_RF_yyyymmdd.csv."""
    for f, n in first_run.row_counts.items():
        assert len(prep.read_table(first_run.folder / f"{f}_20261130.csv")) == n, f


def test_run_log_contents(first_run):
    log = first_run.log.read_text()
    for s in ("bus_dt: 2026-11-30", "calc run ID: 620008", "data run ID: 620", "CPTY_UEN_20261130.csv",
              "counterparties without UEN (named CP:<CPTY_CD>): 1", "total SA-CVA capital", "RATIO",
              "weights method: current"):
        assert s in log, s


def test_skip_extract_reuses_csvs(first_run, tmp_path):
    folder = tmp_path / first_run.folder.name
    folder.mkdir()
    for f in FEEDS:
        (folder / f"{f}_20261130.csv").write_bytes((first_run.folder / f"{f}_20261130.csv").read_bytes())

    def boom():
        raise AssertionError("must not connect with --skip-extract")
    r = run(BUS_DT, IDS, tmp_path, connect_fn=boom, skip_extract=True)
    assert r.total_capital == pytest.approx(first_run.total_capital, rel=1e-12)
    assert r.row_counts == first_run.row_counts
    assert "skip-extract" in r.log.read_text()


def test_skip_extract_missing_file(tmp_path):
    (tmp_path / "20261130_620008").mkdir()
    with pytest.raises(ExtractError, match="CPTY_UEN_20261130.csv"):
        run(BUS_DT, IDS, tmp_path, skip_extract=True)


def test_zero_rows_stops_before_prep(tmp_path):
    empty = bank_tables()["CVA_CALC_RF"].assign(CALC_RUN_ID="620007")
    with pytest.raises(ExtractError, match="CVA_CALC_RF"):
        run(BUS_DT, IDS, tmp_path, connect_fn=lambda: make_db(bank_tables(CVA_CALC_RF=empty)))
    folder = tmp_path / "20261130_620008"
    assert not (folder / "SACVAWeights.csv").exists()
    log = (folder / "run_log.txt").read_text()
    assert "FAILED" in log and "CVA_CALC_RF" in log


def test_grids_option(first_run, tmp_path):
    folder = tmp_path / first_run.folder.name
    folder.mkdir()
    for f in FEEDS:
        (folder / f"{f}_20261130.csv").write_bytes((first_run.folder / f"{f}_20261130.csv").read_bytes())
    r = run(BUS_DT, IDS, tmp_path, skip_extract=True, grids=True)
    assert (r.folder / "rw_grid.xlsx").exists()


def test_cli_run_skip_extract(first_run, tmp_path, capsys):
    folder = tmp_path / first_run.folder.name
    folder.mkdir()
    for f in FEEDS:
        (folder / f"{f}_20261130.csv").write_bytes((first_run.folder / f"{f}_20261130.csv").read_bytes())
    rc = main(["run", "--bus-dt", "20261130", "--data-run-id", "620", "--out-root", str(tmp_path), "--skip-extract"])
    out = capsys.readouterr().out
    assert rc == 0 and f"{first_run.total_capital:,.2f}" in out and str(folder) in out


def test_cli_run_error_exit(tmp_path, capsys):
    rc = main(["run", "--bus-dt", "30-nov-2026", "--calc-run-id", "620008", "--out-root", str(tmp_path),
               "--skip-extract"])
    err = capsys.readouterr().err
    assert rc == 1 and "CVA_LD_SENS_20261130.csv" in err and "Traceback" not in err


def test_cli_run_needs_a_run_id(tmp_path, capsys):
    rc = main(["run", "--bus-dt", "2026-11-30", "--out-root", str(tmp_path), "--skip-extract"])
    assert rc == 1 and "run ID" in capsys.readouterr().err


def test_skip_extract_empty_feed(first_run, tmp_path):
    folder = tmp_path / first_run.folder.name
    folder.mkdir()
    for f in FEEDS:
        (folder / f"{f}_20261130.csv").write_bytes((first_run.folder / f"{f}_20261130.csv").read_bytes())
    p = folder / "CVA_LD_SENS_20261130.csv"
    p.write_text(p.read_text().splitlines()[0] + "\n")
    with pytest.raises(ExtractError, match="CVA_LD_SENS_20261130.csv"):
        run(BUS_DT, IDS, tmp_path, skip_extract=True)
    assert not (folder / "SACVAWeights.csv").exists()
