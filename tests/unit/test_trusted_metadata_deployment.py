import os
import stat
import pytest

from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment
from financial_report_fetcher.trusted_metadata_models import UnsafeRoot


def test_production_spec_uses_the_real_cli_entrypoint_without_accessing_it():
    from pathlib import Path
    from financial_report_fetcher.trusted_metadata_deployment import production_spec, _SOURCE
    spec=production_spec(_SOURCE/'financial_report_fetcher'/'trusted_metadata_cli.py')
    assert spec.source_root == _SOURCE
    with pytest.raises(UnsafeRoot):
        production_spec(Path('/tmp/financial_report_fetcher/trusted_metadata_cli.py'))


def test_readonly_validation_never_creates_private_dir(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment
    spec = synthetic_deployment(tmp_path)
    with open_deployment(spec) as handles:
        assert handles.database_path == spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
        assert not handles.database_path.parent.exists()
    assert stat.S_IMODE(spec.data_target.stat().st_mode) == 0o755


def test_retargeted_link_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment
    spec = synthetic_deployment(tmp_path)
    (spec.source_root/'reports').unlink()
    (spec.source_root/'reports').symlink_to(spec.data_target, target_is_directory=True)
    with pytest.raises(UnsafeRoot):
        with open_deployment(spec): pass


def test_relative_link_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment
    spec = synthetic_deployment(tmp_path)
    (spec.source_root/'reports').unlink()
    (spec.source_root/'reports').symlink_to('../actual-reports', target_is_directory=True)
    with pytest.raises(UnsafeRoot):
        with open_deployment(spec): pass


def test_link_changed_after_open_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment, recheck_deployment
    spec = synthetic_deployment(tmp_path)
    with open_deployment(spec) as handles:
        (spec.source_root/'reports').unlink()
        (spec.source_root/'reports').symlink_to(spec.data_target, target_is_directory=True)
        with pytest.raises(UnsafeRoot): recheck_deployment(handles)


def test_target_permissions_changed_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment, recheck_deployment
    spec = synthetic_deployment(tmp_path)
    with open_deployment(spec) as handles:
        spec.reports_target.chmod(0o777)
        with pytest.raises(UnsafeRoot): recheck_deployment(handles)


def test_private_dir_and_db_created_safely(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment, ensure_private_database
    spec = synthetic_deployment(tmp_path)
    with open_deployment(spec) as handles:
        path = ensure_private_database(handles)
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert ensure_private_database(handles) == path


def test_unsafe_existing_private_dir_rejected_without_chmod(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment, ensure_private_database
    spec = synthetic_deployment(tmp_path)
    private = spec.data_target/'trusted-report-metadata'; private.mkdir(); private.chmod(0o755)
    with pytest.raises(UnsafeRoot):
        with open_deployment(spec): pass
    assert stat.S_IMODE(private.stat().st_mode) == 0o755


def test_existing_db_symlink_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment, ensure_private_database
    spec = synthetic_deployment(tmp_path)
    private = spec.data_target/'trusted-report-metadata'; private.mkdir(mode=0o700)
    (private/'report_metadata.sqlite3').symlink_to(spec.reports_target/'x')
    with pytest.raises(UnsafeRoot):
        with open_deployment(spec): pass


def test_writable_ancestor_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment
    base = tmp_path/'writable'; base.mkdir(mode=0o700)
    spec = synthetic_deployment(base)
    base.chmod(0o777)
    try:
        with pytest.raises(UnsafeRoot):
            with open_deployment(spec): pass
    finally: base.chmod(0o700)


def test_database_hardlink_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment
    spec = synthetic_deployment(tmp_path)
    private = spec.data_target/'trusted-report-metadata'; private.mkdir(mode=0o700)
    db = private/'report_metadata.sqlite3'; db.write_bytes(b'synthetic'); db.chmod(0o600)
    os.link(db, private/'second')
    with pytest.raises(UnsafeRoot):
        with open_deployment(spec): pass


def test_wrong_owner_target_rejected(tmp_path, monkeypatch):
    from financial_report_fetcher import trusted_metadata_deployment as deployment
    spec = synthetic_deployment(tmp_path)
    actual = deployment._safe_dir
    def reject_target(s, *, current_owner=False):
        return False if current_owner else actual(s, current_owner=current_owner)
    monkeypatch.setattr(deployment, '_safe_dir', reject_target)
    with pytest.raises(UnsafeRoot):
        with deployment.open_deployment(spec): pass


def test_target_directory_replacement_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment, recheck_deployment
    spec = synthetic_deployment(tmp_path)
    with open_deployment(spec) as handles:
        spec.reports_target.rename(tmp_path/'old-reports')
        spec.reports_target.mkdir(mode=0o755)
        with pytest.raises(UnsafeRoot): recheck_deployment(handles)


def test_wrong_source_root_rejected():
    from pathlib import Path
    from financial_report_fetcher.trusted_metadata_deployment import production_spec
    with pytest.raises(UnsafeRoot): production_spec(Path('/wrong/code/module.py'))
