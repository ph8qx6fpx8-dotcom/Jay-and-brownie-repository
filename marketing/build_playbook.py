#!/usr/bin/env python3
"""Build the Sophia Martin Jewelry marketing playbook as PDF and Word files.

Combines the Markdown plans in this folder into one branded document, and
also builds the budget on its own:

    Sophia-Martin-Jewelry-Marketing-Playbook.pdf / .docx
    Sophia-Martin-Jewelry-Marketing-Budget.pdf   / .docx

The Markdown files stay the source of truth: edit them, then re-run this.

Setup (once):
    pip install -r marketing/requirements-playbook.txt

Usage:
    python marketing/build_playbook.py                  # all four files
    python marketing/build_playbook.py --only pdf       # just the PDFs
    python marketing/build_playbook.py --date "March 2027"

How it works: pandoc reads each file as GitHub-flavored Markdown, so the
output matches what GitHub shows. WeasyPrint lays out the PDFs from HTML and
CSS; pandoc writes the Word files from a reference document styled below.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

LOG = logging.getLogger("build_playbook")
HERE = Path(__file__).resolve().parent

BRAND = "Sophia Martin Jewelry"
TAGLINE = "Heirlooms Redefined"
HERO_LINE = "Vintage Heirlooms, Beautifully Reimagined"
SITE = "sophiamartinjewelry.com"
PLAYBOOK_TITLE = "Marketing, PR & Advertising Playbook"
PLAYBOOK_STEM = "Sophia-Martin-Jewelry-Marketing-Playbook"
BUDGET_STEM = "Sophia-Martin-Jewelry-Marketing-Budget"

WIDE_TABLE_COLUMNS = 8  # tables this wide are set in smaller type to fit the page
LEAD_IN_MAX_CHARS = 110  # a paragraph this short, sitting directly above a list or table, introduces it
MAX_ROWS_KEPT_TOGETHER = 18  # Word keeps tables up to this long on one page
# Word text inside tables, largest first: (style name, point size, left/right cell padding in twips).
TABLE_TEXT = [("Table Text", 9.0, 90), ("Table Text Small", 8.0, 70), ("Table Text Smaller", 7.0, 45)]

PANDOC = ""  # path to the pandoc program, set in main()
READER = ""  # pandoc input format, set in main()


@dataclass(frozen=True)
class Section:
    slug: str
    source: str
    title: str
    summary: str


SECTIONS = [
    Section("marketing-plan", "marketing-plan.md", "Organic Social Media Marketing Plan",
            "90-day objectives, audience, messaging, channels, content pillars and roadmap."),
    Section("pr-plan", "pr-plan.md", "PR & Earned-Media Plan",
            "Story angles, media targets, press release, pitch templates, creators and partnerships."),
    Section("advertising-plan", "advertising-plan.md", "Paid Advertising Plan",
            "Full-funnel strategy, campaign structure, creative concepts, budget tiers and measurement."),
    Section("budget", "budget.md", "Marketing & Advertising Budget",
            "Line items, sales targets, phasing and release stages for growing from $250,000 to $500,000."),
    Section("campaign-strategy", "campaign-strategy.md", "7-Day Instagram Launch Campaign",
            "Launch-week goals, audience, voice, hashtags and timing."),
    Section("content-calendar", "content-calendar.md", "7-Day Content Calendar",
            "Seven ready-to-post captions with visuals, calls to action and hashtags."),
]
BUDGET = next(s for s in SECTIONS if s.slug == "budget")


# --------------------------------------------------------------------------
# pandoc
# --------------------------------------------------------------------------

def find_pandoc() -> str:
    """Return the pandoc bundled with pypandoc-binary, else one on PATH."""
    try:
        import pypandoc

        return pypandoc.get_pandoc_path()
    except (ImportError, OSError):
        found = shutil.which("pandoc")
        if found:
            return found
    sys.exit("pandoc not found. Run: pip install -r marketing/requirements-playbook.txt")


def pandoc(args: list[str], text: str | None = None) -> bytes:
    proc = subprocess.run(
        [PANDOC, *args],
        input=None if text is None else text.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pandoc {' '.join(args)} failed:\n{proc.stderr.decode('utf-8', 'replace')}")
    return proc.stdout


def markdown_reader() -> str:
    """GitHub-flavored Markdown with curly quotes and no special meaning for $.

    Recent pandoc versions read "$...$" as math, which silently deletes the
    dollar signs from prices, and ":name:" as an emoji. Switch both off.
    """
    known = {ext[1:] for ext in pandoc(["--list-extensions=gfm"]).decode().split()}
    unwanted = [ext for ext in ("emoji", "tex_math_dollars", "tex_math_gfm") if ext in known]
    return "gfm+smart" + "".join(f"-{ext}" for ext in unwanted)


def check_dollars(section: Section, source: str, converted: str) -> None:
    """Fail loudly if a conversion dropped or added a dollar sign."""
    if source.count("$") != converted.count("$"):
        raise RuntimeError(
            f"{section.source}: {source.count('$')} dollar signs in the Markdown but "
            f"{converted.count('$')} after conversion; pandoc is reading some as math."
        )


def read_body(section: Section) -> str:
    """The section's Markdown without its own top heading (the cover supplies one)."""
    text = (HERE / section.source).read_text(encoding="utf-8")
    body, found = re.subn(r"\A\s*#\s+.*\n", "", text, count=1)
    if not found:
        LOG.warning("%s does not start with a '# ' heading", section.source)
    return body.strip() + "\n"


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------

