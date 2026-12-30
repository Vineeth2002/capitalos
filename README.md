# CapitalOS

Deterministic pre-publish verification engine and audit-receipt ledger for Indian financial content compliance.

CapitalOS helps research desks, RIAs, RAs, and content compliance teams verify draft claims—EOD prices, split/bonus adjustments, dividends, and SEBI's 30-day educational data lag—against structured exchange filings before publishing, producing downloadable JSON and CSV audit bundles instead of relying on LLM guesses.

> **Scope note:** CapitalOS does **not** replace SEBI's PaRRVA for official past-return certification. It focuses strictly on **internal pre-publish QA and audit-trail receipts** aligned with SEBI's **May 8, 2026** circular (effective **July 1, 2026**) covering the uniform 30-day lag for educational market data and audit-trail retention.

---

## Why Deterministic Verification?

Most AI compliance tools wrap an LLM prompt and risk hallucinated citations or inconsistent math. CapitalOS enforces a strict, append-only provenance chain:

`Entity → Security → Listing` → `FinancialFact` / `Event` → `ClaimEvidence` → `ChallengeOutput`

Every verification run returns:
- A deterministic verdict (`supported`, `contradicted`, `misleading_unadjusted`, `compliance_flag`, or `unverifiable`)
- Linked `claim_ids` and `evidence_ids` pointing directly to the underlying price observation or corporate-action filing
- An exportable JSON/CSV compliance receipt for internal sign-off archives

---

## Current Capabilities (`v0.4` on `main`)

| Endpoint | Purpose |
|---|---|
| `POST /verify/price` | Checks claimed EOD close against ingested `FinancialFact` rows and flags unadjusted post-split/bonus price drops (`misleading_unadjusted`). |
| `POST /verify/dividend` | Validates claimed dividend amounts against active `CorporateAction` filings and links `Event`-backed `ClaimEvidence` rows. |
| `POST /verify/education-lag` | Enforces SEBI's uniform 30-day educational data-lag window and emits `compliance_flag` for dates inside the window. |
| `GET /verify/receipts` | Lists verification receipts with `case_id`, `verdict`, `limit`, and `offset` filtering. |
| `GET /verify/receipts/{challenge_output_id}` | Fetches a single verification receipt with linked claims and evidence IDs. |
| `GET /verify/cases/{case_id}/summary` | Returns case-level rollups (`total_receipts`, `verdict_counts`, `category_counts`, `compliance_flag_count`). |
| `GET /verify/cases/{case_id}/export?format=json\|csv` | Exports a downloadable JSON audit bundle or CSV compliance log for the research case. |

---

## Quickstart (Local Development)

**Tech stack:** Python, FastAPI, SQLAlchemy (SQLite/PostgreSQL), Pydantic, Pytest.

```powershell
cd C:\capitalos\backend
.\venv\Scripts\Activate.ps1
$env:DATABASE_URL = "sqlite:///./capitalos.db"

# Run the test suite
pytest -q

# Start the API server
uvicorn app.main:app --reload
```

Interactive API docs are available at `[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)`.

---

## Data Boundary & Commercial Note

Exchange data (e.g., NSE/BSE Bhavcopy and corporate actions) is modeled strictly behind provider connectors (`Connector.fetch()` → `Connector.normalize()` → `FinancialFact`). Commercial B2B deployments should connect each client's own licensed market-data feed rather than redistributing raw exchange data.

---

## Status

- **Current baseline:** `main` (`e70a440`) — 240 passing tests across ingestion, corporate actions, deterministic verification, and compliance exports.
- **Next step:** External validation with Indian RA/RIA/brokerage compliance reviewers using real pre-publish drafts before adding Phase 5 features.
