# Little Helper: an AI job application pipeline

[![CI](https://github.com/Hiab12/job-application-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/Hiab12/job-application-pipeline/actions/workflows/ci.yml)
[![Job search](https://github.com/Hiab12/job-application-pipeline/actions/workflows/job-search.yml/badge.svg)](https://github.com/Hiab12/job-application-pipeline/actions/workflows/job-search.yml)
![Python 3.11 | 3.12 | 3.13](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![Coverage 96%](https://img.shields.io/badge/coverage-96%25-brightgreen)

Five times a day, this pipeline fetches new job offers, filters out the ones that can't fit,
asks an LLM to score how well each remaining offer matches my CV, writes a tailored one-page CV
and cover letter for the good matches, and files everything in a Notion board. I read, adjust
and apply myself: **nothing is ever submitted automatically.**

## The problem

As a new graduate looking for a permanent ML / data science role in Paris, I was spending most
of my job-search time on two low-value tasks:

1. **Screening.** A search for "Data Scientist" returns dozens of offers a day, and over half
   are internships, apprenticeships, freelance missions or senior roles. Telling them apart
   means opening each one.
2. **Tailoring.** A good application rewrites the CV and the letter for each offer, choosing
   which experience to put first and using the offer's vocabulary. Done by hand, that's 30 to
   45 minutes per application.

This project automates both, and leaves the decisions (and the final read-through) to me.

## How it works

```mermaid
flowchart LR
    A["Adzuna API<br/>4 keywords, Paris"] --> B["Normalize<br/>JobOffer"]
    B --> C{"Free<br/>pre-filter"}
    C -- "internship, freelance,<br/>senior, fixed-term" --> X["dropped"]
    C --> D{"Already in<br/>Notion?"}
    D -- "same id or same<br/>company + title" --> Y["skipped"]
    D --> E["Claude Haiku<br/>requirements, gaps,<br/>fit score /10"]
    E -- "score ≥ 6" --> F["Claude Sonnet<br/>tailored CV + letter"]
    F --> G["ReportLab<br/>one-page PDFs"]
    G --> H[("Notion<br/>Ready to apply")]
    E -- "5–6, partial description" --> I[("Notion<br/>To review")]
    E -- "below" --> J[("Notion<br/>Skipped")]
```

| Stage | What it does | Cost |
|---|---|---|
| **Fetch** | Adzuna API, one search per keyword, normalised into a common `JobOffer` model | free |
| **Pre-filter** | Drops internships, apprenticeships, freelance, fixed-term and senior roles from the title and contract type | free |
| **Deduplicate** | Skips offers already in Notion, by id or by company + title (reposted ads) | free |
| **Analyse** | Claude Haiku extracts the key requirements, my strengths and gaps, and scores the fit with a confidence level | ≈ $0.0005 / offer |
| **Write** | For matches, Claude Sonnet writes a tailored CV and cover letter in the offer's language (French or English) | ≈ $0.05 / match |
| **Render** | ReportLab produces one-page A4 PDFs, shrinking the layout if the content overflows | free |
| **Track** | One Notion row per offer: score, requirements, gaps, link, and the PDFs attached | free |

It runs on **GitHub Actions** five times a day, with no computer switched on.

## Results

From a real run (4 keywords, Paris area, offers from the last 3 days):

| | Offers |
|---|---:|
| Fetched from Adzuna | 109 |
| Removed by the free pre-filter | 54 |
| Already processed in an earlier run | 7 |
| **Sent to Claude** | **48** |

- **Cost:** about **$2 to $6 per month** at a typical pace of 10 to 25 new offers a day. More
  than half the offers never reach the LLM, each offer is analysed exactly once, and the CV is
  prompt-cached across calls.
- **Time:** reviewing an offer in Notion takes a minute instead of opening each ad; a matched
  offer comes with its CV and letter ready to proofread.
- **Quality:** 195 automated tests, 96% coverage, run on every push on Linux and Windows.

## Engineering highlights

**The LLM writes the wording; the code owns the facts.** The tailored CV is not free text. The
model returns structured JSON that references experiences by their id in my master CV, so job
titles, companies, dates, schools and contact details are always copied from the source, never
typed by the model. An unknown id rejects the answer, skills not found in the CV are removed,
and the gaps found during analysis are passed to the writer as "never claim these".

**Structured, validated outputs.** Every Claude answer is constrained to a JSON schema
generated from a Pydantic model, then validated again on arrival. The score is the last field
of the schema, so the model lists requirements, strengths and gaps *before* deciding on it.

**Honest scores on partial data.** Adzuna only returns the first few hundred characters of an
offer. Instead of letting the model hedge every score towards 5, it scores the visible evidence
on the full scale and reports a separate confidence level. Borderline offers with low
confidence become "To review" rather than being dropped.

**Cheap by design.** A free rule-based filter runs before any paid call, deduplication against
Notion means each offer is paid for once, a small model scores and a stronger one only writes
for matches, and offers are processed four at a time.

**Built to run unattended.** Each offer is analysed, rendered and saved on its own, so an
interrupted run loses nothing. Rate limits and server errors are retried with backoff. A
failure that would affect every offer (expired key, no credit, all sources down) fails the
run, so GitHub sends an email, while a single failed offer is logged and retried next time.

**Private by default on a public repo.** API keys and the CV are GitHub Secrets, and the CV is
rebuilt on the runner's temporary disk for each run. Because logs of public repositories are
public, the scheduled runs log only counts: offer titles, scores and analyses live in Notion.

More detail on every stage: [docs/how-it-works.md](docs/how-it-works.md).

## Tech stack

Python 3.11+ · Anthropic Claude API (Haiku 5.5, Sonnet 5.5) · Pydantic · httpx · ReportLab ·
Notion API · Adzuna API · pytest · ruff · GitHub Actions

## Run it yourself

Requires Python 3.11+, and free accounts on [Adzuna](https://developer.adzuna.com),
[Anthropic](https://console.anthropic.com) and [Notion](https://www.notion.com).

```bash
git clone https://github.com/Hiab12/job-application-pipeline.git
cd job-application-pipeline
python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

cp .env.example .env                   # add your API keys
cp data/master_cv.example.yaml data/master_cv.yaml   # write your CV
python -m jobpipeline --check-cv       # validate it
python -m jobpipeline --setup-notion "<Notion page URL>"   # create the tracker database
python -m jobpipeline --dry-run        # fetch and filter, no paid call
python -m jobpipeline --limit 3        # first real run on 3 offers
```

Search keywords, location, filters, score thresholds and models are set in
[`config.yaml`](config.yaml). To schedule it, add the six secrets listed in
[docs/how-it-works.md](docs/how-it-works.md#scheduled-runs-github-actions) to your fork.

## Limitations

- **Partial descriptions.** Adzuna only provides a snippet of each offer, so many analyses
  are low-confidence. The full offer is one click away in Notion.
- **One source.** France Travail's offers API was integrated first, then removed: it is
  currently closed to new individual users (the code is in the Git history). LinkedIn and Indeed have
  no public job search API, and scraping them is excluded by design.
- **The documents need a human read.** The safeguards prevent invented facts, but tone and
  emphasis are still worth checking before sending.

## Next steps

- Generate the CV and letter **on demand**, when an offer is moved to "Apply" in Notion, so
  documents are only paid for offers I actually apply to.
- **Manual import**: paste any offer (LinkedIn, Welcome to the Jungle) to score it and get
  tailored documents.
- More sources through the existing `JobSource` interface (for example Jooble).

## Project structure

```
src/jobpipeline/
├── sources/      # job boards: common interface + Adzuna
├── filters.py    # free pre-filter
├── llm/          # Claude client, analyzer, writer, prompts (Markdown)
├── documents/    # PDF and Word rendering
├── notion/       # Notion client and tracker
├── pipeline.py   # orchestration: parallel processing, run summary
├── cv.py         # master CV schema and validation
├── config.py     # config.yaml + secrets, validated at startup
└── __main__.py   # command line
tests/            # 195 tests, external APIs simulated
docs/             # detailed documentation
.github/workflows/  # ci.yml (tests) and job-search.yml (scheduled runs)
```

## Author

**Hiba El Harrab**, engineer (Polytech Nancy and Mines Rabat), looking for a permanent
machine learning role in France. [LinkedIn](https://www.linkedin.com/in/hiba-el-harrab-58187b216/)
