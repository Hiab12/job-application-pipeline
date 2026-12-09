# How it works

Detailed documentation of each stage. For the overview, see the [README](../README.md).

- [Configuration](#configuration)
- [Job sources](#job-sources)
- [Pre-filter](#pre-filter)
- [Deduplication](#deduplication)
- [Offer analysis](#offer-analysis)
- [Tailored documents](#tailored-documents)
- [Master CV](#master-cv)
- [Notion tracker](#notion-tracker)
- [Processing and failures](#processing-and-failures)
- [Scheduled runs (GitHub Actions)](#scheduled-runs-github-actions)
- [Command line](#command-line)
- [Testing and CI](#testing-and-ci)

## Configuration

Settings are split by sensitivity:

| File | Contains | Committed |
|---|---|---|
| `config.yaml` | Keywords, location, filters, score thresholds, models, paths | Yes |
| `.env` | API keys (on GitHub: repository secrets with the same names) | No |
| `data/master_cv.yaml` | The full CV, source of every tailored document | No |

Everything is validated at startup with Pydantic: unknown keys, out-of-range values and
missing translations stop the run immediately, with the exact field at fault
(`scoring.min_score: Input should be less than or equal to 10`). API keys are `SecretStr`,
so they never appear in logs or tracebacks.

## Job sources

Each source implements `JobSource` (`sources/base.py`) and converts its API's format into the
common `JobOffer` model, so no later stage depends on a provider. The base class runs one
search per keyword, merges the results by id, and isolates failures: a failing keyword is
logged and skipped, while rejected API keys stop the source at once.

**Adzuna** aggregates many French job boards. The source paginates (50 results per page,
always requested at full size because Adzuna computes offsets from the page size), strips the
HTML highlighting Adzuna adds to titles, translates contract codes, and ignores Adzuna's own
salary *estimates*, which are not the employer's. Adzuna returns only the start of each
description; the full offer is behind the link.

**France Travail** was the first source: OAuth2 client credentials with token caching and
renewal. Its offers API is currently closed to new individual users, so it was removed; the
implementation is in the Git history.

All HTTP calls share one client and a retry policy: rate limits (429), server errors (5xx)
and network errors are retried with exponential backoff, honouring `Retry-After`.

## Pre-filter

Before any paid call, a free rule-based filter (`filters.py`) drops offers that can't fit,
configured in the `filters` section of `config.yaml`:

- **Title words**: internships, apprenticeships, freelance, fixed-term, PhD and senior/lead
  roles (`stage`, `alternance`, `freelance`, `cdd`, `senior`, `lead`...). Matching ignores
  case and accents and works on whole words, so `intern` doesn't match `international` and
  `lead` doesn't match `leading`.
- **Contract type**: with `permanent_only: true`, offers the source marks as fixed-term are
  dropped. Offers that don't state their contract are kept and judged by Claude.

On a real batch of 109 offers it removed 54. The filter is deliberately cautious: a wrongly
excluded offer is never seen, while a wrongly kept one only costs a cheap analysis.
`--log-level DEBUG` lists every excluded offer with its reason.

## Deduplication

Each offer is paid for once. Before any Claude call, the pipeline reads the Notion database
(paginated, archived rows included) and skips an offer when:

- its **id** is already there (`adzuna:5955709584`): it was processed in an earlier run;
- its **fingerprint** (normalised company + title, e.g. `capgemini|data scientist`) is
  already there: the same job reposted under a new id;
- the same fingerprint appeared earlier in the current run: the same ad found by two
  keywords. Offers are sorted newest first, so the newest copy is kept.

Normalisation removes accents, punctuation, gender markers (`H/F`, `(F/H)`), inclusive
suffixes (`ingénieur(e)`) and legal forms (`SAS`, `France`, `Groupe`). Offers without a
company name are matched by id only, since titles alone would collide. Fingerprints are
rebuilt from the Company and Role columns, so no extra column is needed.

## Offer analysis

Each new offer is sent to **Claude Haiku** with the master CV (`llm/analyzer.py`). The answer
follows the `OfferAnalysis` schema:

| Field | Content |
|---|---|
| `language` | Language of the offer (`fr` or `en`), used for the documents |
| `summary` | One sentence describing the role |
| `key_requirements` | The 3 to 8 most important requirements |
| `strengths` / `gaps` | Requirements met (with evidence from the CV) and not met |
| `description_complete` | Whether the description was cut off |
| `fit_reasoning` | Two or three sentences explaining the score |
| `confidence` | `low` if missing information could move the score by 2 points or more |
| `score` | Fit from 0 to 10 |

**Structured outputs.** The request carries a JSON schema generated from the Pydantic model
(`output_config.format`), so the answer is always parseable JSON of the right shape.
Constraints the API doesn't enforce (a score between 0 and 10) are moved into the field
descriptions by `anthropic.transform_schema`, and Pydantic checks them again on arrival.

**Calibration.** The prompt (`llm/prompts/analyze_system.md`) defines the scale, hard caps
(5+ years of experience required: at most 4; internship or apprenticeship: at most 3) and the
rule that a skill the CV doesn't show is a gap, never an assumption. The score is the last
field, so the model reasons before deciding.

**Decision**, with the thresholds from `config.yaml`:

| Result | Status | Documents |
|---|---|---|
| score ≥ `min_score` (6) | Ready to apply | Yes |
| `review_min_score` (5) ≤ score < 6, low confidence | To review | No |
| anything else | Skipped | No |

The CV is sent as a cached system block, so repeated calls read it from the prompt cache.
Token usage is logged at the end of every run.

## Tailored documents

For each match, **Claude Sonnet** writes the content of a one-page CV and a cover letter in
the offer's language (`llm/writer.py`, prompt in `llm/prompts/write_system.md`), as an
`ApplicationContent` object: a headline, a summary, skill lines, the experiences to show (by
id) with rephrased bullets, and the letter's paragraphs.

**Truthfulness is enforced by code, not only by the prompt:**

- Experiences are referenced by their id in the master CV. Titles, companies, dates,
  education, languages and contact details are copied from the CV by the renderer, never
  written by the model. An unknown id rejects the whole answer.
- Every skill is checked against the CV's skills and technologies; unknown ones are removed.
- The gaps found during analysis are passed to the writer as "never claim these".

**Rendering** (`documents/`) uses ReportLab, in pure Python, so the output is identical on
Windows and on GitHub Actions without Word or LibreOffice. The CV is fitted to one A4 page:
if it overflows, every font size and spacing is scaled down step by step (to 85% at most).
Files go into one folder per offer, with clean names for recruiters:

```
output/2026-12-09_ingeniance_developpeur-python-data-engineer-mlops-f/
├── CV_Hiba_El_Harrab.pdf
└── Lettre_de_motivation_Hiba_El_Harrab.pdf
```

Editable Word copies can be added with `documents.formats: ["pdf", "docx"]`.

## Master CV

`data/master_cv.yaml` is the single source of truth for every document. It lists everything
worth saying, in French and English, including more than fits on one page; the writer selects
and rephrases from it, and can't add anything. Dates are validated, every text needs both
languages, and entry ids must be unique. `python -m jobpipeline --check-cv` validates it.
`data/master_cv.example.yaml` shows the format with a fictional person.

## Notion tracker

Every analysed offer becomes a row in a Notion database (`notion/`): role, company, status,
score, confidence, location, contract, salary, key requirements, gaps, reasoning, link, dates,
and the CV and letter uploaded as files. The page body holds the full analysis and the offer
text. Skipped offers get a row too: the database is the memory used for deduplication.

Setup, once:

1. Create an internal connection in Notion's developer portal and put its token in `.env` as
   `NOTION_TOKEN`.
2. Create an empty page and give the connection access to it (page menu ••• > Connections).
3. Run `python -m jobpipeline --setup-notion "<page URL>"`. It creates the database with every
   column configured and prints the `NOTION_DATABASE_ID` line for `.env`.

At the start of each run, the pipeline checks the database's columns, so a Notion problem
stops the run before any paid call. The client targets Notion API version `2026-03-11`
(databases with data sources, direct file uploads).

## Processing and failures

New offers are processed **in parallel**, `llm.concurrency` at a time (4 by default). Each
offer goes through analysis, documents and Notion on its own, so its row is saved as soon as
it's ready, and an interrupted run keeps everything already processed.

| Failure | Effect |
|---|---|
| One keyword search fails | Logged; other keywords and sources continue |
| Every source fails | The run fails (exit code 1) |
| One analysis fails | Logged; no row, so the offer is retried next run |
| Documents fail for a match | Row saved with status "Error" |
| Notion fails for one offer | Logged; the documents stay in `output/` |
| Key rejected, no credit, unknown model | Offers not started are cancelled; the run fails |

Exit codes: `0` run completed (single failures are in the summary), `1` fatal error,
`2` invalid configuration.

## Scheduled runs (GitHub Actions)

`.github/workflows/job-search.yml` runs the pipeline at about 6:20, 10:20, 14:20, 18:20 and
22:20 Paris time. It can also be started by hand from the **Actions** tab (**Job search** >
**Run workflow**), with optional *dry run* and *limit* inputs.

Setup, once: **Settings > Secrets and variables > Actions**, then add six repository secrets:

| Secret | Value |
|---|---|
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Adzuna keys |
| `ANTHROPIC_API_KEY` | Claude API key |
| `NOTION_TOKEN`, `NOTION_DATABASE_ID` | Notion connection and database |
| `MASTER_CV_YAML` | The full content of `data/master_cv.yaml` |

- **Secrets never touch the code.** Keys are passed as environment variables. The CV is
  written from its secret to the runner's temporary disk, validated, and deleted with the
  machine.
- **Private logs.** Logs of public repositories are public, so on GitHub Actions the pipeline
  logs only counts, never offer titles, scores or analyses. Each run's page shows a counts
  table. Locally, `--hide-details` does the same.
- **No overlap.** A concurrency group prevents two runs from processing the same offers.

GitHub pauses scheduled workflows of public repositories after 60 days without a commit and
sends an email; one click in the Actions tab re-enables it.

## Command line

```bash
python -m jobpipeline                    # full run
python -m jobpipeline --dry-run          # fetch, filter, deduplicate and list: nothing paid or saved
python -m jobpipeline --limit 3          # process at most 3 new offers
python -m jobpipeline --hide-details     # log counts only
python -m jobpipeline --log-level DEBUG  # also list excluded offers
python -m jobpipeline --check-cv         # validate the master CV
python -m jobpipeline --setup-notion "<page URL>"   # create the Notion database
```

Logs go to the console and to `logs/pipeline.log` (rotating, 5 × 1 MB).

## Testing and CI

```bash
pytest                      # 195 tests, a few seconds
pytest --cov=jobpipeline    # with coverage (96%)
ruff check . && ruff format --check .
```

The suite never touches the network and needs no API key:

- **External APIs are simulated.** Adzuna and Notion run against `httpx.MockTransport` fakes
  that reproduce their responses, pagination and error codes; Claude is replaced by a fake SDK
  client. Prompts, schemas, error mapping, retries and token renewal are all tested.
- **Real files are rendered.** PDFs and Word files are generated in temporary folders and
  checked: content, file names, and that the CV and letter fit on one page.
- **Concurrency is tested**: offers really run in parallel, rows are saved before the run
  ends, and a fatal error cancels the offers not started yet.
- **Personal data stays out.** Tests use the fictional example CV.

`.github/workflows/ci.yml` runs lint, the formatting check and the tests with coverage on
every push and pull request, on Python 3.11, 3.12 and 3.13 (Linux) and on Windows.
`.gitattributes` stores every text file with LF line endings, so all platforms see identical
files.
