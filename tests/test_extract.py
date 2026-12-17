import sqlite3
from datetime import date, datetime

import pandas as pd
import pytest

from sacva.extract import (FEEDS, ExtractError, RunIds, extract_all, feed_path, load_extract_config, parse_bus_dt,
                           resolve_run_ids)

BUS_DT = date(2026, 11, 30)
IDS = RunIds("648008", "648")
SOURCE_TABLE = {"CPTY_UEN": "CVA_LD_TRADE"}


def make_db(tables: dict[str, pd.DataFrame]) -> sqlite3.Connection:
    """In-memory stand-in for Oracle: tables in an attached CCRDATA schema, ISO text dates."""
    sqlite3.register_adapter(date, date.isoformat)
    con = sqlite3.connect(":memory:")
    con.execute("ATTACH DATABASE ':memory:' AS CCRDATA")
    for name, df in tables.items():       # pandas ignores schema= on sqlite3: load into main, then move
        df.to_sql(name, con, index=False)
        con.execute(f"CREATE TABLE CCRDATA.{name} AS SELECT * FROM main.{name}")
        con.execute(f"DROP TABLE main.{name}")
    return con


def feed_tables(**override) -> dict[str, pd.DataFrame]:
    """One row per feed for 2026-11-30 / run 648 (calc 648008), plus decoys on another date, run and FX source."""
    base = dict(BUS_DT=["2026-11-30", "2026-10-31", "2026-11-30"], DATA_RUN_ID=[648, 648, 647])
    t = {
        "CVA_LD_SENS": pd.DataFrame(dict(base, COUNTERPARTY_ID=["LCH", "X", "Y"], RISK_TYPE="Risk_Credit",
                                         QUALIFIER=["USD", "USD", "USD"], SENSITIVITY_AMOUNT=[0.1, 1.0, 2.0])),
        "CVA_LD_HEDGE_SENS": pd.DataFrame(dict(base, INTERNAL_ENTITY="BMO", SENSITIVITY_AMOUNT=[5.5, 1.0, 1.0])),
        "CVA_LD_MKT_FX": pd.DataFrame(dict(BUS_DT=["2026-11-30"] * 3 + ["2026-10-31"], DATA_RUN_ID=[648] * 4,
                                           CCY_PAIR=["CADUSD", "EURUSD", "CADUSD", "CADUSD"],
                                           FX_SRC=["WSS", "WSS", "BBG", "WSS"], RATE=[0.700403, 1.1, 0.7, 0.71])),
        "CVA_CALC_RF": pd.DataFrame(dict(CALC_RUN_ID=[648008, 648007, 648008],
                                         BUS_DT=["2026-11-30", "2026-11-30", "2026-10-31"],
                                         RISK_TYPE="CCS", SK_CVA=[-1.5, 2.0, 3.0])),
        "CVA_LD_TRADE": pd.DataFrame(dict(base, CPTY_CD=["1000ON", "Z", "Z"], UEN=["38588068", "1", "2"])),
    }
    t.update(override)
    return t


def read(folder, feed):
    return pd.read_csv(feed_path(folder, feed, BUS_DT), dtype=str, keep_default_na=False)


def test_resolve_run_ids():
    assert resolve_run_ids(calc_run_id=648008) == RunIds("648008", "648")
    assert resolve_run_ids(data_run_id="648") == RunIds("648008", "648")
    assert resolve_run_ids(data_run_id=648, suffix="012") == RunIds("648012", "648")
    assert resolve_run_ids(calc_run_id="648012", data_run_id="648") == RunIds("648012", "648")


def test_resolve_run_ids_errors():
    for kw in (dict(), dict(calc_run_id="648"), dict(calc_run_id="648008", data_run_id="649"),
               dict(calc_run_id="64a008"), dict(data_run_id="64x")):
        with pytest.raises(ExtractError):
            resolve_run_ids(**kw)


def test_parse_bus_dt():
    for t in ("2026-11-30", "20261130", "30-nov-2026", "30-NOV-2026", " 30-Nov-2026 "):
        assert parse_bus_dt(t) == BUS_DT
    for bad in ("11/30/2026", "2026-02-30", ""):
        with pytest.raises(ExtractError):
            parse_bus_dt(bad)


def test_feed_path(tmp_path):
    assert feed_path(tmp_path, "CPTY_UEN", BUS_DT) == tmp_path / "CPTY_UEN_20261130.csv"


def test_bundled_config_covers_every_feed():
    cfg = load_extract_config()
    assert set(cfg["queries"]) == set(FEEDS) and cfg["fx_src"] == "WSS"


def test_extract_all_filters_and_names(tmp_path):
    counts = extract_all(make_db(feed_tables()), BUS_DT, IDS, tmp_path, load_extract_config())
    assert list(counts) == list(FEEDS)
    assert counts == {"CVA_LD_SENS": 1, "CVA_LD_HEDGE_SENS": 1, "CVA_LD_MKT_FX": 2, "CVA_CALC_RF": 1, "CPTY_UEN": 1}
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(f"{f}_20261130.csv" for f in FEEDS)
    fx = read(tmp_path, "CVA_LD_MKT_FX")
    assert set(fx["FX_SRC"]) == {"WSS"} and set(fx["DATA_RUN_ID"]) == {"648"}
    assert read(tmp_path, "CVA_CALC_RF")["CALC_RUN_ID"].tolist() == ["648008"]
    assert list(read(tmp_path, "CPTY_UEN").columns) == ["CPTY_CD", "UEN"]


def test_text_kept_verbatim(tmp_path):
    trade = pd.DataFrame(dict(BUS_DT="2026-11-30", DATA_RUN_ID=648, CPTY_CD=["001627", "159191"],
                              UEN=["035070053", "35032529"]))
    extract_all(make_db(feed_tables(CVA_LD_TRADE=trade)), BUS_DT, IDS, tmp_path, load_extract_config())
    uen = read(tmp_path, "CPTY_UEN")
    assert set(uen["CPTY_CD"]) == {"001627", "159191"} and "035070053" in set(uen["UEN"])


def test_floats_full_precision(tmp_path):
    extract_all(make_db(feed_tables()), BUS_DT, IDS, tmp_path, load_extract_config())
    assert read(tmp_path, "CVA_LD_MKT_FX").set_index("CCY_PAIR").loc["CADUSD", "RATE"] == "0.700403"


def test_nulls_written_empty(tmp_path):
    sens = feed_tables()["CVA_LD_SENS"].assign(QUALIFIER=[None, "USD", "USD"])
    extract_all(make_db(feed_tables(CVA_LD_SENS=sens)), BUS_DT, IDS, tmp_path, load_extract_config())
    text = feed_path(tmp_path, "CVA_LD_SENS", BUS_DT).read_text()
    assert "None" not in text and "nan" not in text
    assert read(tmp_path, "CVA_LD_SENS")["QUALIFIER"].tolist() == [""]


class _FakeCursor:
    """DB-API cursor returning Oracle-style values (DATE as datetime) for any query."""

    def __init__(self, rows):
        self.rows, self.arraysize, self.description = rows, 1, None

    def execute(self, sql, binds):
        assert isinstance(binds["bus_dt"], date) and isinstance(binds.get("data_run_id", 0), int)
        self.description = [("BUS_DT",), ("STAMP",), ("DATA_RUN_ID",)]
        self._it = iter(list(self.rows))

    def fetchmany(self, n=None):
        out = []
        for _ in range(n or self.arraysize):
            try:
                out.append(next(self._it))
            except StopIteration:
                break
        return out

    def close(self):
        pass


class _FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return _FakeCursor(self.rows)


def test_dates_written_iso(tmp_path):
    rows = [(datetime(2026, 11, 30), datetime(2026, 11, 30, 16, 8, 41), 648)] * 3
    extract_all(_FakeConn(rows), BUS_DT, IDS, tmp_path, load_extract_config())
    df = read(tmp_path, "CVA_LD_SENS")
    assert len(df) == 3
    assert df["BUS_DT"].unique().tolist() == ["2026-11-30"]
    assert df["STAMP"].unique().tolist() == ["2026-11-30 16:08:41"]
    assert df["DATA_RUN_ID"].unique().tolist() == ["648"]


def test_batches_streamed(tmp_path):
    cfg = dict(load_extract_config(), arraysize=2)
    rows = [(datetime(2026, 11, 30), datetime(2026, 11, 30), i) for i in range(5)]
    counts = extract_all(_FakeConn(rows), BUS_DT, IDS, tmp_path, cfg)
    assert counts["CVA_LD_SENS"] == 5 and len(read(tmp_path, "CVA_LD_SENS")) == 5


def test_zero_rows_raises(tmp_path):
    calc = feed_tables()["CVA_CALC_RF"].assign(CALC_RUN_ID=648007)
    with pytest.raises(ExtractError, match="CVA_CALC_RF"):
        extract_all(make_db(feed_tables(CVA_CALC_RF=calc)), BUS_DT, IDS, tmp_path, load_extract_config())
    assert not feed_path(tmp_path, "CVA_CALC_RF", BUS_DT).exists()
    assert feed_path(tmp_path, "CVA_LD_SENS", BUS_DT).exists()


class _DroppingCursor(_FakeCursor):
    """Fails with a driver error on the second fetch, as a network drop mid-pull would."""

    def fetchmany(self, n=None):
        if getattr(self, "_fetched", False):
            raise RuntimeError("ORA-03113: end-of-file on communication channel")
        self._fetched = True
        return super().fetchmany(n)


class _DroppingConn(_FakeConn):
    def cursor(self):
        return _DroppingCursor(self.rows)


def test_failed_fetch_leaves_no_file(tmp_path):
    cfg = dict(load_extract_config(), arraysize=1)
    rows = [(datetime(2026, 11, 30), datetime(2026, 11, 30), 648)] * 3
    with pytest.raises(ExtractError, match="CVA_LD_SENS.*ORA-03113"):
        extract_all(_DroppingConn(rows), BUS_DT, IDS, tmp_path, cfg)
    assert list(tmp_path.iterdir()) == []


def test_query_error_is_extract_error(tmp_path):
    tables = feed_tables()
    del tables["CVA_LD_TRADE"]
    with pytest.raises(ExtractError, match="CPTY_UEN"):
        extract_all(make_db(tables), BUS_DT, IDS, tmp_path, load_extract_config())
    assert not feed_path(tmp_path, "CPTY_UEN", BUS_DT).exists()
