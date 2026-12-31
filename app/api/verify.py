from datetime import date, datetime
from decimal import Decimal
from typing import Optional

import csv
import io
import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.challenge_output import ChallengeOutput, ChallengeOutputClaim
from app.models.claim import Claim
from app.models.claim_evidence import ClaimEvidence
from app.models.listing import Listing
from app.models.research_case import ResearchCase
from app.services.verification_service import (
    verify_dividend_claim,
    verify_education_lag,
    verify_price_claim,
)

router = APIRouter(prefix="/verify", tags=["verify"])


try:
    from app.db.session import get_db as get_db  # type: ignore[no-redef]
except ImportError:
    def get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()


class PriceVerifyRequest(BaseModel):
    case_title: str = Field(default="Compliance Audit", min_length=1)
    statement: str = Field(..., min_length=1)
    symbol: str = Field(..., min_length=1)
    exchange: Optional[str] = None
    as_of_date: date
    claimed_close: Decimal = Field(..., gt=0)
    tolerance_pct: Decimal = Field(default=Decimal("1.0"), ge=0)
    is_educational: bool = False
    as_of_now: Optional[datetime] = None


class DividendVerifyRequest(BaseModel):
    case_title: str = Field(default="Compliance Audit", min_length=1)
    statement: str = Field(..., min_length=1)
    symbol: str = Field(..., min_length=1)
    exchange: Optional[str] = None
    ex_date: date
    claimed_amount: Decimal = Field(..., ge=0)
    tolerance: Decimal = Field(default=Decimal("0.01"), ge=0)


class EducationLagVerifyRequest(BaseModel):
    case_title: str = Field(default="Compliance Audit", min_length=1)
    statement: str = Field(..., min_length=1)
    reference_date: date
    as_of_now: Optional[datetime] = None
    min_lag_days: int = Field(default=30, ge=0)


class VerificationReceiptResponse(BaseModel):
    case_id: int
    claim_id: int
    verdict: str
    category: str
    challenge_output_id: int
    evidence_ids: list[int]
    summary: str
    created_at: Optional[datetime] = None


class CaseVerificationSummaryResponse(BaseModel):
    case_id: int
    total_receipts: int
    verdict_counts: dict[str, int]
    category_counts: dict[str, int]
    compliance_flag_count: int


class VerificationReceiptDetailResponse(BaseModel):
    challenge_output_id: int
    case_id: int
    claim_ids: list[int]
    evidence_ids: list[int]
    verdict: str
    category: str
    summary: str
    created_at: Optional[datetime] = None


def _get_or_create_case(db: Session, title: str) -> ResearchCase:
    case = db.query(ResearchCase).filter_by(title=title).first()
    if case is not None:
        return case
    case = ResearchCase(title=title, status="active")
    db.add(case)
    db.flush()
    return case


def _create_claim(db: Session, case_id: int, statement: str) -> Claim:
    claim = Claim(
        research_case_id=case_id,
        statement=statement,
        temporal_orientation="retrospective",
        epistemic_role="thesis",
        shape="point_estimate",
        origin="api_verifier",
    )
    db.add(claim)
    db.flush()
    return claim


@router.post("/price", response_model=VerificationReceiptResponse)
def verify_price(payload: PriceVerifyRequest, db: Session = Depends(get_db)):
    try:
        case = _get_or_create_case(db, payload.case_title)
        claim = _create_claim(db, case.id, payload.statement)
        res = verify_price_claim(
            db,
            claim,
            symbol=payload.symbol,
            as_of_date=payload.as_of_date,
            claimed_close=payload.claimed_close,
            exchange=payload.exchange,
            tolerance_pct=payload.tolerance_pct,
            is_educational=payload.is_educational,
            as_of_now=payload.as_of_now,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return VerificationReceiptResponse(
        case_id=case.id,
        claim_id=res.claim_id,
        verdict=res.verdict,
        category=res.category,
        challenge_output_id=res.challenge_output_id,
        evidence_ids=list(res.evidence_ids),
        summary=res.summary,
        created_at=res.created_at,
    )


@router.post("/dividend", response_model=VerificationReceiptResponse)
def verify_dividend(payload: DividendVerifyRequest, db: Session = Depends(get_db)):
    try:
        case = _get_or_create_case(db, payload.case_title)
        claim = _create_claim(db, case.id, payload.statement)
        res = verify_dividend_claim(
            db,
            claim,
            symbol=payload.symbol,
            ex_date=payload.ex_date,
            claimed_amount=payload.claimed_amount,
            exchange=payload.exchange,
            tolerance=payload.tolerance,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return VerificationReceiptResponse(
        case_id=case.id,
        claim_id=res.claim_id,
        verdict=res.verdict,
        category=res.category,
        challenge_output_id=res.challenge_output_id,
        evidence_ids=list(res.evidence_ids),
        summary=res.summary,
        created_at=res.created_at,
    )


@router.post("/education-lag", response_model=VerificationReceiptResponse)
def verify_lag(payload: EducationLagVerifyRequest, db: Session = Depends(get_db)):
    try:
        case = _get_or_create_case(db, payload.case_title)
        claim = _create_claim(db, case.id, payload.statement)
        res = verify_education_lag(
            db,
            claim,
            reference_date=payload.reference_date,
            as_of_now=payload.as_of_now,
            min_lag_days=payload.min_lag_days,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return VerificationReceiptResponse(
        case_id=case.id,
        claim_id=res.claim_id,
        verdict=res.verdict,
        category=res.category,
        challenge_output_id=res.challenge_output_id,
        evidence_ids=list(res.evidence_ids),
        summary=res.summary,
        created_at=res.created_at,
    )


@router.get("/receipts", response_model=list[VerificationReceiptDetailResponse])
def list_verification_receipts(
    case_id: Optional[int] = Query(default=None, ge=1),
    verdict: Optional[str] = Query(default=None, min_length=1),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    q = db.query(ChallengeOutput)
    if case_id is not None:
        q = q.filter(ChallengeOutput.research_case_id == case_id)
    if verdict is not None:
        clean_verdict = verdict.strip().lower()
        q = q.filter(
            (ChallengeOutput.category == clean_verdict)
            | (ChallengeOutput.category.like(f"{clean_verdict}:%"))
        )

    challenges = (
        q.order_by(ChallengeOutput.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    if not challenges:
        return []

    challenge_ids = [c.id for c in challenges]
    claim_links = (
        db.query(ChallengeOutputClaim)
        .filter(ChallengeOutputClaim.challenge_output_id.in_(challenge_ids))
        .order_by(ChallengeOutputClaim.id.asc())
        .all()
    )
    claims_by_challenge: dict[int, list[int]] = {cid: [] for cid in challenge_ids}
    all_claim_ids: list[int] = []
    seen_claims: set[int] = set()
    for link in claim_links:
        claims_by_challenge.setdefault(link.challenge_output_id, []).append(link.claim_id)
        if link.claim_id not in seen_claims:
            seen_claims.add(link.claim_id)
            all_claim_ids.append(link.claim_id)

    evidence_by_claim: dict[int, list[int]] = {}
    if all_claim_ids:
        ev_rows = (
            db.query(ClaimEvidence.claim_id, ClaimEvidence.id)
            .filter(ClaimEvidence.claim_id.in_(all_claim_ids))
            .order_by(ClaimEvidence.id.asc())
            .all()
        )
        for claim_id, ev_id in ev_rows:
            bucket = evidence_by_claim.setdefault(claim_id, [])
            if ev_id not in bucket:
                bucket.append(ev_id)

    receipts: list[VerificationReceiptDetailResponse] = []
    for ch in challenges:
        c_ids = claims_by_challenge.get(ch.id, [])
        ev_ids: list[int] = []
        seen_ev: set[int] = set()
        for cid in c_ids:
            for eid in evidence_by_claim.get(cid, []):
                if eid not in seen_ev:
                    seen_ev.add(eid)
                    ev_ids.append(eid)
        receipt_verdict = ch.category.split(":", 1)[0] if ch.category else "unknown"
        receipts.append(
            VerificationReceiptDetailResponse(
                challenge_output_id=ch.id,
                case_id=ch.research_case_id,
                claim_ids=c_ids,
                evidence_ids=ev_ids,
                verdict=receipt_verdict,
                category=ch.category,
                summary=ch.text,
                created_at=ch.created_at,
            )
        )
    return receipts


@router.get("/receipts/{challenge_output_id}", response_model=VerificationReceiptDetailResponse)
def get_verification_receipt(challenge_output_id: int, db: Session = Depends(get_db)):
    challenge = db.get(ChallengeOutput, challenge_output_id)
    if challenge is None:
        raise HTTPException(status_code=404, detail="Verification receipt not found")

    claim_links = (
        db.query(ChallengeOutputClaim)
        .filter(ChallengeOutputClaim.challenge_output_id == challenge.id)
        .order_by(ChallengeOutputClaim.id.asc())
        .all()
    )
    claim_ids = [link.claim_id for link in claim_links]

    evidence_ids: list[int] = []
    if claim_ids:
        seen_ev: set[int] = set()
        ev_rows = (
            db.query(ClaimEvidence.id)
            .filter(ClaimEvidence.claim_id.in_(claim_ids))
            .order_by(ClaimEvidence.id.asc())
            .all()
        )
        for (ev_id,) in ev_rows:
            if ev_id not in seen_ev:
                seen_ev.add(ev_id)
                evidence_ids.append(ev_id)

    verdict = challenge.category.split(":", 1)[0] if challenge.category else "unknown"
    return VerificationReceiptDetailResponse(
        challenge_output_id=challenge.id,
        case_id=challenge.research_case_id,
        claim_ids=claim_ids,
        evidence_ids=evidence_ids,
        verdict=verdict,
        category=challenge.category,
        summary=challenge.text,
        created_at=challenge.created_at,
    )


@router.get("/cases/{case_id}/summary", response_model=CaseVerificationSummaryResponse)
def get_case_verification_summary(case_id: int, db: Session = Depends(get_db)):
    case = db.get(ResearchCase, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Research case not found")

    challenges = (
        db.query(ChallengeOutput)
        .filter(ChallengeOutput.research_case_id == case_id)
        .order_by(ChallengeOutput.id.asc())
        .all()
    )

    verdict_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}
    for ch in challenges:
        cat = ch.category or "unknown"
        verdict = cat.split(":", 1)[0]
        category_counts[cat] = category_counts.get(cat, 0) + 1
        verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1

    return CaseVerificationSummaryResponse(
        case_id=case_id,
        total_receipts=len(challenges),
        verdict_counts=verdict_counts,
        category_counts=category_counts,
        compliance_flag_count=verdict_counts.get("compliance_flag", 0),
    )


@router.get("/cases/{case_id}/export")
def export_case_verification_bundle(
    case_id: int,
    format: str = Query(default="json", pattern="^(json|csv)$"),
    db: Session = Depends(get_db),
):
    case = db.get(ResearchCase, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Research case not found")

    challenges = (
        db.query(ChallengeOutput)
        .filter(ChallengeOutput.research_case_id == case_id)
        .order_by(ChallengeOutput.id.asc())
        .all()
    )
    challenge_ids = [c.id for c in challenges]

    claim_links = (
        db.query(ChallengeOutputClaim)
        .filter(ChallengeOutputClaim.challenge_output_id.in_(challenge_ids))
        .order_by(ChallengeOutputClaim.id.asc())
        .all()
        if challenge_ids
        else []
    )
    claims_by_challenge: dict[int, list[int]] = {cid: [] for cid in challenge_ids}
    all_claim_ids: list[int] = []
    seen_claims: set[int] = set()
    for link in claim_links:
        claims_by_challenge.setdefault(link.challenge_output_id, []).append(link.claim_id)
        if link.claim_id not in seen_claims:
            seen_claims.add(link.claim_id)
            all_claim_ids.append(link.claim_id)

    evidence_by_claim: dict[int, list[int]] = {}
    if all_claim_ids:
        ev_rows = (
            db.query(ClaimEvidence.claim_id, ClaimEvidence.id)
            .filter(ClaimEvidence.claim_id.in_(all_claim_ids))
            .order_by(ClaimEvidence.id.asc())
            .all()
        )
        for claim_id, ev_id in ev_rows:
            bucket = evidence_by_claim.setdefault(claim_id, [])
            if ev_id not in bucket:
                bucket.append(ev_id)

    verdict_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}
    rows: list[dict] = []
    for ch in challenges:
        cat = ch.category or "unknown"
        verdict = cat.split(":", 1)[0]
        verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
        category_counts[cat] = category_counts.get(cat, 0) + 1

        c_ids = claims_by_challenge.get(ch.id, [])
        ev_ids: list[int] = []
        seen_ev: set[int] = set()
        for cid in c_ids:
            for eid in evidence_by_claim.get(cid, []):
                if eid not in seen_ev:
                    seen_ev.add(eid)
                    ev_ids.append(eid)

        rows.append(
            {
                "challenge_output_id": ch.id,
                "case_id": case_id,
                "claim_ids": c_ids,
                "evidence_ids": ev_ids,
                "verdict": verdict,
                "category": cat,
                "summary": ch.text,
                "created_at": ch.created_at.isoformat() if ch.created_at else None,
            }
        )

    if format == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=[
                "challenge_output_id",
                "case_id",
                "claim_ids",
                "evidence_ids",
                "verdict",
                "category",
                "summary",
                "created_at",
            ],
        )
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "challenge_output_id": r["challenge_output_id"],
                    "case_id": r["case_id"],
                    "claim_ids": ";".join(str(x) for x in r["claim_ids"]),
                    "evidence_ids": ";".join(str(x) for x in r["evidence_ids"]),
                    "verdict": r["verdict"],
                    "category": r["category"],
                    "summary": r["summary"],
                    "created_at": r["created_at"] or "",
                }
            )
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="case_{case_id}_compliance.csv"'
            },
        )

    bundle = {
        "case_id": case_id,
        "case_title": case.title,
        "total_receipts": len(rows),
        "compliance_flag_count": verdict_counts.get("compliance_flag", 0),
        "verdict_counts": verdict_counts,
        "category_counts": category_counts,
        "receipts": rows,
    }
    return Response(
        content=json.dumps(bundle, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="case_{case_id}_compliance.json"'
        },
    )


class BulkDraftVerifyRequest(BaseModel):
    case_title: str = Field(default="Bulk Compliance Audit", min_length=1)
    draft_text: Optional[str] = None
    csv_text: Optional[str] = None
    is_educational: bool = True
    check_education_lag: bool = True
    min_lag_days: int = Field(default=30, ge=0)
    as_of_now: Optional[datetime] = None


class BulkDraftVerifyResponse(BaseModel):
    case_id: int
    total_extracted: int
    receipts: list[VerificationReceiptResponse]
    notes: list[str]


_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), "%Y-%m-%d"),
    (re.compile(r"\b(\d{2}-\d{2}-\d{4})\b"), "%d-%m-%Y"),
    (re.compile(r"\b(\d{2}/\d{2}/\d{4})\b"), "%d/%m/%Y"),
    (re.compile(r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})\b", re.I), "%d %b %Y"),
]
_AMOUNT_RE = re.compile(r"(?:\u20b9|Rs\.?|INR)\s*([0-9,]+(?:\.\d+)?)", re.I)


def _parse_any_date(raw: str) -> Optional[date]:
    s = raw.strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _extract_dates(line: str) -> list[date]:
    found: list[date] = []
    for pat, _ in _DATE_PATTERNS:
        for m in pat.findall(line):
            d = _parse_any_date(m)
            if d and d not in found:
                found.append(d)
    return found


def _to_receipt_resp(case_id: int, res) -> VerificationReceiptResponse:
    return VerificationReceiptResponse(
        case_id=case_id,
        claim_id=res.claim_id,
        verdict=res.verdict,
        category=res.category,
        challenge_output_id=res.challenge_output_id,
        evidence_ids=list(res.evidence_ids),
        summary=res.summary,
        created_at=res.created_at,
    )


@router.post("/bulk", response_model=BulkDraftVerifyResponse)
def verify_bulk_draft(payload: BulkDraftVerifyRequest, db: Session = Depends(get_db)):
    if not (payload.draft_text and payload.draft_text.strip()) and not (payload.csv_text and payload.csv_text.strip()):
        raise HTTPException(status_code=400, detail="Provide either draft_text or csv_text.")

    receipts: list[VerificationReceiptResponse] = []
    notes: list[str] = []

    try:
        case = _get_or_create_case(db, payload.case_title)

        if payload.csv_text and payload.csv_text.strip():
            reader = csv.DictReader(io.StringIO(payload.csv_text.strip()))
            for idx, row in enumerate(reader, start=2):
                norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                ctype = norm.get("type", "").lower()
                stmt = norm.get("statement") or f"CSV row {idx}: {norm}"
                ref_date = _parse_any_date(norm.get("date", ""))
                sym = norm.get("symbol", "").upper()
                exch = norm.get("exchange", "").upper() or None
                val_raw = norm.get("value", "").replace(",", "")

                if ctype == "price" and sym and ref_date and val_raw:
                    claim = _create_claim(db, case.id, stmt)
                    res = verify_price_claim(
                        db, claim, symbol=sym, as_of_date=ref_date,
                        claimed_close=Decimal(val_raw), exchange=exch,
                        is_educational=payload.is_educational, as_of_now=payload.as_of_now,
                    )
                    receipts.append(_to_receipt_resp(case.id, res))
                elif ctype == "dividend" and sym and ref_date and val_raw:
                    claim = _create_claim(db, case.id, stmt)
                    res = verify_dividend_claim(
                        db, claim, symbol=sym, ex_date=ref_date,
                        claimed_amount=Decimal(val_raw), exchange=exch,
                    )
                    receipts.append(_to_receipt_resp(case.id, res))
                elif ctype in ("lag", "education_lag") and ref_date:
                    claim = _create_claim(db, case.id, stmt)
                    res = verify_education_lag(
                        db, claim, reference_date=ref_date,
                        as_of_now=payload.as_of_now, min_lag_days=payload.min_lag_days,
                    )
                    receipts.append(_to_receipt_resp(case.id, res))
                else:
                    notes.append(f"Skipped CSV row {idx}: missing required fields (expected type, symbol, date, value).")

        if payload.draft_text and payload.draft_text.strip():
            known_symbols = {r[0] for r in db.query(Listing.symbol).distinct().all() if r[0]}
            seen_lag_dates: set[date] = set()
            lines = [ln.strip() for ln in re.split(r"[\r\n]+|(?<=[.!?])\s+", payload.draft_text) if ln.strip()]

            for line in lines:
                dates = _extract_dates(line)
                amounts = [Decimal(a.replace(",", "")) for a in _AMOUNT_RE.findall(line)]
                tokens = re.findall(r"\b[A-Z][A-Z0-9&-]{1,14}\b", line)
                symbols = [t for t in dict.fromkeys(tokens) if t in known_symbols]
                is_div = bool(re.search(r"\bdiv(?:idend)?\b", line, re.I))

                if symbols and dates and amounts:
                    claim = _create_claim(db, case.id, line)
                    if is_div:
                        res = verify_dividend_claim(db, claim, symbol=symbols[0], ex_date=dates[0], claimed_amount=amounts[0])
                    else:
                        res = verify_price_claim(
                            db, claim, symbol=symbols[0], as_of_date=dates[0],
                            claimed_close=amounts[0], is_educational=payload.is_educational,
                            as_of_now=payload.as_of_now,
                        )
                        seen_lag_dates.add(dates[0])
                    receipts.append(_to_receipt_resp(case.id, res))
                elif payload.check_education_lag and dates:
                    for d in dates:
                        if d not in seen_lag_dates:
                            seen_lag_dates.add(d)
                            claim = _create_claim(db, case.id, line)
                            res = verify_education_lag(
                                db, claim, reference_date=d,
                                as_of_now=payload.as_of_now, min_lag_days=payload.min_lag_days,
                            )
                            receipts.append(_to_receipt_resp(case.id, res))

            if not receipts:
                notes.append("No verifiable claims detected. Include a ticker (e.g. TCS), an amount (e.g. Rs. 4100), and a date (e.g. 2026-12-20).")

        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return BulkDraftVerifyResponse(
        case_id=case.id,
        total_extracted=len(receipts),
        receipts=receipts,
        notes=notes,
    )
