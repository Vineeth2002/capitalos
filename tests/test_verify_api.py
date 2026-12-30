from datetime import date, datetime
from decimal import Decimal

from fastapi.testclient import TestClient

from app.api.verify import get_db
from app.main import app
from app.models.corporate_action import CorporateAction
from app.models.financial_fact import FinancialFact
from app.services.security_service import resolve_or_create_listing


def test_verify_price_dividend_and_education_lag_endpoints(db_session):
    lst = resolve_or_create_listing(
        db_session, isin="INE239C01020", exchange="NSE", symbol="STYLAMIND"
    )
    db_session.add(
        FinancialFact(
            listing_id=lst.id,
            fact_type="eod_close",
            value_numeric=Decimal("1000.00"),
            currency="INR",
            as_of_date=date(2027, 1, 7),
        )
    )
    db_session.add(
        CorporateAction(
            security_id=lst.security_id,
            exchange="NSE",
            source_symbol="STYLAMIND",
            action_type="split",
            ex_date=date(2027, 1, 8),
            ratio_numerator=Decimal("5"),
            ratio_denominator=Decimal("1"),
            purpose_raw="Split 5 -> 1",
        )
    )
    db_session.add(
        CorporateAction(
            security_id=lst.security_id,
            exchange="NSE",
            source_symbol="STYLAMIND",
            action_type="dividend",
            ex_date=date(2026, 12, 30),
            cash_amount=Decimal("3"),
            currency="INR",
            purpose_raw="Interim Dividend - Rs 3 Per Share",
        )
    )
    db_session.commit()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        r_ok = client.post(
            "/verify/price",
            json={
                "statement": "STYLAMIND closed at 1000",
                "symbol": "STYLAMIND",
                "exchange": "NSE",
                "as_of_date": "2027-01-07",
                "claimed_close": "1000",
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["verdict"] == "supported"
        assert len(r_ok.json()["evidence_ids"]) == 1

        r_adj = client.post(
            "/verify/price",
            json={
                "statement": "STYLAMIND dropped 80% to 200",
                "symbol": "STYLAMIND",
                "exchange": "NSE",
                "as_of_date": "2027-01-07",
                "claimed_close": "200",
            },
        )
        assert r_adj.status_code == 200
        assert r_adj.json()["verdict"] == "misleading_unadjusted"

        r_div = client.post(
            "/verify/dividend",
            json={
                "statement": "STYLAMIND paid Rs 3 dividend",
                "symbol": "STYLAMIND",
                "exchange": "NSE",
                "ex_date": "2026-12-30",
                "claimed_amount": "3",
            },
        )
        assert r_div.status_code == 200
        assert r_div.json()["verdict"] == "supported"

        r_lag = client.post(
            "/verify/education-lag",
            json={
                "statement": "Recent chart in educational reel",
                "reference_date": "2026-12-20",
                "as_of_now": datetime(2026, 12, 30, 12, 0, 0).isoformat(),
            },
        )
        assert r_lag.status_code == 200
        assert r_lag.json()["verdict"] == "compliance_flag"
    finally:
        app.dependency_overrides.clear()


def test_get_verification_receipt_and_404(db_session):
    lst = resolve_or_create_listing(
        db_session, isin="INE239C01020", exchange="NSE", symbol="STYLAMIND"
    )
    db_session.add(
        FinancialFact(
            listing_id=lst.id,
            fact_type="eod_close",
            value_numeric=Decimal("1000.00"),
            currency="INR",
            as_of_date=date(2027, 1, 7),
        )
    )
    db_session.commit()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        created = client.post(
            "/verify/price",
            json={
                "statement": "STYLAMIND closed at 1000",
                "symbol": "STYLAMIND",
                "exchange": "NSE",
                "as_of_date": "2027-01-07",
                "claimed_close": "1000",
            },
        )
        assert created.status_code == 200
        body = created.json()

        fetched = client.get(f"/verify/receipts/{body['challenge_output_id']}")
        assert fetched.status_code == 200
        detail = fetched.json()
        assert detail["challenge_output_id"] == body["challenge_output_id"]
        assert detail["case_id"] == body["case_id"]
        assert detail["claim_ids"] == [body["claim_id"]]
        assert detail["evidence_ids"] == body["evidence_ids"]
        assert detail["verdict"] == "supported"
        assert detail["category"] == "supported:eod_close"
        assert detail["summary"] == body["summary"]

        missing = client.get("/verify/receipts/999999")
        assert missing.status_code == 404
    finally:
        app.dependency_overrides.clear()
