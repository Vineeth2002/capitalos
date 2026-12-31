from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Optional

from app.core.time_utils import utc_now
from app.models.challenge_output import ChallengeOutput, ChallengeOutputClaim
from app.models.claim import Claim
from app.models.claim_evidence import ClaimEvidence
from app.models.event import Event
from app.models.corporate_action import CorporateAction
from app.models.financial_fact import FinancialFact
from app.models.listing import Listing
from app.models.research_case import ResearchCase
from app.services.corporate_action_service import (
    compute_price_adjustment_factor,
    list_active_corporate_actions,
)

EDUCATION_LAG_DAYS = 30
DEFAULT_TOLERANCE_PCT = Decimal("1.0")


@dataclass(frozen=True)
class VerificationResult:
    claim_id: int
    verdict: str  # supported | contradicted | misleading_unadjusted | compliance_flag | unverifiable
    category: str
    summary: str
    challenge_output_id: int
    evidence_ids: tuple[int, ...]
    created_at: Optional[datetime] = None


IST = timezone(timedelta(hours=5, minutes=30))


def _fmt_dec(val: Decimal) -> str:
    s = format(val.normalize(), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _dedupe_actions_across_exchanges(
    actions: list[CorporateAction], preferred_exchange: Optional[str] = None
) -> list[CorporateAction]:
    """Keep one canonical row per corporate action when dual-listed on NSE & BSE."""
    pref = (preferred_exchange or "NSE").strip().upper()
    rank = {"NSE": 1, "BSE": 2}
    rank[pref] = 0
    grouped: dict[tuple, list[CorporateAction]] = {}
    for a in actions:
        amt = _fmt_dec(Decimal(a.cash_amount)) if a.cash_amount is not None else None
        ratio = None
        if a.ratio_numerator and a.ratio_denominator:
            ratio = _fmt_dec(Decimal(a.ratio_numerator) / Decimal(a.ratio_denominator))
        key = (a.ex_date, a.action_type, ratio, amt)
        grouped.setdefault(key, []).append(a)
    result: list[CorporateAction] = []
    for bucket in grouped.values():
        bucket.sort(key=lambda x: (rank.get((x.exchange or "").upper(), 99), x.id))
        result.append(bucket[0])
    result.sort(key=lambda x: (x.ex_date, x.id))
    return result


def _resolve_security_id(db, claim: Claim, symbol: Optional[str], exchange: Optional[str]) -> Optional[int]:
    if symbol:
        q = db.query(Listing.security_id).filter(Listing.symbol == symbol.strip().upper())
        if exchange:
            q = q.filter(Listing.exchange == exchange.strip().upper())
        row = q.first()
        if row:
            return row[0]
    if claim.entity_id is not None:
        row = db.query(Listing.security_id).join(
            Listing.security
        ).filter_by().first()
        _ = row
    return None


def _latest_close_fact(
    db, security_id: int, target_date: date, exchange: Optional[str] = None
) -> Optional[FinancialFact]:
    q = (
        db.query(FinancialFact)
        .join(Listing, FinancialFact.listing_id == Listing.id)
        .filter(
            Listing.security_id == security_id,
            FinancialFact.fact_type == "eod_close",
            FinancialFact.as_of_date <= target_date,
        )
    )
    if exchange:
        q = q.filter(Listing.exchange == exchange.strip().upper())
    return q.order_by(FinancialFact.as_of_date.desc(), FinancialFact.id.desc()).first()


def _attach_fact_evidence(
    db, claim_id: int, fact_id: int, relationship_type: str, note: str
) -> Optional[int]:
    existing = (
        db.query(ClaimEvidence)
        .filter(ClaimEvidence.claim_id == claim_id, ClaimEvidence.financial_fact_id == fact_id)
        .first()
    )
    if existing:
        return existing.id
    ev = ClaimEvidence(
        claim_id=claim_id,
        financial_fact_id=fact_id,
        event_id=None,
        relationship_type=relationship_type,
        note=note,
    )
    db.add(ev)
    db.flush()
    return ev.id


def _attach_event_evidence(
    db, claim_id: int, event_id: int, relationship_type: str, note: str
) -> Optional[int]:
    existing = (
        db.query(ClaimEvidence)
        .filter(ClaimEvidence.claim_id == claim_id, ClaimEvidence.event_id == event_id)
        .first()
    )
    if existing:
        return existing.id
    ev = ClaimEvidence(
        claim_id=claim_id,
        financial_fact_id=None,
        event_id=event_id,
        relationship_type=relationship_type,
        note=note,
    )
    db.add(ev)
    db.flush()
    return ev.id


def _ensure_dividend_event(
    db, security_id: int, symbol: str, ex_date: date, action: CorporateAction
) -> Optional[int]:
    cols = Event.__table__.columns
    label = f"Dividend {symbol} ex-date {ex_date.isoformat()} ({action.id})"
    event_dt = datetime.combine(ex_date, time.min)

    query = db.query(Event)
    if "event_type" in cols:
        query = query.filter(Event.event_type == "corporate_action_dividend")
    if "source_record_id" in cols and action.source_record_id is not None:
        query = query.filter(Event.source_record_id == action.source_record_id)
    elif "title" in cols:
        query = query.filter(Event.title == label)
    elif "summary" in cols:
        query = query.filter(Event.summary == label)
    else:
        query = query.filter(Event.occurred_at == event_dt) if "occurred_at" in cols else query

    existing = query.first()
    if existing is not None:
        return existing.id

    kwargs = {}
    if "event_type" in cols:
        kwargs["event_type"] = "corporate_action_dividend"
    if "title" in cols:
        kwargs["title"] = label
    if "summary" in cols:
        kwargs["summary"] = action.purpose_raw or label
    if "description" in cols:
        kwargs["description"] = action.purpose_raw or label
    if "entity_id" in cols:
        from app.models.listing import Listing
        listing = db.query(Listing).filter(Listing.security_id == security_id).first()
        if listing is not None:
            sec = getattr(listing, "security", None)
            issuer_id = getattr(sec, "issuer_entity_id", None)
            if issuer_id is not None:
                kwargs["entity_id"] = issuer_id
    if "security_id" in cols:
        kwargs["security_id"] = security_id
    if "occurred_at" in cols:
        kwargs["occurred_at"] = event_dt
    if "event_date" in cols:
        kwargs["event_date"] = ex_date
    if "published_at" in cols:
        kwargs["published_at"] = getattr(action, "created_at", None) or utc_now()
    if "source_record_id" in cols and action.source_record_id is not None:
        kwargs["source_record_id"] = action.source_record_id

    ev = Event(**kwargs)
    db.add(ev)
    db.flush()
    return ev.id

def _record_challenge(
    db,
    case_id: int,
    claim_id: int,
    category: str,
    text: str,
    evidence_ids: list[int],
) -> VerificationResult:
    verdict = category.split(":", 1)[0]
    challenge = ChallengeOutput(research_case_id=case_id, category=category, text=text)
    db.add(challenge)
    db.flush()
    db.add(ChallengeOutputClaim(challenge_output_id=challenge.id, claim_id=claim_id))
    return VerificationResult(
        claim_id=claim_id,
        verdict=verdict,
        category=category,
        summary=text,
        challenge_output_id=challenge.id,
        evidence_ids=tuple(evidence_ids),
        created_at=getattr(challenge, "created_at", None),
    )


def verify_education_lag(
    db,
    claim: Claim,
    *,
    reference_date: date,
    as_of_now: Optional[datetime] = None,
    min_lag_days: int = EDUCATION_LAG_DAYS,
) -> VerificationResult:
    now_dt = as_of_now or utc_now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    today_ist = now_dt.astimezone(IST).date()
    age_days = (today_ist - reference_date).days
    if age_days < min_lag_days:
        text = (
            f"SEBI 30-day educational lag violation: reference date {reference_date.isoformat()} "
            f"is {age_days} days old (requires >= {min_lag_days} days)."
        )
        return _record_challenge(db, claim.research_case_id, claim.id, "compliance_flag:education_lag", text, [])
    text = (
        f"SEBI 30-day educational lag satisfied: reference date {reference_date.isoformat()} "
        f"is {age_days} days old."
    )
    return _record_challenge(db, claim.research_case_id, claim.id, "supported:education_lag", text, [])


def verify_price_claim(
    db,
    claim: Claim,
    *,
    symbol: str,
    as_of_date: date,
    claimed_close: Decimal,
    exchange: Optional[str] = None,
    tolerance_pct: Decimal = DEFAULT_TOLERANCE_PCT,
    is_educational: bool = False,
    as_of_now: Optional[datetime] = None,
) -> VerificationResult:
    case = db.get(ResearchCase, claim.research_case_id)
    if case and case.knowledge_cutoff_at is not None:
        if datetime.combine(as_of_date, time.min) > case.knowledge_cutoff_at:
            text = f"Look-ahead boundary: as_of_date {as_of_date} exceeds case knowledge_cutoff_at."
            return _record_challenge(db, claim.research_case_id, claim.id, "unverifiable:cutoff", text, [])

    if is_educational:
        lag_res = verify_education_lag(db, claim, reference_date=as_of_date, as_of_now=as_of_now)
        if lag_res.verdict == "compliance_flag":
            return lag_res

    security_id = _resolve_security_id(db, claim, symbol, exchange)
    if security_id is None:
        text = f"Unverifiable: no listing found for symbol={symbol!r} exchange={exchange!r}."
        return _record_challenge(db, claim.research_case_id, claim.id, "unverifiable:listing", text, [])

    fact = _latest_close_fact(db, security_id, as_of_date, exchange)
    if fact is None:
        text = f"Unverifiable: no eod_close fact on or before {as_of_date.isoformat()} for {symbol}."
        return _record_challenge(db, claim.research_case_id, claim.id, "unverifiable:missing_fact", text, [])

    observed = Decimal(fact.value_numeric)
    actions = _dedupe_actions_across_exchanges(
        list_active_corporate_actions(db, security_id, exchange=exchange),
        preferred_exchange=exchange,
    )
    factor = compute_price_adjustment_factor(actions, fact.as_of_date)
    adjusted = observed * factor

    rel_pct = (abs(claimed_close - observed) / observed * Decimal("100")) if observed else Decimal("999")
    ev_ids: list[int] = []
    if rel_pct <= tolerance_pct:
        ev_id = _attach_fact_evidence(db, claim.id, fact.id, "supports", f"Matches eod_close {observed} on {fact.as_of_date}")
        if ev_id:
            ev_ids.append(ev_id)
        return _record_challenge(
            db,
            claim.research_case_id,
            claim.id,
            "supported:eod_close",
            f"Supported: {symbol} close on {fact.as_of_date} is {_fmt_dec(observed)} (claimed {_fmt_dec(claimed_close)}).",
            ev_ids,
        )

    if factor != Decimal("1"):
        adj_pct = (abs(claimed_close - adjusted) / adjusted * Decimal("100")) if adjusted else Decimal("999")
        if adj_pct <= tolerance_pct:
            ev_id = _attach_fact_evidence(
                db, claim.id, fact.id, "context", f"Raw close {observed}, factor {factor}, adjusted {adjusted}"
            )
            if ev_id:
                ev_ids.append(ev_id)
            return _record_challenge(
                db,
                claim.research_case_id,
                claim.id,
                "misleading_unadjusted:corporate_action",
                f"Misleading unadjusted: {symbol} raw close {_fmt_dec(observed)} vs adjusted {_fmt_dec(adjusted)} (factor {_fmt_dec(factor)}).",
                ev_ids,
            )

    ev_id = _attach_fact_evidence(
        db, claim.id, fact.id, "contradicts", f"Observed eod_close {observed} on {fact.as_of_date}"
    )
    if ev_id:
        ev_ids.append(ev_id)
    return _record_challenge(
        db,
        claim.research_case_id,
        claim.id,
        "contradicted:eod_close",
        f"Contradicted: {symbol} observed close {_fmt_dec(observed)} on {fact.as_of_date} vs claimed {_fmt_dec(claimed_close)}.",
        ev_ids,
    )


def verify_dividend_claim(
    db,
    claim: Claim,
    *,
    symbol: str,
    ex_date: date,
    claimed_amount: Decimal,
    exchange: Optional[str] = None,
    tolerance: Decimal = Decimal("0.01"),
) -> VerificationResult:
    security_id = _resolve_security_id(db, claim, symbol, exchange)
    if security_id is None:
        text = f"Unverifiable: no listing found for symbol={symbol!r}."
        return _record_challenge(db, claim.research_case_id, claim.id, "unverifiable:listing", text, [])

    actions = _dedupe_actions_across_exchanges(
        [
            a
            for a in list_active_corporate_actions(db, security_id, exchange=exchange)
            if a.action_type == "dividend" and a.ex_date == ex_date and a.cash_amount is not None
        ],
        preferred_exchange=exchange,
    )
    if not actions:
        text = f"Unverifiable: no active dividend corporate action for {symbol} on {ex_date}."
        return _record_challenge(db, claim.research_case_id, claim.id, "unverifiable:corporate_action", text, [])

    matched = [a for a in actions if abs(Decimal(a.cash_amount) - claimed_amount) <= tolerance]
    ev_ids: list[int] = []
    for act in actions:
        ev_id = _ensure_dividend_event(db, security_id, symbol, ex_date, act)
        if ev_id is not None:
            rel = "supports" if any(m.id == act.id for m in matched) else "contradicts"
            attached = _attach_event_evidence(
                db, claim.id, ev_id, rel, f"Active dividend filing {act.id} on {ex_date}"
            )
            if attached is not None and attached not in ev_ids:
                ev_ids.append(attached)

    if matched:
        amounts = ", ".join(_fmt_dec(Decimal(a.cash_amount)) for a in matched)
        text = f"Supported: {symbol} dividend on {ex_date} matches active filing ({amounts} INR)."
        return _record_challenge(db, claim.research_case_id, claim.id, "supported:dividend", text, ev_ids)

    amounts = ", ".join(_fmt_dec(Decimal(a.cash_amount)) for a in actions)
    text = f"Contradicted: {symbol} dividend on {ex_date} is {amounts} INR (claimed {_fmt_dec(claimed_amount)})."
    return _record_challenge(db, claim.research_case_id, claim.id, "contradicted:dividend", text, ev_ids)