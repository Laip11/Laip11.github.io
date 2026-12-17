#!/usr/bin/env python3
"""
Single-Source-of-Truth generator for Peng Lai's personal homepage and bilingual academic CVs.

Reads:
  content/data.yaml

Generates:
  - content/profile.md          (homepage sidebar profile fragment)
  - content/main.md             (homepage main content fragment)
  - index.html                  (updates inline fallback blocks + FNV-1a source digests)
  - cv/CV.tex       -> CV.pdf   (English academic CV via XeLaTeX)
  - cv/CV_zh.tex    -> CV_zh.pdf (Chinese academic CV via XeLaTeX)

Usage:
  python3 scripts/sync_site_and_cv.py
  python3 scripts/sync_site_and_cv.py --web-only
  python3 scripts/sync_site_and_cv.py --cv-only
  python3 scripts/sync_site_and_cv.py --no-compile
"""

from __future__ import annotations

import argparse
from datetime import date
import html
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = REPO_ROOT / "content" / "data.yaml"
PROFILE_MD_PATH = REPO_ROOT / "content" / "profile.md"
MAIN_MD_PATH = REPO_ROOT / "content" / "main.md"
INDEX_HTML_PATH = REPO_ROOT / "index.html"
CV_DIR = REPO_ROOT / "cv"
CV_BUILD_DIR = CV_DIR / "build"

SVG_PAPER_ICON = (
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1-2.5-2.5Z"/>'
    '<path d="M6 6h10M6 10h10"/></svg>'
)

SVG_CODE_ICON = (
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>'
)


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def compute_age(birthday_str: str) -> tuple[int, str]:
    """Compute exact current age and YYYY.MM label from YYYY-MM-DD."""
    parts = [int(x) for x in birthday_str.strip().split("-")]
    born = date(parts[0], parts[1], parts[2])
    today = date.today()
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    ym = f"{born.year}.{born.month:02d}"
    return age, ym


def fnv1a_js(text: str) -> str:
    """Exact replica of index.html's JS fnv1a(str) over UTF-16 code units."""
    raw = text.encode("utf-16-le")
    code_units = struct.unpack(f"<{len(raw) // 2}H", raw)
    h = 0x811C9DC5
    for unit in code_units:
        h ^= unit
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f"{h:x}"


def parse_author_token(token: str) -> tuple[str, bool, bool]:
    """
    Parse an author entry from data.yaml.
    Formats:
      "**Peng Lai***" -> ("Peng Lai", is_self=True, is_equal=True)
      "**Peng Lai**"  -> ("Peng Lai", is_self=True, is_equal=False)
      "He Zhu*"       -> ("He Zhu",   is_self=False, is_equal=True)
      "Yun Chen"      -> ("Yun Chen", is_self=False, is_equal=False)
    """
    is_self = token.startswith("**") and token.endswith("**")
    inner = token[2:-2] if is_self else token
    is_equal = inner.endswith("*")
    name = inner[:-1] if is_equal else inner
    return name, is_self, is_equal


def format_authors_html(authors: list[str]) -> str:
    parts: list[str] = []
    for token in authors:
        name, is_self, is_equal = parse_author_token(token)
        escaped = html.escape(name)
        sup = "<sup>*</sup>" if is_equal else ""
        if is_self:
            parts.append(f"<strong>{escaped}{sup}</strong>")
        else:
            parts.append(f"{escaped}{sup}")
    return ", ".join(parts)


def latex_escape(text: str) -> str:
    """Escape special LaTeX characters in plain text."""
    replacements = [
        ("\\", r"\textbackslash{}"),
        ("&", r"\&"),
        ("%", r"\%"),
        ("$", r"\$"),
        ("#", r"\#"),
        ("_", r"\_"),
        ("{", r"\{"),
        ("}", r"\}"),
        ("~", r"\textasciitilde{}"),
        ("^", r"\textasciicircum{}"),
    ]
    out = text
    for src, dst in replacements:
        out = out.replace(src, dst)
    out = out.replace("—", "---").replace("–", "--").replace("·", r"$\cdot$")
    return out


def format_topics_latex(topics: list[dict[str, str]]) -> str:
    color_map = {
        "topic-posttrain": ("TagPostBg", "TagPostFg"),
        "topic-reward": ("TagRewardBg", "TagRewardFg"),
        "topic-data": ("TagDataBg", "TagDataFg"),
        "topic-agentic": ("TagAgentBg", "TagAgentFg"),
        "topic-hacking": ("TagHackingBg", "TagHackingFg"),
    }
    pills: list[str] = []
    for t in topics:
        bg, fg = color_map.get(t.get("class", ""), ("TagDefaultBg", "TagDefaultFg"))
        pills.append(rf"\cvtag{{{bg}}}{{{fg}}}{{{latex_escape(t['label'])}}}")
    return r"\;".join(pills)


def _ordinal_en(n: int) -> str:
    if 10 <= (n % 100) <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _ordinal_zh(n: int) -> str:
    return f"第{n}"


def get_self_author_role(pub: dict[str, Any], lang: str) -> tuple[str, bool]:
    """Infer explicit author-role label (Sole First / Co-First with rank) and whether 1st-listed."""
    override_key = f"cv_role_{lang}"
    if pub.get(override_key):
        return pub[override_key], pub.get("author_rank") == 1
    for idx, token in enumerate(pub.get("authors", [])):
        _, is_self, is_equal = parse_author_token(token)
        if is_self:
            rank = idx + 1
            if is_equal:
                if lang == "zh":
                    return f"共同一作（{_ordinal_zh(rank)}）", (idx == 0)
                return f"Co-First Author ({_ordinal_en(rank)})", (idx == 0)
            if idx == 0:
                return ("第一作者" if lang == "zh" else "First Author"), True
            return ("合作作者" if lang == "zh" else "Co-Author"), False
    return ("合作作者" if lang == "zh" else "Co-Author"), False


def format_authors_latex(authors: list[str]) -> str:
    parts: list[str] = []
    for token in authors:
        name, is_self, is_equal = parse_author_token(token)
        escaped = latex_escape(name)
        sup = r"\textsuperscript{*}" if is_equal else ""
        if is_self:
            parts.append(rf"\textbf{{{escaped}}}{sup}")
        else:
            parts.append(f"{escaped}{sup}")
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Website Fragment Generators
# ---------------------------------------------------------------------------

