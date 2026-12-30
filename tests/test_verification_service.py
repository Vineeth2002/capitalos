from datetime import date, datetime, timedelta
from decimal import Decimal

from app.models.claim import Claim
from app.models.claim_evidence import ClaimEvidence
from app.models.corporate_action import CorporateAction
from app.models.financial_fact import FinancialFact
from app.models.research_case import ResearchCase
from app.services.security_service import resolve_or_create_listing
from app.services.verification_service import (
    verify_dividend_claim,
    verify_education_lag,
    verify_price_claim,
)


def _make_claim(db_session, cutoff=None):
    case = ResearchCase(title="Audit Case", status="active", knowledge_cutoff_at=cutoff)
    db_session.add(case)
    db_session.flush()
    claim = Claim(
        research_case_id=case.id,
        statement="Test claim",
        temporal_orientation="retrospective",
        epistemic_role="thesis",
        shape="point_estimate",
        origin="test",
    )
    db_session.add(claim)
    db_session.flush()
    return claim


def test_price_supported_contradicted_and_unadjusted_split(db_session):
    lst = resolve_or_create_listing(db_session, isin="INE239C01020", exchange="NSE", symbol="STYLAMIND")
    fact = FinancialFact(
        listing_id=lst.id,
        fact_type="eod_close",
        value_numeric=Decimal("1000.00"),
        currency="INR",
        as_of_date=date(2027, 1, 7),
    )
    db_session.add(fact)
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
    db_session.flush()

    c1 = _make_claim(db_session)
    r1 = verify_price_claim(db_session, c1, symbol="STYLAMIND", as_of_date=date(2027, 1, 7), claimed_close=Decimal("1000"))
    assert r1.verdict == "supported"
    assert db_session.query(ClaimEvidence).filter_by(claim_id=c1.id).count() == 1

    c2 = _make_claim(db_session)
    r2 = verify_price_claim(db_session, c2, symbol="STYLAMIND", as_of_date=date(2027, 1, 7), claimed_close=Decimal("200"))
    assert r2.verdict == "misleading_unadjusted"

    c3 = _make_claim(db_session)
    r3 = verify_price_claim(db_session, c3, symbol="STYLAMIND", as_of_date=date(2027, 1, 7), claimed_close=Decimal("500"))
    assert r3.verdict == "contradicted"


def test_dividend_and_sebi_30_day_lag(db_session):
    lst = resolve_or_create_listing(db_session, isin="INE242A01010", exchange="NSE", symbol="IOC")
    db_session.add(
        CorporateAction(
            security_id=lst.security_id,
            exchange="NSE",
            source_symbol="IOC",
            action_type="dividend",
            ex_date=date(2026, 12, 30),
            cash_amount=Decimal("3"),
            currency="INR",
            purpose_raw="Interim Dividend - Rs 3 Per Share",
        )
    )
    db_session.flush()

    c_div = _make_claim(db_session)
    assert verify_dividend_claim(db_session, c_div, symbol="IOC", ex_date=date(2026, 12, 30), claimed_amount=Decimal("3")).verdict == "supported"

    now = datetime(2026, 12, 30, 12, 0, 0)
    c_lag_bad = _make_claim(db_session)
    bad = verify_education_lag(db_session, c_lag_bad, reference_date=date(2026, 12, 15), as_of_now=now)
    assert bad.verdict == "compliance_flag"

    c_lag_ok = _make_claim(db_session)
    ok = verify_education_lag(db_session, c_lag_ok, reference_date=now.date() - timedelta(days=31), as_of_now=now)
    assert ok.verdict == "supported"