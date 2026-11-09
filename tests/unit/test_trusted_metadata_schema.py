import sqlite3
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import SchemaError, StorageError


def test_v1_constraints_and_no_implicit_legacy_tables(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db):
        pass
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA foreign_keys=ON")
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO locators VALUES ('x.pdf',1,'missing','sha256:'||?,1)", ("a"*64,))
        assert c.execute("SELECT count(*) FROM revisions").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM operations").fetchone()[0] == 0


def test_unknown_schema_preserved(tmp_path):
    db = tmp_path / "future.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA user_version=99")
        c.execute("CREATE TABLE keep_me(x)")
        c.execute("INSERT INTO keep_me VALUES (7)")
    before = db.read_bytes()
    with pytest.raises(SchemaError):
        MetadataStore(db)
    assert db.read_bytes() == before


def test_nonempty_unversioned_and_corrupt_rejected(tmp_path):
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE legacy(x)")
    with pytest.raises(SchemaError):
        MetadataStore(db)
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"not a database")
    with pytest.raises(StorageError):
        MetadataStore(bad)
    assert bad.read_bytes() == b"not a database"


def test_v1_allows_unrelated_trigger_but_rejects_changed_required_trigger(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db):
        pass
    with sqlite3.connect(db) as c:
        c.execute("CREATE TRIGGER inject_audit_failure BEFORE INSERT ON audit "
                  "WHEN NEW.operation_id='fault' BEGIN SELECT RAISE(ABORT,'injected'); END")
    with MetadataStore(db):
        pass
    with sqlite3.connect(db) as c:
        c.execute("DROP TRIGGER audit_no_delete")
        c.execute("CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT 1; END")
    with pytest.raises(SchemaError):
        MetadataStore(db)
