# Job Application Pipeline

[![CI](https://github.com/Hiab12/job-application-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/Hiab12/job-application-pipeline/actions/workflows/ci.yml)
![Python 3.11 | 3.12 | 3.13](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![Coverage 95%](https://img.shields.io/badge/coverage-95%25-brightgreen)

An automated assistant for job hunting. Every few hours it fetches new job offers
from Adzuna, uses Claude to score how well each one matches my
CV, writes a tailored one-page CV and cover letter for the good matches, and logs
everything in a Notion database. I review and apply manually: nothing is ever
submitted automatically.

```
Adzuna ─► normalize ─► dedup ─► score (Claude) ─► CV + letter (.docx) ─► Notion
                                      │ borderline, partial description ─► "To review"
                                      └─► below thresholds ─► "Skipped"
```

## Data sources

| Source | Access | Notes |
|---|---|---|
| Adzuna | Free keys, instant | Aggregates many French job boards. Returns a description snippet; the full offer is behind the link. |

Sources share one interface (`sources/base.py`), so adding a board means writing one class.
France Travail's Offres d'emploi API was implemented first, then removed: since 2026 it is no
longer open to individual use. The implementation remains in the Git history.

## Status

| Step | Feature | Status |
|---|---|---|
| 1 | Project skeleton: config, logging, models, CLI | ✅ |
| 2 | France Travail source (removed: API closed to individuals) | ✅ |
| 3 | Adzuna source | ✅ |
| 4 | Structured master CV | ✅ |
| 5 | Offer analysis and scoring | ✅ |
| 6 | CV and cover letter generation | ✅ |
| 7 | Notion integration | ✅ |
| 8 | Deduplication | ✅ |
| 9 | Pipeline orchestration (error isolation, run summary) | ✅ |
| 10 | Tests and CI (GitHub Actions, 3 Python versions + Windows) | ✅ |
| 11 | Scheduled runs on GitHub Actions (every 4 hours, private logs) | ✅ |

## Quick start

Requires Python 3.11+.

```bash
git clone <repo-url> && cd job-application-pipeline
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

cp .env.example .env               # then fill in your API keys
cp data/master_cv.example.yaml data/master_cv.yaml   # then fill in your CV
python -m jobpipeline --check-cv   # validate the CV
python -m jobpipeline --dry-run    # check the setup without any paid call
```

## Configuration

Settings are split by sensitivity:

| File | Contains | Committed? |
|---|---|---|
| `config.yaml` | Keywords, location, minimum score, models, paths | Yes |
| `.env` | API keys | No (gitignored) |
| `data/master_cv.yaml` | Full CV, the source for tailored versions | No (gitignored) |

Both are validated at startup. A typo or an invalid value stops the run immediately
with the exact field at fault, for example `search.max_age_days: must be one of (1, 3, 7, 14, 31)`.

On GitHub Actions, the keys from `.env` are stored as repository secrets with the same names.

## Usage

```bash
python -m jobpipeline              # full run
python -m jobpipeline --dry-run    # fetch and log only: no Claude calls, no files, no Notion
python -m jobpipeline --limit 3    # analyze at most 3 offers (caps API costs)
python -m jobpipeline --log-level DEBUG
python -m jobpipeline --check-cv   # validate data/master_cv.yaml and print a summary
python -m jobpipeline --setup-notion <page URL>   # create the Notion tracker database
```

## Offer analysis

Each offer is sent to Claude with the master CV. Claude returns a structured analysis: the
offer's language, its 3 to 8 key requirements, the candidate's strengths and gaps for each,
whether the description was complete, a short justification, and a score out of 10. Offers
below `scoring.min_score` are skipped.

- **Structured output.** Claude must answer through a tool whose input schema is the
  `OfferAnalysis` Pydantic model, so the answer is always valid, typed data.
- **Calibrated scores.** The score is the last field, so Claude lists strengths and gaps
  before deciding. The scale, hard caps (e.g. 5+ years required) and the rule "never assume a
  skill the CV doesn't show" are in `llm/prompts/analyze_system.md`.
- **Cheap by design.** A small, fast model scores every offer; the CV is marked for prompt
  caching. Token usage is logged at the end of every run.
- **Confidence, not compressed scores.** Some offers come as short snippets. Claude scores the
  visible evidence on the full scale and reports a `high`/`low` confidence separately.

| Result | Status | Documents |
|---|---|---|
| score ≥ `min_score` | Ready to apply | Yes |
| `review_min_score` ≤ score < `min_score`, low confidence | To review | No |
| anything else | Skipped | No |

- **Failures stay local.** One failed analysis is logged and skipped. A rejected key, missing
  credit or unknown model stops the run at once, since every other call would fail too.

## Tailored documents

For each match, a stronger model writes a one-page CV and a cover letter in the offer's
language (French or English), saved as PDF in one folder per offer:

```
output/2026-11-06_hachette-livre_ingenieur-ia-generative/
├── CV_Hiba_El_Harrab.pdf
└── Lettre_de_motivation_Hiba_El_Harrab.pdf
```

PDFs are generated directly with ReportLab (pure Python), so no Word or LibreOffice is
needed and the output is identical on Windows and on GitHub Actions. If a CV overflows, the
whole layout is scaled down step by step until it fits on one A4 page. Editable Word copies
can be added with `documents.formats: ["pdf", "docx"]` in `config.yaml`.

Claude writes the *content*; the code keeps control of the *facts*:
- Entries are referenced by their id in the master CV, so job titles, companies, dates,
  education and contact details are always copied from the CV, never typed by the model.
  An unknown id rejects the whole answer.
- Skills are checked against the CV; any skill not found in it is dropped and logged.
- The gaps found during analysis are passed to the writer as "never claim these".
- Layout is fixed in code (`documents/`), so every CV has the same style.

## Scheduled runs (GitHub Actions)

`.github/workflows/job-search.yml` runs the pipeline five times a day (about 6:20, 10:20,
14:20, 18:20 and 22:20, Paris time), with no computer switched on. It can also be started by
hand from the **Actions** tab (**Job search** > **Run workflow**), with optional *dry run* and
*limit* options.

**Setup, once:** in the repository, open **Settings > Secrets and variables > Actions** and
add six repository secrets:

| Secret | Value |
|---|---|
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Adzuna keys |
| `ANTHROPIC_API_KEY` | Claude API key |
| `NOTION_TOKEN`, `NOTION_DATABASE_ID` | Notion integration and database |
| `MASTER_CV_YAML` | The full content of `data/master_cv.yaml` |

**How it is built:**

- **Secrets never touch the code.** Keys are injected as environment variables; the CV is
  rebuilt from its secret into the runner's temporary disk, validated, and deleted with the
  machine at the end of the run.
- **Private logs on a public repository.** Anyone can read the logs of a public repo, so on
  GitHub Actions the pipeline logs only counts (`fetched`, `new`, `matched`...), never offer
  titles, scores or analyses. Those live in Notion. A counts table is also shown on each run's
  page.
- **Saved as you go.** Each offer goes through analysis, documents and Notion on its own, so
  an interrupted run keeps every offer already processed.
- **Parallel.** Offers are processed 4 at a time (`llm.concurrency`), so a run with 50 new
  offers takes about a minute and a half instead of six.
- **Failures are visible.** If Claude can't be used (key expired, no credit), or if every job
  source fails, the run fails and GitHub sends an email. A single failed offer only counts as
  an error and is retried on the next run when possible.
- **No overlap.** Two runs never process the same offers at once (`concurrency: job-search`).

GitHub pauses scheduled workflows of public repositories after 60 days without a commit, and
sends an email; one click in the Actions tab re-enables it.

## Notion tracker

Every analyzed offer becomes a row in a Notion database, with its score, confidence, key
requirements, gaps, link, and the full analysis in the page body. Matches get their CV and
cover letter uploaded into the row, so they open from any device. Skipped offers get a row
too: the database is the record of what was already processed.

Setup, once:
1. Create an internal integration at notion.so/profile/integrations and put its token in
   `.env` as `NOTION_TOKEN`.
2. Create an empty page and share it with the integration (page menu ••• > Connections).
3. Run `python -m jobpipeline --setup-notion <page URL>`. It creates the database with every
   column already configured and prints the `NOTION_DATABASE_ID` line to add to `.env`.

At the start of each run, the pipeline checks the database's columns, so a Notion problem
stops the run before any paid Claude call. The client targets Notion API version
`2026-03-11` (databases with data sources, direct file uploads).

## Pre-filter

Before any paid call, a free filter drops offers that obviously don't fit, configured in
the `filters` section of `config.yaml`:

- **Title words**: internships, apprenticeships, freelance, fixed-term, PhD and senior/lead
  roles (`stage`, `alternance`, `freelance`, `cdd`, `senior`, `lead`...). Matching ignores
  case and accents and works on whole words, so `intern` doesn't match `international`.
- **Contract type**: with `permanent_only: true`, offers the source marks as fixed-term are
  dropped. Offers that don't state their contract are kept and judged by Claude.

On a real batch of 115 Paris offers, it removed 63 before Claude, more than half the cost.
The filter is deliberately cautious: a wrongly excluded offer is never seen, while a wrongly
kept one only costs a cheap analysis.

## Deduplication

Each run only pays for offers it has never seen. Before any Claude call, the pipeline reads
the Notion database (paginated, archived rows included) and skips an offer when:

- its **id** is already there (`adzuna:5955709584`), i.e. it was processed in an earlier run;
- its **fingerprint** (normalised company + title, e.g. `capgemini|data scientist`) is
  already there, which catches the same job reposted under a new id;
- the same fingerprint appeared earlier in the current run (the same ad found by two
  keywords). Offers are sorted newest first, so the newest copy is kept.

Offers without a company name are matched by id only, since their titles alone would
collide. Fingerprints are rebuilt from the Company and Role columns, so no extra column is
needed. An offer whose analysis failed has no row, so it is simply retried next run.
Each offer is therefore scored exactly once, and the run summary reports
`fetched`, `already_seen` and `new`.

Without Notion keys there is no memory between runs, and every fetched offer counts as new.

## Master CV

`data/master_cv.yaml` is the single source of truth for every generated document. It lists
everything worth saying, in French and English, including more than fits on one page. For each
offer, Claude selects and rephrases the most relevant parts, and is never allowed to add
anything that isn't in this file. See `data/master_cv.example.yaml` for the format.

Exit codes: `0` run completed, `1` fatal error, `2` invalid configuration.
Logs go to the console and to `logs/pipeline.log` (rotating, 5 x 1 MB).

## Project structure

```
src/jobpipeline/
├── __main__.py       # CLI entry point
├── config.py         # config.yaml + .env loading and validation
├── cv.py             # master CV schema, validation and text rendering
├── documents/        # PDF (ReportLab) and Word rendering, one-page fit, file naming
├── errors.py         # exception hierarchy
├── filters.py        # free pre-filter: title words and contract type
├── http.py           # shared HTTP client + retry policy (429, 5xx, network errors)
├── llm/
│   ├── client.py     # Claude API wrapper: structured output, error mapping, token usage
│   ├── analyzer.py   # offer analysis and scoring
│   ├── writer.py     # tailored CV and cover letter content, with truthfulness checks
│   └── prompts/      # prompts as Markdown files
├── logging_setup.py  # console + rotating file logs
├── models.py         # JobOffer, OfferAnalysis, normalization helpers
├── notion/
│   ├── client.py     # minimal Notion API client: databases, pages, file uploads
│   └── tracker.py    # database schema, one row per offer, page content
├── pipeline.py       # orchestration and run summary
└── sources/
    ├── base.py            # JobSource interface + shared per-keyword loop
    └── adzuna.py          # Adzuna API (pagination, HTML cleanup)
tests/                # pytest suite, external APIs simulated with httpx.MockTransport
.github/workflows/    # ci.yml: lint + tests on every push; job-search.yml: scheduled runs
```

## Development

```bash
pytest                       # run the tests
pytest --cov=jobpipeline     # with coverage
ruff check .                 # lint
ruff format .                # format
```

### Testing approach

The suite (about 190 tests, 95% coverage, under 3 seconds) never touches the network and
needs no API key:

- **External APIs are simulated.** Adzuna and Notion run against `httpx.MockTransport`
  fakes that reproduce their real responses, pagination and error codes. Claude is
  replaced by a fake SDK client, so prompts, schemas and error handling are tested without
  any call.
- **Real files are rendered.** PDF and Word documents are generated in temporary folders and
  checked: content, file names, and that the CV and letter fit on one page.
- **Personal data stays out.** Tests use `data/master_cv.example.yaml` (a fictional
  person), never the real CV.

### Continuous integration

Every push and pull request runs `.github/workflows/ci.yml`: lint (ruff), formatting check,
and the full test suite with coverage, on Python 3.11, 3.12 and 3.13 (Linux) and on Windows.
`.gitattributes` stores every text file with LF line endings, so Windows and Linux see
identical files.

## Design choices

- **Config is validated, not just read.** Pydantic models reject unknown keys and out-of-range values at startup.
- **Secrets never touch the code or the logs.** Keys are `SecretStr`, which prints as `**********`.
- **Sources share one model.** Each API is converted into `JobOffer`, so later stages don't depend on any provider's format.
- **Failures stay local.** A failing keyword doesn't stop the other keywords, and a failing source doesn't stop the other sources. Every error is counted in the run summary.
- **Network calls are resilient.** Rate limits and temporary server errors are retried with exponential backoff, honouring the server's `Retry-After` header.
- **No network in tests.** API responses are simulated, so the suite runs in under a second and never needs real keys.
- **Expected errors are typed.** Everything raised on purpose inherits from `PipelineError`, which separates operational failures from bugs.
