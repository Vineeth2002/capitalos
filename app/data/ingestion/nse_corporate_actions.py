import csv
import hashlib
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

from app.core.time_utils import utc_now
from app.models.corporate_action import CorporateAction
from app.models.ingestion_run import IngestionRun
from app.models.listing import Listing
from app.models.source_record import SourceRecord
from app.services.corporate_action_service import (
    ParsedAction,
    list_active_corporate_actions,
    parse_exchange_date,
    parse_nse_purpose,
)

PROVIDER_NAME = "nse_corporate_actions"
CONNECTOR_VERSION = "1.0.0"


@dataclass(frozen=True)
class CorporateActionIngestSummary:
    rows_parsed: int
    rows_skipped_duplicate: int
    rows_ignored: int
    rows_unresolved: int
    rows_ingested: int
    actions_created: int
    actions_superseded: int
    unresolved_symbols: tuple[str, ...] = ()


def build_ca_record_identifier(
    exchange: str, symbol: str, series: str, ex_date: date, purpose: str
) -> str:
    norm_purpose = " ".join(purpose.strip().split()).upper()
    digest = hashlib.sha1(norm_purpose.encode("utf-8")).hexdigest()[:12]
    return f"{exchange.upper()}_CA:{symbol.upper()}:{series.upper()}:{ex_date.isoformat()}:{digest}"


def parse_nse_corporate_actions_csv(
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
) -> list[dict[str, str]]:
    series_set = {s.strip().upper() for s in allowed_series if s.strip()}
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []

    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned = {
            (k.strip().upper() if k else ""): (v.strip() if v is not None else "")
            for k, v in raw_row.items()
        }
        if not any(cleaned.values()):
            continue
        series = cleaned.get("SERIES", "").upper()
        if series_set and series and series not in series_set:
            continue
        rows.append(cleaned)
    return rows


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
                IngestionRun.provider_name == PROVIDER_NAME,
                IngestionRun.status == "completed",
                SourceRecord.record_identifier.in_(chunk),
            )
            .all()
        )
        existing.update(m[0] for m in matches)
    return existing


def _lookup_security_ids(db, symbols: set[str], chunk_size: int = 500) -> dict[str, int]:
    if not symbols:
        return {}
    mapping: dict[str, int] = {}
    ordered = sorted(symbols)
    for i in range(0, len(ordered), chunk_size):
        chunk = ordered[i : i + chunk_size]
        rows = (
            db.query(Listing.symbol, Listing.security_id)
            .filter(Listing.exchange == "NSE", Listing.symbol.in_(chunk))
            .all()
        )
        for sym, sec_id in rows:
            mapping[sym.upper()] = sec_id
    return mapping

def _prepare_row(row: dict[str, str]):
    symbol = row.get("SYMBOL", "").strip().upper()
    series = row.get("SERIES", "EQ").strip().upper() or "EQ"
    purpose = row.get("PURPOSE", "").strip()
    ex_date_raw = row.get("EX-DATE") or row.get("EX DATE") or ""
    ex_date = parse_exchange_date(ex_date_raw)
    if not symbol or ex_date is None:
        return None
    actions = parse_nse_purpose(purpose)
    if not actions:
        return None
    return {
        "symbol": symbol,
        "series": series,
        "purpose": purpose,
        "ex_date": ex_date,
        "record_date": parse_exchange_date(row.get("RECORD DATE")),
        "bc_start_date": parse_exchange_date(row.get("BOOK CLOSURE START DATE")),
        "bc_end_date": parse_exchange_date(row.get("BOOK CLOSURE END DATE")),
        "actions": actions,
        "record_id": build_ca_record_identifier("NSE", symbol, series, ex_date, purpose),
    }


def _finish_run(db, run_id: int, status: str) -> None:
    run = db.get(IngestionRun, run_id)
    run.status = status
    run.completed_at = utc_now()
    db.commit()


