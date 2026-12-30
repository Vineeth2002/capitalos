from datetime import date
from decimal import Decimal

import pytest

from app.data.connectors.nse_bhavcopy import NseBhavcopyConnector
from app.data.connectors.registry import list_registered_providers, register_connector
from app.data.ingestion.nse_bhavcopy import ingest_nse_bhavcopy_csv, parse_nse_bhavcopy_csv
from app.models.entity import Entity
from app.models.financial_fact import FinancialFact
from app.models.ingestion_run import IngestionRun
from app.models.listing import Listing
from app.models.security import Security
from app.models.source_record import SourceRecord
from app.services.security_service import resolve_or_create_listing

SAMPLE_BHAVCOPY = """\
TradDt,ISIN,TckrSymb,SctySrs,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol
2026-12-30,INE002A01018,RELIANCE,EQ,RELIANCE INDUSTRIES LTD,1250.50,1268.00,1245.25,1262.75,8450123
2026-12-30,INE467B01029,TCS,EQ,TATA CONSULTANCY SERV LT,4100.00,4125.50,4080.00,4112.20,1920450
2026-12-30,INE002A08999,RELIANCE,N1,RELIANCE NCD,1000.00,1001.00,999.00,1000.50,500
"""


def _ensure_registered():
    if NseBhavcopyConnector.provider_name not in list_registered_providers():
        register_connector(NseBhavcopyConnector.provider_name, NseBhavcopyConnector)


def test_parse_filters_to_eq_series():
    rows = parse_nse_bhavcopy_csv(SAMPLE_BHAVCOPY)
    assert [r["TckrSymb"] for r in rows] == ["RELIANCE", "TCS"]


def test_resolve_or_create_listing_is_idempotent_and_supports_dual_listing(db_session):
    nse_1 = resolve_or_create_listing(
        db_session, isin="INE002A01018", exchange="NSE", symbol="RELIANCE", company_name="Reliance Industries Ltd"
    )
    nse_2 = resolve_or_create_listing(
        db_session, isin="ine002a01018", exchange="nse", symbol="reliance"
    )
    bse = resolve_or_create_listing(
        db_session, isin="INE002A01018", exchange="BSE", symbol="500325"
    )

    assert nse_1.id == nse_2.id
    assert bse.security_id == nse_1.security_id
    assert bse.id != nse_1.id
    assert db_session.query(Entity).count() == 1
    assert db_session.query(Security).count() == 1
    assert db_session.query(Listing).count() == 2


def test_ingest_nse_bhavcopy_csv_persists_ohlcv_and_lineage(db_session):
    _ensure_registered()
    created = ingest_nse_bhavcopy_csv(db_session, SAMPLE_BHAVCOPY)

    assert len(created) == 10
    assert db_session.query(Security).count() == 2
    assert db_session.query(Listing).count() == 2
    assert db_session.query(SourceRecord).count() == 2

    run = db_session.query(IngestionRun).one()
    assert run.provider_name == "nse_bhavcopy"
    assert run.connector_version == "1.0.0"
    assert run.status == "completed"

    rel_listing = db_session.query(Listing).filter_by(symbol="RELIANCE").one()
    rel_facts = {
        f.fact_type: f
        for f in db_session.query(FinancialFact).filter_by(listing_id=rel_listing.id).all()
    }
    assert rel_facts["eod_close"].value_numeric == Decimal("1262.75")
    assert rel_facts["eod_close"].currency == "INR"
    assert rel_facts["eod_close"].as_of_date == date(2026, 12, 30)
    assert rel_facts["eod_volume"].value_numeric == Decimal("8450123")
    assert rel_facts["eod_volume"].unit == "shares"
    assert len({f.source_record_id for f in rel_facts.values()}) == 1


def test_ingest_nse_bhavcopy_csv_rolls_back_on_bad_price(db_session):
    _ensure_registered()
    bad_csv = """\
TradDt,ISIN,TckrSymb,SctySrs,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol
2026-12-30,INE002A01018,RELIANCE,EQ,RELIANCE INDUSTRIES LTD,1250.50,NOT_A_PRICE,1245.25,1262.75,8450123
"""
    with pytest.raises(ValueError, match="Invalid decimal"):
        ingest_nse_bhavcopy_csv(db_session, bad_csv)

    assert db_session.query(FinancialFact).count() == 0
    assert db_session.query(SourceRecord).count() == 0
    assert db_session.query(IngestionRun).one().status == "failed"