"""Generic source-reference verification for model-interpreted market answers."""

import importlib.util
import json
from dataclasses import fields

import pytest


def _api():
    spec = importlib.util.find_spec("webapp.market_answer_evidence")
    assert spec is not None, "market answer evidence verifier has not been implemented"
    import webapp.market_answer_evidence as api
    return api


def _draft(**claim_overrides):
    claim = {
        "metric": "price",
        "value": 8.59,
        "unit": "元/股",
        "period": "2026-10-19",
        "period_kind": "point_in_time",
        "entity_scope": "company",
        "company_code": "601398",
        "source_id": "call-1",
        "value_pointer": "/0/price",
        "identity_pointer": "/0/symbol",
        "time_pointer": "/0/time",
    }
    claim.update(claim_overrides)
    return {"answer": "工商银行现价 8.59 元/股，外部参考。", "claims": [claim]}


def _market_source(**changes):
    from webapp.source_runtime import SourceResult

    values = {
        "call_id": "call-1",
        "provider": "tencent",
        "operation": "quote",
        "category": "market",
        "status": "success",
        "as_of": "2026-10-19 14:55:00",
        "payload": ({
            "symbol": "sh601398",
            "price": 8.59,
            "time": "2026-10-19 14:55:00",
        },),
        "request_context": {"symbol": "sh601398"},
    }
    values.update(changes)
    if "content" not in changes and values.get("payload") is not None:
        values["content"] = json.dumps(values["payload"], ensure_ascii=False, separators=(",", ":"))
    if "request_context" not in {item.name for item in fields(SourceResult)}:
        values.pop("request_context", None)
    return SourceResult(**values)


@pytest.mark.parametrize("side", ["bid1", "ask1", "bid5", "ask5"])
@pytest.mark.parametrize("metric,field,unit", [
    ("price", "price", "元/股"), ("volume", "volume", "手"),
])
def test_tencent_order_book_is_not_last_price_or_total_volume(side, metric, field, unit):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload=({
        "symbol": "sh601398", "time": "2026-10-19 14:55:00",
        "bid_ask": {side: {field: 8.59}},
    },))
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        metric=metric, unit=unit, value_pointer=f"/0/bid_ask/{side}/{field}",
    ), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"),
        window=None, intent="market_quote",
    )
    assert result.status == "blocked"
    assert not result.facts
    assert result.rejected == ("ambiguous_metric_semantics",)


def test_market_answer_draft_accepts_only_the_declared_schema():
    api = _api()
    parsed = api.parse_market_answer_draft(json.dumps(_draft(), ensure_ascii=False))
    assert parsed.answer == "工商银行现价 8.59 元/股，外部参考。"
    assert len(parsed.claims) == 1


@pytest.mark.parametrize("bad_claim", [
    {**_draft()["claims"][0], "unexpected": True},
    {**_draft()["claims"][0], "value": True},
    {**_draft()["claims"][0], "value": float("nan")},
    {**_draft()["claims"][0], "value_pointer": "/0/__proto__"},
])
def test_market_answer_draft_rejects_unsafe_claim_shapes(bad_claim):
    api = _api()
    raw = json.dumps({"answer": "现价 8.59 元/股", "claims": [bad_claim]}, ensure_ascii=False)
    with pytest.raises(ValueError):
        api.parse_market_answer_draft(raw)


@pytest.mark.parametrize("metric,field,accepted", [
    ("limit_up_count", "advancing_count", False),
    ("limit_down_count", "declining_count", False),
    ("limit_up_count", "limit_up_count", True),
    ("limit_down_count", "limit_down_count", True),
    ("limit_up_count", "涨停家数", True),
    ("limit_down_count", "跌停家数", True),
])
def test_limit_counts_require_limit_specific_source_fields(metric, field, accepted):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload=({
        "symbol": "sh000001", field: 120,
        "time": "2026-10-19 14:55:00",
    },), request_context={"symbol": "sh000001"})
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        metric=metric, value=120, unit="家", entity_scope="market",
        company_code="000001", value_pointer=f"/0/{field}",
    ), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("000001", "合成市场"),
        window=None, intent="market_recap",
    )
    if accepted:
        assert result.status == "passed"
        assert len(result.facts) == 1
        assert result.facts[0].metric == metric
    else:
        assert result.status == "blocked"
        assert not result.facts
        assert result.rejected == ("ambiguous_metric_semantics",)