def render_profile_md(data: dict[str, Any]) -> str:
    p = data["profile"]
    pillars = data["research_pillars"]
    role_html = html.escape(p["role_en"]).replace(" · ", " &middot; ")

    focus_items = "\n".join(
        f'      <li data-pillar="{html.escape(item["key"])}" tabindex="0">{html.escape(item["name_en"])}</li>'
        for item in pillars
    )

    return f'''<img class="profile-avatar" src="{html.escape(p["avatar"])}" alt="{html.escape(p["avatar_alt"])}" width="256" height="256" fetchpriority="high" decoding="async">
<div class="profile-info">
  <h1 class="profile-name">{html.escape(p["display_name"])}</h1>
  <p class="profile-role">{role_html}</p>
  <p class="profile-dept">{html.escape(p["dept_en"])}<br>Advised by <a href="{html.escape(p["advisor"]["url"])}" target="_blank" rel="noopener noreferrer">{html.escape(p["advisor"]["name_en"])}</a></p>
  <div class="profile-focus" aria-label="Research Focus">
    <span class="profile-focus-label">Research Focus</span>
    <ul class="profile-focus-list">
{focus_items}
    </ul>
  </div>
  <div class="quick-links icon-links" aria-label="Profile Links">
    <a class="icon-link icon-scholar" href="{html.escape(p["scholar"])}" target="_blank" rel="noopener noreferrer" aria-label="Google Scholar" data-tooltip="Google Scholar">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 10v6M2 10l10-5 10 5-10 5z"/><path d="M6 12v5c3 3 9 3 12 0v-5"/></svg>
    </a>
    <a class="icon-link icon-github" href="{html.escape(p["github"])}" target="_blank" rel="noopener noreferrer" aria-label="GitHub" data-tooltip="GitHub">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/></svg>
    </a>
    <a class="icon-link icon-email" href="mailto:{html.escape(p["email"])}" aria-label="Email: {html.escape(p["email"])}" data-tooltip="{html.escape(p["email"])}">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>
    </a>
    <button type="button" class="icon-link icon-wechat wechat-trigger" data-wechat="{html.escape(p["wechat"])}" aria-label="Copy WeChat ID: {html.escape(p["wechat"])}" data-tooltip="WeChat: {html.escape(p["wechat"])}">
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16.95 10.6C16.7 7 13.45 4 9.5 4 5.36 4 2 6.8 2 10.25c0 1.97 1.09 3.73 2.8 4.88L4 17.5l2.7-.9c.88.26 1.82.4 2.8.4h.1"/><path d="M15.5 10.5c-3.31 0-6 2.18-6 4.88 0 2.7 2.69 4.87 6 4.87.77 0 1.5-.12 2.18-.34l2.32.79-.65-2.02c1.31-.88 2.15-2.16 2.15-3.3 0-2.7-2.69-4.88-6-4.88Z"/><circle cx="7" cy="9.2" r="0.8" fill="currentColor" stroke="none"/><circle cx="11.5" cy="9.2" r="0.8" fill="currentColor" stroke="none"/><circle cx="13.8" cy="14.7" r="0.7" fill="currentColor" stroke="none"/><circle cx="17.2" cy="14.7" r="0.7" fill="currentColor" stroke="none"/></svg>
    </button>
  </div>
</div>'''


