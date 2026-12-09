"""Free pre-filter: drops offers that obviously don't fit, before any paid Claude call.

Two rules, both set in config.yaml:

* Title words: an offer is dropped if its title contains one of ``exclude_title_words``
  ("stage", "alternance", "freelance", "senior"...). Matching ignores case and accents,
  and works on whole words, so "intern" does not match "international".
* Contract type: with ``permanent_only``, an offer the source marks as *not* permanent
  (e.g. a fixed-term contract) is dropped. Offers whose contract is unknown are kept,
  since many ads don't state it; Claude still sees the contract when scoring.

Filtering is free and deterministic, so filtered offers are not recorded anywhere: the
next run simply filters them again.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field

from jobpipeline.config import FiltersConfig
from jobpipeline.models import JobOffer, normalize_text

logger = logging.getLogger(__name__)

NOT_PERMANENT = "contrat non CDI"


@dataclass
class FilterResult:
    kept: list[JobOffer] = field(default_factory=list)
    excluded: list[tuple[JobOffer, str]] = field(default_factory=list)

    def reasons(self) -> Counter[str]:
        return Counter(reason for _, reason in self.excluded)


class OfferFilter:
    def __init__(self, config: FiltersConfig) -> None:
        self._permanent_only = config.permanent_only
        # word -> normalized form, padded with spaces for whole-word matching
        self._words = {
            word: f" {normalize_text(word)} "
            for word in config.exclude_title_words
            if normalize_text(word)
        }

    def exclusion_reason(self, offer: JobOffer) -> str | None:
        """The first rule that excludes this offer, or None if it is kept."""
        if self._permanent_only and offer.is_permanent is False:
            return NOT_PERMANENT
        title = f" {normalize_text(offer.title)} "
        for word, pattern in self._words.items():
            if pattern in title:
                return word
        return None

    def apply(self, offers: list[JobOffer]) -> FilterResult:
        result = FilterResult()
        for offer in offers:
            reason = self.exclusion_reason(offer)
            if reason is None:
                result.kept.append(offer)
            else:
                result.excluded.append((offer, reason))
                logger.debug("Filtered out (%s): %s | %s", reason, offer.title, offer.company)
        if result.excluded:
            top = ", ".join(f"{r}: {n}" for r, n in result.reasons().most_common(6))
            logger.info("Pre-filter: %d offers excluded for free (%s)", len(result.excluded), top)
        return result
