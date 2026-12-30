import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Optional

from app.models.corporate_action import CorporateAction

_BLANK_DATES = {"", "-", "--", "N/A", "NA", "NIL"}
_CLAUSE_SPLIT_RE = re.compile(r"\s*/(?!-)\s*")
_SPLIT_RE = re.compile(
    r"from\s+(?:rs\.?|re\.?)\s*-?\s*(\d+(?:\.\d+)?)\s*(?:/-)?\s*(?:per\s+share\s+)?to\s+(?:rs\.?|re\.?)\s*-?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_BONUS_RE = re.compile(r"\bbonus\b[^0-9]*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_DIVIDEND_RE = re.compile(r"\bdividend\b.*?(?:rs\.?|re\.?)\s*-?\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_SPLIT_KEYWORDS = ("split", "sub-division", "subdivision", "face value", "consolidation")


@dataclass(frozen=True)
class ParsedAction:
    action_type: str
    purpose_raw: str
    ratio_numerator: Optional[Decimal] = None
    ratio_denominator: Optional[Decimal] = None
    cash_amount: Optional[Decimal] = None
    currency: Optional[str] = None


def parse_exchange_date(raw_value: Optional[str]) -> Optional[date]:
    text = " ".join((raw_value or "").strip().split())
    if text.upper() in _BLANK_DATES:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d %b %Y", "%d %B %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized corporate action date: {raw_value!r}")


def parse_corporate_action_purpose(purpose: str) -> list[ParsedAction]:
    """Parse an NSE PURPOSE string (including compound '/'-separated clauses)."""
    raw = (purpose or "").strip()
    if not raw:
        return []

    parsed: list[ParsedAction] = []
    for clause in _CLAUSE_SPLIT_RE.split(raw):
        text = clause.strip()
        if not text:
            continue
        lower = text.lower()

        if any(kw in lower for kw in _SPLIT_KEYWORDS):
            match = _SPLIT_RE.search(text)
            if match:
                old_fv = Decimal(match.group(1))
                new_fv = Decimal(match.group(2))
                if old_fv > 0 and new_fv > 0 and old_fv != new_fv:
                    parsed.append(
                        ParsedAction(
                            action_type="split",
                            purpose_raw=text,
                            ratio_numerator=old_fv,
                            ratio_denominator=new_fv,
                        )
                    )
                    continue

        if "bonus" in lower:
            match = _BONUS_RE.search(text)
            if match:
                bonus_shares = Decimal(match.group(1))
                held_shares = Decimal(match.group(2))
                if bonus_shares > 0 and held_shares > 0:
                    parsed.append(
                        ParsedAction(
                            action_type="bonus",
                            purpose_raw=text,
                            ratio_numerator=bonus_shares + held_shares,
                            ratio_denominator=held_shares,
                        )
                    )
                    continue

        if "dividend" in lower:
            match = _DIVIDEND_RE.search(text)
            if match:
                amount = Decimal(match.group(1))
                if amount >= 0:
                    parsed.append(
                        ParsedAction(
                            action_type="dividend",
                            purpose_raw=text,
                            cash_amount=amount,
                            currency="INR",
                        )
                    )
                    continue

    return parsed


parse_nse_purpose = parse_corporate_action_purpose


def list_active_corporate_actions(
    db,
    security_id: int,
    *,
    action_types: Optional[Iterable[str]] = None,
    exchange: Optional[str] = None,
) -> list[CorporateAction]:
    """Return currently in-force (unsuperseded) corporate actions for a security."""
    superseded = db.query(CorporateAction.supersedes_id).filter(
        CorporateAction.supersedes_id.isnot(None)
    )
    query = db.query(CorporateAction).filter(
        CorporateAction.security_id == security_id,
        CorporateAction.id.notin_(superseded),
    )
    if action_types:
        query = query.filter(CorporateAction.action_type.in_(list(action_types)))
    if exchange:
        query = query.filter(CorporateAction.exchange == exchange.strip().upper())
    return query.order_by(CorporateAction.ex_date.asc(), CorporateAction.id.asc()).all()


def compute_price_adjustment_factor(
    actions: Iterable[CorporateAction],
    price_date: date,
    *,
    as_of_date: Optional[date] = None,
) -> Decimal:
    """
    Return multiplier for an observed raw price on price_date to align it with
    as_of_date (split/bonus only). Deduplicates identical cross-exchange entries.
    """
    factor = Decimal("1")
    seen: set[tuple[date, str, Decimal, Decimal]] = set()

    for action in actions:
        if action.action_type not in ("split", "bonus"):
            continue
        if action.ratio_numerator is None or action.ratio_denominator is None:
            continue
        if action.ex_date <= price_date:
            continue
        if as_of_date is not None and action.ex_date > as_of_date:
            continue

        num = Decimal(action.ratio_numerator).normalize()
        den = Decimal(action.ratio_denominator).normalize()
        key = (action.ex_date, action.action_type, num, den)
        if key in seen:
            continue
        seen.add(key)
        factor *= den / num

    return factor