from datetime import date
from decimal import Decimal, InvalidOperation

from app.data.connectors.base import FinancialDataConnector
from app.data.contracts.financial_fact import CanonicalFinancialFact

REQUIRED_FIELDS = (
    "listing_id",
    "ISIN",
    "TckrSymb",
    "TradDt",
    "OpnPric",
    "HghPric",
    "LwPric",
    "ClsPric",
    "TtlTradgVol",
)

PRICE_FIELDS = (
    ("OpnPric", "eod_open"),
    ("HghPric", "eod_high"),
    ("LwPric", "eod_low"),
    ("ClsPric", "eod_close"),
)


def _parse_decimal(raw_value, field_name: str) -> Decimal:
    if raw_value is None:
        raise ValueError(f"NSE Bhavcopy record missing required value for {field_name}")
    text = str(raw_value).strip()
    if not text:
        raise ValueError(f"NSE Bhavcopy record has blank value for {field_name}")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {raw_value!r}") from exc


def _parse_date(raw_value) -> date:
    if isinstance(raw_value, date):
        return raw_value
    text = str(raw_value or "").strip()
    if not text:
        raise ValueError("NSE Bhavcopy record has blank TradDt")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid TradDt (expected YYYY-MM-DD): {raw_value!r}") from exc



def build_record_identifier(isin: str, symbol: str, trad_dt: date) -> str:
    return f"NSE:{isin.strip().upper()}:{symbol.strip().upper()}:{trad_dt.isoformat()}"


class NseBhavcopyConnector(FinancialDataConnector):
    """
    Adapter for NSE UDiFF daily equity Bhavcopy records.

    Expects records whose ISIN + TckrSymb have already been resolved to a
    CapitalOS listing_id. Never makes network calls.
    """

    provider_name = "nse_bhavcopy"
    connector_version = "1.0.0"

    def __init__(self, raw_records=None):
        self._raw_records = raw_records if raw_records is not None else []

    def fetch(self):
        return self._raw_records

    def normalize(self, raw_records) -> list[CanonicalFinancialFact]:
        canonical: list[CanonicalFinancialFact] = []

        for record in raw_records:
            for field in REQUIRED_FIELDS:
                if field not in record or record[field] is None:
                    raise ValueError(f"NSE Bhavcopy record missing required field: {field}")

            listing_id = int(record["listing_id"])
            isin = str(record["ISIN"]).strip().upper()
            symbol = str(record["TckrSymb"]).strip().upper()
            if not isin or not symbol:
                raise ValueError("NSE Bhavcopy record has blank ISIN or TckrSymb")

            trad_dt = _parse_date(record["TradDt"])
            source_id = record.get("source_id")
            record_identifier = build_record_identifier(isin, symbol, trad_dt)

            for csv_field, fact_type in PRICE_FIELDS:
                canonical.append(
                    CanonicalFinancialFact(
                        listing_id=listing_id,
                        fact_type=fact_type,
                        value_numeric=_parse_decimal(record[csv_field], csv_field),
                        currency="INR",
                        as_of_date=trad_dt,
                        source_id=source_id,
                        source_record_identifier=record_identifier,
                    )
                )

            canonical.append(
                CanonicalFinancialFact(
                    listing_id=listing_id,
                    fact_type="eod_volume",
                    value_numeric=_parse_decimal(record["TtlTradgVol"], "TtlTradgVol"),
                    unit="shares",
                    as_of_date=trad_dt,
                    source_id=source_id,
                    source_record_identifier=record_identifier,
                )
            )

        return canonical