# Emoji get their own font. Listing the emoji font as a general fallback would
# make it supply ordinary digits too, which prints every number spaced out.
EMOJI = re.compile(
    "(?:[0-9#*]\ufe0f?\u20e3"
    "|[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]"
    "[\ufe0f\u200d\U0001F3FB-\U0001F3FF]*)+"
)
TAG = re.compile(r"(<[^>]+>)")


def wrap_emoji(markup: str) -> str:
    parts = TAG.split(markup)
    for i in range(0, len(parts), 2):  # even items are text, odd items are tags
        parts[i] = EMOJI.sub(lambda m: f'<span class="emoji">{m.group(0)}</span>', parts[i])
    return "".join(parts)


def mark_rollup_rows(markup: str) -> str:
    """Tag subtotal and total rows (blank first cell, bold second) for shading."""
    return re.sub(
        r'<tr(?: class="[^"]*")?>(\s*<td[^>]*></td>\s*<td[^>]*><strong>)',
        r'<tr class="rollup">\1',
        markup,
    )


LEAD_IN = re.compile(r"<p>((?:(?!</p>).)*)</p>(?=\s*<(?:ul|ol|table|blockquote)\b)", re.S)


def mark_lead_ins(markup: str) -> str:
    """Tag a paragraph that introduces a list, table or quote so it stays on the same page."""

    def tag(match: re.Match) -> str:
        inner = match.group(1)
        text = re.sub(r"<[^>]+>", "", inner).strip()
        all_bold = re.fullmatch(r"<strong>(?:(?!</strong>).)*</strong>", inner.strip(), re.S) is not None
        if all_bold or text.endswith(":") or len(text) <= LEAD_IN_MAX_CHARS:
            return f'<p class="lead-in">{inner}</p>'
        return match.group(0)

    return LEAD_IN.sub(tag, markup)


def mark_wide_tables(markup: str) -> str:
    """Tag tables with many columns so CSS can shrink them to fit the page."""

    def tag(match: re.Match) -> str:
        table = match.group(0)
        columns = len(re.findall(r"<th[\s>]", table.split("</tr>", 1)[0]))
        return table.replace("<table", '<table class="wide"', 1) if columns >= WIDE_TABLE_COLUMNS else table

    return re.sub(r"<table.*?</table>", tag, markup, flags=re.S)


def section_html(section: Section) -> str:
    body = read_body(section)
    markup = pandoc(["-f", READER, "-t", "html5", "--wrap=none"], body).decode("utf-8")
    check_dollars(section, body, markup)
    # Heading ids repeat across documents ("1-..."), so make them unique.
    markup = re.sub(r'\bid="([^"]+)"', rf'id="{section.slug}--\1"', markup)
    markup = re.sub(r'href="#([^"]+)"', rf'href="#{section.slug}--\1"', markup)
    return wrap_emoji(mark_lead_ins(mark_wide_tables(mark_rollup_rows(markup))))


