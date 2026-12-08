"""Renders the tailored CV and the cover letter as PDF, with ReportLab (pure Python).

No Word or LibreOffice needed, so the same code runs on Windows and on GitHub Actions.
The CV is fitted to one A4 page: if the content overflows, every font size and spacing is
scaled down a little and the page is rendered again, down to a readable minimum.

Text uses the built-in Helvetica font, which covers French and English (accents, « », €,
œ, –). The rare characters it lacks are replaced (see ``pdf_safe``).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from jobpipeline.cv import Entry, Language, MasterCV
from jobpipeline.documents.cv_renderer import SECTION_TITLES
from jobpipeline.documents.styling import format_letter_date, format_period
from jobpipeline.errors import DocumentError
from jobpipeline.models import CoverLetter, JobOffer, SelectedEntry, TailoredCV

ACCENT = colors.HexColor("#1F3A5F")
MUTED = colors.HexColor("#555555")
FONT, FONT_BOLD, FONT_ITALIC = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique"

CV_MARGINS_CM = (1.6, 1.2)  # (left/right, top/bottom)
FRAME_PADDING = 6  # points: ReportLab's default padding inside the page frame
CV_TEXT_WIDTH = A4[0] - 2 * CV_MARGINS_CM[0] * cm - 2 * FRAME_PADDING

CV_SCALES = (1.0, 0.96, 0.92, 0.88, 0.85)  # tried in order until the CV fits on one page
LETTER_SCALES = (1.0, 0.95, 0.9)

_REPLACEMENTS = {"≥": ">=", "≤": "<=", "→": "->", "←": "<-", "✓": "-", "✔": "-", "\u00a0": " "}


def pdf_safe(text: str) -> str:
    """Escape markup characters and replace what Helvetica can't draw."""
    out = []
    for ch in text:
        if ch in _REPLACEMENTS:
            out.append(_REPLACEMENTS[ch])
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            ascii_ = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
            out.append(ascii_)
    return escape("".join(out))


@dataclass(frozen=True)
class _Styles:
    """Paragraph styles for one scale factor."""

    scale: float

    def style(self, name: str, size: float, **kwargs) -> ParagraphStyle:
        size *= self.scale
        kwargs.setdefault("leading", size * 1.25)
        kwargs.setdefault("fontName", FONT)
        return ParagraphStyle(name, fontSize=size, **kwargs)

    def space(self, points: float) -> Spacer:
        return Spacer(1, points * self.scale)


# ------------------------------------------------------------------------ CV


def render_cv_pdf(master: MasterCV, content: TailoredCV, lang: Language, path: Path) -> Path:
    """Write the CV as a one-page PDF and return its path."""
    for scale in CV_SCALES:
        data, pages = _build(
            _cv_story(master, content, lang, _Styles(scale)), margins=CV_MARGINS_CM, title="CV"
        )
        if pages == 1:
            break
    # If even the smallest scale overflows, keep the 2-page result rather than failing.
    return _write(path, data)


def _cv_story(master: MasterCV, content: TailoredCV, lang: Language, s: _Styles) -> list:
    p = master.personal
    titles = SECTION_TITLES[lang]
    colon = " : " if lang == "fr" else ": "

    name = s.style("name", 20, fontName=FONT_BOLD, textColor=ACCENT, leading=24 * s.scale)
    headline = s.style("headline", 12, textColor=ACCENT)
    small = s.style("small", 9, textColor=MUTED)
    body = s.style("body", 10)
    tech = s.style("tech", 9, fontName=FONT_ITALIC, textColor=MUTED)
    period = s.style("period", 10, textColor=MUTED, alignment=TA_RIGHT)

    story: list = [
        Paragraph(pdf_safe(p.name), name),
        Paragraph(pdf_safe(content.headline), headline),
    ]
    story.append(s.space(2))
    contact = [x for x in (p.phone, p.email, p.location, p.linkedin, p.github) if x]
    extra = [x.get(lang) for x in (p.availability, p.mobility) if x]
    for parts in (contact, extra):
        if parts:
            story.append(Paragraph(pdf_safe(" • ".join(parts)), small))

    def section(title: str) -> list:
        heading = s.style("section", 10.5, fontName=FONT_BOLD, textColor=ACCENT)
        return [
            s.space(8),
            Paragraph(pdf_safe(title.upper()), heading),
            HRFlowable(width="100%", thickness=0.6, color=ACCENT, spaceBefore=1, spaceAfter=3),
        ]

    story += section(titles["summary"])
    story.append(Paragraph(pdf_safe(content.summary), body))

    story += section(titles["skills"])
    for line in content.skills:
        text = f"<b>{pdf_safe(line.category)}{colon}</b>{pdf_safe(', '.join(line.items))}"
        story.append(Paragraph(text, body))

    selected = {e.id: e for e in content.entries}
    for key, entries in (("experience", master.experience), ("projects", master.projects)):
        chosen = [e for e in entries if e.id in selected]  # master CV order
        if chosen:
            story += section(titles[key])
            for entry in chosen:
                story.append(_cv_entry(entry, selected[entry.id], lang, s, body, period, tech))

    story += section(titles["education"])
    for ed in master.education:
        title = f"<b>{pdf_safe(ed.degree.get(lang))}</b> — {pdf_safe(ed.school)}"
        story.append(s.space(2))
        story.append(_row(Paragraph(title, body), f"{ed.start} – {ed.end}", period))

    if master.languages:
        story += section(titles["languages"])
        langs = " • ".join(
            f"{lg.name.get(lang)}{colon}{lg.level.get(lang)}" for lg in master.languages
        )
        story.append(Paragraph(pdf_safe(langs), body))
    return story


def _cv_entry(
    entry: Entry,
    selected: SelectedEntry,
    lang: Language,
    s: _Styles,
    body: ParagraphStyle,
    period: ParagraphStyle,
    tech: ParagraphStyle,
):
    where = ", ".join(x for x in (entry.organization, entry.location) if x)
    title = f"<b>{pdf_safe(entry.title.get(lang))}</b>"
    if where:
        title += f" — {pdf_safe(where)}"
    parts = [
        s.space(4),
        _row(Paragraph(title, body), format_period(entry.start, entry.end, lang), period),
        ListFlowable(
            [
                ListItem(Paragraph(pdf_safe(b), body), leftIndent=12 * s.scale)
                for b in selected.bullets
            ],
            bulletType="bullet",
            start="•",
            leftIndent=12 * s.scale,
            bulletFontSize=9 * s.scale,
        ),
    ]
    if entry.technologies:
        parts.append(Paragraph(pdf_safe(", ".join(entry.technologies)), tech))
    return KeepTogether(parts)


def _row(left: Paragraph, period: str, period_style: ParagraphStyle) -> Table:
    """Title on the left and the period aligned right, on one line.

    The period column is exactly as wide as its text, so dates never wrap; the title
    takes the rest of the line and wraps if needed.
    """
    period_width = stringWidth(period, period_style.fontName, period_style.fontSize) + 2
    table = Table(
        [[left, Paragraph(pdf_safe(period), period_style)]],
        colWidths=[CV_TEXT_WIDTH - period_width, period_width],
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    return table


# -------------------------------------------------------------------- letter


def render_cover_letter_pdf(
    master: MasterCV,
    letter: CoverLetter,
    offer: JobOffer,
    lang: Language,
    path: Path,
    today: date | None = None,
) -> Path:
    """Write the cover letter as a one-page PDF and return its path."""
    for scale in LETTER_SCALES:
        story = _letter_story(master, letter, offer, lang, today or date.today(), _Styles(scale))
        data, pages = _build(story, margins=(2.3, 2.0), title="Cover letter")
        if pages == 1:
            break
    return _write(path, data)


def _letter_story(
    master: MasterCV, letter: CoverLetter, offer: JobOffer, lang: Language, today: date, s: _Styles
) -> list:
    p = master.personal
    body = s.style("letter", 11, leading=15 * s.scale, alignment=TA_JUSTIFY, spaceAfter=8 * s.scale)
    plain = s.style("plain", 11, leading=14 * s.scale)
    right = s.style("right", 11, leading=14 * s.scale, alignment=TA_RIGHT)

    sender = [f"<b>{pdf_safe(p.name)}</b>"] + [
        pdf_safe(x) for x in (p.phone, p.email, p.location) if x
    ]
    story: list = [Paragraph("<br/>".join(sender), plain)]
    if offer.company:
        story += [s.space(12), Paragraph(pdf_safe(offer.company), right)]
    city = p.location.split(",")[0].strip()
    story += [s.space(12), Paragraph(pdf_safe(format_letter_date(today, city, lang)), right)]

    label = "Objet : " if lang == "fr" else "Subject: "
    story += [
        s.space(18),
        Paragraph(f"<b>{label}{pdf_safe(letter.subject)}</b>", plain),
        s.space(12),
    ]
    story.append(Paragraph(pdf_safe(letter.salutation), body))
    story += [Paragraph(pdf_safe(t), body) for t in letter.paragraphs]
    story.append(Paragraph(pdf_safe(letter.closing), body))
    story += [s.space(12), Paragraph(pdf_safe(p.name), right)]
    return story


# ------------------------------------------------------------------- helpers


def _build(story: list, margins: tuple[float, float], title: str) -> tuple[bytes, int]:
    """Render to memory and return (pdf bytes, page count)."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=margins[0] * cm,
        rightMargin=margins[0] * cm,
        topMargin=margins[1] * cm,
        bottomMargin=margins[1] * cm,
        title=title,
    )
    doc.build(story)
    return buffer.getvalue(), doc.page


def _write(path: Path, data: bytes) -> Path:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        raise DocumentError(f"Could not write {path}: {exc}") from exc
    return path
