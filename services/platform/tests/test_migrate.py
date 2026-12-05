import pytest

from pipeline.migrate import pending


def test_pending_skips_applied_and_refuses_edits(tmp_path):
    a = tmp_path / "0001_a.sql"
    a.write_text("SELECT 1;")
    b = tmp_path / "0002_b.sql"
    b.write_text("SELECT 2;")
    import hashlib
    done = {"0001_a.sql": hashlib.sha256(a.read_bytes()).hexdigest()}
    assert [f.name for f in pending(done, [a, b])] == ["0002_b.sql"]
    a.write_text("SELECT 99;")
    with pytest.raises(RuntimeError):
        pending(done, [a, b])