@pytest.mark.parametrize("field,unit,code,day,accepted", [
    ("close", "元/股", "601398", "2026-10-19", True),
    ("open", "元/股", "601398", "2026-10-19", False),
    ("close", "点", "601398", "2026-10-19", False),
    ("close", "元/股", "600000", "2026-10-19", False),
    ("close", "元/股", "601398", "2026-10-16", False),
])
def test_equity_kline_close_is_price_evidence_without_bypassing_anchors(field, unit, code, day, accepted):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(operation="kline", payload={
        "symbol": "sh601398",
        "bars": [{"date": "2026-10-19", field: 8.59}],
    })
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        unit=unit, company_code=code, period=day,
        value_pointer=f"/bars/0/{field}", identity_pointer="/symbol",
        time_pointer="/bars/0/date",
    ), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"),
        window=None, intent="market_trend",
    )
    assert result.status == ("passed" if accepted else "blocked")
    assert bool(result.facts) == accepted
    if accepted:
        assert result.facts[0].metric == "price"
        assert result.facts[0].value == 8.59
        assert result.facts[0].evidence_ids == ("call-1#/bars/0/close",)


@pytest.mark.parametrize("operation", ["quote", "kline"])
@pytest.mark.parametrize("unit", ["股", "手"])
def test_tencent_volume_claim_preserves_native_lot_unit(operation, unit):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(operation=operation, payload=({
        "symbol": "sh601398", "volume": 120,
        "time": "2026-10-19 14:55:00",
    },))
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        metric="volume", value=120, unit=unit, value_pointer="/0/volume",
    ), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"),
        window=None, intent="market_quote",
    )
    if unit == "手":
        assert result.status == "passed"
        assert result.facts[0].unit == "手"
    else:
        assert result.status == "blocked"
        assert not result.facts
        assert result.rejected == ("market_unit_mismatch",)


@pytest.mark.parametrize("row_date,accepted", [
    ("2026-10-16", False),
    ("invalid-date", False),
    ("2026-10-19", True),
])
@pytest.mark.parametrize("time_pointer", ["", "/as_of"])
def test_kline_row_date_cannot_be_overridden_by_retrieval_time(row_date, accepted, time_pointer):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(
        operation="kline", request_context={"symbol": "sh000001"},
        payload={"as_of": "2026-10-19", "bars": [{"date": row_date, "close": 3000}]},
    )
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        metric="index_close", value=3000, unit="点", entity_scope="index",
        company_code="000001", value_pointer="/bars/0/close",
        identity_pointer="", time_pointer=time_pointer,
    ), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("000001", "合成指数"),
        window=None, intent="market_trend",
    )
    if accepted:
        assert result.status == "passed"
        assert result.facts[0].period == row_date
    else:
        assert result.status == "blocked"
        assert not result.facts
        assert result.rejected == ("market_time_mismatch",)


def test_historical_kline_claim_retains_its_row_date():
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(
        operation="kline", request_context={"symbol": "sh000001"},
        payload={"bars": [{"date": "2026-10-16", "close": 3000}]},
    )
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        metric="index_close", value=3000, unit="点", entity_scope="index",
        company_code="000001", period="2026-10-16", value_pointer="/bars/0/close",
        identity_pointer="", time_pointer="/bars/0/date",
    ), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("000001", "合成指数"),
        window=None, intent="market_trend",
    )
    assert result.status == "passed"
    assert result.facts[0].period == "2026-10-16"


