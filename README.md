# Personal Homepage & Bilingual CV (Single Source of Truth)

This repository maintains the personal homepage and both English/Chinese academic CVs from a single structured data file: `content/data.yaml`.

## Daily Workflow

1. Edit `content/data.yaml` (profile, research focus, news, publications, working papers, internships, education, awards, services, teaching, and optional CV-only details).
2. Run the sync script:

```bash
python3 scripts/sync_site_and_cv.py
```

This automatically updates:
- `content/profile.md` & `content/main.md` (homepage fragments)
- `index.html` (inline fallback blocks and FNV-1a digests)
- `cv/CV.tex` -> `CV.pdf` (English academic CV, compiled via `xelatex`)
- `cv/CV_zh.tex` -> `CV_zh.pdf` (Chinese academic CV, compiled via `xelatex`)

Optional flags:
- `python3 scripts/sync_site_and_cv.py --web-only` (only update homepage files)
- `python3 scripts/sync_site_and_cv.py --cv-only` (only update `.tex` and `.pdf`)
- `python3 scripts/sync_site_and_cv.py --no-compile` (generate `.tex` without running `xelatex`)

## Key Files

- `content/data.yaml`: single source of truth for homepage and CVs
- `scripts/sync_site_and_cv.py`: generator script for homepage + bilingual LaTeX CVs
- `index.html`: layout, style, and page behavior
- `CV.pdf` / `CV_zh.pdf`: generated English and Chinese CVs
- `images/`: avatar and paper figures
- `blog/posts.json` & `blog/posts/<slug>/index.html`: research blog posts

## Local Preview

```bash
python3 -m http.server 8000
```

Then open `http://127.0.0.1:8000`.