def render_main_md(data: dict[str, Any]) -> str:
    pillars = data["research_pillars"]
    p_by_key = {item["key"]: item for item in pillars}

    pillar_cards = "\n".join(
        f'''    <div class="pillar-item pillar-{html.escape(item["key"])}" data-pillar="{html.escape(item["key"])}" tabindex="0">
      <h3 class="pillar-title"><span class="pillar-dot" aria-hidden="true"></span>{html.escape(item["name_en"])}</h3>
      <p class="pillar-desc">{html.escape(item["desc_en"])}</p>
    </div>'''
        for item in pillars
    )

    news_items = "\n".join(
        f'  <li><span class="modern-list-date">{html.escape(item["date"])}</span>'
        f'<span class="modern-list-content">{item["html"]}</span></li>'
        for item in data["news"]
    )

    pubs = data["publications"]
    selected_count = sum(1 for pub in pubs if pub.get("selected"))
    all_count = len(pubs)

    pub_cards: list[str] = []
    for pub in pubs:
        sel_attr = ' data-selected="true"' if pub.get("selected") else ""
        topics_html = "".join(
            f'<span class="topic-badge {html.escape(t["class"])}">{html.escape(t["label"])}</span>'
            for t in pub.get("topics", [])
        )
        img = pub["image"]
        links_parts: list[str] = []
        if pub.get("paper_url"):
            links_parts.append(
                f'        <a href="{html.escape(pub["paper_url"])}" class="quick-link" target="_blank" rel="noopener noreferrer">\n'
                f'          {SVG_PAPER_ICON}\n'
                f'          Paper\n'
                f'        </a>'
            )
        if pub.get("code_url"):
            links_parts.append(
                f'        <a href="{html.escape(pub["code_url"])}" class="quick-link" target="_blank" rel="noopener noreferrer">\n'
                f'          {SVG_CODE_ICON}\n'
                f'          Code\n'
                f'        </a>'
            )
        links_html = "\n".join(links_parts)
        pub_cards.append(
            f'''<div class="paper-card"{sel_attr} data-author-rank="{pub["author_rank"]}" data-year="{pub["year"]}">
  <div class="paper-image-container"><span class="venue-ribbon">{html.escape(pub["venue"])}</span><div class="paper-image-frame"><img src="{html.escape(img["src"])}" alt="{html.escape(img["alt"])}" width="{img["width"]}" height="{img["height"]}" loading="lazy" decoding="async"></div></div>
  <div class="paper-content">
    <div class="title-row">
      <div class="paper-title">{html.escape(pub["title"])}</div>
      <div class="title-topics">{topics_html}</div>
    </div>
    <div class="paper-authors">{format_authors_html(pub["authors"])}</div>
    <div class="paper-tldr"><span class="tldr-label">TL;DR</span>{html.escape(pub["tldr"])}</div>
    <div class="paper-footer">
      <div class="paper-links">
{links_html}
      </div>
    </div>
  </div>
</div>'''
        )
    pubs_html = "\n\n".join(pub_cards)

    wp_cards: list[str] = []
    for wp in data["working_papers"]:
        topics_html = "".join(
            f'<span class="topic-badge {html.escape(t["class"])}">{html.escape(t["label"])}</span>'
            for t in wp.get("topics", [])
        )
        status_cls = "status-review" if wp.get("status_type") == "review" else "status-prep"
        status_html = html.escape(wp["status_en"]).replace(" · ", " &middot; ")
        wp_cards.append(
            f'''<div class="mini-card">
  <div class="title-row">
    <div class="mini-card-title">{html.escape(wp["title"])}</div>
    <div class="title-topics">{topics_html}</div>
  </div>
  <div class="mini-card-authors">{format_authors_html(wp["authors"])}</div>
  <div class="mini-card-status"><span class="status-pill {status_cls}">{status_html}</span></div>
</div>'''
        )
    wps_html = "\n".join(wp_cards)

    intern_cards: list[str] = []
    for item in data["internships"]:
        logo = item["logo"]
        intern_cards.append(
            f'''  <div class="intern-card">
    <div class="intern-card-top">
      <img class="intern-logo" src="{html.escape(logo["src"])}" alt="{html.escape(logo["alt"])}" width="{logo["width"]}" height="{logo["height"]}" loading="lazy" decoding="async">
      <div class="intern-org">
        <div class="intern-company">{html.escape(item["company_en"])}</div>
        <div class="intern-dept">{html.escape(item["dept_en"])}</div>
      </div>
    </div>
    <div class="intern-card-meta">
      <span class="intern-role">{html.escape(item["role_en"])}</span>
      <span class="exp-date">{html.escape(item["date_en"])}</span>
    </div>
  </div>'''
        )
    interns_html = "\n".join(intern_cards)

    edu_cards: list[str] = []
    for item in data["education"]:
        logo = item["logo"]
        edu_cards.append(
            f'''  <div class="intern-card">
    <div class="intern-card-top">
      <img class="intern-logo" src="{html.escape(logo["src"])}" alt="{html.escape(logo["alt"])}" width="{logo["width"]}" height="{logo["height"]}" loading="lazy" decoding="async">
      <div class="intern-org">
        <div class="intern-company">{html.escape(item["school_en"])}</div>
        <div class="intern-dept">{html.escape(item["dept_en"])}</div>
      </div>
    </div>
    <div class="intern-card-meta">
      <span class="intern-role">{html.escape(item["degree_en"])}</span>
      <span class="exp-date">{html.escape(item["date_en"])}</span>
    </div>
  </div>'''
        )
    edus_html = "\n".join(edu_cards)

    awards_html = "\n".join(
        f'  <li><span class="modern-list-content"><strong>{html.escape(a["title_en"])}</strong>, {html.escape(a["org_en"])}</span>'
        f'<span class="modern-list-date">{html.escape(str(a["date"]))}</span></li>'
        for a in data["awards"]
    )

    service_rows: list[str] = []
    for svc in data["services"]:
        venue_chunks = [
            f'{html.escape(v["name"])} <span class="service-years">({html.escape(v["years"])})</span>'
            for v in svc["venues"]
        ]
        joined = '<span class="service-sep" aria-hidden="true">&middot;</span>'.join(venue_chunks)
        service_rows.append(
            f'  <li><span class="modern-list-content"><strong>{html.escape(svc["role_en"])}:</strong> {joined}</span></li>'
        )
    services_html = "\n".join(service_rows)

    teaching_html = "\n".join(
        f'  <li><span class="modern-list-content">{html.escape(t["course_en"])}</span>'
        f'<span class="modern-list-date">{html.escape(t["term_en"])}</span></li>'
        for t in data["teaching"]
    )

    return f'''<h1 id="about-me" class="section-title">About Me</h1>

<p class="lead">
  {data["about"]["lead_html"]}
</p>

<div class="research-showcase">
  <p class="vision-sentence">
    My research aims to build <strong>closed-loop, self-evolving LLM agents</strong>—coupling
    <span class="focus-inline focus-inline-agentic" data-pillar="agentic" tabindex="0">{html.escape(p_by_key["agentic"]["inline_en"])}</span>
    with
    <span class="focus-inline focus-inline-reward" data-pillar="reward" tabindex="0">{html.escape(p_by_key["reward"]["inline_en"])}</span>,
    and extending these loops toward
    <span class="focus-inline focus-inline-ideation" data-pillar="ideation" tabindex="0">{html.escape(p_by_key["ideation"]["inline_en"])}</span>.
  </p>

  <div class="pillar-grid">
{pillar_cards}
  </div>
</div>

<p class="collab-note">
  {data["about"]["collab_html"]}
</p>

<h1 id="news" class="section-title">News</h1>
<ul class="modern-list dated-list">
{news_items}
</ul>

<h1 id="publications" class="section-title">Publications</h1>
<div class="publications-toolbar">
  <p class="muted-note">(<sup>*</sup> indicates equal contribution.)</p>
  <div class="paper-toggle" role="tablist" aria-label="Publication filter">
    <button type="button" class="paper-toggle-btn is-active" data-filter="selected" role="tab" aria-selected="true">Selected ({selected_count})</button>
    <button type="button" class="paper-toggle-btn" data-filter="all" role="tab" aria-selected="false">All ({all_count})</button>
  </div>
</div>

<div id="published-papers" class="is-selected-only">
{pubs_html}

</div>

<h1 id="working-papers" class="section-title">Working Papers</h1>
<div class="working-list">
{wps_html}
</div>

<h1 id="internships" class="section-title">Internships</h1>
<div class="intern-grid">
{interns_html}
</div>

<h1 id="education" class="section-title">Education</h1>
<div class="intern-grid">
{edus_html}
</div>

<h1 id="awards" class="section-title">Awards</h1>
<ul class="modern-list split-list">
{awards_html}
</ul>

<h1 id="services" class="section-title">Academic Services</h1>
<ul class="modern-list service-list">
{services_html}
</ul>

<h1 id="teaching" class="section-title">Teaching Assistantships</h1>
<ul class="modern-list split-list teaching-list">
{teaching_html}
</ul>'''


