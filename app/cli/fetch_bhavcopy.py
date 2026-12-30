import argparse
from datetime import date
from pathlib import Path

from app.data.ingestion.bhavcopy_fetcher import ExchangeFetchResult, fetch_bhavcopy_range
from app.db.session import SessionLocal


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid date {value!r}; expected YYYY-MM-DD") from exc


def _parse_exchanges(value: str) -> tuple[str, ...]:
    raw = value.strip().lower()
    if raw == "all":
        return ("NSE", "BSE")
    parts = [p.strip().upper() for p in raw.split(",") if p.strip()]
    if not parts or any(p not in ("NSE", "BSE") for p in parts):
        raise argparse.ArgumentTypeError("Use 'nse', 'bse', 'nse,bse', or 'all'")
    return tuple(dict.fromkeys(parts))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download and ingest NSE/BSE UDiFF Bhavcopies for a date or date range."
    )
    parser.add_argument("--date", type=_parse_date, help="Single date (YYYY-MM-DD)")
    parser.add_argument("--from", dest="start_date", type=_parse_date, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--to", dest="end_date", type=_parse_date, help="End date (YYYY-MM-DD)")
    parser.add_argument("--exchange", default="all", type=_parse_exchanges, help="nse, bse, or all (default: all)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Directory to save/reuse raw downloaded files")
    parser.add_argument("--delay", type=float, default=1.5, help="Seconds between HTTP requests (default: 1.5)")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds (default: 30)")
    parser.add_argument("--source-id", type=int, default=None, help="Optional ResearchSource ID")
    parser.add_argument("--include-weekends", action="store_true", help="Do not skip Saturday/Sunday")
    parser.add_argument("--allow-duplicates", action="store_true", help="Ingest even if rows already exist")
    parser.add_argument("--no-strict-date", action="store_true", help="Allow files whose TradDt differs from request")
    return parser


def _print_result(res: ExchangeFetchResult) -> None:
    src = " (cache)" if res.saved_path and not res.made_request else ""
    print(f"{res.target_date.isoformat()} [{res.exchange}] {res.status}{src}: {res.message}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.date and (args.start_date or args.end_date):
        parser.error("Use either --date or --from/--to, not both.")
    if args.date:
        start_date = end_date = args.date
    elif args.start_date:
        start_date = args.start_date
        end_date = args.end_date or args.start_date
    else:
        parser.error("Provide --date YYYY-MM-DD or --from YYYY-MM-DD [--to YYYY-MM-DD].")

    if end_date < start_date:
        parser.error("--to cannot be earlier than --from.")

    db = SessionLocal()
    try:
        results = fetch_bhavcopy_range(
            db,
            exchanges=args.exchange,
            start_date=start_date,
            end_date=end_date,
            cache_dir=args.cache_dir,
            skip_duplicates=not args.allow_duplicates,
            skip_weekends=not args.include_weekends,
            strict_date=not args.no_strict_date,
            delay_seconds=args.delay,
            timeout=args.timeout,
            source_id=args.source_id,
            on_result=_print_result,
        )
    finally:
        db.close()

    total_facts = sum(r.summary.facts_created for r in results if r.summary)
    ingested = sum(1 for r in results if r.status == "ingested")
    errors = sum(1 for r in results if r.status == "error")
    print(f"\nDone: {ingested} ingested, {total_facts} facts created, {errors} errors.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())