def test_market_claim_is_bound_to_the_current_source_value_identity_and_time():
    api = _api()
    from webapp.chat_models import Scope

    draft = api.parse_market_answer_draft(json.dumps(_draft(), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft,
        sources=(_market_source(),),
        existing_facts=(),
        scope=Scope.company_only("601398", "工商银行"),
        window=None,
        intent="market_quote",
    )
    assert result.status == "passed"
    assert len(result.facts) == 1
    assert result.facts[0].value == 8.59
    assert result.facts[0].evidence_ids == ("call-1#/0/price",)


@pytest.mark.parametrize("source,claim_changes", [
    (_market_source(payload=({"symbol": "sh600519", "price": 8.59, "time": "2026-10-19 14:55:00"},)), {}),
    (_market_source(as_of="2026-10-16 14:55:00", payload=({"symbol": "sh601398", "price": 8.59, "time": "2026-10-16 14:55:00"},)), {}),
    (_market_source(), {"value": 8.95}),
    (_market_source(), {"unit": "元/手"}),
    (_market_source(payload=({"price": 8.59, "time": "2026-10-19 14:55:00"},), request_context={}), {}),
])
def test_market_claim_mismatch_is_rejected(source, claim_changes):
    api = _api()
    from webapp.chat_models import Scope

    draft = api.parse_market_answer_draft(json.dumps(_draft(**claim_changes), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft,
        sources=(source,),
        existing_facts=(),
        scope=Scope.company_only("601398", "工商银行"),
        window=None,
        intent="market_quote",
    )
    assert result.status in {"partial", "blocked"}
    assert not result.facts
    assert result.rejected


@pytest.mark.parametrize("anchor,reason", [
    ("identity_pointer", "market_identity_mismatch"),
    ("time_pointer", "market_time_mismatch"),
])
def test_market_claim_cannot_splice_anchors_from_another_row(anchor, reason):
    api = _api()
    from webapp.chat_models import Scope

    rows = (
        {"symbol": "sh600519", "price": 8.59, "time": "2026-10-16 14:55:00"},
        {"symbol": "sh601398", "price": 9.25, "time": "2026-10-19 14:55:00"},
    )
    # Isolate each mismatch: the other anchor remains local and valid.
    rows = tuple(dict(row) for row in rows)
    if anchor == "identity_pointer":
        rows[0]["time"] = rows[1]["time"]
    else:
        rows[0]["symbol"] = rows[1]["symbol"]
    changes = {anchor: "/1/symbol" if anchor == "identity_pointer" else "/1/time"}
    draft = api.parse_market_answer_draft(json.dumps(_draft(**changes)))
    result = api.validate_market_answer_claims(
        draft, sources=(_market_source(payload=rows),), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"), window=None, intent="market_quote",
    )
    assert result.status == "blocked"
    assert not result.facts
    assert result.rejected == (reason,)


@pytest.mark.parametrize("identity_pointer", ["", "/requested_symbol"])
@pytest.mark.parametrize("identity_field", ["symbol", "code"])
def test_request_identity_cannot_override_a_conflicting_quote_row(identity_pointer, identity_field):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload={
        "requested_symbol": "sh601398",
        "rows": [{identity_field: "sh600519", "price": 8.59,
                  "time": "2026-10-19 14:55:00"}],
    })
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        value_pointer="/rows/0/price", identity_pointer=identity_pointer,
        time_pointer="/rows/0/time",
    )))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"), window=None, intent="market_quote",
    )
    assert result.status == "blocked"
    assert not result.facts
    assert result.rejected == ("market_identity_mismatch",)


@pytest.mark.parametrize("identity", [{}, {"symbol": "sh601398"}, {"code": "601398"}])
def test_request_identity_fallback_preserves_matching_or_unlabelled_rows(identity):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload=({
        **identity, "price": 8.59, "time": "2026-10-19 14:55:00",
    },))
    draft = api.parse_market_answer_draft(json.dumps(_draft(identity_pointer="")))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"), window=None, intent="market_quote",
    )
    assert result.status == "passed"
    assert len(result.facts) == 1


@pytest.mark.parametrize("time_pointer", ["", "/retrieved_at"])
def test_source_timestamp_cannot_relabel_a_historical_row_as_current(time_pointer):
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload={
        "retrieved_at": "2026-10-19 14:55:00",
        "rows": [{"symbol": "sh601398", "price": 8.59,
                  "time": "2026-10-16 14:55:00"}],
    })
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        value_pointer="/rows/0/price", identity_pointer="/rows/0/symbol",
        time_pointer=time_pointer,
    )))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"), window=None, intent="market_quote",
    )
    assert result.status == "blocked"
    assert not result.facts
    assert result.rejected == ("market_time_mismatch",)