def sync_index_html(profile_html: str, main_html: str) -> None:
    """Update inline fallback fragments and FNV-1a digests in index.html."""
    index_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
    profile_digest = fnv1a_js(profile_html.strip())
    main_digest = fnv1a_js(main_html.strip())

    profile_pattern = re.compile(
        r'(<header class="profile-header" id="profile-header" data-source-digest=")[^"]*(">)(.*?)(      </header>)',
        re.DOTALL,
    )
    new_index, p_count = profile_pattern.subn(
        lambda m: f"{m.group(1)}{profile_digest}{m.group(2)}\n{profile_html}\n{m.group(4)}",
        index_text,
        count=1,
    )
    if p_count != 1:
        raise RuntimeError("Could not locate #profile-header block in index.html")

    main_pattern = re.compile(
        r'(<div id="main-content" data-source-digest=")[^"]*(">)(.*?)(      </div>\s*\n\s*<section id="blog-view")',
        re.DOTALL,
    )
    new_index, m_count = main_pattern.subn(
        lambda m: f"{m.group(1)}{main_digest}{m.group(2)}\n{main_html}\n{m.group(4)}",
        new_index,
        count=1,
    )
    if m_count != 1:
        raise RuntimeError("Could not locate #main-content block in index.html")

    cv_hash_src = DATA_PATH.read_text(encoding="utf-8")
    for tex_f in (CV_DIR / "CV.tex", CV_DIR / "CV_zh.tex"):
        if tex_f.exists():
            cv_hash_src += "\n" + tex_f.read_text(encoding="utf-8")
    cv_version = fnv1a_js(cv_hash_src)
    new_index = re.sub(
        r'const CV_VERSION = "[^"]*";',
        f'const CV_VERSION = "{cv_version}";',
        new_index,
        count=1,
    )

    INDEX_HTML_PATH.write_text(new_index, encoding="utf-8")


# ---------------------------------------------------------------------------
# LaTeX Academic CV Generators (English & Chinese)
# ---------------------------------------------------------------------------

LATEX_PREAMBLE_COMMON = r"""\documentclass[10pt,a4paper]{article}

\usepackage[top=0.28in,bottom=0.24in,left=0.48in,right=0.48in,footskip=0pt]{geometry}
\usepackage{fontspec}
\usepackage{xeCJK}
\usepackage[dvipsnames,svgnames]{xcolor}
\usepackage{titlesec}
\usepackage{enumitem}
\usepackage{tabularx}
\usepackage{fontawesome5}
\usepackage{needspace}
\usepackage{fancyhdr}
\usepackage[hidelinks]{hyperref}

% Colors: refined academic navy + muted slate + subtle topic pill tints
\definecolor{Accent}{HTML}{1B3A5C}
\definecolor{LinkBlue}{HTML}{1D4E89}
\definecolor{Muted}{HTML}{55606E}
\definecolor{RuleGray}{HTML}{CBD5E1}
\definecolor{TagPostBg}{HTML}{EEF2FF}
\definecolor{TagPostFg}{HTML}{3730A3}
\definecolor{TagRewardBg}{HTML}{ECFDF5}
\definecolor{TagRewardFg}{HTML}{065F46}
\definecolor{TagDataBg}{HTML}{FFF7ED}
\definecolor{TagDataFg}{HTML}{9A3412}
\definecolor{TagAgentBg}{HTML}{F0F9FF}
\definecolor{TagAgentFg}{HTML}{075985}
\definecolor{TagHackingBg}{HTML}{FEF2F2}
\definecolor{TagHackingFg}{HTML}{991B1B}
\definecolor{TagDefaultBg}{HTML}{F1F5F9}
\definecolor{TagDefaultFg}{HTML}{334155}

\hypersetup{
  colorlinks=true,
  urlcolor=LinkBlue,
  linkcolor=LinkBlue,
  pdfauthor={Peng Lai},
  pdftitle={__PDF_TITLE__}
}

% Fonts with graceful cross-platform fallback (macOS + TeX Live Linux)
\IfFontExistsTF{Charter}{
  \setmainfont{Charter}[
    BoldFont = Charter Bold,
    ItalicFont = Charter Italic,
    BoldItalicFont = Charter Bold Italic
  ]
}{
  \setmainfont{TeX Gyre Pagella}
}

\IfFontExistsTF{Songti SC}{
  \setCJKmainfont{Songti SC}[
    BoldFont = Heiti SC Medium,
    AutoFakeSlant = 0.15
  ]
  \setCJKsansfont{PingFang SC}
}{
  \setCJKmainfont{FandolSong}[BoldFont = FandolHei]
  \setCJKsansfont{FandolHei}
}

\setlength{\parindent}{0pt}
\setlength{\parskip}{0pt}
\linespread{0.98}

% Clean 1-page resume: suppress footer page number
\pagestyle{empty}

% Section heading style
\titleformat{\section}
  {\normalsize\bfseries\color{Accent}__SECTION_STYLE__}
  {}{0pt}{}
  [\vspace{1pt}{\color{Accent}\titlerule[0.75pt]}]
\titlespacing*{\section}{0pt}{4.5pt}{2pt}

% Reusable layout helpers
\newcommand{\cvlink}[2]{\href{#1}{\color{LinkBlue}\footnotesize[\,#2\,]}}
\newcommand{\cvtag}[3]{{\setlength{\fboxsep}{1.6pt}\colorbox{#1}{\scriptsize\bfseries\color{#2}\,#3\,}}}
\newcommand{\cventry}[4]{%
  \noindent\textbf{#1} \hfill {\small\color{Muted}#2}\\[0.5pt]
  {\small\textit{#3}} \hfill {\small\color{Muted}#4}\par\vspace{1.5pt}%
}
\newcommand{\cventryzh}[4]{%
  \noindent\textbf{#1} \hfill {\small\color{Muted}#2}\\[0.5pt]
  {\small #3} \hfill {\small\color{Muted}#4}\par\vspace{1.5pt}%
}
"""


