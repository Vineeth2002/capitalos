from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.data.connectors.base import FinancialDataConnector
from app.data.contracts.financial_fact import CanonicalFinancialFact

BASE_REQUIRED_FIELDS = (
    "listing_id",
    "ISIN",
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


def build_udiff_record_identifier(exchange: str, isin: str, symbol: str, trad_dt: date) -> str:
    return f"{exchange.strip().upper()}:{isin.strip().upper()}:{symbol.strip().upper()}:{trad_dt.isoformat()}"


def _parse_decimal(raw_value, field_name: str) -> Decimal:
    if raw_value is None:
        raise ValueError(f"Bhavcopy record missing required value for {field_name}")
    text = str(raw_value).strip()
    if not text:
        raise ValueError(f"Bhavcopy record has blank value for {field_name}")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {raw_value!r}") from exc


def _parse_date(raw_value) -> date:
    if isinstance(raw_value, datetime):
        return raw_value.date()
    if isinstance(raw_value, date):
        return raw_value
    text = str(raw_value or "").strip()
    if not text:
        raise ValueError("Bhavcopy record has blank TradDt")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid TradDt (expected YYYY-MM-DD): {raw_value!r}") from exc


class UdiffBhavcopyConnector(FinancialDataConnector):
    """Base adapter for SEBI UDiFF daily equity Bhavcopy records (NSE/BSE)."""

    exchange: str
    symbol_field: str = "TckrSymb"
    connector_version = "1.0.0"

    def __init__(self, raw_records=None):
        self._raw_records = raw_records if raw_records is not None else []

    def fetch(self):
        return self._raw_records

    def normalize(self, raw_records) -> list[CanonicalFinancialFact]:
        canonical: list[CanonicalFinancialFact] = []
        required_fields = BASE_REQUIRED_FIELDS + (self.symbol_field,)

        for record in raw_records:
            for field in required_fields:
                if field not in record or record[field] is None:
                    raise ValueError(f"{self.exchange} Bhavcopy record missing required field: {field}")

            listing_id = int(record["listing_id"])
            isin = str(record["ISIN"]).strip().upper()
            symbol = str(record[self.symbol_field]).strip().upper()
            if not isin or not symbol:
                raise ValueError(f"{self.exchange} Bhavcopy record has blank ISIN or {self.symbol_field}")

            trad_dt = _parse_date(record["TradDt"])
            source_id = record.get("source_id")
            record_identifier = build_udiff_record_identifier(self.exchange, isin, symbol, trad_dt)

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