@pytest.mark.parametrize("row_time", [None, "2026-10-19 14:55:00"])
def test_source_timestamp_fallback_preserves_undated_or_matching_rows(row_time):
    api = _api()
    from webapp.chat_models import Scope

    row = {"symbol": "sh601398", "price": 8.59}
    if row_time is not None:
        row["time"] = row_time
    draft = api.parse_market_answer_draft(json.dumps(_draft(time_pointer="")))
    result = api.validate_market_answer_claims(
        draft, sources=(_market_source(payload=(row,)),), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"), window=None, intent="market_quote",
    )
    assert result.status == "passed"
    assert len(result.facts) == 1


def test_historical_row_time_can_differ_from_source_retrieval_time():
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload=({
        "symbol": "sh601398", "price": 8.59, "time": "2026-10-16 14:55:00",
    },))
    draft = api.parse_market_answer_draft(json.dumps(_draft(period="2026-10-16")))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "合成公司"), window=None, intent="market_quote",
    )
    assert result.status == "passed"
    assert result.facts[0].period == "2026-10-16"


def test_model_cannot_cite_payload_rows_not_visible_in_the_bounded_source_snapshot():
    api = _api()
    from webapp.chat_models import Scope

    hidden = _market_source(content='{"returned_rows":800,"sampled_bars":[]}')
    draft = api.parse_market_answer_draft(json.dumps(_draft(), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(hidden,), existing_facts=(),
        scope=Scope.company_only("601398", "工商银行"), window=None, intent="market_quote",
    )

    assert result.status == "blocked"
    assert result.rejected == ("source_snapshot_not_visible",)


def test_market_claim_cannot_cross_run_missing_path_or_requested_window():

    api = _api()
    from datetime import date
    from types import SimpleNamespace
    from webapp.chat_models import Scope

    scope = Scope.company_only("601398", "工商银行")
    for claim_changes, window in (
        ({"source_id": "other-run"}, None),
        ({"value_pointer": "/0/not_present"}, None),
        ({}, SimpleNamespace(start_date=date(2026, 10, 20), end_date=date(2026, 10, 21))),
    ):
        draft = api.parse_market_answer_draft(json.dumps(_draft(**claim_changes), ensure_ascii=False))
        result = api.validate_market_answer_claims(
            draft, sources=(_market_source(),), existing_facts=(), scope=scope,
            window=window, intent="market_quote",
        )
        assert result.status == "blocked"
        assert result.rejected


def test_model_selected_pointers_support_a_different_payload_shape_without_provider_mapping():

    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload=({
        "ticker": "601398",
        "last_price": 8.59,
        "quote_time": "2026-10-19 14:55:00",
    },))
    draft_data = _draft(value_pointer="/0/last_price", identity_pointer="/0/ticker", time_pointer="/0/quote_time")
    draft = api.parse_market_answer_draft(json.dumps(draft_data, ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft,
        sources=(source,),
        existing_facts=(),
        scope=Scope.company_only("601398", "工商银行"),
        window=None,
        intent="market_quote",
    )
    assert result.status == "passed"
    assert result.facts[0].value == 8.59


def test_raw_provider_change_percentage_is_not_accepted_as_recalculated_evidence():
    api = _api()
    from webapp.chat_models import Scope

    source = _market_source(payload=({
        "symbol": "sh601398", "price": 8.59, "prev_close": 8.50,
        "change_pct": 1.06, "time": "2026-10-19 14:55:00",
    },))
    claim = _draft(
        metric="price_change_pct", value=1.06, unit="%",
        value_pointer="/0/change_pct", formula="",
    )
    draft = api.parse_market_answer_draft(json.dumps(claim, ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft, sources=(source,), existing_facts=(),
        scope=Scope.company_only("601398", "工商银行"), window=None, intent="market_quote",
    )

    assert result.status == "blocked"
    assert not result.facts
    assert "derived_metric_requires_server_fact" in result.rejected


def test_derived_market_fact_requires_its_current_run_lineage():
    api = _api()
    from webapp.chat_models import Fact, Scope

    current = Fact("price", 8.59, "元/股", "2026-10-19", "point_in_time", "security", "601398",
                   "tool", ("call-1#/0/price",), "reference", "2026-10-19 14:55:00", source_category="market")
    previous = Fact("previous_close", 8.50, "元/股", "2026-10-16", "point_in_time", "security", "601398",
                    "tool", ("call-1#/0/prev_close",), "reference", "2026-10-19 14:55:00", source_category="market")
    derived = Fact("price_change_pct", 1.0588235, "百分比", "2026-10-19", "interval", "security", "601398",
                   "derived", ("market-formula",), "verified", source_category="market",
                   derived_from_ids=(current.id, previous.id), formula="price_change_pct")
    claim = _draft(
        metric="price_change_pct", value=derived.value, unit=derived.unit,
        period_kind="interval", entity_scope="security", source_id="", value_pointer="", identity_pointer="", time_pointer="",
        fact_id=derived.id, formula="price_change_pct",
    )
    draft = api.parse_market_answer_draft(json.dumps(claim, ensure_ascii=False))
    scope = Scope.company_only("601398", "工商银行")

    missing_lineage = api.validate_market_answer_claims(
        draft, sources=(), existing_facts=(derived,), scope=scope, window=None, intent="market_quote",
    )
    complete_lineage = api.validate_market_answer_claims(
        draft, sources=(), existing_facts=(current, previous, derived),
        scope=scope, window=None, intent="market_quote",
    )

    assert missing_lineage.status == "blocked"
    assert complete_lineage.status == "passed"
    assert complete_lineage.facts == (derived,)


@pytest.mark.parametrize("bounds,accepted", [
    (("2026-10-20", "2026-10-21"), False),
    (("2026-10-17", "2026-10-18"), False),
    (("2026-10-19", "2026-10-19"), True),
    ((None, "2026-10-19"), True),
    (("2026-10-19", None), True),
])
def test_existing_market_fact_respects_requested_window(bounds, accepted):
    from datetime import date
    from types import SimpleNamespace
    from webapp.chat_models import Fact, Scope

    api = _api()
    fact = Fact("price", 8.59, "元/股", "2026-10-19", "point_in_time", "company", "601398",
                "tool", ("call-1#/0/price",), "reference", "2026-10-19 14:55:00", source_category="market")
    draft = api.parse_market_answer_draft(json.dumps(_draft(
        source_id="", value_pointer="", identity_pointer="", time_pointer="", fact_id=fact.id,
    ), ensure_ascii=False))
    window = SimpleNamespace(
        start_date=date.fromisoformat(bounds[0]) if bounds[0] else None,
        end_date=date.fromisoformat(bounds[1]) if bounds[1] else None,
    )
    result = api.validate_market_answer_claims(
        draft, sources=(), existing_facts=(fact,),
        scope=Scope.company_only("601398", "合成公司"), window=window, intent="market_quote",
    )
    assert result.status == ("passed" if accepted else "blocked")
    assert result.facts == ((fact,) if accepted else ())
    if not accepted:
        assert result.rejected == ("market_time_mismatch",)


def test_json_pointer_follows_rfc6901_escaping_for_slashes_and_tildes():

    api = _api()

    assert api._resolve_pointer({"a/b": {"~2": 8.59}}, "/a~1b/~02") == 8.59
    with pytest.raises(ValueError):
        api._resolve_pointer({"a": 1}, "/a~2")


def test_invalid_json_and_unavailable_sources_fail_closed():

    api = _api()
    from webapp.chat_models import Scope

    with pytest.raises(ValueError):
        api.parse_market_answer_draft("not json")
    draft = api.parse_market_answer_draft(json.dumps(_draft(), ensure_ascii=False))
    result = api.validate_market_answer_claims(
        draft,
        sources=(_market_source(status="failed", payload=None),),
        existing_facts=(),
        scope=Scope.company_only("601398", "工商银行"),
        window=None,
        intent="market_quote",
    )
    assert result.status == "blocked"
    assert not result.facts