def render_cv_en_tex(data: dict[str, Any]) -> str:
    p = data["profile"]
    cv_extra = p.get("cv_extra") or {}
    phone = (cv_extra.get("phone") or "").strip()
    target_role = (cv_extra.get("target_role_en") or "").strip()

    contact_items = [
        rf"\faIcon{{envelope}}\;\href{{mailto:{p['email']}}}{{{latex_escape(p['email'])}}}",
        rf"\faIcon{{globe}}\;\href{{{p['homepage']}}}{{{latex_escape(p['homepage_label'])}}}",
        rf"\faIcon{{github}}\;\href{{{p['github']}}}{{github.com/{latex_escape(p['github_handle'])}}}",
        rf"\faIcon{{graduation-cap}}\;\href{{{p['scholar']}}}{{Google Scholar}}",
    ]
    if phone:
        contact_items.insert(0, rf"\faIcon{{phone}}\;{latex_escape(phone)}")
    contact_line = r" \enspace{\color{RuleGray}|}\enspace ".join(contact_items)

    subtitle_parts = [
        latex_escape(p["role_en"]),
        latex_escape(p["dept_en"]),
        latex_escape(p["location_en"]),
    ]
    if target_role:
        subtitle_parts.insert(0, rf"\textbf{{{latex_escape(target_role)}}}")
    subtitle_line = r" $\cdot$ ".join(subtitle_parts)

    # Compact Research Interests (job-resume style)
    pillar_keywords = r" $\cdot$ ".join(
        rf"\textbf{{{latex_escape(item['name_en'])}}}" for item in data["research_pillars"]
    )

    # Education
    edu_blocks: list[str] = []
    for edu in data["education"]:
        advisor_str = latex_escape(edu["advisor_en"]) if edu.get("advisor_en") else ""
        edu_blocks.append(
            rf"\cventry{{{latex_escape(edu['school_en'])}}}{{{latex_escape(edu['date_en'])}}}"
            rf"{{{latex_escape(edu['degree_en'])}, {latex_escape(edu['dept_en'])}}}{{{advisor_str}}}"
        )
    edu_tex = "\n".join(edu_blocks)

    # Publications
    sorted_pubs = sorted(
        (pub for pub in data["publications"] if pub.get("include_in_cv", True)),
        key=lambda pub: pub.get("author_rank", 99),
    )
    pub_items: list[str] = []
    for pub in sorted_pubs:
        links: list[str] = []
        if pub.get("paper_url"):
            links.append(rf"\cvlink{{{pub['paper_url']}}}{{Paper}}")
        if pub.get("code_url"):
            links.append(rf"\cvlink{{{pub['code_url']}}}{{Code}}")
        links_str = (" " + " ".join(links)) if links else ""
        venue_str = latex_escape(pub["venue"])
        note_en = (pub.get("cv_venue_note_en") or "").strip()
        role_en_raw, is_first_en = get_self_author_role(pub, "en")
        role_en = latex_escape(role_en_raw)
        venue_display = rf"{{\small\textit{{\color{{Accent}}{venue_str}}}}}"
        if note_en:
            venue_display += rf" {{\small(\textbf{{\color{{Accent}}{latex_escape(note_en)}}})}}"
        if is_first_en:
            venue_display += rf" {{\small$\cdot$ \textbf{{\color{{Accent}}{role_en}}}}}"
        else:
            venue_display += rf" {{\small$\cdot$ \color{{Muted}}{role_en}}}"
        tldr_en = pub.get("cv_tldr_en") or pub.get("tldr")
        tldr_line = ""
        if tldr_en:
            tldr_line = f"\\\\[0.5pt]\n        {{\\footnotesize\\color{{Muted}}\\textbf{{TL;DR:}} {latex_escape(tldr_en)}}}"
        topics_str = format_topics_latex(pub.get("topics", []))
        topics_tail = (rf" \hfill {topics_str}") if topics_str else ""
        pub_items.append(
            f"  \\item \\textbf{{{latex_escape(pub['title'])}}}\\\\[0.5pt]\n"
            f"        {venue_display}{links_str}{topics_tail}{tldr_line}"
        )
    pubs_tex = "\n".join(pub_items)

    # Selected Working Papers (compact 2-line format when include_in_cv: true)
    cv_wps_en = [wp for wp in data.get("working_papers", []) if wp.get("include_in_cv")]
    wp_section_en = ""
    if cv_wps_en:
        wp_items_en: list[str] = []
        for wp in cv_wps_en:
            role_raw, is_first = get_self_author_role(wp, "en")
            role_esc = latex_escape(role_raw)
            role_disp = (
                rf"\textbf{{\color{{Accent}}{role_esc}}}" if is_first else rf"\color{{Muted}}{role_esc}"
            )
            topics_str = format_topics_latex(wp.get("topics", []))
            topics_tail = (rf" \hfill {topics_str}") if topics_str else ""
            tldr_wp_en = wp.get("cv_tldr_en") or wp.get("tldr")
            tldr_wp_line_en = (
                f"\\\\[0.5pt]\n        {{\\footnotesize\\color{{Muted}}\\textbf{{TL;DR:}} {latex_escape(tldr_wp_en)}}}"
                if tldr_wp_en
                else ""
            )
            wp_link_en = rf" \cvlink{{{wp['paper_url']}}}{{arXiv}}" if wp.get("paper_url") else ""
            wp_items_en.append(
                f"  \\item \\textbf{{{latex_escape(wp['title'])}}}\\\\[0.5pt]\n"
                f"        {{\\small\\textit{{\\color{{Muted}}{latex_escape(wp['status_en'])}}}}} "
                f"{{\\small$\\cdot$ {role_disp}}}{wp_link_en}{topics_tail}{tldr_wp_line_en}"
            )
        wp_section_en = (
            "\n% -------------------- Working Papers --------------------\n"
            "\\section{Selected Working Papers}\n"
            "\\begin{enumerate}[leftmargin=1.8em, label={\\small[W\\arabic*]}, itemsep=1pt, topsep=1pt, parsep=0pt]\n"
            + "\n".join(wp_items_en)
            + "\n\\end{enumerate}\n"
        )

    # Internships / Research Experience
    intern_blocks: list[str] = []
    for item in data["internships"]:
        block = (
            rf"\cventry{{{latex_escape(item['company_en'])}}}{{{latex_escape(item['date_en'])}}}"
            rf"{{{latex_escape(item['role_en'])}, {latex_escape(item['dept_en'])}}}{{}}"
        )
        bullets = item.get("cv_bullets_en") or []
        if bullets:
            bullet_lines = "\n".join(rf"  \item {latex_escape(b)}" for b in bullets)
            block += (
                "\n\\vspace{-3pt}\n"
                "\\begin{itemize}[leftmargin=1.4em, itemsep=1.5pt, topsep=1pt, parsep=0pt]\n"
                f"{bullet_lines}\n"
                "\\end{itemize}\n\\vspace{3pt}"
            )
        intern_blocks.append(block)
    intern_tex = "\n".join(intern_blocks)

    def format_award_org(org: str) -> str:
        escaped = latex_escape(org)
        return re.sub(
            r"(Top\s+\d+(?:\\%)?|前\s*\d+(?:\\%)?|第一名)",
            r"\\textbf{\\color{Accent}\1}",
            escaped,
        )

    # Awards (only awards with include_in_cv != False)
    cv_awards = [a for a in data["awards"] if a.get("include_in_cv", True)]
    award_lines = "\n".join(
        rf"  \item {{\small \textbf{{{latex_escape(a['title_en'])}}}, {format_award_org(a['org_en'])}}} \hfill {{\small\color{{Muted}}{latex_escape(str(a['date']))}}}"
        for a in cv_awards
    )

    # Research Interests (directly synced from homepage research_pillars)
    ri_lines = "\n".join(
        rf"  \item {{\small \textbf{{{latex_escape(item['name_en'])}}}: {latex_escape(item['desc_en'])}}}"
        for item in data["research_pillars"]
    )
    ri_section = (
        "\n% -------------------- Research Interests --------------------\n"
        "\\section{Research Interests}\n"
        "\\begin{itemize}[leftmargin=1.2em, itemsep=1pt, topsep=1pt, parsep=0pt]\n"
        f"{ri_lines}\n"
        "\\end{itemize}\n"
    )

    # Optional Skills
    skills_section = ""
    if data.get("cv_skills"):
        skill_lines = "\n".join(
            rf"  \item \textbf{{{latex_escape(s['label_en'])}}}: {latex_escape(s['value_en'])}"
            for s in data["cv_skills"]
        )
        skills_section = (
            "\n\\needspace{4\\baselineskip}\n"
            "\\section{Technical Skills}\n"
            "\\begin{itemize}[leftmargin=1.2em, itemsep=1.5pt, topsep=1pt, parsep=0pt]\n"
            f"{skill_lines}\n"
            "\\end{itemize}\n"
        )

    preamble = (
        LATEX_PREAMBLE_COMMON
        .replace("__PDF_TITLE__", f"{p['name_en']} - Curriculum Vitae")
        .replace("__SECTION_STYLE__", r"\scshape\large")
    )

    return rf"""{preamble}
\begin{{document}}

% -------------------- Header --------------------
\begin{{center}}
  {{\LARGE\bfseries\color{{Accent}} {latex_escape(p['name_en'])}}} \;{{\large\color{{Muted}}({p['name_zh']})}}\\[3pt]
  {{\small\color{{Muted}} {subtitle_line}}}\\[4pt]
  {{\small {contact_line}}}
\end{{center}}
\vspace{{-6pt}}

% -------------------- Education --------------------
\section{{Education}}
{edu_tex}
{ri_section}
% -------------------- Publications --------------------
\section{{Publications}}
\begin{{enumerate}}[leftmargin=1.5em, label={{\small[\arabic*]}}, itemsep=1.5pt, topsep=1pt, parsep=0pt]
{pubs_tex}
\end{{enumerate}}
{wp_section_en}

% -------------------- Internship Experience --------------------
\needspace{{5\baselineskip}}
\section{{Internship Experience}}
{intern_tex}

% -------------------- Awards --------------------
\section{{Honors \& Awards}}
\begin{{itemize}}[leftmargin=1.2em, itemsep=0.5pt, topsep=1pt, parsep=0pt]
{award_lines}
\end{{itemize}}
{skills_section}
\end{{document}}
"""