CSS = """
html { font: 9.7pt/1.5 'Liberation Sans', 'DejaVu Sans', sans-serif; color: #2b2320; }
body { margin: 0; }
.emoji { font-family: 'Noto Color Emoji', 'DejaVu Sans', sans-serif; font-size: 0.9em; }

/* Cover */
.cover { page: cover; position: relative; height: 11in; text-align: center; }
.cover .frame { position: absolute; top: 0.5in; right: 0.5in; bottom: 0.5in; left: 0.5in; border: 0.8pt solid #c9b4a6; }
.cover .inner { position: absolute; top: 3in; left: 1.2in; right: 1.2in; }
.orn { font: 20pt 'DejaVu Sans', sans-serif; color: #c9b4a6; margin: 0 0 14pt; }
.cover .brand { font: 29pt 'Liberation Serif', serif; letter-spacing: 0.14em; text-transform: uppercase; color: #5c463a; margin: 0; }
.cover .tagline { font: italic 14pt 'Liberation Serif', serif; color: #8a6d5b; margin: 8pt 0 0; }
.cover .rule { width: 1.1in; border-top: 0.8pt solid #c9b4a6; margin: 30pt auto; }
.cover .title { font: bold 20pt 'Liberation Serif', serif; color: #5c463a; margin: 0; }
.cover .hero { font: italic 11.5pt 'Liberation Serif', serif; color: #6b5d55; margin: 10pt 0 0; }
.cover .meta { position: absolute; bottom: 1in; left: 0; right: 0; font-size: 8pt; letter-spacing: 0.2em; text-transform: uppercase; color: #8a6d5b; margin: 0; }

/* Contents */
.contents { page: contents; break-before: page; }
.contents h1 { font: bold 24pt 'Liberation Serif', serif; color: #5c463a; margin: 0 0 20pt; padding-bottom: 10pt; border-bottom: 1.2pt solid #c9b4a6; }
.toc { list-style: none; margin: 0; padding: 0; }
.toc li { padding: 11pt 0; border-bottom: 0.5pt solid #e3d3c8; break-inside: avoid; }
.toc a { display: block; color: #5c463a; text-decoration: none; font: bold 13pt 'Liberation Serif', serif; }
.toc a::after { content: target-counter(attr(href), page); float: right; font: 10pt 'Liberation Sans', sans-serif; color: #8a6d5b; }
.toc .num { display: inline-block; width: 0.5in; font-weight: normal; color: #b39a8a; }
.toc .summary { margin: 2pt 0.5in 0 0.5in; font-size: 9pt; color: #6b5d55; }

/* Section opener */
.doc { break-before: page; }
.opener { margin: 0 0 16pt; padding-bottom: 12pt; border-bottom: 1.2pt solid #c9b4a6; }
.opener .label { font-size: 7.5pt; letter-spacing: 0.24em; text-transform: uppercase; color: #8a6d5b; margin: 0 0 5pt; }
.opener h1 { font: bold 24pt/1.15 'Liberation Serif', serif; color: #5c463a; margin: 0 0 6pt; string-set: section content(); }
.opener .summary { font: italic 11pt 'Liberation Serif', serif; color: #6b5d55; margin: 0; }
.masthead { text-align: center; }
.masthead .orn { font-size: 15pt; margin-bottom: 6pt; }
.masthead .label { letter-spacing: 0.3em; }

/* Text */
h2 { font: bold 15pt/1.25 'Liberation Serif', serif; color: #5c463a; margin: 18pt 0 7pt; padding-top: 13pt; border-top: 0.6pt solid #e3d3c8; break-after: avoid; }
h3 { font: bold 10.8pt/1.3 'Liberation Sans', sans-serif; color: #6b4e3d; margin: 14pt 0 5pt; break-after: avoid; }
h4 { font: bold 9.7pt/1.3 'Liberation Sans', sans-serif; color: #6b4e3d; margin: 10pt 0 4pt; break-after: avoid; }
p { margin: 0 0 7pt; orphans: 2; widows: 2; }
p.lead-in { break-after: avoid; }
ul, ol { margin: 0 0 8pt; padding-left: 17pt; }
li { margin-bottom: 3pt; break-inside: avoid; }
li > ul, li > ol { margin: 3pt 0 0; }
li > p { margin-bottom: 3pt; }
strong { color: #33261f; }
a { color: #6b4e3d; text-decoration: underline; text-decoration-color: #c9b4a6; }
hr { border: 0; border-top: 0.6pt solid #e3d3c8; margin: 15pt 0; }
hr:has(+ h2) { display: none; }  /* each h2 draws its own rule, so it stays with the heading */
blockquote { margin: 8pt 0 10pt; padding: 8pt 12pt 2pt; background: #faf5f1; border-left: 2.5pt solid #c9b4a6; break-inside: avoid; }
code { font: 8pt 'DejaVu Sans Mono', monospace; background: #f4ece6; padding: 0.5pt 2.5pt; border-radius: 2pt; }

/* Tables */
table { width: 100%; border-collapse: collapse; margin: 8pt 0 12pt; font-size: 8.5pt; line-height: 1.35; break-inside: avoid; }
th, td { padding: 4pt 6pt; vertical-align: top; text-align: left; border-bottom: 0.5pt solid #e9dcd3; }
thead th { background: #efe3db; color: #4a372d; vertical-align: bottom; border-bottom: 1pt solid #c9b4a6; }
tr { break-inside: avoid; }
tr.rollup td { background: #faf5f1; border-bottom-color: #c9b4a6; }
table.wide { font-size: 6.4pt; }
table.wide th, table.wide td { padding: 3pt; overflow-wrap: break-word; }
table.wide code { font-size: 6pt; padding: 0; background: none; }
"""


