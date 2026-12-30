from decimal import Decimal

from app.cli import ingest_bse_bhavcopy as cli_mod
from app.data.connectors.bse_bhavcopy import BseBhavcopyConnector
from app.data.connectors.nse_bhavcopy import NseBhavcopyConnector
from app.data.connectors.registry import list_registered_providers, register_connector
from app.data.ingestion.bse_bhavcopy import ingest_bse_bhavcopy_csv, parse_bse_bhavcopy_csv
from app.data.ingestion.nse_bhavcopy import ingest_nse_bhavcopy_csv
from app.models.entity import Entity
from app.models.financial_fact import FinancialFact
from app.models.ingestion_run import IngestionRun
from app.models.listing import Listing
from app.models.security import Security

SAMPLE_NSE = """\
TradDt,ISIN,TckrSymb,SctySrs,FinInstrmTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol
2026-12-30,INE002A01018,RELIANCE,EQ,STK,RELIANCE INDUSTRIES LTD,1250.50,1268.00,1245.25,1262.75,8450123
"""

SAMPLE_BSE = """\
TradDt,ISIN,TckrSymb,SctySrs,FinInstrmTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol
2026-12-30,INE002A01018,RELIANCE,A,STK,RELIANCE INDUSTRIES LTD,1251.00,1269.00,1246.00,1263.10,410200
2026-12-30,INE999Z01011,BSEONLY,B,STK,BSE ONLY CORP,100.00,105.00,98.00,102.50,15000
2026-12-30,INE002A08999,RELNCD,F,DEB,RELIANCE NCD,1000.00,1001.00,999.00,1000.50,200
2026-12-30,,NOISIN,A,STK,NO ISIN CO,50.00,51.00,49.00,50.50,100
"""


def _ensure_registered():
    registered = set(list_registered_providers())
    for cls in (NseBhavcopyConnector, BseBhavcopyConnector):
        if cls.provider_name not in registered:
            register_connector(cls.provider_name, cls)


def test_bse_parse_filters_to_stk_and_requires_isin():
    rows = parse_bse_bhavcopy_csv(SAMPLE_BSE)
    assert [r["TckrSymb"] for r in rows] == ["RELIANCE", "BSEONLY"]


def test_bse_and_nse_dual_listing_share_security_and_entity(db_session):
    _ensure_registered()
    nse_facts = ingest_nse_bhavcopy_csv(db_session, SAMPLE_NSE)
    bse_facts = ingest_bse_bhavcopy_csv(db_session, SAMPLE_BSE)

    assert len(nse_facts) == 5
    assert len(bse_facts) == 10
    assert db_session.query(Entity).count() == 2
    assert db_session.query(Security).count() == 2
    assert db_session.query(Listing).count() == 3
    assert db_session.query(FinancialFact).count() == 15

    providers = [r.provider_name for r in db_session.query(IngestionRun).order_by(IngestionRun.id).all()]
    assert providers == ["nse_bhavcopy", "bse_bhavcopy"]

    nse_rel = db_session.query(Listing).filter_by(exchange="NSE", symbol="RELIANCE").one()
    bse_rel = db_session.query(Listing).filter_by(exchange="BSE", symbol="RELIANCE").one()
    assert nse_rel.security_id == bse_rel.security_id
    assert nse_rel.id != bse_rel.id

    nse_close = db_session.query(FinancialFact).filter_by(listing_id=nse_rel.id, fact_type="eod_close").one()
    bse_close = db_session.query(FinancialFact).filter_by(listing_id=bse_rel.id, fact_type="eod_close").one()
    assert nse_close.value_numeric == Decimal("1262.75")
    assert bse_close.value_numeric == Decimal("1263.10")


def test_bse_reingest_skips_duplicates_and_cli_runs(db_session, tmp_path, monkeypatch, capsys):
    _ensure_registered()
    csv_path = tmp_path / "BhavCopy_BSE_CM_20261230.CSV"
    csv_path.write_text(SAMPLE_BSE, encoding="utf-8")

    class _NoCloseSession:
        def __init__(self, s):
            self._s = s
        def close(self):
            pass
        def __getattr__(self, name):
            return getattr(self._s, name)

    monkeypatch.setattr(cli_mod, "SessionLocal", lambda: _NoCloseSession(db_session))
    assert cli_mod.main([str(csv_path)]) == 0
    out1 = capsys.readouterr().out
    assert "Rows ingested: 2" in out1
    assert "Facts created: 10" in out1

    assert cli_mod.main([str(csv_path)]) == 0
    out2 = capsys.readouterr().out
    assert "Rows skipped:  2" in out2
    assert "Rows ingested: 0" in out2

    assert cli_mod.main([str(tmp_path / "missing.csv")]) == 1