def render_cv_zh_tex(data: dict[str, Any]) -> str:
    p = data["profile"]
    cv_extra = p.get("cv_extra") or {}
    phone = (cv_extra.get("phone") or "").strip()
    birthday = (cv_extra.get("birthday") or "").strip()
    target_role = (cv_extra.get("target_role_zh") or "").strip()
    show_wechat = bool(cv_extra.get("show_wechat_in_zh", False))

    contact_items = [
        rf"\faIcon{{envelope}}\;\href{{mailto:{p['email']}}}{{{latex_escape(p['email'])}}}",
        rf"\faIcon{{globe}}\;\href{{{p['homepage']}}}{{{latex_escape(p['homepage_label'])}}}",
        rf"\faIcon{{github}}\;\href{{{p['github']}}}{{github.com/{latex_escape(p['github_handle'])}}}",
        rf"\faIcon{{graduation-cap}}\;\href{{{p['scholar']}}}{{Google Scholar}}",
    ]
    if show_wechat and p.get("wechat"):
        contact_items.append(rf"\faIcon{{weixin}}\;{latex_escape(p['wechat'])}")
    if phone:
        contact_items.insert(0, rf"\faIcon{{phone}}\;{latex_escape(phone)}")
    contact_line = r" \enspace{\color{RuleGray}|}\enspace ".join(contact_items)

    subtitle_parts = [
        latex_escape(p["role_zh"]),
        latex_escape(p["dept_zh"]),
        latex_escape(p["location_zh"]),
    ]
    if birthday:
        age, _ = compute_age(birthday)
        subtitle_parts.append(f"{age}岁")
    if target_role:
        subtitle_parts.insert(0, rf"\textbf{{求职意向：{latex_escape(target_role)}}}")
    subtitle_line = r" $\cdot$ ".join(subtitle_parts)

    pillar_keywords = "、".join(
        rf"\textbf{{{latex_escape(item['name_zh'].split(' (')[0])}}}" for item in data["research_pillars"]
    )

    edu_blocks: list[str] = []
    for edu in data["education"]:
        advisor_str = latex_escape(edu["advisor_zh"]) if edu.get("advisor_zh") else ""
        edu_blocks.append(
            rf"\cventryzh{{{latex_escape(edu['school_zh'])}}}{{{latex_escape(edu['date_zh'])}}}"
            rf"{{{latex_escape(edu['degree_zh'])}，{latex_escape(edu['dept_zh'])}}}{{{advisor_str}}}"
        )
    edu_tex = "\n".join(edu_blocks)

    sorted_pubs = sorted(
        (pub for pub in data["publications"] if pub.get("include_in_cv", True)),
        key=lambda pub: pub.get("author_rank", 99),
    )
    pub_items: list[str] = []
    for pub in sorted_pubs:
        links: list[str] = []
        if pub.get("paper_url"):
            links.append(rf"\cvlink{{{pub['paper_url']}}}{{Paper}}")
        if pub.get("code_url"):
            links.append(rf"\cvlink{{{pub['code_url']}}}{{Code}}")
        links_str = (" " + " ".join(links)) if links else ""
        venue_str = latex_escape(pub["venue"])
        note_zh = (pub.get("cv_venue_note_zh") or pub.get("cv_venue_note_en") or "").strip()
        role_zh_raw, is_first_zh = get_self_author_role(pub, "zh")
        role_zh = latex_escape(role_zh_raw)
        venue_display = rf"{{\small\textit{{\color{{Accent}}{venue_str}}}}}"
        if note_zh:
            venue_display += rf"{{\small（\textbf{{\color{{Accent}}{latex_escape(note_zh)}}}）}}"
        if is_first_zh:
            venue_display += rf" {{\small$\cdot$ \textbf{{\color{{Accent}}{role_zh}}}}}"
        else:
            venue_display += rf" {{\small$\cdot$ \color{{Muted}}{role_zh}}}"
        tldr_zh = pub.get("cv_tldr_zh") or pub.get("tldr_zh") or pub.get("tldr")
        tldr_line = ""
        if tldr_zh:
            tldr_line = f"\\\\[0.5pt]\n        {{\\footnotesize\\color{{Muted}}\\textbf{{TL;DR：}} {latex_escape(tldr_zh)}}}"
        topics_str = format_topics_latex(pub.get("topics", []))
        topics_tail = (rf" \hfill {topics_str}") if topics_str else ""
        pub_items.append(
            f"  \\item \\textbf{{{latex_escape(pub['title'])}}}\\\\[0.5pt]\n"
            f"        {venue_display}{links_str}{topics_tail}{tldr_line}"
        )
    pubs_tex = "\n".join(pub_items)

    cv_wps_zh = [wp for wp in data.get("working_papers", []) if wp.get("include_in_cv")]
    wp_section_zh = ""
    if cv_wps_zh:
        wp_items_zh: list[str] = []
        for wp in cv_wps_zh:
            role_raw, is_first = get_self_author_role(wp, "zh")
            role_esc = latex_escape(role_raw)
            role_disp = (
                rf"\textbf{{\color{{Accent}}{role_esc}}}" if is_first else rf"\color{{Muted}}{role_esc}"
            )
            topics_str = format_topics_latex(wp.get("topics", []))
            topics_tail = (rf" \hfill {topics_str}") if topics_str else ""
            tldr_wp_zh = wp.get("cv_tldr_zh") or wp.get("cv_tldr_en") or wp.get("tldr")
            tldr_wp_line_zh = (
                f"\\\\[0.5pt]\n        {{\\footnotesize\\color{{Muted}}\\textbf{{TL;DR：}} {latex_escape(tldr_wp_zh)}}}"
                if tldr_wp_zh
                else ""
            )
            wp_link_zh = rf" \cvlink{{{wp['paper_url']}}}{{arXiv}}" if wp.get("paper_url") else ""
            wp_items_zh.append(
                f"  \\item \\textbf{{{latex_escape(wp['title'])}}}\\\\[0.5pt]\n"
                f"        {{\\small\\color{{Muted}}{latex_escape(wp['status_zh'])}}} "
                f"{{\\small$\\cdot$ {role_disp}}}{wp_link_zh}{topics_tail}{tldr_wp_line_zh}"
            )
        wp_section_zh = (
            "\n% -------------------- Working Papers --------------------\n"
            "\\section{在审与在研论文}\n"
            "\\begin{enumerate}[leftmargin=1.8em, label={\\small[W\\arabic*]}, itemsep=1pt, topsep=1pt, parsep=0pt]\n"
            + "\n".join(wp_items_zh)
            + "\n\\end{enumerate}\n"
        )

    intern_blocks: list[str] = []
    for item in data["internships"]:
        block = (
            rf"\cventryzh{{{latex_escape(item['company_zh'])}}}{{{latex_escape(item['date_zh'])}}}"
            rf"{{{latex_escape(item['role_zh'])}，{latex_escape(item['dept_zh'])}}}{{}}"
        )
        bullets = item.get("cv_bullets_zh") or []
        if bullets:
            bullet_lines = "\n".join(rf"  \item {latex_escape(b)}" for b in bullets)
            block += (
                "\n\\vspace{-3pt}\n"
                "\\begin{itemize}[leftmargin=1.4em, itemsep=1.5pt, topsep=1pt, parsep=0pt]\n"
                f"{bullet_lines}\n"
                "\\end{itemize}\n\\vspace{3pt}"
            )
        intern_blocks.append(block)
    intern_tex = "\n".join(intern_blocks)

    def format_award_org_zh(org: str) -> str:
        escaped = latex_escape(org)
        return re.sub(
            r"(Top\s+\d+(?:\\%)?|前\s*\d+(?:\\%)?|第一名)",
            r"\\textbf{\\color{Accent}\1}",
            escaped,
        )

    cv_awards_zh = [a for a in data["awards"] if a.get("include_in_cv", True)]
    award_lines = "\n".join(
        rf"  \item {{\small \textbf{{{latex_escape(a['title_zh'])}}}，{format_award_org_zh(a['org_zh'])}}} \hfill {{\small\color{{Muted}}{latex_escape(str(a['date']))}}}"
        for a in cv_awards_zh
    )

    ri_lines_zh = "\n".join(
        rf"  \item {{\small \textbf{{{latex_escape(item['name_zh'])}}}：{latex_escape(item['desc_zh'])}}}"
        for item in data["research_pillars"]
    )
    ri_section_zh = (
        "\n% -------------------- Research Interests --------------------\n"
        "\\section{研究方向}\n"
        "\\begin{itemize}[leftmargin=1.2em, itemsep=1pt, topsep=1pt, parsep=0pt]\n"
        f"{ri_lines_zh}\n"
        "\\end{itemize}\n"
    )

    skills_section = ""
    if data.get("cv_skills"):
        skill_lines = "\n".join(
            rf"  \item \textbf{{{latex_escape(s['label_zh'])}}}：{latex_escape(s['value_zh'])}"
            for s in data["cv_skills"]
        )
        skills_section = (
            "\n\\needspace{4\\baselineskip}\n"
            "\\section{专业技能}\n"
            "\\begin{itemize}[leftmargin=1.2em, itemsep=1.5pt, topsep=1pt, parsep=0pt]\n"
            f"{skill_lines}\n"
            "\\end{itemize}\n"
        )

    preamble = (
        LATEX_PREAMBLE_COMMON
        .replace("__PDF_TITLE__", f"{p['name_zh']} ({p['name_en']}) - 个人简历")
        .replace("__SECTION_STYLE__", r"\large")
    )

    return rf"""{preamble}
\begin{{document}}

% -------------------- Header --------------------
\begin{{center}}
  {{\LARGE\bfseries\color{{Accent}} {p['name_zh']}}} \;{{\large\color{{Muted}}({latex_escape(p['name_en'])})}}\\[3pt]
  {{\small\color{{Muted}} {subtitle_line}}}\\[4pt]
  {{\small {contact_line}}}
\end{{center}}
\vspace{{-6pt}}

% -------------------- Education --------------------
\section{{教育背景}}
{edu_tex}
{ri_section_zh}
% -------------------- Publications --------------------
\section{{发表论文}}
\begin{{enumerate}}[leftmargin=1.5em, label={{\small[\arabic*]}}, itemsep=1.5pt, topsep=1pt, parsep=0pt]
{pubs_tex}
\end{{enumerate}}
{wp_section_zh}

% -------------------- Internship Experience --------------------
\needspace{{5\baselineskip}}
\section{{实习经历}}
{intern_tex}

% -------------------- Awards --------------------
\needspace{{4\baselineskip}}
\section{{荣誉与奖项}}
\begin{{itemize}}[leftmargin=1.2em, itemsep=1pt, topsep=1pt, parsep=0pt]
{award_lines}
\end{{itemize}}
{skills_section}
\end{{document}}
"""


