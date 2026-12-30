import csv
import io
import time
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.data.connectors.bse_bhavcopy import BseBhavcopyConnector
from app.data.connectors.nse_bhavcopy import NseBhavcopyConnector
from app.data.ingestion.service import IngestionValidationError
from app.data.ingestion.udiff_bhavcopy import (
    BhavcopyIngestSummary,
    ingest_udiff_bhavcopy_csv,
)

REQUIRED_HEADERS = {"TradDt", "ISIN", "ClsPric"}
DEFAULT_UA = "Mozilla/5.0"

HttpGet = Callable[[str, dict[str, str], float], tuple[int, str, bytes]]


@dataclass(frozen=True)
class ExchangeFetchResult:
    exchange: str
    target_date: date
    status: str
    message: str
    summary: Optional[BhavcopyIngestSummary] = None
    saved_path: Optional[Path] = None
    made_request: bool = False


def build_bhavcopy_url(exchange: str, target_date: date) -> tuple[str, dict[str, str], str]:
    ex = exchange.strip().upper()
    stamp = target_date.strftime("%Y%m%d")
    if ex == "NSE":
        name = f"BhavCopy_NSE_CM_0_0_0_{stamp}_F_0000.csv.zip"
        return (f"https://nsearchives.nseindia.com/content/cm/{name}", {"User-Agent": DEFAULT_UA}, name)
    if ex == "BSE":
        name = f"BhavCopy_BSE_CM_0_0_0_{stamp}_F_0000.CSV"
        headers = {"User-Agent": DEFAULT_UA, "Referer": "https://www.bseindia.com/"}
        return (f"https://www.bseindia.com/download/BhavCopy/Equity/{name}", headers, name)
    raise ValueError(f"Unsupported exchange: {exchange!r} (expected NSE or BSE)")


def iter_dates(start_date: date, end_date: date) -> Iterable[date]:
    if end_date < start_date:
        raise ValueError(f"end_date ({end_date}) cannot be before start_date ({start_date})")
    cur = start_date
    while cur <= end_date:
        yield cur
        cur += timedelta(days=1)


def default_http_get(url: str, headers: dict[str, str], timeout: float = 30.0) -> tuple[int, str, bytes]:
    req = Request(url, headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return (resp.status, resp.headers.get("Content-Type", ""), resp.read())
    except HTTPError as exc:
        ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
        return (exc.code, ctype, b"")


def _is_html_payload(content_type: str, payload: bytes) -> bool:
    if "html" in (content_type or "").lower():
        return True
    head = payload.lstrip()[:64].lower()
    return head.startswith((b"<!doctype", b"<html", b"<head", b"<body", b"<script", b"<xml", b"<?xml"))


def _extract_csv_text(payload: bytes, is_zip: bool, label: str) -> str:
    if not is_zip:
        return payload.decode("utf-8-sig")
    with zipfile.ZipFile(io.BytesIO(payload), "r") as zf:
        csv_names = [
            n for n in zf.namelist()
            if n.lower().endswith(".csv") and not n.startswith("__MACOSX/")
        ]
        if len(csv_names) != 1:
            raise ValueError(f"Expected 1 CSV inside {label}, found {len(csv_names)}")
        return zf.read(csv_names[0]).decode("utf-8-sig")


def _inspect_trade_date(csv_text: str) -> Optional[date]:
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    headers = {h.strip() for h in (reader.fieldnames or []) if h}
    if not REQUIRED_HEADERS.issubset(headers):
        raise ValueError("Missing required UDiFF headers (TradDt, ISIN, ClsPric)")
    for raw_row in reader:
        cleaned = {(k.strip() if k else ""): (v.strip() if v else "") for k, v in raw_row.items()}
        raw_dt = cleaned.get("TradDt", "")
        if raw_dt:
            return date.fromisoformat(raw_dt)
    return None

def fetch_and_ingest_bhavcopy(
    db,
    exchange: str,
    target_date: date,
    *,
    cache_dir: Optional[str | Path] = None,
    skip_duplicates: bool = True,
    skip_weekends: bool = True,
    strict_date: bool = True,
    timeout: float = 30.0,
    source_id: Optional[int] = None,
    http_get: Optional[HttpGet] = None,
) -> ExchangeFetchResult:
    ex = exchange.strip().upper()
    if skip_weekends and target_date.weekday() >= 5:
        return ExchangeFetchResult(ex, target_date, "skipped_weekend", "Weekend")

    url, headers, filename = build_bhavcopy_url(ex, target_date)
    is_zip = filename.lower().endswith(".zip")
    cache_path = (Path(cache_dir) / filename) if cache_dir is not None else None
    made_request = False
    saved_path: Optional[Path] = None

    if cache_path is not None and cache_path.is_file():
        payload = cache_path.read_bytes()
        saved_path = cache_path
    else:
        getter = http_get or default_http_get
        made_request = True
        try:
            status_code, content_type, payload = getter(url, headers, timeout)
        except (URLError, TimeoutError, OSError) as exc:
            return ExchangeFetchResult(ex, target_date, "error", f"Network error: {exc}", made_request=True)

        if status_code == 404:
            return ExchangeFetchResult(ex, target_date, "not_available", "HTTP 404 (holiday or unavailable)", made_request=True)
        if status_code != 200:
            return ExchangeFetchResult(ex, target_date, "error", f"HTTP {status_code}", made_request=True)
        if not payload.strip() or _is_html_payload(content_type, payload):
            return ExchangeFetchResult(ex, target_date, "not_available", "HTML/empty response (likely holiday)", made_request=True)

    try:
        csv_text = _extract_csv_text(payload, is_zip, filename)
        file_date = _inspect_trade_date(csv_text)
    except (ValueError, zipfile.BadZipFile) as exc:
        return ExchangeFetchResult(ex, target_date, "error", f"Invalid file: {exc}", made_request=made_request)

    if strict_date and file_date is not None and file_date != target_date:
        msg = f"Stale file (TradDt={file_date.isoformat()}, expected {target_date.isoformat()})"
        return ExchangeFetchResult(ex, target_date, "stale_date", msg, made_request=made_request)

    if cache_path is not None and made_request:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(payload)
        saved_path = cache_path

    ingest_kwargs = (
        {"exchange": "NSE", "provider_name": NseBhavcopyConnector.provider_name, "allowed_series": ("EQ",)}
        if ex == "NSE"
        else {"exchange": "BSE", "provider_name": BseBhavcopyConnector.provider_name, "allowed_instrument_types": ("STK",), "require_isin": True}
    )

    try:
        _, summary = ingest_udiff_bhavcopy_csv(
            db, csv_text, source_id=source_id, skip_duplicates=skip_duplicates, **ingest_kwargs
        )
    except (ValueError, IngestionValidationError) as exc:
        return ExchangeFetchResult(ex, target_date, "error", f"Ingestion failed: {exc}", saved_path=saved_path, made_request=made_request)

    if summary.rows_parsed == 0:
        return ExchangeFetchResult(ex, target_date, "skipped_empty", "0 matching rows", summary, saved_path, made_request)
    if summary.rows_ingested == 0 and summary.rows_skipped > 0:
        msg = f"{summary.rows_skipped} skipped (already ingested)"
        return ExchangeFetchResult(ex, target_date, "skipped_duplicate", msg, summary, saved_path, made_request)

    msg = f"{summary.rows_ingested} rows ingested, {summary.rows_skipped} skipped, {summary.facts_created} facts"
    return ExchangeFetchResult(ex, target_date, "ingested", msg, summary, saved_path, made_request)


def fetch_bhavcopy_range(
    db,
    *,
    exchanges: Iterable[str],
    start_date: date,
    end_date: date,
    cache_dir: Optional[str | Path] = None,
    skip_duplicates: bool = True,
    skip_weekends: bool = True,
    strict_date: bool = True,
    delay_seconds: float = 1.5,
    timeout: float = 30.0,
    source_id: Optional[int] = None,
    http_get: Optional[HttpGet] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    on_result: Optional[Callable[[ExchangeFetchResult], None]] = None,
) -> list[ExchangeFetchResult]:
    results: list[ExchangeFetchResult] = []
    need_delay = False

    for target_date in iter_dates(start_date, end_date):
        for exchange in exchanges:
            ex = exchange.strip().upper()
            if skip_weekends and target_date.weekday() >= 5:
                res = ExchangeFetchResult(ex, target_date, "skipped_weekend", "Weekend")
            else:
                if need_delay and delay_seconds > 0:
                    _, _, fname = build_bhavcopy_url(ex, target_date)
                    is_cached = cache_dir is not None and (Path(cache_dir) / fname).is_file()
                    if not is_cached:
                        sleep_fn(delay_seconds)
                res = fetch_and_ingest_bhavcopy(
                    db, ex, target_date, cache_dir=cache_dir, skip_duplicates=skip_duplicates,
                    skip_weekends=False, strict_date=strict_date, timeout=timeout,
                    source_id=source_id, http_get=http_get,
                )
                if res.made_request:
                    need_delay = True
            results.append(res)
            if on_result is not None:
                on_result(res)
    return results
