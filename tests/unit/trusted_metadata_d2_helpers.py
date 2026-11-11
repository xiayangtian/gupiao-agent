from pathlib import Path


def synthetic_deployment(base: Path):
    from financial_report_fetcher.trusted_metadata_deployment import DeploymentSpec
    root = base.resolve()
    source = root / 'code'; reports = root / 'actual-reports'; data = root / 'actual-data'
    for path in (source, reports, data):
        path.mkdir(mode=0o755)
        path.chmod(0o755)
    (source/'reports').symlink_to(reports, target_is_directory=True)
    (source/'data').symlink_to(data, target_is_directory=True)
    return DeploymentSpec(source, reports, data)
