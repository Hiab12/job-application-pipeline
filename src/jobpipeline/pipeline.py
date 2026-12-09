"""Pipeline orchestration.

``Pipeline.run`` chains the stages: fetch -> dedup -> analyze -> generate -> Notion.
Each stage is isolated: one failing source or offer is logged and counted, and the run
continues with the rest. Only errors that would fail every call (a rejected API key,
no credit) stop the run.

New offers are processed in parallel (``llm.concurrency`` at a time). Each offer goes
through analysis -> documents -> Notion on its own, so its row is saved as soon as it is
ready: an interrupted run keeps everything already processed.

Decision after analysis, with the thresholds from config.yaml:

    score >= min_score                                -> documents, "Ready to apply"
    review_min_score <= score < min_score, low conf.  -> "To review" (no documents)
    anything else                                     -> "Skipped"
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Protocol

from jobpipeline.config import ScoringConfig, Settings
from jobpipeline.cv import load_master_cv
from jobpipeline.documents import DocumentGenerator
from jobpipeline.errors import (
    ConfigError,
    DocumentError,
    LLMError,
    LLMFatalError,
    NotionError,
    SourceError,
)
from jobpipeline.filters import OfferFilter
from jobpipeline.http import build_http_client
from jobpipeline.llm import ClaudeClient, DocumentWriter, OfferAnalyzer, TokenUsage
from jobpipeline.models import (
    ApplicationStatus,
    GeneratedDocuments,
    JobOffer,
    KnownOffers,
    OfferAnalysis,
    ScoredOffer,
)
from jobpipeline.notion import NotionClient, NotionTracker
from jobpipeline.sources import JobSource, build_sources

logger = logging.getLogger(__name__)


class Analyzer(Protocol):
    @property
    def usage(self) -> TokenUsage: ...

    def analyze(self, offer: JobOffer) -> OfferAnalysis: ...


class Generator(Protocol):
    def generate(self, scored: ScoredOffer) -> GeneratedDocuments: ...


class Tracker(Protocol):
    def connect(self) -> None: ...

    def known_offers(self) -> KnownOffers: ...

    def record(self, scored: ScoredOffer) -> str: ...


@dataclass
class RunSummary:
    """Counters and results reported at the end of every run."""

    fetched: int = 0
    filtered_out: int = 0
    already_seen: int = 0
    new: int = 0
    analyzed: int = 0
    matched: int = 0
    to_review: int = 0
    generated: int = 0
    in_notion: int = 0
    errors: int = 0
    duration_s: float = 0.0
    error_messages: list[str] = field(default_factory=list)
    results: list[ScoredOffer] = field(default_factory=list)

    def record_error(self, message: str) -> None:
        self.errors += 1
        self.error_messages.append(message)

    def with_status(self, *statuses: ApplicationStatus) -> list[ScoredOffer]:
        return [r for r in self.results if r.status in statuses]

    def log(self) -> None:
        logger.info(
            "Run finished in %.1fs | fetched=%d filtered_out=%d already_seen=%d new=%d "
            "analyzed=%d matched=%d to_review=%d generated=%d in_notion=%d errors=%d",
            self.duration_s,
            self.fetched,
            self.filtered_out,
            self.already_seen,
            self.new,
            self.analyzed,
            self.matched,
            self.to_review,
            self.generated,
            self.in_notion,
            self.errors,
        )
        for message in self.error_messages:
            logger.warning("Error during run: %s", message)


@dataclass
class _Outcome:
    """What happened to one offer in a worker thread."""

    offer: JobOffer
    scored: ScoredOffer | None = None
    errors: list[str] = field(default_factory=list)


_LABELS = {
    ApplicationStatus.READY: "MATCH ",
    ApplicationStatus.ERROR: "MATCH!",
    ApplicationStatus.TO_REVIEW: "REVIEW",
    ApplicationStatus.SKIPPED: "skip  ",
}


def decide_status(analysis: OfferAnalysis, scoring: ScoringConfig) -> ApplicationStatus:
    """Status before document generation (a match becomes READY once its documents exist)."""
    if analysis.score >= scoring.min_score:
        return ApplicationStatus.READY
    if analysis.score >= scoring.review_min_score and analysis.confidence == "low":
        return ApplicationStatus.TO_REVIEW
    return ApplicationStatus.SKIPPED


class Pipeline:
    """Runs one full pass of the job application pipeline."""

    def __init__(
        self,
        settings: Settings,
        sources: list[JobSource] | None = None,
        analyzer: Analyzer | None = None,
        generator: Generator | None = None,
        tracker: Tracker | None = None,
        *,
        show_details: bool = True,
    ) -> None:
        """
        Args:
            settings: Validated configuration.
            sources, analyzer, generator, tracker: Overrides used by tests. By default
                they are built from the configuration and the API keys. Without Notion
                keys, results stay in the logs and the output folder.
            show_details: Log each offer's title, score and analysis. Turn it off where
                logs are public (GitHub Actions on a public repo): only counts are logged,
                and the details stay in Notion.
        """
        self.settings = settings
        self._sources = sources
        self._analyzer = analyzer
        self._generator = generator
        self._tracker = tracker
        self._show_details = show_details
        self._stop = threading.Event()  # set by a worker hitting a fatal error

    def run(self, *, dry_run: bool = False, limit: int | None = None) -> RunSummary:
        """Execute one pass.

        Args:
            dry_run: Fetch and log offers only: no Claude calls, no files, no Notion writes.
            limit: Maximum number of offers to analyze (caps API costs while testing).

        Raises:
            LLMFatalError: if Claude can't be used at all (bad key, no credit, unknown model).
            SourceError: if every job source failed.
            NotionError: if the Notion database can't be reached.
        """
        summary = RunSummary()
        start = time.perf_counter()
        search = self.settings.config.search
        logger.info(
            "Pipeline started | dry_run=%s limit=%s keywords=%s location=%s",
            dry_run,
            limit,
            search.keywords,
            search.location,
        )

        with ExitStack() as stack:
            http = None
            if self._sources is None or self._tracker is None:
                http = stack.enter_context(build_http_client())
            sources = (
                self._sources if self._sources is not None else build_sources(self.settings, http)
            )
            fetched = self._fetch_offers(sources, summary)
            summary.fetched = len(fetched)

            filtered = OfferFilter(self.settings.config.filters).apply(fetched)
            summary.filtered_out = len(filtered.excluded)
            offers = filtered.kept

            # Notion is the memory of past runs. Connecting first also means a Notion
            # problem stops the run before any Claude cost. Read-only in a dry run.
            tracker = self._connect_tracker(http) if offers else None
            known = tracker.known_offers() if tracker else KnownOffers()
            new_offers = self._keep_new(offers, known, summary)
            selected = new_offers[:limit] if limit else new_offers

            if dry_run:
                self._log_offers(selected)
            elif selected:
                self._build_llm_stages()
                try:
                    self._process_offers(selected, tracker, summary)
                finally:
                    logger.info("Claude usage: %s", self._analyzer.usage.describe())
                self._log_results(summary)
            else:
                logger.info("No new offer since the last run")

        summary.duration_s = time.perf_counter() - start
        summary.log()
        return summary

    # ------------------------------------------------------------------ setup

    def _build_llm_stages(self) -> None:
        """Create the analyzer and generator, sharing one Claude client (one usage count)."""
        if self._analyzer and self._generator:
            return
        config, secrets = self.settings.config, self.settings.secrets
        if secrets.anthropic_api_key is None:
            raise ConfigError("ANTHROPIC_API_KEY is missing in .env")
        client = ClaudeClient(
            secrets.anthropic_api_key.get_secret_value(), max_retries=config.llm.max_retries
        )
        cv = load_master_cv(config.paths.master_cv)
        self._analyzer = self._analyzer or OfferAnalyzer(client, cv, config.llm.analysis_model)
        self._generator = self._generator or DocumentGenerator(
            DocumentWriter(client, cv, config.llm.writer_model),
            cv,
            config.paths.output_dir,
            config.documents.formats,
        )

    def _connect_tracker(self, http) -> Tracker | None:
        tracker = self._tracker
        if tracker is None:
            secrets = self.settings.secrets
            if secrets.missing_for("notion"):
                logger.warning("Notion disabled: keys missing in .env (results stay local)")
                return None
            client = NotionClient(secrets.notion_token.get_secret_value(), http)
            tracker = NotionTracker(client, secrets.notion_database_id.get_secret_value())
        tracker.connect()
        return tracker

    # ------------------------------------------------------------------ fetch

    def _fetch_offers(self, sources: list[JobSource], summary: RunSummary) -> list[JobOffer]:
        """Collect offers from every source, merged by uid. A failing source is skipped."""
        if not sources:
            logger.warning("No job source enabled: add API keys to .env")
            return []

        offers: dict[str, JobOffer] = {}
        failures: list[str] = []
        for source in sources:
            try:
                for offer in source.fetch(self.settings.config.search):
                    offers.setdefault(offer.uid, offer)
            except SourceError as exc:
                logger.error("Source %s failed: %s", source.name, exc)
                summary.record_error(str(exc))
                failures.append(str(exc))
        if failures and len(failures) == len(sources):
            # Nothing could be fetched at all: fail the run so it shows up (red run and
            # email on GitHub) instead of looking like a quiet day with no offers.
            raise SourceError(f"Every job source failed. First error: {failures[0]}")
        return sorted(
            offers.values(),
            key=lambda o: o.published_at.timestamp() if o.published_at else 0.0,
            reverse=True,
        )

    # ------------------------------------------------------------------ dedup

    @staticmethod
    def _keep_new(
        offers: list[JobOffer], known: KnownOffers, summary: RunSummary
    ) -> list[JobOffer]:
        """Drop offers processed in earlier runs, and repeats within this run.

        An offer is a repeat if its uid is known, or if another offer with the same
        company + title was seen (a reposted ad, or the same job found by two keywords
        under different ids). Offers arrive newest first, so the newest copy is kept.
        """
        seen = KnownOffers(uids=set(known.uids), fingerprints=set(known.fingerprints))
        new: list[JobOffer] = []
        for offer in offers:
            if seen.contains(offer):
                continue
            seen.add(offer)
            new.append(offer)
        summary.new = len(new)
        summary.already_seen = len(offers) - len(new)
        logger.info(
            "%d new offers (%d already processed or duplicated)", summary.new, summary.already_seen
        )
        return new

    # ---------------------------------------------------------------- process

    def _process_offers(
        self, offers: list[JobOffer], tracker: Tracker | None, summary: RunSummary
    ) -> None:
        """Process offers in parallel; tally results in the main thread as they finish.

        A fatal error (bad key, no credit) cancels the offers not started yet and is
        re-raised. Offers already running finish, and their rows are saved.
        """
        scoring = self.settings.config.scoring
        workers = min(self.settings.config.llm.concurrency, len(offers))
        logger.info(
            "Processing %d offers, %d at a time (match from %.1f, review from %.1f)",
            len(offers),
            workers,
            scoring.min_score,
            scoring.review_min_score,
        )
        self._stop.clear()
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="offer")
        futures: dict[Future[_Outcome], JobOffer] = {
            pool.submit(self._process_one, offer, tracker): offer for offer in offers
        }
        try:
            for done, future in enumerate(as_completed(futures), 1):
                self._tally(future.result(), summary, done, len(offers))
        except LLMFatalError:
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        pool.shutdown(wait=True)

    def _process_one(self, offer: JobOffer, tracker: Tracker | None) -> _Outcome:
        """Analyze one offer, write its documents if it matches, save its Notion row.

        Runs in a worker thread. Returns what happened; only fatal errors are raised.
        An offer whose analysis failed gets no row, so the next run retries it.
        """
        outcome = _Outcome(offer)
        if self._stop.is_set():  # another worker hit a fatal error: don't start this one
            return outcome
        try:
            analysis = self._analyzer.analyze(offer)
        except LLMFatalError:
            self._stop.set()
            raise
        except LLMError as exc:
            outcome.errors.append(f"{offer.uid}: analysis failed: {exc}")
            return outcome

        status = decide_status(analysis, self.settings.config.scoring)
        scored = outcome.scored = ScoredOffer(offer=offer, analysis=analysis, status=status)

        if status is ApplicationStatus.READY:
            try:
                scored.documents = self._generator.generate(scored)
            except LLMFatalError:
                self._stop.set()
                raise  # nothing saved: the next run redoes this offer from the start
            except (LLMError, DocumentError) as exc:
                scored.status = ApplicationStatus.ERROR
                outcome.errors.append(f"{offer.uid}: documents failed: {exc}")

        if tracker:
            try:
                scored.notion_url = tracker.record(scored)
            except NotionError as exc:
                outcome.errors.append(f"{offer.uid}: Notion failed: {exc}")
        return outcome

    def _tally(self, outcome: _Outcome, summary: RunSummary, done: int, total: int) -> None:
        """Update the summary with one finished offer (main thread only)."""
        for message in outcome.errors:
            logger.error("%s", message)
            summary.record_error(message)
        scored = outcome.scored
        if scored is None:
            return

        summary.analyzed += 1
        summary.results.append(scored)
        summary.matched += scored.status in (ApplicationStatus.READY, ApplicationStatus.ERROR)
        summary.to_review += scored.status is ApplicationStatus.TO_REVIEW
        summary.generated += scored.documents is not None
        summary.in_notion += scored.notion_url is not None

        if self._show_details:
            a = scored.analysis
            logger.info(
                "%3d/%d %s %4.1f/10 (%s confidence) | %s | %s",
                done,
                total,
                _LABELS[scored.status],
                a.score,
                a.confidence,
                scored.offer.title,
                scored.offer.company or "(company not disclosed)",
            )
        elif done % 10 == 0 or done == total:
            logger.info("%d/%d offers processed", done, total)

    # ---------------------------------------------------------------- logging

    def _log_offers(self, offers: list[JobOffer]) -> None:
        if not self._show_details:
            logger.info("%d offers would be analyzed (details hidden)", len(offers))
            return
        for i, offer in enumerate(offers, 1):
            published = offer.published_at.date().isoformat() if offer.published_at else "?"
            logger.info(
                "%3d. [%s] %s | %s | %s | %s\n     %s",
                i,
                offer.source,
                offer.title,
                offer.company or "(company not disclosed)",
                offer.location or "?",
                published,
                offer.url,
            )

    def _log_results(self, summary: RunSummary) -> None:
        if not self._show_details:
            return
        shown = summary.with_status(
            ApplicationStatus.READY, ApplicationStatus.ERROR, ApplicationStatus.TO_REVIEW
        )
        if not shown:
            logger.info("No match and nothing to review in this run")
            return
        logger.info("Results, best first:")
        for r in sorted(shown, key=lambda r: r.analysis.score, reverse=True):
            a = r.analysis
            logger.info(
                "  [%s] %.1f/10 %s | %s\n     Pourquoi : %s\n     Exigences : %s\n"
                "     Lacunes : %s\n     %s%s",
                r.status,
                a.score,
                r.offer.title,
                r.offer.company or "(company not disclosed)",
                a.fit_reasoning,
                "; ".join(a.key_requirements),
                "; ".join(a.gaps) or "aucune",
                r.offer.url,
                (f"\n     Documents : {r.documents.folder}" if r.documents else "")
                + (f"\n     Notion : {r.notion_url}" if r.notion_url else ""),
            )
