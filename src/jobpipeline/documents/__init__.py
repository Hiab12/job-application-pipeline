"""Turns a matched offer into a tailored CV and cover letter (PDF, and optionally .docx)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Protocol

from jobpipeline.cv import MasterCV
from jobpipeline.documents.cv_renderer import render_cv
from jobpipeline.documents.letter_renderer import render_cover_letter
from jobpipeline.documents.pdf_renderer import render_cover_letter_pdf, render_cv_pdf
from jobpipeline.documents.styling import file_safe, slugify
from jobpipeline.errors import DocumentError
from jobpipeline.models import ApplicationContent, GeneratedDocuments, ScoredOffer

__all__ = [
    "DocumentGenerator",
    "render_cover_letter",
    "render_cover_letter_pdf",
    "render_cv",
    "render_cv_pdf",
]

# format -> (CV renderer, letter renderer)
RENDERERS: dict[str, tuple[Callable, Callable]] = {
    "pdf": (render_cv_pdf, render_cover_letter_pdf),
    "docx": (render_cv, render_cover_letter),
}
FILE_NAMES = {
    "fr": ("CV_{name}.{ext}", "Lettre_de_motivation_{name}.{ext}"),
    "en": ("CV_{name}.{ext}", "Cover_letter_{name}.{ext}"),
}


class ContentWriter(Protocol):
    def write(self, scored: ScoredOffer) -> ApplicationContent: ...


class DocumentGenerator:
    """Writes the content with Claude once, then renders it in each configured format.

    Folder: ``output/2026-11-06_hachette-livre_ingenieur-ia-generative/``, so the files sent
    to recruiters keep clean names (``CV_Hiba_El_Harrab.pdf``).
    """

    def __init__(
        self,
        writer: ContentWriter,
        cv: MasterCV,
        output_dir: Path,
        formats: Sequence[str] = ("pdf",),
    ) -> None:
        unknown = set(formats) - RENDERERS.keys()
        if unknown or not formats:
            raise ValueError(f"Unsupported document formats: {sorted(unknown) or 'none given'}")
        self._writer = writer
        self._cv = cv
        self._output_dir = output_dir
        self._formats = list(formats)

    def generate(self, scored: ScoredOffer, today: date | None = None) -> GeneratedDocuments:
        """
        Raises:
            LLMFatalError / LLMError: from the writer.
            DocumentError: if the files couldn't be written.
        """
        content = self._writer.write(scored)
        today = today or date.today()
        lang = scored.analysis.language
        offer = scored.offer
        folder = self._output_dir / (
            f"{today.isoformat()}_{slugify(offer.company or 'entreprise', 25)}"
            f"_{slugify(offer.title, 40)}"
        )
        name = file_safe(self._cv.personal.name)

        files: list[tuple[Path, Path]] = []
        for ext in self._formats:
            render_cv_fn, render_letter_fn = RENDERERS[ext]
            cv_name, letter_name = (n.format(name=name, ext=ext) for n in FILE_NAMES[lang])
            try:
                cv_path = render_cv_fn(self._cv, content.cv, lang, folder / cv_name)
                letter_path = render_letter_fn(
                    self._cv, content.cover_letter, offer, lang, folder / letter_name, today
                )
            except OSError as exc:
                raise DocumentError(f"Could not write documents in {folder}: {exc}") from exc
            files.append((cv_path, letter_path))

        (cv_path, letter_path), others = files[0], files[1:]
        return GeneratedDocuments(
            folder=folder,
            cv_path=cv_path,
            cover_letter_path=letter_path,
            other_files=[path for pair in others for path in pair],
        )
