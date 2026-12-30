import csv
import io
from typing import Iterable, Optional

import app.data.connectors  # noqa: F401 - ensures built-in connectors are registered
from app.data.ingestion.service import ingest_from_provider
from app.services.security_service import resolve_or_create_listing


def parse_nse_bhavcopy_csv(
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
) -> list[dict[str, str]]:
    """Parse NSE UDiFF Bhavcopy CSV text, keeping only rows in allowed_series."""
    series_set = {s.strip().upper() for s in allowed_series}
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []

    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned = {
            (k.strip() if k else ""): (v.strip() if v is not None else "")
            for k, v in raw_row.items()
        }
        if not any(cleaned.values()):
            continue
        series = cleaned.get("SctySrs", "").upper()
        if series_set and series not in series_set:
            continue
        rows.append(cleaned)
    return rows


def ingest_nse_bhavcopy_csv(
    db,
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
):
    """
    Resolve NSE Bhavcopy rows into CapitalOS listings (anchored by ISIN) and
    ingest OHLCV facts through ingest_from_provider('nse_bhavcopy', ...).
    """
    rows = parse_nse_bhavcopy_csv(csv_text, allowed_series=allowed_series)
    resolved_records = []

    for row in rows:
        listing = resolve_or_create_listing(
            db,
            isin=row.get("ISIN", ""),
            exchange="NSE",
            symbol=row.get("TckrSymb", ""),
            company_name=row.get("FinInstrmNm") or None,
            commit=False,
        )
        record = dict(row)
        record["listing_id"] = listing.id
        if source_id is not None:
            record["source_id"] = source_id
        resolved_records.append(record)

    db.commit()
    return ingest_from_provider(db, "nse_bhavcopy", resolved_records)