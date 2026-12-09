"""Tests for the free pre-filter."""

from __future__ import annotations

import pytest

from jobpipeline.config import FiltersConfig
from jobpipeline.filters import NOT_PERMANENT, OfferFilter
from jobpipeline.models import JobOffer, OfferSource


def offer(title: str, is_permanent: bool | None = None) -> JobOffer:
    return JobOffer(
        source=OfferSource.ADZUNA,
        source_id=title,
        title=title,
        company="Acme",
        url="https://example.com",
        is_permanent=is_permanent,
    )


@pytest.fixture
def default_filter() -> OfferFilter:
    return OfferFilter(FiltersConfig())


@pytest.mark.parametrize(
    "title, reason",
    [
        ("Stage - Data Scientist H/F", "stage"),
        ("STAGE – Ingénieur IA (H/F) – 6 mois", "stage"),
        ("Stagiaire AI Engineer H/F", "stagiaire"),
        ("Machine Learning Engineer Intern - Radar", "intern"),
        ("Alternance : chargé(e) de projet IA", "alternance"),
        ("Développeur Python (Apprentissage/Alternance)", "alternance"),
        ("AI Engineer - Freelance", "freelance"),
        ("Data scientist (CDD)", "cdd"),
        ("Ingénieur IA en Thèse CIFRE", "these"),  # accents ignored
        ("Senior Deep Learning Scientist", "senior"),
        ("Lead Data Scientist F/H (CDI)", "lead"),
        ("Architecte IA Agentique - Lead / Principal", "lead"),
        ("Head of Data", "head of"),
    ],
)
def test_titles_that_are_excluded(default_filter, title, reason):
    assert default_filter.exclusion_reason(offer(title)) == reason


@pytest.mark.parametrize(
    "title",
    [
        "Data Scientist F/H (CDI)",
        "AI Engineer (GenAI / LLM / Agentic) - F/H",
        "Data Engineer Junior (H/F) - CDI",
        "Consultant International Data",  # "intern" must not match "international"
        "Leading AI startup hires ML Engineer",  # "lead" must not match "leading"
        "Ingénieur Machine Learning - Mise en scène de données",  # not "stage"
    ],
)
def test_titles_that_are_kept(default_filter, title):
    assert default_filter.exclusion_reason(offer(title)) is None


def test_fixed_term_contract_is_excluded_but_unknown_is_kept(default_filter):
    assert default_filter.exclusion_reason(offer("Data Scientist", False)) == NOT_PERMANENT
    assert default_filter.exclusion_reason(offer("Data Scientist", None)) is None
    assert default_filter.exclusion_reason(offer("Data Scientist", True)) is None


def test_contract_rule_can_be_disabled():
    f = OfferFilter(FiltersConfig(permanent_only=False, exclude_title_words=[]))
    assert f.exclusion_reason(offer("Stage Data", False)) is None


def test_custom_words_and_multi_word_phrases():
    f = OfferFilter(FiltersConfig(exclude_title_words=["Product Owner", "  "]))
    assert f.exclusion_reason(offer("AI Product Owner F/H")) == "Product Owner"
    assert f.exclusion_reason(offer("Product Manager")) is None


def test_apply_splits_offers_and_counts_reasons(default_filter):
    offers = [offer("Stage A"), offer("Stage B"), offer("Senior C"), offer("Data Scientist")]
    result = default_filter.apply(offers)

    assert [o.title for o in result.kept] == ["Data Scientist"]
    assert result.reasons() == {"stage": 2, "senior": 1}
