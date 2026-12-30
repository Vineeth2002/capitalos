import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

import app.data.connectors  # noqa: F401 - ensures built-in connectors are registered
from app.data.connectors.nse_bhavcopy import NseBhavcopyConnector, build_record_identifier
from app.data.ingestion.service import ingest_from_provider
from app.models.ingestion_run import IngestionRun
from app.models.source_record import SourceRecord
from app.services.security_service import resolve_or_create_listing


@dataclass(frozen=True)
class BhavcopyIngestSummary:
    rows_parsed: int
    rows_skipped: int
    rows_ingested: int
    facts_created: int


def read_bhavcopy_csv_text(file_path: str | Path) -> str:
    """Read an NSE Bhavcopy from a .csv file or a .zip archive containing one .csv."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Bhavcopy file not found: {path}")

    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path, "r") as zf:
            csv_names = [
                n for n in zf.namelist()
                if n.lower().endswith(".csv") and not n.startswith("__MACOSX/")
            ]
            if len(csv_names) != 1:
                raise ValueError(
                    f"Expected exactly 1 CSV inside {path.name}, found {len(csv_names)}"
                )
            return zf.read(csv_names[0]).decode("utf-8-sig")

    return path.read_text(encoding="utf-8-sig")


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


def _row_record_identifier(row: dict[str, str]) -> Optional[str]:
    isin = row.get("ISIN", "").strip()
    symbol = row.get("TckrSymb", "").strip()
    trad_dt_raw = row.get("TradDt", "").strip()
    if not isin or not symbol or not trad_dt_raw:
        return None
    try:
        trad_dt = date.fromisoformat(trad_dt_raw)
    except ValueError:
        return None
    return build_record_identifier(isin, symbol, trad_dt)


def _find_existing_identifiers(db, identifiers: list[str], chunk_size: int = 500) -> set[str]:
    unique = sorted(set(identifiers))
    if not unique:
        return set()
    existing: set[str] = set()
    for i in range(0, len(unique), chunk_size):
        chunk = unique[i : i + chunk_size]
        matches = (
            db.query(SourceRecord.record_identifier)
            .join(IngestionRun, SourceRecord.ingestion_run_id == IngestionRun.id)
            .filter(
                IngestionRun.provider_name == NseBhavcopyConnector.provider_name,
                IngestionRun.status == "completed",
                SourceRecord.record_identifier.in_(chunk),
            )
            .all()
        )
        existing.update(m[0] for m in matches)
    return existing


def _ingest_csv(
    db,
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> tuple[list, BhavcopyIngestSummary]:
    rows = parse_nse_bhavcopy_csv(csv_text, allowed_series=allowed_series)
    if not rows:
        return [], BhavcopyIngestSummary(0, 0, 0, 0)

    row_ids = [_row_record_identifier(row) for row in rows]
    existing_ids = (
        _find_existing_identifiers(db, [rid for rid in row_ids if rid is not None])
        if skip_duplicates
        else set()
    )

    seen_in_batch: set[str] = set()
    to_ingest: list[dict[str, str]] = []
    skipped = 0
    for row, rid in zip(rows, row_ids):
        if skip_duplicates and rid is not None and (rid in existing_ids or rid in seen_in_batch):
            skipped += 1
            continue
        if rid is not None:
            seen_in_batch.add(rid)
        to_ingest.append(row)

    if not to_ingest:
        return [], BhavcopyIngestSummary(len(rows), skipped, 0, 0)

    resolved_records = []
    for row in to_ingest:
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
    created = ingest_from_provider(db, NseBhavcopyConnector.provider_name, resolved_records)
    return created, BhavcopyIngestSummary(len(rows), skipped, len(to_ingest), len(created))


def ingest_nse_bhavcopy_csv(
    db,
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
):
    """Resolve NSE Bhavcopy rows by ISIN and ingest OHLCV facts via the connector registry."""
    created, _ = _ingest_csv(
        db, csv_text, allowed_series=allowed_series, source_id=source_id, skip_duplicates=skip_duplicates
    )
    return created


def ingest_nse_bhavcopy_file(
    db,
    file_path: str | Path,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> BhavcopyIngestSummary:
    """Read a .csv or .zip NSE Bhavcopy file, ingest new rows, and return a summary."""
    csv_text = read_bhavcopy_csv_text(file_path)
    _, summary = _ingest_csv(
        db, csv_text, allowed_series=allowed_series, source_id=source_id, skip_duplicates=skip_duplicates
    )
    return summary