import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Callable, Optional

from app.core.time_utils import utc_now
from app.models.corporate_action import CorporateAction
from app.models.ingestion_run import IngestionRun
from app.models.source_record import SourceRecord
from app.services.corporate_action_service import ParsedAction, list_active_corporate_actions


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
    exchange: str, identifier: str, series: str, ex_date: date, purpose: str
) -> str:
    norm_purpose = " ".join(purpose.strip().split()).upper()
    digest = hashlib.sha1(norm_purpose.encode("utf-8")).hexdigest()[:12]
    return f"{exchange.upper()}_CA:{identifier.upper()}:{series.upper()}:{ex_date.isoformat()}:{digest}"


def _find_existing_identifiers(
    db, provider_name: str, identifiers: list[str], chunk_size: int = 500
) -> set[str]:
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


def _finish_run(db, run_id: int, status: str) -> None:
    run = db.get(IngestionRun, run_id)
    run.status = status
    run.completed_at = utc_now()
    db.commit()


def ingest_prepared_corporate_actions(
    db,
    *,
    exchange: str,
    provider_name: str,
    connector_version: str,
    rows_parsed: int,
    prepared: list[dict],
    ignored: int,
    lookup_security_ids: Callable[[object, set[str]], dict[str, int]],
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> CorporateActionIngestSummary:
    if not prepared:
        return CorporateActionIngestSummary(rows_parsed, 0, ignored, 0, 0, 0, 0)

    clean_exchange = exchange.strip().upper()
    existing_ids = (
        _find_existing_identifiers(db, provider_name, [p["record_id"] for p in prepared])
        if skip_duplicates
        else set()
    )
    security_map = lookup_security_ids(db, {p["lookup_key"] for p in prepared})

    seen_in_batch: set[str] = set()
    to_ingest = []
    skipped_dup = 0
    unresolved = 0
    unresolved_keys: set[str] = set()

    for item in prepared:
        rid = item["record_id"]
        if skip_duplicates and (rid in existing_ids or rid in seen_in_batch):
            skipped_dup += 1
            continue
        sec_id = security_map.get(item["lookup_key"])
        if sec_id is None:
            unresolved += 1
            unresolved_keys.add(item["lookup_key"])
            continue
        seen_in_batch.add(rid)
        copy = dict(item)
        copy["security_id"] = sec_id
        to_ingest.append(copy)

    if not to_ingest:
        return CorporateActionIngestSummary(
            rows_parsed, skipped_dup, ignored, unresolved, 0, 0, 0, tuple(sorted(unresolved_keys))
        )

    # Snapshot prior active actions before inserting so sibling rows in the same
    # run (e.g., separate final + special dividend rows) never supersede each other.
    prior_by_key: dict[tuple[int, date, str], list[CorporateAction]] = defaultdict(list)
    for sec_id in {item["security_id"] for item in to_ingest}:
        for ca in list_active_corporate_actions(db, sec_id, exchange=clean_exchange):
            prior_by_key[(sec_id, ca.ex_date, ca.action_type)].append(ca)

    incoming_counts: dict[tuple[int, date, str], int] = defaultdict(int)
    for item in to_ingest:
        for pa in item["actions"]:
            incoming_counts[(item["security_id"], item["ex_date"], pa.action_type)] += 1

    run = IngestionRun(
        provider_name=provider_name,
        connector_version=connector_version,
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
            src_rec = SourceRecord(ingestion_run_id=run_id, record_identifier=item["record_id"])
            db.add(src_rec)
            db.flush()

            parsed_list: list[ParsedAction] = item["actions"]
            for pa in parsed_list:
                key = (item["security_id"], item["ex_date"], pa.action_type)
                candidates = prior_by_key.get(key, [])
                supersedes_id = None
                supersession_reason = None
                if (
                    len(candidates) == 1
                    and incoming_counts[key] == 1
                    and candidates[0].id not in already_superseded_ids
                ):
                    supersedes_id = candidates[0].id
                    supersession_reason = "Revised exchange filing"
                    already_superseded_ids.add(supersedes_id)
                    actions_superseded += 1

                db.add(
                    CorporateAction(
                        security_id=item["security_id"],
                        exchange=clean_exchange,
                        source_symbol=item["source_symbol"],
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
                        published_at=item.get("published_at") or utc_now(),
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
        rows_parsed,
        skipped_dup,
        ignored,
        unresolved,
        len(to_ingest),
        actions_created,
        actions_superseded,
        tuple(sorted(unresolved_keys)),
    )