# Job Watcher

[![Tests](https://github.com/jackcollins05/job-watcher/actions/workflows/tests.yml/badge.svg)](https://github.com/jackcollins05/job-watcher/actions/workflows/tests.yml)

Job Watcher is a Financial Data Analytics project that records public job-board
postings, tracks changes over time, and presents the results as a website. The
repository is [github.com/jackcollins05/job-watcher](https://github.com/jackcollins05/job-watcher),
and the published site is [jackcollins05.github.io/job-watcher](https://jackcollins05.github.io/job-watcher/).
GitHub Actions runs the daily pipeline, commits its data outputs, and publishes
the site through GitHub Pages. The repository contains production data and a
deployed three-page site; this is not a pipeline-only scaffold.

## Watched employers and ATS

The production registry contains these 15 employers. It reads anonymous JSON
from their listed applicant tracking systems (ATS), not job-page HTML.

| Employer | Source key | ATS / data source |
| --- | --- | --- |
| Tyson Foods | `tyson_foods` | Workday CXS |
| KeyBank | `keybank` | Workday CXS |
| PepsiCo | `pepsico` | iCIMS / Jibe |
| J.B. Hunt | `jb_hunt` | Workday CXS |
| Simmons Bank | `simmons_bank` | Workday CXS |
| Bank of America | `bank_of_america` | Workday CXS |
| JPMorgan Chase | `jpmorgan_chase` | Oracle Recruiting Candidate Experience |
| Wells Fargo | `wells_fargo` | Workday CXS |
| Huntington Bank | `huntington_bank` | Workday CXS |
| Truist | `truist` | Workday CXS |
| PNC | `pnc` | Workday CXS |
| U.S. Bank | `us_bank` | Workday CXS |
| Capital One | `capital_one` | Workday CXS |
| Fifth Third Bank | `fifth_third_bank` | Workday CXS |
| BMO | `bmo` | Workday CXS |

This is 13 Workday CXS sources, one Oracle Recruiting source, and one iCIMS/Jibe
source. JPMorgan Chase's board exceeded 5,000 postings in the source audit, so
the request always includes the server-side search term **`analyst`**. The audit
observed 7,008 unfiltered postings and 1,003 results for that term; this search
narrows coverage and is not an exact-title filter. Citi and Walmart are excluded
because each Workday board reported 2,000 results and complete traversal beyond
that possible cap was not established. Regions Bank returned HTTP 404; Nestlé
and Arvest Bank did not have validated anonymous JSON endpoints. Those five
excluded configurations remain documented for audit and regression tests, not
production collection. See [source_audit.md](source_audit.md) and
[`job_watcher/sources.py`](job_watcher/sources.py).

### Current rate-limit observation

The December 2, 2026 scheduled run recorded HTTP 429 responses from 13 sources.
That run started before the subsequent Workday request-pacing change was merged.
The audit cannot establish whether those responses were temporary throttling or
persistent blocks, and there is no post-change scheduled result in the checked
data. Workday requests now include a one-second inter-attempt delay and a bounded
retry policy, but recovery has **not** been verified. The project does not claim
that the rate limiting is resolved. No live collection should be started just
to check it; use a naturally scheduled run as the next evidence.

## Finance & Banking Analyst title rule

[`job_watcher/role.py`](job_watcher/role.py) implements the single rule
`in_role(title)`. It examines only the title. It Unicode-normalizes (NFKC),
case-folds, normalizes punctuation and whitespace, and expands `FP&A` / `FP & A`
to a dedicated token. It matches a whole-word **analyst** immediately before or
after an approved family, with zero to two intervening level tokens (`senior`,
`sr`, `lead`, `principal`, `junior`, `jr`, `i`–`iv`, or `1`–`4`). Approved
families are financial, finance, FP&A, financial planning and analysis,
treasury, credit, commercial banking, corporate banking, capital markets,
investment banking, banking, and explicit financial-risk phrases: financial,
banking, credit, market, liquidity, treasury, capital, investment, or
counterparty risk.

For example, `Senior Financial Analyst`, `Analyst, Finance`, `FP&A Analyst`,
`Treasury Analyst`, `Investment Banking Analyst`, and `Financial Risk Analyst`
match. Bare `Risk Analyst`, `Data Analyst`, `Business Analyst`, and
`Finance Manager` do not. The pipeline stores every normalized posting, whether
or not it matches; the site uses the stored `in_role` value.

## Collection and reproducible history

The scheduled workflow calls each production source independently. It saves
complete response envelopes, including the source's JSON pages and collection
metadata, as deterministic gzip files at
`data/raw/<UTC-date>/<source-key>.json.gz`. A failed or incomplete source has no
successful raw file for that date; its status is still recorded, and the other
sources continue. A valid empty result is distinct from a failed request.

The raw archive is the input of record. `history.csv` is rebuilt from every
dated raw snapshot, sorted by date and source, without reading the existing
history file. The replay applies the title rule to all postings, updates
first-seen and last-seen dates, removes postings only when that source has a
valid snapshot that omits them, and reopens postings that return. `first_run`
marks postings present in that source's earliest successful snapshot. A failed
or missing source snapshot cannot create false removals. `status.json` is also
derived from the archive and describes the latest run and per-source outcome.
Daily reruns replace that date's raw results and rebuild derived files again.

Rebuild `data/history.csv` from the committed archive:

```sh
python -m job_watcher.build_history
```

Compare the rebuild with the committed history without rewriting it:

```sh
python -m job_watcher.build_history --verify
```

`--verify` fails if the generated bytes differ from `data/history.csv`.
`python -m job_watcher.pipeline` is the production collection command used by
GitHub Actions; it contacts employer sources and should not be used for offline
rebuilds.

## Website

The deployed site has three pages sharing navigation, fonts, and colors:

- **Today** (`index.html`) shows the latest run time, source health, summary
  counts, and new and removed postings.
- **Browse** (`browse.html`) searches open postings, defaults to the in-role
  subset, and offers all-postings mode, employer/location/days-open filters,
  title search, first-seen sorting, application links, and a browser-stored
  shortlist.
- **Market** (`market.html`) calculates charts in the browser from `history.csv`:
  new postings per day, removals per day, open postings by employer, median days
  open, share removed within seven days, and top open-posting locations.

`data/status.json` and `data/history.csv` are loaded by the pages. The manifest
and service worker make the site installable and retain the last successfully
loaded data for offline use. Offline data is available after a successful load
and service-worker activation; browser storage may be cleared by the browser or
device. GitHub Pages deploys on relevant site/data changes to `main`, and after a
successful daily pipeline workflow.

## GitHub Actions and tests

`.github/workflows/daily.yml` schedules collection at 12:17 UTC and 19:47 UTC
each day, and also supports manual dispatch. It runs the offline tests, collects
source data, rebuilds and verifies history, prepares or updates the dated GitHub
Issue (including closing the previous day's issue), then commits raw snapshots,
history, and status to `main`. Individual source failures are recorded without
stopping the run. `.github/workflows/tests.yml` runs the pytest suite on pushes
and pull requests. `.github/workflows/pages.yml` builds and deploys the site to
GitHub Pages.

The runtime targets Python 3.11 or newer and uses only the standard library;
pytest is the optional test dependency. From the repository root, install the
project and test dependency in a virtual environment and run tests offline:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[test]'
python -m pytest
```

The full test suite uses local fixtures and does not collect from employers.
To check formatting and confirm the raw-only history is reproducible:

```sh
git diff --check
python -m job_watcher.build_history --verify
```

## Repository file map

This map covers the tracked project files. The raw archive pattern below denotes
each individually tracked gzip snapshot; dates and present source keys vary by
run.

### Workflows and project configuration

| Path | Purpose |
| --- | --- |
| `.github/workflows/daily.yml` | Scheduled/manual collection, tests, history verification, daily Issue, and generated-data commit. |
| `.github/workflows/pages.yml` | Packages site/data files and deploys GitHub Pages. |
| `.github/workflows/tests.yml` | Runs pytest on pushes and pull requests. |
| `.gitignore` | Excludes local environments, caches, and generated temporary files. |
| `pyproject.toml` | Python package metadata, Python requirement, optional pytest dependency, and test discovery settings. |
| `README.md` | Project overview, usage, rules, data flow, and this file map. |

### Python package: `job_watcher/`

| Path | Purpose |
| --- | --- |
| `job_watcher/__init__.py` | Package marker. |
| `job_watcher/schema.py` | Normalized posting/history schema and validation. |
| `job_watcher/role.py` | Finance & Banking Analyst title classifier. |
| `job_watcher/sources.py` | Production, backup, and excluded source registry. |
| `job_watcher/raw.py` | Raw envelope validation, deterministic gzip read/write, and snapshot conversion. |
| `job_watcher/fetch.py` | Explicit dry-run fetching CLI and source result handling. |
| `job_watcher/pipeline.py` | Daily multi-source collection and derived-output pipeline. |
| `job_watcher/history.py` | Deterministic snapshot replay and CSV serialization. |
| `job_watcher/build_history.py` | Offline raw-archive rebuild and byte-comparison CLI. |
| `job_watcher/status.py` | Latest-run and per-source status calculation. |
| `job_watcher/issues.py` | Daily Issue formatting, preview, and GitHub upsert/close behavior. |
| `job_watcher/storage.py` | Atomic writes for derived output files. |
| `job_watcher/adapters/__init__.py` | Adapter selection by source platform. |
| `job_watcher/adapters/base.py` | JSON transport, bounded retry/pacing, error handling, and shared conversion helpers. |
| `job_watcher/adapters/workday.py` | Workday CXS search, pagination, and posting conversion. |
| `job_watcher/adapters/oracle.py` | Oracle Recruiting CE search, pagination, and posting conversion. |
| `job_watcher/adapters/jibe.py` | PepsiCo iCIMS/Jibe search and posting conversion. |

### Tests: `tests/`

| Path | Purpose |
| --- | --- |
| `tests/conftest.py` | Shared test fixtures and helpers. |
| `tests/fixtures/adapters.json` | Saved adapter response fixtures. |
| `tests/js_runtime.py` | JavaScript runtime harness used by site tests. |
| `tests/test_adapters.py` | Adapter conversion and pagination behavior. |
| `tests/test_cloud_failures.py` | Failure handling and cloud/workflow edge cases. |
| `tests/test_history.py` | History dates, removals, reappearances, and deterministic replay. |
| `tests/test_issues.py` | Daily Issue formatting and upsert behavior. |
| `tests/test_pipeline.py` | Collection isolation, raw replacement, status, and output behavior. |
| `tests/test_role.py` | Title normalization and classification rule. |
| `tests/test_site.py` | Site structure, data contract, and browser behavior. |
| `tests/test_source_plan.py` | Configured production/excluded sources and workflow contract. |
| `tests/test_status.py` | Latest-run status calculations. |
| `tests/test_transport.py` | JSON transport, delays, retries, and HTTP failures. |

### Site files

| Path | Purpose |
| --- | --- |
| `index.html` | Today page. |
| `browse.html` | Browse/search/shortlist page. |
| `market.html` | Market history and charts page. |
| `css/styles.css` | Shared site styles, typography, colors, and responsive layout. |
| `js/common.js` | Shared data loading, validation, formatting, links, and shortlist utilities. |
| `js/today.js` | Today page rendering. |
| `js/browse.js` | Browse filters, search, sorting, paging, and shortlist UI. |
| `js/market.js` | Market metrics and analysis rendering. |
| `js/charts.js` | Shared chart rendering helpers. |
| `js/landscape.js` | Employer landscape visualization for Today. |
| `manifest.webmanifest` | Installable web-app metadata and icons. |
| `service-worker.js` | Network-first site/data loading and last-good offline snapshot cache. |
| `assets/favicon.svg` | Site favicon. |
| `assets/icon-192.png` | 192-pixel app icon. |
| `assets/icon-512.png` | 512-pixel app icon. |
| `assets/employers/SOURCES.md` | Employer mark source and attribution registry. |
| `assets/employers/bank-of-america.svg` | Bank of America mark. |
| `assets/employers/bmo.png` | BMO mark. |
| `assets/employers/capital-one.png` | Capital One mark. |
| `assets/employers/fifth-third-bank.png` | Fifth Third Bank mark. |
| `assets/employers/huntington-bank.png` | Huntington Bank mark. |
| `assets/employers/jb-hunt.png` | J.B. Hunt mark. |
| `assets/employers/jpmorgan-chase.png` | JPMorgan Chase mark. |
| `assets/employers/keybank.png` | KeyBank mark. |
| `assets/employers/pepsico.png` | PepsiCo mark. |
| `assets/employers/pnc.svg` | PNC mark. |
| `assets/employers/simmons-bank.png` | Simmons Bank mark. |
| `assets/employers/truist.png` | Truist mark. |
| `assets/employers/tyson-foods.png` | Tyson Foods mark. |
| `assets/employers/us-bank.svg` | U.S. Bank mark. |
| `assets/employers/wells-fargo.png` | Wells Fargo mark. |

### Data and audit evidence

| Path | Purpose |
| --- | --- |
| `data/history.csv` | Current derived row-per-posting history. |
| `data/status.json` | Current derived run time, counts, and status for every configured source. |
| `data/raw/<date>/<source>.json.gz` | Tracked compressed response envelopes, one successful source snapshot per UTC date; the repository currently contains snapshots from November 14 through December 2, 2026. |
| `audit/probe_sources.py` | Bounded source-audit probe utility; not part of scheduled collection. |
| `audit/sources.json` | Saved source-audit request/configuration evidence. |
| `source_audit.md` | Detailed source endpoint and field audit. |
| `SITE_AUDIT.md` | Site audit notes and observed behavior. |
