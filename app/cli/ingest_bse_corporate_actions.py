import argparse
import sys
from pathlib import Path

from app.data.ingestion.bse_corporate_actions import ingest_bse_corporate_actions_file
from app.db.session import SessionLocal


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ingest a BSE Corporate Actions CSV into CapitalOS.")
    parser.add_argument("file", type=Path, help="Path to the BSE corporate actions .csv file")
    parser.add_argument("--source-id", type=int, default=None, help="Optional ResearchSource ID")
    parser.add_argument("--allow-duplicates", action="store_true", help="Ingest duplicate rows too")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db = SessionLocal()
    try:
        s = ingest_bse_corporate_actions_file(
            db, args.file, source_id=args.source_id, skip_duplicates=not args.allow_duplicates
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(f"File:               {args.file.name}")
    print(f"Rows parsed:        {s.rows_parsed}")
    print(f"Rows skipped (dup): {s.rows_skipped_duplicate}")
    print(f"Rows ignored:       {s.rows_ignored}")
    print(f"Rows unresolved:    {s.rows_unresolved}")
    print(f"Rows ingested:      {s.rows_ingested}")
    print(f"Actions created:    {s.actions_created}")
    print(f"Actions superseded: {s.actions_superseded}")
    if s.unresolved_symbols:
        preview = ", ".join(s.unresolved_symbols[:10])
        suffix = f" (+{len(s.unresolved_symbols) - 10} more)" if len(s.unresolved_symbols) > 10 else ""
        print(f"Unresolved codes:   {preview}{suffix}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())