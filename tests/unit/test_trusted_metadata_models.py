from dataclasses import replace, FrozenInstanceError
import pytest
from financial_report_fetcher.trusted_metadata_models import Claim, Asset, ValidationError


def valid_claim():
    return Claim(company_ref="cn-stock:600519", report_type="annual",
                 period_start="2025-01-01", period_end="2025-12-31",
                 period_kind="annual", disclosure_date=None)


def test_valid_unknown_disclosure_and_immutable():
    c = valid_claim()
    assert c.disclosure_date is None
    with pytest.raises(FrozenInstanceError):
        c.company_ref = "cn-stock:000001"


@pytest.mark.parametrize("field,value", [
    ("company_ref", ""), ("company_ref", "600519"), ("company_ref", 600519),
    ("report_type", "Annual"), ("period_kind", "year_to_date"),
    ("period_start", "2025-02-30"), ("period_start", "20250101"),
    ("period_start", "2026-01-01"), ("period_end", None),
    ("disclosure_date", "2026-13-01"),
])
def test_invalid_claim(field, value):
    with pytest.raises(ValidationError):
        replace(valid_claim(), **{field: value})


def test_unknown_and_missing_fields():
    with pytest.raises(TypeError):
        Claim(company_ref="cn-stock:600519")
    with pytest.raises(TypeError):
        Claim(**{**valid_claim().__dict__, "report_id": "legacy"})


@pytest.mark.parametrize("h", ["", "sha1:"+"a"*40, "sha256:"+"A"*64, "sha256:"+"g"*64, None])
def test_asset_hash_strict(h):
    with pytest.raises(ValidationError):
        Asset(asset_id="a"*32, pdf_hash=h)


def test_quarterly_kinds_do_not_guess_months():
    c = Claim("cn-stock:600519", "quarterly", "2025-07-01", "2025-09-30", "single_quarter")
    cumulative = replace(c, period_start="2025-01-01", period_kind="year_to_date")
    assert c.period_kind != cumulative.period_kind


def test_declaration_strict_fields():
    from financial_report_fetcher.trusted_metadata_models import Declaration
    d = Declaration('a'*32, 1, 'confirmed', 'sha256:'+'a'*64, valid_claim(),
                    'local-uid:1000', 'user_declaration', 'reason', '2026-01-01T00:00:00+00:00', None)
    for changes in ({'revision': True}, {'revision': 0}, {'status': 'pending'},
                    {'pdf_hash': 'bad'}, {'claim': {}}, {'actor': 'provider:trusted'},
                    {'source': 'provider'}, {'reason': '  '}, {'reason': 'x'*1001},
                    {'supersedes_revision': 0}):
        with pytest.raises(ValidationError):
            replace(d, **changes)


def test_locator_and_result_strict_fields():
    from financial_report_fetcher.trusted_metadata_models import Locator, OperationResult
    a = Asset('a'*32, 'sha256:'+'a'*64)
    loc = Locator('one.pdf', 1, a.asset_id, a.pdf_hash, True)
    for changes in ({'basename': '../one.pdf'}, {'version': True}, {'version': 0},
                    {'asset_id': 'bad'}, {'pdf_hash': 'bad'}, {'available': 1}):
        with pytest.raises(ValidationError):
            replace(loc, **changes)
    result = OperationResult('op', 'create_asset', a, None, loc)
    for changes in ({'operation_id': 'bad/id'}, {'action': 'unknown'}, {'asset': {}},
                    {'declaration': {}}, {'locator': {}}):
        with pytest.raises(ValidationError):
            replace(result, **changes)


def test_audit_event_strict_fields():
    from financial_report_fetcher.trusted_metadata_models import AuditEvent
    e = AuditEvent(1, 'op', 'confirm', 'success', None, 'a'*32, 'sha256:'+'a'*64,
                   None, 1, 'local-uid:1000', 'reason', '2026-01-01T00:00:00+00:00')
    for changes in ({'event_id': True}, {'operation_id': 'bad/id'}, {'action': 'bad'},
                    {'outcome': 'bad'}, {'asset_id': 'bad'}, {'pdf_hash': 'bad'},
                    {'before_revision': False}, {'actor': 'bad'}, {'reason': ''}):
        with pytest.raises(ValidationError):
            replace(e, **changes)


@pytest.mark.parametrize('predecessor', [1.0, True, '1'])
def test_declaration_predecessor_requires_integer(predecessor):
    from financial_report_fetcher.trusted_metadata_models import Declaration
    args = ('a'*32, 2, 'confirmed', 'sha256:'+'a'*64, valid_claim(),
            'local-uid:1000', 'user_declaration', 'reason', 'now')
    with pytest.raises(ValidationError):
        Declaration(*args, predecessor)
    assert Declaration(*args, 1).supersedes_revision == 1
