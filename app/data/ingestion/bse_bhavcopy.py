from pathlib import Path
from typing import Iterable, Optional

from app.data.connectors.bse_bhavcopy import BseBhavcopyConnector
from app.data.ingestion.udiff_bhavcopy import (
    BhavcopyIngestSummary,
    ingest_udiff_bhavcopy_csv,
    ingest_udiff_bhavcopy_file,
    parse_udiff_bhavcopy_csv,
)


def parse_bse_bhavcopy_csv(
    csv_text: str,
    *,
    allowed_instrument_types: Optional[Iterable[str]] = ("STK",),
    allowed_series: Optional[Iterable[str]] = None,
    require_isin: bool = True,
) -> list[dict[str, str]]:
    return parse_udiff_bhavcopy_csv(
        csv_text,
        allowed_instrument_types=allowed_instrument_types,
        allowed_series=allowed_series,
        require_isin=require_isin,
    )


def ingest_bse_bhavcopy_csv(
    db,
    csv_text: str,
    *,
    allowed_instrument_types: Optional[Iterable[str]] = ("STK",),
    allowed_series: Optional[Iterable[str]] = None,
    require_isin: bool = True,
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
):
    created, _ = ingest_udiff_bhavcopy_csv(
        db,
        csv_text,
        exchange="BSE",
        provider_name=BseBhavcopyConnector.provider_name,
        allowed_instrument_types=allowed_instrument_types,
        allowed_series=allowed_series,
        require_isin=require_isin,
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )
    return created


def ingest_bse_bhavcopy_file(
    db,
    file_path: str | Path,
    *,
    allowed_instrument_types: Optional[Iterable[str]] = ("STK",),
    allowed_series: Optional[Iterable[str]] = None,
    require_isin: bool = True,
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> BhavcopyIngestSummary:
    return ingest_udiff_bhavcopy_file(
        db,
        file_path,
        exchange="BSE",
        provider_name=BseBhavcopyConnector.provider_name,
        allowed_instrument_types=allowed_instrument_types,
        allowed_series=allowed_series,
        require_isin=require_isin,
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )