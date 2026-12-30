import argparse
import json
import sys
from datetime import date
from decimal import Decimal

from app.db.session import SessionLocal
from app.models.claim import Claim
from app.models.research_case import ResearchCase
from app.services.verification_service import (
    verify_dividend_claim,
    verify_education_lag,
    verify_price_claim,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deterministically verify a claim against CapitalOS data.")
    sub = p.add_subparsers(dest="mode", required=True)

    price = sub.add_parser("price", help="Verify an EOD close claim")
    price.add_argument("--case-title", default="Compliance Audit")
    price.add_argument("--statement", required=True)
    price.add_argument("--symbol", required=True)
    price.add_argument("--exchange", default=None)
    price.add_argument("--as-of-date", required=True)
    price.add_argument("--claimed-close", required=True)
    price.add_argument("--educational", action="store_true")

    div = sub.add_parser("dividend", help="Verify a dividend claim")
    div.add_argument("--case-title", default="Compliance Audit")
    div.add_argument("--statement", required=True)
    div.add_argument("--symbol", required=True)
    div.add_argument("--exchange", default=None)
    div.add_argument("--ex-date", required=True)
    div.add_argument("--claimed-amount", required=True)

    lag = sub.add_parser("education-lag", help="Check SEBI 30-day lag on a reference date")
    lag.add_argument("--case-title", default="Compliance Audit")
    lag.add_argument("--statement", required=True)
    lag.add_argument("--reference-date", required=True)
    return p


def _get_or_create_case(db, title: str) -> ResearchCase:
    case = db.query(ResearchCase).filter_by(title=title).first()
    if case:
        return case
    case = ResearchCase(title=title, status="active")
    db.add(case)
    db.flush()
    return case


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db = SessionLocal()
    try:
        case = _get_or_create_case(db, args.case_title)
        claim = Claim(
            research_case_id=case.id,
            statement=args.statement,
            temporal_orientation="retrospective",
            epistemic_role="thesis",
            shape="point_estimate",
            origin="cli_verifier",
        )
        db.add(claim)
        db.flush()

        if args.mode == "price":
            res = verify_price_claim(
                db,
                claim,
                symbol=args.symbol,
                as_of_date=date.fromisoformat(args.as_of_date),
                claimed_close=Decimal(args.claimed_close),
                exchange=args.exchange,
                is_educational=args.educational,
            )
        elif args.mode == "dividend":
            res = verify_dividend_claim(
                db,
                claim,
                symbol=args.symbol,
                ex_date=date.fromisoformat(args.ex_date),
                claimed_amount=Decimal(args.claimed_amount),
                exchange=args.exchange,
            )
        else:
            res = verify_education_lag(
                db, claim, reference_date=date.fromisoformat(args.reference_date)
            )
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(
        json.dumps(
            {
                "claim_id": res.claim_id,
                "verdict": res.verdict,
                "category": res.category,
                "challenge_output_id": res.challenge_output_id,
                "evidence_ids": list(res.evidence_ids),
                "summary": res.summary,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())