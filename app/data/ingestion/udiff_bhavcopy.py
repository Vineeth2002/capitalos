import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

import app.data.connectors  # noqa: F401 - ensures built-in connectors are registered
from app.data.connectors.udiff_bhavcopy import build_udiff_record_identifier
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
    """Read a UDiFF Bhavcopy from a .csv file or a .zip archive containing one .csv."""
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
                raise ValueError(f"Expected exactly 1 CSV inside {path.name}, found {len(csv_names)}")
            return zf.read(csv_names[0]).decode("utf-8-sig")

    return path.read_text(encoding="utf-8-sig")


def parse_udiff_bhavcopy_csv(
    csv_text: str,
    *,
    allowed_series: Optional[Iterable[str]] = None,
    allowed_instrument_types: Optional[Iterable[str]] = None,
    require_isin: bool = False,
) -> list[dict[str, str]]:
    series_set = {s.strip().upper() for s in allowed_series if s.strip()} if allowed_series else set()
    type_set = {t.strip().upper() for t in allowed_instrument_types if t.strip()} if allowed_instrument_types else set()
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []

    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned = {(k.strip() if k else ""): (v.strip() if v is not None else "") for k, v in raw_row.items()}
        if not any(cleaned.values()):
            continue
        if type_set and cleaned.get("FinInstrmTp", "").upper() not in type_set:
            continue
        if series_set and cleaned.get("SctySrs", "").upper() not in series_set:
            continue
        if require_isin and not cleaned.get("ISIN", ""):
            continue
        rows.append(cleaned)
    return rows


def _row_record_identifier(exchange: str, row: dict[str, str], symbol_field: str = "TckrSymb") -> Optional[str]:
    isin = row.get("ISIN", "").strip()
    symbol = row.get(symbol_field, "").strip()
    trad_dt_raw = row.get("TradDt", "").strip()
    if not isin or not symbol or not trad_dt_raw:
        return None
    try:
        trad_dt = date.fromisoformat(trad_dt_raw)
    except ValueError:
        return None
    return build_udiff_record_identifier(exchange, isin, symbol, trad_dt)


def _find_existing_identifiers(db, provider_name: str, identifiers: list[str], chunk_size: int = 500) -> set[str]:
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
                IngestionRun.provider_name == provider_name,
                IngestionRun.status == "completed",
                SourceRecord.record_identifier.in_(chunk),
            )
            .all()
        )
        existing.update(m[0] for m in matches)
    return existing


def ingest_udiff_bhavcopy_csv(
    db,
    csv_text: str,
    *,
    exchange: str,
    provider_name: str,
    allowed_series: Optional[Iterable[str]] = None,
    allowed_instrument_types: Optional[Iterable[str]] = None,
    require_isin: bool = False,
    symbol_field: str = "TckrSymb",
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> tuple[list, BhavcopyIngestSummary]:
    rows = parse_udiff_bhavcopy_csv(
        csv_text,
        allowed_series=allowed_series,
        allowed_instrument_types=allowed_instrument_types,
        require_isin=require_isin,
    )
    if not rows:
        return [], BhavcopyIngestSummary(0, 0, 0, 0)

    row_ids = [_row_record_identifier(exchange, row, symbol_field) for row in rows]
    existing_ids = (
        _find_existing_identifiers(db, provider_name, [rid for rid in row_ids if rid is not None])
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
            exchange=exchange,
            symbol=row.get(symbol_field, ""),
            company_name=row.get("FinInstrmNm") or None,
            exchange_instrument_id=row.get("FinInstrmId") or None,
            commit=False,
        )
        record = dict(row)
        record["listing_id"] = listing.id
        if source_id is not None:
            record["source_id"] = source_id
        resolved_records.append(record)

    db.commit()
    created = ingest_from_provider(db, provider_name, resolved_records)
    return created, BhavcopyIngestSummary(len(rows), skipped, len(to_ingest), len(created))


def ingest_udiff_bhavcopy_file(db, file_path: str | Path, **kwargs) -> BhavcopyIngestSummary:
    csv_text = read_bhavcopy_csv_text(file_path)
    _, summary = ingest_udiff_bhavcopy_csv(db, csv_text, **kwargs)
    return summary


def backfill_listing_instrument_ids_from_file(
    db,
    file_path: str | Path,
    *,
    exchange: str,
    allowed_series: Optional[Iterable[str]] = None,
    allowed_instrument_types: Optional[Iterable[str]] = None,
    require_isin: bool = False,
    symbol_field: str = "TckrSymb",
) -> int:
    """Populate NULL Listing.exchange_instrument_id values from a UDiFF Bhavcopy file."""
    from app.models.listing import Listing
    from app.models.security import Security

    rows = parse_udiff_bhavcopy_csv(
        read_bhavcopy_csv_text(file_path),
        allowed_series=allowed_series,
        allowed_instrument_types=allowed_instrument_types,
        require_isin=require_isin,
    )
    mapping: dict[tuple[str, str], str] = {}
    for row in rows:
        isin = row.get("ISIN", "").strip().upper()
        sym = row.get(symbol_field, "").strip().upper()
        inst_id = row.get("FinInstrmId", "").strip()
        if isin and sym and inst_id:
            mapping[(isin, sym)] = inst_id
    if not mapping:
        return 0

    missing = (
        db.query(Listing, Security.identifier)
        .join(Security, Listing.security_id == Security.id)
        .filter(
            Listing.exchange == exchange.strip().upper(),
            Listing.exchange_instrument_id.is_(None),
            Security.identifier_type == "ISIN",
        )
        .all()
    )
    updated = 0
    for listing, isin in missing:
        inst_id = mapping.get(((isin or "").upper(), listing.symbol.upper()))
        if inst_id:
            listing.exchange_instrument_id = inst_id
            updated += 1
    if updated:
        db.commit()
    return updated