def page_css(footer: str) -> str:
    return f"""
@page {{
  size: Letter;
  margin: 0.9in 0.85in 0.95in 0.85in;
  @bottom-left {{ content: {footer}; font: 7.5pt 'Liberation Sans', sans-serif; letter-spacing: 0.06em; color: #8a6d5b; }}
  @bottom-right {{ content: counter(page); font: 8pt 'Liberation Sans', sans-serif; color: #8a6d5b; }}
}}
@page cover {{ margin: 0; background: #faf5f1; @bottom-left {{ content: none; }} @bottom-right {{ content: none; }} }}
@page contents {{ @bottom-left {{ content: "{BRAND}  ·  {TAGLINE}"; }} }}
"""


def html_page(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title>"
        f'<meta name="author" content="{html.escape(BRAND)}"></head><body>{body}</body></html>'
    )


def opener(label: str, section: Section, extra_class: str = "", ornament: bool = False) -> str:
    orn = '<p class="orn">❦</p>' if ornament else ""
    return (
        f'<header class="opener {extra_class}">{orn}<p class="label">{html.escape(label)}</p>'
        f"<h1>{html.escape(section.title)}</h1>"
        f'<p class="summary">{html.escape(section.summary)}</p></header>'
    )


def playbook_html(date: str) -> str:
    cover = (
        '<section class="cover"><div class="frame"></div><div class="inner">'
        f'<p class="orn">❦</p><p class="brand">{html.escape(BRAND)}</p>'
        f'<p class="tagline">{html.escape(TAGLINE)}</p><div class="rule"></div>'
        f'<p class="title">{html.escape(PLAYBOOK_TITLE)}</p>'
        f'<p class="hero">{html.escape(HERO_LINE)}</p></div>'
        f'<p class="meta">Updated {html.escape(date)}  ·  {SITE}</p></section>'
    )
    entries = "".join(
        f'<li><a href="#sec-{s.slug}"><span class="num">{i:02d}</span>{html.escape(s.title)}</a>'
        f'<div class="summary">{html.escape(s.summary)}</div></li>'
        for i, s in enumerate(SECTIONS, 1)
    )
    contents = f'<section class="contents"><h1>Contents</h1><ol class="toc">{entries}</ol></section>'
    sections = "".join(
        f'<section class="doc" id="sec-{s.slug}">{opener(f"Section {i:02d}", s)}{section_html(s)}</section>'
        for i, s in enumerate(SECTIONS, 1)
    )
    return html_page(f"{BRAND} — {PLAYBOOK_TITLE}", cover + contents + sections)


def budget_html(date: str) -> str:
    label = f"{BRAND}  ·  Updated {date}"
    body = f'<section>{opener(label, BUDGET, "masthead", ornament=True)}{section_html(BUDGET)}</section>'
    return html_page(f"{BRAND} — {BUDGET.title}", body)


