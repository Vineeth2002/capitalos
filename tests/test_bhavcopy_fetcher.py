import io
import zipfile
from datetime import date

import pytest

from app.cli import fetch_bhavcopy as cli_mod
from app.data.connectors.bse_bhavcopy import BseBhavcopyConnector
from app.data.connectors.nse_bhavcopy import NseBhavcopyConnector
from app.data.connectors.registry import list_registered_providers, register_connector
from app.data.ingestion.bhavcopy_fetcher import fetch_and_ingest_bhavcopy, fetch_bhavcopy_range
from app.models.financial_fact import FinancialFact
from app.models.listing import Listing
from app.models.security import Security

HEADER = "TradDt,ISIN,TckrSymb,SctySrs,FinInstrmTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"


def _csv(trad_dt: str, series: str = "EQ", close: str = "1200.00") -> str:
    return HEADER + f"{trad_dt},INE002A01018,RELIANCE,{series},STK,RELIANCE,{close},{close},{close},{close},1000\n"


def _zip_bytes(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, text)
    return buf.getvalue()


def _ensure_registered():
    registered = set(list_registered_providers())
    for cls in (NseBhavcopyConnector, BseBhavcopyConnector):
        if cls.provider_name not in registered:
            register_connector(cls.provider_name, cls)


def test_fetch_nse_and_bse_uses_cache_on_rerun(db_session, tmp_path):
    _ensure_registered()
    calls = []

    def fake_get(url, headers, timeout):
        calls.append(url)
        if "nseindia" in url:
            return (200, "application/zip", _zip_bytes("nse.csv", _csv("2026-12-29", "EQ", "1210.00")))
        return (200, "text/csv", _csv("2026-12-29", "A", "1211.00").encode("utf-8"))

    first = fetch_bhavcopy_range(
        db_session, exchanges=("NSE", "BSE"), start_date=date(2026, 12, 29),
        end_date=date(2026, 12, 29), cache_dir=tmp_path, delay_seconds=0, http_get=fake_get,
    )
    assert [r.status for r in first] == ["ingested", "ingested"]
    assert len(calls) == 2
    assert db_session.query(Security).count() == 1
    assert db_session.query(Listing).count() == 2
    assert db_session.query(FinancialFact).count() == 10

    second = fetch_bhavcopy_range(
        db_session, exchanges=("NSE", "BSE"), start_date=date(2026, 12, 29),
        end_date=date(2026, 12, 29), cache_dir=tmp_path, delay_seconds=0, http_get=fake_get,
    )
    assert [r.status for r in second] == ["skipped_duplicate", "skipped_duplicate"]
    assert len(calls) == 2  # served from cache


def test_fetch_skips_weekends_404_and_bse_html_holiday(db_session, tmp_path):
    _ensure_registered()
    calls = []

    def fake_get(url, headers, timeout):
        calls.append(url)
        if "nseindia" in url:
            return (404, "text/html", b"")
        return (200, "text/html", b"<!DOCTYPE html><html><body>Not Found</body></html>")

    results = fetch_bhavcopy_range(
        db_session, exchanges=("NSE", "BSE"), start_date=date(2026, 12, 25),
        end_date=date(2026, 12, 27), cache_dir=tmp_path, delay_seconds=0, http_get=fake_get,
    )
    statuses = {(r.target_date.isoformat(), r.exchange): r.status for r in results}
    assert statuses[("2026-12-25", "NSE")] == "not_available"
    assert statuses[("2026-12-25", "BSE")] == "not_available"
    assert statuses[("2026-12-26", "NSE")] == "skipped_weekend"
    assert statuses[("2026-12-27", "BSE")] == "skipped_weekend"
    assert len(calls) == 2
    assert list(tmp_path.iterdir()) == []


def test_fetch_rejects_stale_trade_date(db_session, tmp_path):
    _ensure_registered()
    stale_zip = _zip_bytes("nse.csv", _csv("2026-12-24", "EQ"))
    res = fetch_and_ingest_bhavcopy(
        db_session, "NSE", date(2026, 12, 25), cache_dir=tmp_path,
        http_get=lambda u, h, t: (200, "application/zip", stale_zip),
    )
    assert res.status == "stale_date"
    assert db_session.query(FinancialFact).count() == 0
    assert list(tmp_path.iterdir()) == []


def test_delay_only_between_network_calls_and_cli_exit_code(db_session, tmp_path, monkeypatch, capsys):
    _ensure_registered()
    sleeps = []

    def fake_get(url, headers, timeout):
        if "20261224" in url:
            return (200, "text/csv", _csv("2026-12-24", "A").encode("utf-8"))
        return (500, "text/plain", b"err")

    results = fetch_bhavcopy_range(
        db_session, exchanges=("BSE",), start_date=date(2026, 12, 24),
        end_date=date(2026, 12, 28), cache_dir=tmp_path, delay_seconds=2.0,
        http_get=fake_get, sleep_fn=sleeps.append,
    )
    # Network calls on Thu 24, Fri 25, Mon 28 -> 2 sleeps (between 24->25 and 25->28)
    assert sleeps == [2.0, 2.0]
    assert any(r.status == "error" for r in results)

    class _NoCloseSession:
        def __init__(self, s):
            self._s = s
        def close(self):
            pass
        def __getattr__(self, name):
            return getattr(self._s, name)

    monkeypatch.setattr(cli_mod, "SessionLocal", lambda: _NoCloseSession(db_session))
    monkeypatch.setattr("app.data.ingestion.bhavcopy_fetcher.default_http_get", fake_get)
    assert cli_mod.main(["--exchange", "bse", "--date", "2026-12-24", "--cache-dir", str(tmp_path), "--delay", "0"]) == 0
    assert "skipped_duplicate (cache)" in capsys.readouterr().out
    assert cli_mod.main(["--exchange", "bse", "--date", "2026-12-25", "--delay", "0"]) == 1

    with pytest.raises(SystemExit):
        cli_mod.main(["--from", "2026-12-28", "--to", "2026-12-24"])