def compile_latex(tex_path: Path, output_pdf: Path) -> None:
    """Compile a .tex file with xelatex (2 passes for stable references) and copy PDF to repo root."""
    CV_BUILD_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        "xelatex",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-output-directory={CV_BUILD_DIR}",
        str(tex_path),
    ]
    for run_idx in (1, 2):
        res = subprocess.run(cmd, cwd=CV_DIR, capture_output=True, text=True)
        if res.returncode != 0:
            log_tail = "\n".join(res.stdout.splitlines()[-40:])
            raise RuntimeError(
                f"xelatex failed on {tex_path.name} (pass {run_idx}):\n{log_tail}\n{res.stderr}"
            )
    built_pdf = CV_BUILD_DIR / f"{tex_path.stem}.pdf"
    shutil.copy2(built_pdf, output_pdf)
    print(f"  [PDF] {output_pdf.relative_to(REPO_ROOT)}")

    # Render crisp WebP preview image(s) for smooth mobile viewing (avoids iOS/Android PDF iframe scroll lock)
    preview_stem = "cv-zh" if tex_path.stem.endswith("_zh") else "cv-en"
    render_pdf_preview(output_pdf, REPO_ROOT / "images" / f"{preview_stem}.webp")


def render_pdf_preview(pdf_path: Path, out_webp: Path) -> None:
    """Render PDF page 1 (or stacked pages) to a crisp WebP image for mobile CV preview."""
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return
    tmp_prefix = CV_BUILD_DIR / f"preview_{out_webp.stem}"
    for old in CV_BUILD_DIR.glob(f"preview_{out_webp.stem}-*.png"):
        old.unlink()
    subprocess.run(
        [pdftoppm, "-png", "-r", "200", str(pdf_path), str(tmp_prefix)],
        check=True,
        capture_output=True,
    )
    pages = sorted(CV_BUILD_DIR.glob(f"preview_{out_webp.stem}-*.png"))
    if not pages:
        return
    from PIL import Image

    imgs = [Image.open(p).convert("RGB") for p in pages]
    if len(imgs) == 1:
        combined = imgs[0]
    else:
        width = max(im.width for im in imgs)
        gap = 24
        total_h = sum(im.height for im in imgs) + gap * (len(imgs) - 1)
        combined = Image.new("RGB", (width, total_h), (241, 245, 249))
        y = 0
        for im in imgs:
            combined.paste(im, ((width - im.width) // 2, y))
            y += im.height + gap
    out_webp.parent.mkdir(parents=True, exist_ok=True)
    combined.save(out_webp, "WEBP", quality=90, method=4)
    print(f"  [IMG] {out_webp.relative_to(REPO_ROOT)}")


# ---------------------------------------------------------------------------
# Main Entry
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Sync homepage and bilingual CVs from content/data.yaml.")
    parser.add_argument("--web-only", action="store_true", help="Only update website files.")
    parser.add_argument("--cv-only", action="store_true", help="Only generate CV .tex and .pdf files.")
    parser.add_argument("--no-compile", action="store_true", help="Write .tex files without running xelatex.")
    args = parser.parse_args()

    data = yaml.safe_load(DATA_PATH.read_text(encoding="utf-8"))

    if not args.cv_only:
        profile_html = render_profile_md(data)
        main_html = render_main_md(data)
        PROFILE_MD_PATH.write_text(profile_html, encoding="utf-8")
        MAIN_MD_PATH.write_text(main_html, encoding="utf-8")
        sync_index_html(profile_html, main_html)
        print("  [WEB] Updated content/profile.md, content/main.md, and index.html")

    if not args.web_only:
        CV_DIR.mkdir(parents=True, exist_ok=True)
        en_tex_path = CV_DIR / "CV.tex"
        zh_tex_path = CV_DIR / "CV_zh.tex"
        en_tex_path.write_text(render_cv_en_tex(data), encoding="utf-8")
        zh_tex_path.write_text(render_cv_zh_tex(data), encoding="utf-8")
        print("  [TEX] Generated cv/CV.tex and cv/CV_zh.tex")

        if not args.no_compile:
            compile_latex(en_tex_path, REPO_ROOT / "CV.pdf")
            compile_latex(zh_tex_path, REPO_ROOT / "CV_zh.pdf")

    return 0


if __name__ == "__main__":
    sys.exit(main())
