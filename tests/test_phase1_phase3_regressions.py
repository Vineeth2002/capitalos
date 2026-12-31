from datetime import date
from decimal import Decimal
from types import SimpleNamespace
import csv
import io

from app.api.verify import _AMOUNT_RE
from app.services.corporate_action_service import compute_price_adjustment_factor
from app.services.verification_service import _dedupe_actions_across_exchanges


def _action(aid, exchange, action_type, ex_date, cash=None, num=None, den=None):
    return SimpleNamespace(
        id=aid,
        exchange=exchange,
        action_type=action_type,
        ex_date=ex_date,
        cash_amount=cash,
        ratio_numerator=num,
        ratio_denominator=den,
    )


def test_dedupe_dividend_across_nse_and_bse():
    d = date(2026, 12, 30)
    raw = [
        _action(1, "NSE", "dividend", d, cash=Decimal("3")),
        _action(7, "BSE", "dividend", d, cash=Decimal("3.0000")),
    ]
    deduped = _dedupe_actions_across_exchanges(raw)
    assert len(deduped) == 1
    assert deduped[0].exchange == "NSE"

    prefer_bse = _dedupe_actions_across_exchanges(raw, preferred_exchange="BSE")
    assert len(prefer_bse) == 1
    assert prefer_bse[0].exchange == "BSE"


def test_dedupe_preserves_distinct_same_day_dividends():
    d = date(2026, 12, 30)
    raw = [
        _action(1, "NSE", "dividend", d, cash=Decimal("3")),
        _action(2, "NSE", "dividend", d, cash=Decimal("5")),
        _action(3, "BSE", "dividend", d, cash=Decimal("3")),
    ]
    deduped = _dedupe_actions_across_exchanges(raw)
    assert len(deduped) == 2
    assert {Decimal(a.cash_amount) for a in deduped} == {Decimal("3"), Decimal("5")}


def test_dedupe_split_prevents_double_adjustment():
    ex = date(2027, 1, 8)
    nse = _action(5, "NSE", "split", ex, num=5, den=1)
    bse = _action(13, "BSE", "split", ex, num=10, den=2)  # equivalent 5:1
    deduped = _dedupe_actions_across_exchanges([nse, bse])
    assert len(deduped) == 1

    price_dt = date(2026, 12, 30)
    f_single = compute_price_adjustment_factor([nse], price_dt)
    f_deduped = compute_price_adjustment_factor(deduped, price_dt)
    f_raw = compute_price_adjustment_factor([nse, bse], price_dt)
    assert f_deduped == f_single
    assert f_deduped != f_raw


def test_education_lag_whole_day_ist_boundary(client):
    # 2026-12-30 18:15 UTC == 2026-12-30 23:45 IST -> exactly 10 days (not 9.8)
    r = client.post(
        "/verify/education-lag",
        json={
            "case_title": "IST Lag Test",
            "statement": "Chart from Dec 20",
            "reference_date": "2026-12-20",
            "as_of_now": "2026-12-30T18:15:00Z",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["verdict"] == "compliance_flag"
    assert "10 days old" in body["summary"]
    assert "9.8" not in body["summary"]
    assert body["created_at"] is not None

    # 2026-12-30 18:00 UTC == 2026-12-30 23:30 IST -> 29 days since Dec 1 (flag)
    r29 = client.post(
        "/verify/education-lag",
        json={
            "case_title": "IST Lag Test",
            "statement": "Before IST midnight",
            "reference_date": "2026-12-01",
            "as_of_now": "2026-12-30T18:00:00Z",
        },
    )
    assert r29.status_code == 200
    assert r29.json()["verdict"] == "compliance_flag"
    assert "29 days old" in r29.json()["summary"]

    # 2026-12-30 19:00 UTC == 2026-12-31 00:30 IST -> 30 days since Dec 1 (supported)
    r30 = client.post(
        "/verify/education-lag",
        json={
            "case_title": "IST Lag Test",
            "statement": "After IST midnight",
            "reference_date": "2026-12-01",
            "as_of_now": "2026-12-30T19:00:00Z",
        },
    )
    assert r30.status_code == 200
    assert r30.json()["verdict"] == "supported"
    assert "30 days old" in r30.json()["summary"]


def test_receipts_and_exports_include_created_at(client):
    post = client.post(
        "/verify/education-lag",
        json={
            "case_title": "Export Timestamp Test",
            "statement": "Old chart",
            "reference_date": "2026-10-01",
            "as_of_now": "2026-12-31T06:00:00Z",
        },
    )
    assert post.status_code == 200
    created = post.json()
    case_id = created["case_id"]
    rid = created["challenge_output_id"]
    assert created["created_at"] is not None

    listed = client.get(f"/verify/receipts?case_id={case_id}")
    assert listed.status_code == 200
    assert listed.json()[0]["created_at"] is not None

    detail = client.get(f"/verify/receipts/{rid}")
    assert detail.status_code == 200
    assert detail.json()["created_at"] is not None

    jexp = client.get(f"/verify/cases/{case_id}/export?format=json")
    assert jexp.status_code == 200
    assert jexp.json()["receipts"][0]["created_at"] is not None

    cexp = client.get(f"/verify/cases/{case_id}/export?format=csv")
    assert cexp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(cexp.text)))
    assert len(rows) == 1
    assert rows[0]["created_at"] != ""


def test_amount_regex_supports_rupee_symbol_and_variants():
    assert _AMOUNT_RE.findall("Closed at \u20b94,125.50 yesterday") == ["4,125.50"]
    assert _AMOUNT_RE.findall("Dividend of Rs. 3 or INR 10") == ["3", "10"]


def test_bulk_verify_validation_csv_and_draft_dates(client):
    empty = client.post("/verify/bulk", json={"case_title": "Empty"})
    assert empty.status_code == 400

    csv_payload = (
        "type,symbol,exchange,date,value,statement\n"
        "lag,,,2026-12-20,,Recent educational chart\n"
        "lag,,,2026-10-01,,Old educational chart\n"
        "price,TCS,,,,Missing date and value\n"
    )
    r_csv = client.post(
        "/verify/bulk",
        json={
            "case_title": "Bulk CSV Test",
            "csv_text": csv_payload,
            "as_of_now": "2026-12-31T06:00:00Z",
        },
    )
    assert r_csv.status_code == 200
    data = r_csv.json()
    assert data["total_extracted"] == 2
    assert [x["verdict"] for x in data["receipts"]] == ["compliance_flag", "supported"]
    assert any("Skipped CSV row 4" in n for n in data["notes"])

    # Repeated standalone date in draft text should only be flagged once
    r_txt = client.post(
        "/verify/bulk",
        json={
            "case_title": "Bulk Draft Test",
            "draft_text": "Look at 2026-12-20. Also check 20/12/2026 again.",
            "check_education_lag": True,
            "as_of_now": "2026-12-31T06:00:00Z",
        },
    )
    assert r_txt.status_code == 200
    tdata = r_txt.json()
    assert tdata["total_extracted"] == 1
    assert tdata["receipts"][0]["verdict"] == "compliance_flag"
