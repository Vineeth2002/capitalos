from datetime import date
from decimal import Decimal

from app.cli import ingest_bse_corporate_actions as cli_mod
from app.data.connectors.bse_bhavcopy import BseBhavcopyConnector
from app.data.connectors.registry import list_registered_providers, register_connector
from app.data.ingestion.bse_bhavcopy import ingest_bse_bhavcopy_csv
from app.data.ingestion.bse_corporate_actions import ingest_bse_corporate_actions_csv
from app.data.ingestion.nse_corporate_actions import ingest_nse_corporate_actions_csv
from app.data.ingestion.udiff_bhavcopy import backfill_listing_instrument_ids_from_file
from app.models.corporate_action import CorporateAction
from app.models.ingestion_run import IngestionRun
from app.models.listing import Listing
from app.services.corporate_action_service import (
    compute_price_adjustment_factor,
    list_active_corporate_actions,
    parse_corporate_action_purpose,
    parse_exchange_date,
)
from app.services.security_service import resolve_or_create_listing

SAMPLE_BSE_BHAV = """\
TradDt,ISIN,FinInstrmId,TckrSymb,SctySrs,FinInstrmTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol
2026-12-30,INE002A01018,500325,RELIANCE,A,STK,RELIANCE INDUSTRIES LTD.,1200,1220,1195,1211.20,410200
"""

SAMPLE_BSE_CA = """\
Security Code,Issuer Name,Security Name,Ex Date,Purpose,Record Date,BC Start Date,BC End Date
530965,Indian Oil Corp,IOC,10 Jul 2026,Final Dividend - Rs. - 12.0000,10 Jul 2026,-,-
530965,Indian Oil Corp,IOC,10 Jul 2026,Special Dividend - Rs. - 10.0000,10 Jul 2026,-,-
530965,Indian Oil Corp,IOC,30 Dec 2026,Interim Dividend,30 Dec 2026,-,-
500034,Bajaj Finance Ltd,BAJFINANCE,16 Jun 2025,Bonus issue 1:1,16 Jun 2025,-,-
500034,Bajaj Finance Ltd,BAJFINANCE,16 Jun 2025,Stock  Split From Rs.10/- to Rs.2/-,16 Jun 2025,-,-
999999,Unknown Ltd,UNKNOWN,30 Dec 2026,Interim Dividend - Rs. - 5.0000,30 Dec 2026,-,-
"""


def _ensure_bse_registered():
    if BseBhavcopyConnector.provider_name not in set(list_registered_providers()):
        register_connector(BseBhavcopyConnector.provider_name, BseBhavcopyConnector)


def test_bse_date_and_purpose_parsing():
    assert parse_exchange_date("30 Dec 2026") == date(2026, 12, 30)
    assert parse_exchange_date("30  December 2026") == date(2026, 12, 30)
    assert parse_exchange_date("-") is None

    div = parse_corporate_action_purpose("Interim Dividend - Rs. - 3.0000")
    assert len(div) == 1 and div[0].cash_amount == Decimal("3.0000")
    assert parse_corporate_action_purpose("Interim Dividend") == []
    assert parse_corporate_action_purpose("Right Issue of Equity Shares") == []

    split = parse_corporate_action_purpose("Stock Split From Rs.5/- to Re. - 1/-")
    assert (split[0].ratio_numerator, split[0].ratio_denominator) == (Decimal("5"), Decimal("1"))

    bonus = parse_corporate_action_purpose("Bonus issue 1:1")
    assert (bonus[0].ratio_numerator, bonus[0].ratio_denominator) == (Decimal("2"), Decimal("1"))


