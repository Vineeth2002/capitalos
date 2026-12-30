from pathlib import Path
from typing import Iterable, Optional

from app.data.connectors.nse_bhavcopy import NseBhavcopyConnector
from app.data.ingestion.udiff_bhavcopy import (
    BhavcopyIngestSummary,
    ingest_udiff_bhavcopy_csv,
    ingest_udiff_bhavcopy_file,
    parse_udiff_bhavcopy_csv,
    read_bhavcopy_csv_text,
)

__all__ = [
    "BhavcopyIngestSummary",
    "read_bhavcopy_csv_text",
    "parse_nse_bhavcopy_csv",
    "ingest_nse_bhavcopy_csv",
    "ingest_nse_bhavcopy_file",
]


def parse_nse_bhavcopy_csv(csv_text: str, *, allowed_series: Iterable[str] = ("EQ",)) -> list[dict[str, str]]:
    return parse_udiff_bhavcopy_csv(csv_text, allowed_series=allowed_series)


def ingest_nse_bhavcopy_csv(
    db,
    csv_text: str,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
):
    created, _ = ingest_udiff_bhavcopy_csv(
        db,
        csv_text,
        exchange="NSE",
        provider_name=NseBhavcopyConnector.provider_name,
        allowed_series=allowed_series,
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )
    return created


def ingest_nse_bhavcopy_file(
    db,
    file_path: str | Path,
    *,
    allowed_series: Iterable[str] = ("EQ",),
    source_id: Optional[int] = None,
    skip_duplicates: bool = True,
) -> BhavcopyIngestSummary:
    return ingest_udiff_bhavcopy_file(
        db,
        file_path,
        exchange="NSE",
        provider_name=NseBhavcopyConnector.provider_name,
        allowed_series=allowed_series,
        source_id=source_id,
        skip_duplicates=skip_duplicates,
    )