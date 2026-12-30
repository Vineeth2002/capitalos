import csv
import io
from pathlib import Path
from typing import Optional

from app.data.ingestion.corporate_actions import (
    CorporateActionIngestSummary,
    build_ca_record_identifier,
    ingest_prepared_corporate_actions,
)
from app.models.listing import Listing
from app.services.corporate_action_service import parse_corporate_action_purpose, parse_exchange_date

PROVIDER_NAME = "bse_corporate_actions"
CONNECTOR_VERSION = "1.0.0"


def parse_bse_corporate_actions_csv(csv_text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned = {(k.strip().upper() if k else ""): (v.strip() if v is not None else "") for k, v in raw_row.items()}
        if any(cleaned.values()):
            rows.append(cleaned)
    return rows


def _lookup_security_ids(db, codes: set[str], chunk_size: int = 500) -> dict[str, int]:
    mapping: dict[str, int] = {}
    ordered = sorted(codes)
    for i in range(0, len(ordered), chunk_size):
        chunk = ordered[i : i + chunk_size]
        rows = (
            db.query(Listing.exchange_instrument_id, Listing.security_id)
            .filter(Listing.exchange == "BSE", Listing.exchange_instrument_id.in_(chunk))
            .all()
        )
        for code, sec_id in rows:
            if code:
                mapping[code.strip()] = sec_id
    return mapping


def _prepare_row(row: dict[str, str]):
    code = row.get("SECURITY CODE", "").strip()
    purpose = row.get("PURPOSE", "").strip()
    ex_date = parse_exchange_date(row.get("EX DATE") or row.get("EX-DATE"))
    if not code or ex_date is None:
        return None
    actions = parse_corporate_action_purpose(purpose)
    if not actions:
        return None
    return {
        "lookup_key": code,
        "source_symbol": code,
        "purpose": purpose,
        "ex_date": ex_date,
        "record_date": parse_exchange_date(row.get("RECORD DATE")),
        "bc_start_date": parse_exchange_date(row.get("BC START DATE")),
        "bc_end_date": parse_exchange_date(row.get("BC END DATE")),
        "actions": actions,
        "record_id": build_ca_record_identifier("BSE", code, "ALL", ex_date, purpose),
    }


def ingest_bse_corporate_actions_csv(
    db,
    csv_text: str,
    *,
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> CorporateActionIngestSummary:
    rows = parse_bse_corporate_actions_csv(csv_text)
    prepared, ignored = [], 0
    for row in rows:
        item = _prepare_row(row)
        if item is None:
            ignored += 1
        else:
            prepared.append(item)
    return ingest_prepared_corporate_actions(
        db,
        exchange="BSE",
        provider_name=PROVIDER_NAME,
        connector_version=CONNECTOR_VERSION,
        rows_parsed=len(rows),
        prepared=prepared,
        ignored=ignored,
        lookup_security_ids=_lookup_security_ids,
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )


def ingest_bse_corporate_actions_file(
    db,
    file_path: str | Path,
    *,
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> CorporateActionIngestSummary:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Corporate actions file not found: {path}")
    return ingest_bse_corporate_actions_csv(
        db,
        path.read_text(encoding="utf-8-sig"),
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )