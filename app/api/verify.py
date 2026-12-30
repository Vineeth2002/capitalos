from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.challenge_output import ChallengeOutput, ChallengeOutputClaim
from app.models.claim import Claim
from app.models.claim_evidence import ClaimEvidence
from app.models.research_case import ResearchCase
from app.services.verification_service import (
    verify_dividend_claim,
    verify_education_lag,
    verify_price_claim,
)

router = APIRouter(prefix="/verify", tags=["verify"])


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


class VerificationReceiptDetailResponse(BaseModel):
    challenge_output_id: int
    case_id: int
    claim_ids: list[int]
    evidence_ids: list[int]
    verdict: str
    category: str
    summary: str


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
    )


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
    )