def ingest_nse_corporate_actions_csv(
    db,
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> CorporateActionIngestSummary:
    rows = parse_nse_corporate_actions_csv(csv_text, allowed_series=allowed_series)
    if not rows:
        return CorporateActionIngestSummary(0, 0, 0, 0, 0, 0, 0)

    prepared = []
    ignored = 0
    for row in rows:
        item = _prepare_row(row)
        if item is None:
            ignored += 1
        else:
            prepared.append(item)

    if not prepared:
        return CorporateActionIngestSummary(len(rows), 0, ignored, 0, 0, 0, 0)

    existing_ids = (
        _find_existing_identifiers(db, [p["record_id"] for p in prepared])
        if skip_duplicates
        else set()
    )
    security_map = _lookup_security_ids(db, {p["symbol"] for p in prepared})

    seen_in_batch: set[str] = set()
    to_ingest = []
    skipped_dup = 0
    unresolved = 0
    unresolved_syms: set[str] = set()

    for item in prepared:
        rid = item["record_id"]
        if skip_duplicates and (rid in existing_ids or rid in seen_in_batch):
            skipped_dup += 1
            continue
        sec_id = security_map.get(item["symbol"])
        if sec_id is None:
            unresolved += 1
            unresolved_syms.add(item["symbol"])
            continue
        seen_in_batch.add(rid)
        item["security_id"] = sec_id
        to_ingest.append(item)

    if not to_ingest:
        return CorporateActionIngestSummary(
            len(rows), skipped_dup, ignored, unresolved, 0, 0, 0, tuple(sorted(unresolved_syms))
        )

    run = IngestionRun(
        provider_name=PROVIDER_NAME,
        connector_version=CONNECTOR_VERSION,
        status="running",
        started_at=utc_now(),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    run_id = run.id

    actions_created = 0
    actions_superseded = 0
    already_superseded_ids: set[int] = set()

    try:
        for item in to_ingest:
            prior_active = list_active_corporate_actions(db, item["security_id"], exchange="NSE")
            prior_by_type: dict[str, list[CorporateAction]] = defaultdict(list)
            for ca in prior_active:
                if ca.ex_date == item["ex_date"] and ca.id not in already_superseded_ids:
                    prior_by_type[ca.action_type].append(ca)

            src_rec = SourceRecord(ingestion_run_id=run_id, record_identifier=item["record_id"])
            db.add(src_rec)
            db.flush()

            parsed_list: list[ParsedAction] = item["actions"]
            for pa in parsed_list:
                supersedes_id = None
                supersession_reason = None
                candidates = prior_by_type.get(pa.action_type, [])
                if len(candidates) == 1 and candidates[0].id not in already_superseded_ids:
                    supersedes_id = candidates[0].id
                    supersession_reason = "Revised exchange filing"
                    already_superseded_ids.add(supersedes_id)
                    actions_superseded += 1

                db.add(
                    CorporateAction(
                        security_id=item["security_id"],
                        exchange="NSE",
                        source_symbol=item["symbol"],
                        action_type=pa.action_type,
                        ex_date=item["ex_date"],
                        record_date=item["record_date"],
                        bc_start_date=item["bc_start_date"],
                        bc_end_date=item["bc_end_date"],
                        ratio_numerator=pa.ratio_numerator,
                        ratio_denominator=pa.ratio_denominator,
                        cash_amount=pa.cash_amount,
                        currency=pa.currency,
                        purpose_raw=pa.purpose_raw,
                        source_id=source_id,
                        source_record_id=src_rec.id,
                        supersedes_id=supersedes_id,
                        supersession_reason=supersession_reason,
                    )
                )
                actions_created += 1

        db.commit()
    except Exception:
        db.rollback()
        _finish_run(db, run_id, "failed")
        raise

    _finish_run(db, run_id, "completed")
    return CorporateActionIngestSummary(
        len(rows),
        skipped_dup,
        ignored,
        unresolved,
        len(to_ingest),
        actions_created,
        actions_superseded,
        tuple(sorted(unresolved_syms)),
    )


def ingest_nse_corporate_actions_file(
    db,
    file_path: str | Path,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> CorporateActionIngestSummary:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Corporate actions file not found: {path}")
    return ingest_nse_corporate_actions_csv(
        db,
        path.read_text(encoding="utf-8-sig"),
        allowed_series=allowed_series,
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )
