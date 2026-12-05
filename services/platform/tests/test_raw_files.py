import gzip

import pytest

from app.services import raw_files as rf
from pipeline import raw_store
from pipeline.raw_store import LocalStore, is_raw_name, seed


@pytest.fixture
def store(tmp_path):
    s = LocalStore(tmp_path / "raw")
    s.write("meters.csv", b"meter_id,feeder_id,category\nM1,F01,household\n")
    s.write("meter_readings/2024-01.csv.gz", gzip.compress(b"meter_id,reading_ts,value\nM1,2024-01-01 00:00,1.2\n"))
    return s


def test_names():
    assert is_raw_name("meters.csv") and is_raw_name("meter_readings/2024-02.csv.gz")
    for bad in ("../etc/passwd.csv", "/abs.csv", "a/b/c.csv", "notes.txt", "meter_readings/", "x//y.csv"):
        assert not is_raw_name(bad), bad


def test_replacing_a_file_with_the_same_columns(store):
    out = rf.upload(store, "meters.csv", b"meter_id,feeder_id,category,extra\nM2,F01,shop,1\n")
    assert out["replaces"] and out["checked_against"] == "meters.csv"
    assert b"M2" in store.read("meters.csv")


def test_new_month_is_checked_against_its_folder(store):
    out = rf.upload(store, "meter_readings/2024-02.csv.gz",
                    gzip.compress(b"meter_id,reading_ts,value\nM1,2024-02-01 00:00,1.0\n"))
    assert out["checked_against"] == "meter_readings/2024-01.csv.gz" and not out["replaces"]


def test_missing_column_is_rejected_and_nothing_written(store):
    with pytest.raises(rf.RejectedUpload, match="missing columns"):
        rf.upload(store, "meters.csv", b"meter_id,category\nM2,shop\n")
    assert b"F01" in store.read("meters.csv")


@pytest.mark.parametrize("name,data,msg", [
    ("unknown.csv", b"a,b\n1,2\n", "does not read"),
    ("meters.csv", b"meter_id,feeder_id,category\n", "no data rows"),
    ("meter_readings/2024-03.csv.gz", b"not gzip at all", "readable gzip"),
    ("meters.txt", b"a\n1\n", "must be a .csv"),
])
def test_rejections(store, name, data, msg):
    with pytest.raises(rf.RejectedUpload, match=msg):
        rf.check(store, name, data)


def test_size_limit(store, monkeypatch):
    monkeypatch.setattr(rf, "MAX_BYTES", 10)
    with pytest.raises(rf.RejectedUpload, match="limit"):
        rf.check(store, "meters.csv", b"meter_id,feeder_id,category\nM1,F01,x\n")


def test_seed_never_overwrites(store, tmp_path):
    local = LocalStore(tmp_path / "local")
    local.write("meters.csv", b"meter_id,feeder_id,category\nOLD,F09,x\n")
    local.write("crews.csv", b"crew_id,zone\nC1,Z1\n")
    out = seed(store, tmp_path / "local")
    assert out["added"] == ["crews.csv"]
    assert b"OLD" not in store.read("meters.csv")


def test_pipeline_reads_gzip_from_the_store_and_records_checksums(store, monkeypatch):
    from pipeline import run
    monkeypatch.setattr(run, "STORE", store)
    monkeypatch.setattr(run, "SOURCES", {})
    df = run.read_raw("meter_readings/2024-01.csv.gz")
    assert list(df["meter_id"]) == ["M1"] and df["_row"].tolist() == [2]
    assert run.SOURCES["meter_readings/2024-01.csv.gz"]["sha256"]


def test_no_connection_string_means_local_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("AZURE_STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    assert raw_store.open_store().kind == "local"


def test_report_write_failure_does_not_fail_the_run(monkeypatch, tmp_path):
    from pipeline import run
    from pipeline.rules import Quarantine
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(run, "REPORT", blocker / "report.md")     # parent is a file: mkdir fails
    text = run.write_report("run-x", {}, Quarantine(), {}, 1.0)
    assert "Data quality report" in text