def test_bhavcopy_sets_and_backfills_exchange_instrument_id(db_session, tmp_path):
    _ensure_bse_registered()
    ingest_bse_bhavcopy_csv(db_session, SAMPLE_BSE_BHAV)
    listing = db_session.query(Listing).filter_by(exchange="BSE", symbol="RELIANCE").one()
    assert listing.exchange_instrument_id == "500325"

    listing.exchange_instrument_id = None
    db_session.commit()

    csv_path = tmp_path / "bse.CSV"
    csv_path.write_text(SAMPLE_BSE_BHAV, encoding="utf-8")
    assert backfill_listing_instrument_ids_from_file(db_session, csv_path, exchange="BSE", allowed_instrument_types=("STK",)) == 1
    db_session.refresh(listing)
    assert listing.exchange_instrument_id == "500325"
    assert backfill_listing_instrument_ids_from_file(db_session, csv_path, exchange="BSE", allowed_instrument_types=("STK",)) == 0


def test_bse_ingest_same_day_rows_and_cross_exchange_factor(db_session):
    ioc = resolve_or_create_listing(db_session, isin="INE242A01010", exchange="BSE", symbol="IOC", exchange_instrument_id="530965")
    baj_bse = resolve_or_create_listing(db_session, isin="INE296A01024", exchange="BSE", symbol="BAJFINANCE", exchange_instrument_id="500034")
    resolve_or_create_listing(db_session, isin="INE296A01024", exchange="NSE", symbol="BAJFINANCE")

    first = ingest_bse_corporate_actions_csv(db_session, SAMPLE_BSE_CA)
    assert (first.rows_parsed, first.rows_ignored, first.rows_unresolved) == (6, 1, 1)
    assert first.unresolved_symbols == ("999999",)
    assert (first.rows_ingested, first.actions_created, first.actions_superseded) == (4, 4, 0)

    ioc_divs = list_active_corporate_actions(db_session, ioc.security_id)
    assert sorted(d.cash_amount for d in ioc_divs) == [Decimal("10"), Decimal("12")]

    second = ingest_bse_corporate_actions_csv(db_session, SAMPLE_BSE_CA)
    assert (second.rows_skipped_duplicate, second.rows_unresolved, second.actions_created) == (4, 1, 0)
    assert db_session.query(IngestionRun).count() == 1

    nse_dup = "SYMBOL,SERIES,PURPOSE,EX-DATE\nBAJFINANCE,EQ,Bonus 1:1/Face Value Split - From Rs 10/- Per Share To Rs 2/- Per Share,16-Jun-2025\n"
    ingest_nse_corporate_actions_csv(db_session, nse_dup)
    all_baj = list_active_corporate_actions(db_session, baj_bse.security_id)
    assert compute_price_adjustment_factor(all_baj, date(2025, 6, 15)) == Decimal("0.1")


def test_bse_revision_supersedes_and_cli_runs(db_session, tmp_path, monkeypatch, capsys):
    lst = resolve_or_create_listing(db_session, isin="INE242A01010", exchange="BSE", symbol="IOC", exchange_instrument_id="530965")
    v1 = "Security Code,Ex Date,Purpose\n530965,30 Dec 2026,Interim Dividend - Rs. - 6.0000\n"
    v2 = "Security Code,Ex Date,Purpose\n530965,30 Dec 2026,Interim Dividend - Rs. - 7.5000 (Revised)\n"

    ingest_bse_corporate_actions_csv(db_session, v1)
    rev = ingest_bse_corporate_actions_csv(db_session, v2)
    assert (rev.actions_created, rev.actions_superseded) == (1, 1)
    active = list_active_corporate_actions(db_session, lst.security_id)
    assert len(active) == 1 and active[0].cash_amount == Decimal("7.5")

    csv_path = tmp_path / "bse_ca.csv"
    csv_path.write_text(v2, encoding="utf-8")

    class _NoCloseSession:
        def __init__(self, s):
            self._s = s
        def close(self):
            pass
        def __getattr__(self, name):
            return getattr(self._s, name)

    monkeypatch.setattr(cli_mod, "SessionLocal", lambda: _NoCloseSession(db_session))
    assert cli_mod.main([str(csv_path)]) == 0
    assert "Rows skipped (dup): 1" in capsys.readouterr().out
    assert cli_mod.main([str(tmp_path / "missing.csv")]) == 1