from datetime import date
from decimal import Decimal

from app.cli import ingest_nse_corporate_actions as cli_mod
from app.data.ingestion.nse_corporate_actions import ingest_nse_corporate_actions_csv
from app.models.corporate_action import CorporateAction
from app.models.ingestion_run import IngestionRun
from app.services.corporate_action_service import (
    compute_price_adjustment_factor,
    list_active_corporate_actions,
    parse_exchange_date,
    parse_nse_purpose,
)
from app.services.security_service import resolve_or_create_listing

SAMPLE_CSV = """\
SYMBOL,COMPANY NAME,SERIES,PURPOSE,FACE VALUE,EX-DATE,RECORD DATE,BOOK CLOSURE START DATE,BOOK CLOSURE END DATE
PERSISTENT,Persistent Systems Ltd,EQ,Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share,5,28-Mar-2024,01-Apr-2024,-,-
PERSISTENT,Persistent Systems Ltd,EQ,Annual General Meeting/Dividend - Rs 12 Per Share/ Special Dividend - Rs 10 Per Share,5,11-Jul-2023,-,12-Jul-2023,18-Jul-2023
PERSISTENT,Persistent Systems Ltd,EQ,Annual General Meeting,5,16-Jul-2020,-,18-Jul-2020,24-Jul-2020
BAJFINANCE,Bajaj Finance Ltd,EQ,Bonus 1:1/Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share,2,16-Jun-2025,16-Jun-2025,-,-
UNKNOWNCO,Unknown Corp,EQ,Bonus 2:5,10,02-Nov-2026,02-Nov-2026,-,-
"""


def test_parse_purpose_and_dates():
    assert parse_exchange_date("27-Jul-2026") == date(2026, 7, 27)
    assert parse_exchange_date("-") is None

    re_div = parse_nse_purpose("INTERIM DIVIDEND - RE 1 PER SHARE")
    assert len(re_div) == 1
    assert re_div[0].cash_amount == Decimal("1")

    re_split = parse_nse_purpose("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share")
    assert (re_split[0].ratio_numerator, re_split[0].ratio_denominator) == (Decimal("10"), Decimal("1"))

    bonus = parse_nse_purpose("BONUS 2:5")
    assert (bonus[0].ratio_numerator, bonus[0].ratio_denominator) == (Decimal("7"), Decimal("5"))


def test_ingest_compound_dedupe_unresolved_and_factor(db_session):
    pers = resolve_or_create_listing(db_session, isin="INE262H01021", exchange="NSE", symbol="PERSISTENT")
    baj = resolve_or_create_listing(db_session, isin="INE296A01024", exchange="NSE", symbol="BAJFINANCE")

    first = ingest_nse_corporate_actions_csv(db_session, SAMPLE_CSV)
    assert first.rows_parsed == 5
    assert first.rows_ignored == 1
    assert first.rows_unresolved == 1
    assert first.unresolved_symbols == ("UNKNOWNCO",)
    assert first.rows_ingested == 3
    assert first.actions_created == 5  # 1 split + 2 dividends + 1 bonus + 1 split
    assert first.actions_superseded == 0

    # Re-ingest is a no-op with no extra IngestionRun
    second = ingest_nse_corporate_actions_csv(db_session, SAMPLE_CSV)
    assert second.rows_skipped_duplicate == 3
    assert second.rows_unresolved == 1
    assert second.actions_created == 0
    assert db_session.query(IngestionRun).count() == 1

    # Split 10 -> 5 on 2024-03-28 gives 0.5 factor before ex-date, 1 on/after
    pers_actions = list_active_corporate_actions(db_session, pers.security_id)
    assert compute_price_adjustment_factor(pers_actions, date(2024, 3, 27)) == Decimal("0.5")
    assert compute_price_adjustment_factor(pers_actions, date(2024, 3, 28)) == Decimal("1")

    # Compound Bonus 1:1 (0.5) + Split 10 -> 2 (0.2) = 0.1
    baj_actions = list_active_corporate_actions(db_session, baj.security_id)
    assert compute_price_adjustment_factor(baj_actions, date(2025, 6, 15)) == Decimal("0.1")


def test_revised_filing_supersedes_prior_and_cli_runs(db_session, tmp_path, monkeypatch, capsys):
    lst = resolve_or_create_listing(db_session, isin="INE262H01021", exchange="NSE", symbol="PERSISTENT")
    v1 = "SYMBOL,SERIES,PURPOSE,EX-DATE\nPERSISTENT,EQ,Interim Dividend - Rs 6/- Per Share,02-Feb-2018\n"
    v2 = "SYMBOL,SERIES,PURPOSE,EX-DATE\nPERSISTENT,EQ,Interim Dividend - Rs 7/- Per Share (Purpose Revised),02-Feb-2018\n"

    ingest_nse_corporate_actions_csv(db_session, v1)
    rev = ingest_nse_corporate_actions_csv(db_session, v2)
    assert rev.actions_created == 1
    assert rev.actions_superseded == 1

    all_rows = db_session.query(CorporateAction).order_by(CorporateAction.id).all()
    assert len(all_rows) == 2
    assert all_rows[1].supersedes_id == all_rows[0].id

    active = list_active_corporate_actions(db_session, lst.security_id)
    assert len(active) == 1
    assert active[0].cash_amount == Decimal("7")

    csv_path = tmp_path / "ca.csv"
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