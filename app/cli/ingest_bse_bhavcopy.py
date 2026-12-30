import argparse
import sys
import zipfile
from pathlib import Path

from app.data.ingestion.bse_bhavcopy import ingest_bse_bhavcopy_file
from app.db.session import SessionLocal


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ingest a BSE UDiFF Bhavcopy (.csv or .zip) into CapitalOS."
    )
    parser.add_argument("file", type=Path, help="Path to the Bhavcopy .csv or .zip file")
    parser.add_argument(
        "--instrument-types",
        default="STK",
        help="Comma-separated FinInstrmTp values to ingest (default: STK)",
    )
    parser.add_argument(
        "--series",
        default="",
        help="Optional comma-separated BSE scrip groups (e.g. A,B). Blank keeps all.",
    )
    parser.add_argument(
        "--source-id",
        type=int,
        default=None,
        help="Optional ResearchSource ID to attach for lineage",
    )
    parser.add_argument(
        "--allow-duplicates",
        action="store_true",
        help="Ingest rows even if a completed SourceRecord already exists",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    inst_types = tuple(t.strip().upper() for t in args.instrument_types.split(",") if t.strip()) or None
    series = tuple(s.strip().upper() for s in args.series.split(",") if s.strip()) or None

    db = SessionLocal()
    try:
        summary = ingest_bse_bhavcopy_file(
            db,
            args.file,
            allowed_instrument_types=inst_types,
            allowed_series=series,
            source_id=args.source_id,
            skip_duplicates=not args.allow_duplicates,
        )
    except (FileNotFoundError, ValueError, zipfile.BadZipFile) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(f"File:          {args.file.name}")
    print(f"Rows parsed:   {summary.rows_parsed}")
    print(f"Rows skipped:  {summary.rows_skipped}")
    print(f"Rows ingested: {summary.rows_ingested}")
    print(f"Facts created: {summary.facts_created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())