def write_pdf(markup: str, footer: str, out: Path) -> None:
    from weasyprint import CSS as Stylesheet
    from weasyprint import HTML

    HTML(string=markup, base_url=str(HERE)).write_pdf(
        str(out), stylesheets=[Stylesheet(string=page_css(footer) + CSS)]
    )
    LOG.info("wrote %s (%d KB)", out.name, out.stat().st_size // 1024)


# --------------------------------------------------------------------------
# Word
# --------------------------------------------------------------------------

def blocks(markdown: str, reader: str | None = None) -> list:
    return json.loads(pandoc(["-f", reader or READER, "-t", "json"], markdown))["blocks"]


def prefix_heading_ids(node, slug: str) -> None:
    """Make heading bookmarks unique across the combined document."""
    if isinstance(node, list):
        for item in node:
            prefix_heading_ids(item, slug)
    elif isinstance(node, dict):
        if node.get("t") == "Header" and node["c"][1][0]:
            node["c"][1][0] = f"{slug}--{node['c'][1][0]}"
        prefix_heading_ids(node.get("c"), slug)


WORD_RULE = (
    '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="4" w:space="1" w:color="E3D3C8"/></w:pBdr>'
    '<w:spacing w:before="120" w:after="200"/></w:pPr></w:p>'
)


def word_rules(body: list) -> list:
    """Replace pandoc's horizontal rules, which Word draws as heavy dark bars.

    A rule directly above a section heading is dropped (the Heading 2 style draws its own
    hairline); any other rule becomes an empty paragraph with a hairline in the brand color.
    """
    out = []
    for block, following in zip(body, body[1:] + [None]):
        if block["t"] == "HorizontalRule":
            if following is not None and following["t"] == "Header" and following["c"][0] == 2:
                continue
            block = {"t": "RawBlock", "c": ["openxml", WORD_RULE]}
        out.append(block)
    return out


def styled(style: str, text: str) -> str:
    """A paragraph in a named Word style (pandoc 'custom-style')."""
    return f'::: {{custom-style="{style}"}}\n{text}\n:::\n\n'


def section_blocks(section: Section, label: str | None) -> list:
    head = ""
    if label:
        head += styled("Section Label", label)
        head += f"# {section.title} {{#sec-{section.slug}}}\n\n"
        head += styled("Section Summary", section.summary)
    source = read_body(section)
    body = blocks(source)
    check_dollars(section, source, json.dumps(body, ensure_ascii=False))
    prefix_heading_ids(body, section.slug)
    return blocks(head, "markdown-tex_math_dollars") + word_rules(body)


def front_matter(title: str, subtitle: str, date: str) -> dict:
    meta = f'---\ntitle: "{title}"\nsubtitle: "{subtitle}"\ndate: "Updated {date}"\nlang: en-US\n---\n'
    return json.loads(pandoc(["-f", "markdown-tex_math_dollars", "-t", "json"], meta))


def playbook_doc(date: str) -> dict:
    doc = front_matter(BRAND, PLAYBOOK_TITLE, date)
    intro = styled("Cover Line", f"*{TAGLINE} — {HERO_LINE}*") + styled("Cover Line", SITE)
    intro += styled("Contents Title", "Contents")
    for i, s in enumerate(SECTIONS, 1):
        intro += styled("Contents Entry", f"[**{i:02d}  {s.title}**](#sec-{s.slug})\\\n{s.summary}")
    doc["blocks"] = blocks(intro, "markdown-tex_math_dollars")
    for i, s in enumerate(SECTIONS, 1):
        doc["blocks"] += section_blocks(s, f"Section {i:02d}")
    return doc


def budget_doc(date: str) -> dict:
    doc = front_matter(BUDGET.title, f"{BRAND} — {TAGLINE}", date)
    doc["blocks"] = section_blocks(BUDGET, None)
    return doc


def make_reference_docx(path: Path, cover_page: bool) -> None:
    """Restyle pandoc's default Word template in the brand's colors and fonts."""
    import docx
    from docx.enum.style import WD_STYLE_TYPE
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Inches, Pt, RGBColor

    serif, sans = "Georgia", "Arial"
    brown, soft, ink = "5C463A", "8A6D5B", "2B2320"
    path.write_bytes(pandoc(["--print-default-data-file", "reference.docx"]))
    doc = docx.Document(str(path))
    styles = doc.styles

    def font(style, name=None, size=None, color=None, bold=None, italic=None):
        rpr = style.element.get_or_add_rPr()
        if name:
            fonts = rpr.find(qn("w:rFonts"))
            if fonts is None:
                fonts = parse_xml(f"<w:rFonts {nsdecls('w')}/>")
                rpr.insert(0, fonts)
            for attr in list(fonts.attrib):  # theme fonts would override the name
                del fonts.attrib[attr]
            for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
                fonts.set(qn(f"w:{attr}"), name)
        if size:
            style.font.size = Pt(size)
        if color:
            style.font.color.rgb = RGBColor.from_string(color)
        if bold is not None:
            style.font.bold = bold
        if italic is not None:
            style.font.italic = italic

    def para(style, before=None, after=None, line=None, align=None, keep=None, new_page=None):
        fmt = style.paragraph_format
        if before is not None:
            fmt.space_before = Pt(before)
        if after is not None:
            fmt.space_after = Pt(after)
        if line is not None:
            fmt.line_spacing = line
        if align is not None:
            fmt.alignment = align
        if keep is not None:
            fmt.keep_with_next = keep
        if new_page is not None:
            fmt.page_break_before = new_page

    def add(name, base="Normal"):
        style = styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = styles[base]
        style.quick_style = True
        return style

    # Document defaults: body font and size.
    defaults = styles.element.find(qn("w:docDefaults")).find(qn("w:rPrDefault")).find(qn("w:rPr"))
    fonts = defaults.find(qn("w:rFonts"))
    for attr in list(fonts.attrib):
        del fonts.attrib[attr]
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        fonts.set(qn(f"w:{attr}"), sans)
    for tag in ("w:sz", "w:szCs"):
        defaults.find(qn(tag)).set(qn("w:val"), "20")  # 10 pt
    font(styles["Normal"], color=ink)

    center = WD_ALIGN_PARAGRAPH.CENTER
    for name, size, color, bold, italic in [
        ("Title", 30, brown, False, False),
        ("Subtitle", 16, brown, True, False),
        ("Date", 9.5, soft, False, False),
        ("Heading 1", 22, brown, True, False),
        ("Heading 2", 15, brown, True, False),
        ("Heading 3", 11.5, "6B4E3D", True, False),
        ("Heading 4", 10.5, "6B4E3D", True, True),
    ]:
        face = sans if name in ("Heading 3", "Heading 4", "Date") else serif
        font(styles[name], face, size, color, bold, italic)
        linked = f"{name} Char"
        if linked in styles:
            font(styles[linked], face, size, color, bold, italic)
    para(styles["Title"], before=190 if cover_page else 0, after=10)
    para(styles["Subtitle"], before=0, after=8)
    para(styles["Date"], before=6, after=18)
    para(styles["Heading 1"], before=0, after=6)
    para(styles["Heading 2"], before=20, after=6)
    para(styles["Heading 3"], before=12, after=4)
    para(styles["Body Text"], before=0, after=7, line=1.15)
    para(styles["Compact"], before=1.5, after=1.5, line=1.1)
    # A hairline above each numbered section, as in the PDF.
    styles["Heading 2"].element.get_or_add_pPr().insert_element_before(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:top w:val="single" w:sz="4" w:space="12" w:color="E3D3C8"/></w:pBdr>'),
        "w:shd", "w:tabs", "w:spacing", "w:ind", "w:contextualSpacing", "w:jc", "w:outlineLvl")
    font(styles["Hyperlink"], color="6B4E3D")
    font(styles["Verbatim Char"], "Consolas", 9)

    # Quoted blocks (captions, the press release): tinted, with a rule on the left.
    quote = styles["Block Text"]
    para(quote, before=3, after=3, line=1.15)
    quote.paragraph_format.left_indent = Inches(0.15)
    quote.paragraph_format.right_indent = Inches(0.15)
    ppr = quote.element.get_or_add_pPr()
    ppr.insert(0, parse_xml(
        f'<w:pBdr {nsdecls("w")}><w:left w:val="single" w:sz="18" w:space="8" w:color="C9B4A6"/></w:pBdr>'))
    ppr.insert(1, parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="FAF5F1"/>'))

    # Tables: ruled rows and a shaded header.
    old = next(s for s in styles if s.style_id == "Table").element
    old.getparent().replace(old, parse_xml(f"""
<w:style {nsdecls("w")} w:type="table" w:default="1" w:styleId="Table">
  <w:name w:val="Table"/><w:basedOn w:val="TableNormal"/><w:semiHidden/><w:unhideWhenUsed/><w:qFormat/>
  <w:tblPr>
    <w:tblInd w:w="0" w:type="dxa"/>
    <w:tblBorders>
      <w:top w:val="single" w:sz="6" w:space="0" w:color="C9B4A6"/>
      <w:bottom w:val="single" w:sz="6" w:space="0" w:color="C9B4A6"/>
      <w:insideH w:val="single" w:sz="4" w:space="0" w:color="E3D3C8"/>
    </w:tblBorders>
    <w:tblCellMar>
      <w:top w:w="45" w:type="dxa"/><w:left w:w="90" w:type="dxa"/>
      <w:bottom w:w="45" w:type="dxa"/><w:right w:w="90" w:type="dxa"/>
    </w:tblCellMar>
  </w:tblPr>
  <w:tblStylePr w:type="firstRow">
    <w:rPr><w:b/><w:color w:val="4A372D"/></w:rPr>
    <w:tcPr>
      <w:tcBorders><w:bottom w:val="single" w:sz="8" w:space="0" w:color="C9B4A6"/></w:tcBorders>
      <w:shd w:val="clear" w:color="auto" w:fill="EFE3DB"/>
      <w:vAlign w:val="bottom"/>
    </w:tcPr>
  </w:tblStylePr>
</w:style>"""))

    # Text inside tables; finish_docx() picks the size that fits the number of columns.
    for name, size, _ in TABLE_TEXT:
        cell_text = add(name, "Compact")
        font(cell_text, size=size)
        para(cell_text, before=1, after=1, line=1.1)

    # Styles used by the cover, contents and section openers.
    label = add("Section Label")
    font(label, sans, 8, soft)
    label.font.all_caps = True
    para(label, before=0, after=4, keep=True, new_page=True)
    summary = add("Section Summary")
    font(summary, serif, 11.5, "6B5D55", italic=True)
    para(summary, before=0, after=16)
    cover_line = add("Cover Line")
    font(cover_line, serif, 11.5, soft)
    para(cover_line, before=0, after=6, align=center)
    contents_title = add("Contents Title")
    font(contents_title, serif, 22, brown, bold=True)
    para(contents_title, before=0, after=14, new_page=True)
    entry = add("Contents Entry")
    font(entry, sans, 9.5, "6B5D55")
    para(entry, before=0, after=10, line=1.25)

    # US Letter, with a page-number footer on every page after the first.
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = Inches(0.95)
    section.top_margin, section.bottom_margin = Inches(0.95), Inches(0.9)
    section.footer_distance = Inches(0.45)
    section.different_first_page_header_footer = True
    footer = section.footer.paragraphs[0]
    footer.alignment = center
    run = footer.add_run(f"{BRAND}  ·  {TAGLINE}  ·  ")
    run.font.size, run.font.color.rgb = Pt(8), RGBColor.from_string(soft)
    footer._p.append(parse_xml(
        f'<w:fldSimple {nsdecls("w")} w:instr="PAGE"><w:r><w:rPr><w:sz w:val="16"/>'
        f'<w:color w:val="{soft}"/></w:rPr><w:t>1</w:t></w:r></w:fldSimple>'))
    doc.save(str(path))


# Rough widths of Arial's characters, in ems, for sizing table columns in Word.
CHAR_EMS = {**dict.fromkeys("iljI.,:;'|!\u2018\u2019", 0.26), **dict.fromkeys("ftr()[]-/\" \u201c\u201d\u00b7", 0.34),
            **dict.fromkeys("mwMW%@\u2014", 0.92)}


def text_ems(text: str) -> float:
    """About how wide `text` is in Arial, in ems, with a little allowance for bold."""
    def ems(char: str) -> float:
        if char in CHAR_EMS:
            return CHAR_EMS[char]
        if char.isupper() or char == "&":
            return 0.70
        if ord(char) > 0x2100:  # arrows, symbols, emoji
            return 1.1
        return 0.57  # lower case, digits, currency
    return sum(map(ems, text)) * 1.06


def column_needs(rows: list[list[str]], em: float, pad: float) -> tuple[list[float], list[float]]:
    """For each column: the least it needs (its longest word) and what it would like (its longest line).

    `em` is the font size and `pad` the cell padding, in the units the widths are wanted in.
    """
    columns = list(zip(*rows))
    least = [max((text_ems(word) for cell in column for word in cell.split()), default=1) * em + pad
             for column in columns]
    liked = [max((text_ems(line) for cell in column for line in cell.splitlines()), default=1) * em + pad
             for column in columns]
    return least, liked


def column_widths(least: list[float], liked: list[float], total: int) -> list[int]:
    """Share `total` between a table's columns the way a browser would.

    If every column can have what it would like, the spare room is shared in proportion;
    otherwise each gets its minimum plus a share of what is left.
    """
    if sum(liked) <= total:
        widths = [w * total / sum(liked) for w in liked]
    elif sum(least) <= total:
        spare, wanted = total - sum(least), sum(liked) - sum(least)
        widths = [low + spare * (high - low) / wanted for low, high in zip(least, liked)]
    else:
        widths = [w * total / sum(least) for w in least]
    widths = [int(w) for w in widths]
    widths[-1] += total - sum(widths)
    return widths


def cell_text(cell) -> str:
    """A cell's text, for measuring. Code is set in a wider fixed-width face, so count it as digits."""
    lines = []
    for paragraph in cell.paragraphs:
        parts = []
        for item in paragraph.iter_inner_content():  # runs and hyperlinks
            style = getattr(item, "style", None)
            code = style is not None and style.name == "Verbatim Char"
            parts.append(re.sub(r"\S", "0", item.text) if code else item.text)
        lines.append("".join(parts))
    return "\n".join(lines)


def fit_table(table, styles, text_width: int) -> None:
    """Size a table's columns to their content, keep it on one page, shade its subtotal rows."""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Pt, Twips

    rows = [[cell_text(cell) for cell in row.cells] for row in table.rows]
    count = len(rows[0])
    # Start from the text size that suits the number of columns; go smaller if words would break.
    choice = 0 if count < 6 else 1 if count < WIDE_TABLE_COLUMNS else 2
    while True:
        style_name, size, margin = TABLE_TEXT[choice]
        least, liked = column_needs(rows, size * 20, 2 * margin + 40)  # 20 twips to the point
        if sum(least) <= text_width or choice == len(TABLE_TEXT) - 1:
            break
        choice += 1
    widths = column_widths(least, liked, text_width)
    if choice:
        table._tbl.tblPr.insert_element_before(
            parse_xml(f'<w:tblCellMar {nsdecls("w")}><w:left w:w="{margin}" w:type="dxa"/>'
                      f'<w:right w:w="{margin}" w:type="dxa"/></w:tblCellMar>'),
            "w:tblLook", "w:tblCaption", "w:tblDescription")

    table.autofit = False
    table_width = table._tbl.tblPr.find(qn("w:tblW"))
    table_width.set(qn("w:type"), "dxa")
    table_width.set(qn("w:w"), str(text_width))
    for column, width in zip(table.columns, widths):
        column.width = Twips(width)

    keep_together = len(rows) <= MAX_ROWS_KEPT_TOGETHER
    for index, row in enumerate(table.rows):
        row._tr.get_or_add_trPr().append(parse_xml(f'<w:cantSplit {nsdecls("w")}/>'))
        cells = row.cells
        subtotal = (index > 0 and len(cells) > 1 and not cells[0].text.strip()
                    and any(run.bold for paragraph in cells[1].paragraphs for run in paragraph.runs))
        for cell, width in zip(cells, widths):
            cell.width = Twips(width)
            if subtotal:
                cell._tc.get_or_add_tcPr().append(
                    parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="FAF5F1"/>'))
            for paragraph in cell.paragraphs:
                paragraph.style = styles[style_name]
                if keep_together and index < len(rows) - 1:
                    paragraph.paragraph_format.keep_with_next = True
                for run in paragraph.runs:
                    if run.style is not None and run.style.name == "Verbatim Char":
                        run.font.size = Pt(size - 1)  # the code style has a size of its own


def space_blocks(doc) -> None:
    """Give lists and tables room below, and keep each one with the line that introduces it."""
    from docx.oxml.ns import qn
    from docx.shared import Pt
    from docx.text.paragraph import Paragraph

    def is_list_item(paragraph) -> bool:
        properties = paragraph._p.pPr
        return properties is not None and properties.numPr is not None

    def introduces(paragraph) -> bool:
        if paragraph.style.name not in ("Body Text", "First Paragraph"):
            return False
        text = paragraph.text.strip()
        all_bold = all(run.bold for run in paragraph.runs if run.text.strip())
        return bool(text) and (all_bold or text.endswith(":") or len(text) <= LEAD_IN_MAX_CHARS)

    plain = ("Body Text", "First Paragraph", "Compact", "Block Text")
    items = [(el.tag == qn("w:tbl"), None if el.tag == qn("w:tbl") else Paragraph(el, doc))
             for el in doc.element.body if el.tag in (qn("w:p"), qn("w:tbl"))]
    for (_, before), (is_table, here), (next_is_table, after) in zip(
            [(False, None)] + items, items, items[1:] + [(False, None)]):
        starts_block = is_table or (is_list_item(here) and (before is None or not is_list_item(before)))
        if starts_block and before is not None and introduces(before):
            before.paragraph_format.keep_with_next = True
        if is_table:
            if after is not None and after.style.name in plain:
                after.paragraph_format.space_before = Pt(9)
        elif is_list_item(here) and (after is None or not is_list_item(after)):
            here.paragraph_format.space_after = Pt(7)
        elif here.style.name == "Block Text" and (after is None or after.style.name != "Block Text"):
            here.paragraph_format.space_after = Pt(9)


def finish_docx(path: Path) -> None:
    """Tidy what pandoc leaves rough: table sizes and page breaks, and the space around lists."""
    import docx

    doc = docx.Document(str(path))
    section = doc.sections[0]
    text_width = int((section.page_width - section.left_margin - section.right_margin) / 635)  # twips
    for table in doc.tables:
        fit_table(table, doc.styles, text_width)
    space_blocks(doc)
    doc.save(str(path))


def write_docx(doc: dict, out: Path, cover_page: bool) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        reference = Path(tmp) / "reference.docx"
        make_reference_docx(reference, cover_page)
        pandoc(["-f", "json", "-t", "docx", f"--reference-doc={reference}", "-o", str(out)], json.dumps(doc))
    finish_docx(out)
    LOG.info("wrote %s (%d KB)", out.name, out.stat().st_size // 1024)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", choices=["pdf", "docx"], help="build just one format")
    parser.add_argument("--date", default=dt.date.today().strftime("%B %Y"),
                        help='date shown on the cover (default: this month, e.g. "March 2027")')
    parser.add_argument("--out-dir", type=Path, default=HERE, help="where to write the files")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    global PANDOC, READER
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(message)s")
    for noisy in ("weasyprint", "fontTools", "PIL"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    PANDOC = find_pandoc()
    READER = markdown_reader()
    LOG.debug("pandoc: %s (reading %s)", PANDOC, READER)
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)

    if args.only != "docx":
        write_pdf(playbook_html(args.date), f'"{BRAND}  ·  " string(section)', out / f"{PLAYBOOK_STEM}.pdf")
        write_pdf(budget_html(args.date), f'"{BRAND}  ·  {BUDGET.title}"', out / f"{BUDGET_STEM}.pdf")
    if args.only != "pdf":
        write_docx(playbook_doc(args.date), out / f"{PLAYBOOK_STEM}.docx", cover_page=True)
        write_docx(budget_doc(args.date), out / f"{BUDGET_STEM}.docx", cover_page=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
