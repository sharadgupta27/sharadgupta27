#!/usr/bin/env python3
"""Refresh Google Scholar metrics in README.md and assets/impact.svg.

Data source: the public Scholar profile page. If Google blocks the request
(common from CI IP ranges) and SERPAPI_KEY is set, SerpAPI is used instead.

Updates:
  * README badge ("Scholar-<n>_citations")
  * impact.svg alt text in README
  * "Cited = Google Scholar citations (<Mon YYYY>)" note
  * the last ("Cited") cell of every table row linking a citation_for_view id
  * assets/impact.svg: totals, h/i10, journal count, cumulative IF, yearly chart

Only the standard library is used. Exits non-zero if no data could be fetched,
leaving files untouched.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request

USER_ID = "OHWQMuIAAAAJ"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
SVG = os.path.join(ROOT, "assets", "impact.svg")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# --------------------------------------------------------------------------- fetch
def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def fetch_scholar() -> dict:
    papers: dict[str, int] = {}
    page = ""
    for start in range(0, 1000, 100):
        url = (f"https://scholar.google.com/citations?user={USER_ID}&hl=en"
               f"&cstart={start}&pagesize=100")
        chunk = _get(url)
        if start == 0:
            page = chunk
        rows = re.findall(r'<tr class="gsc_a_tr">.*?</tr>', chunk, re.S)
        for row in rows:
            m = re.search(r"citation_for_view=([\w:-]+)", row)
            c = re.search(r'class="gsc_a_ac[^"]*">(\d*)<', row)
            if m:
                papers[m.group(1)] = int(c.group(1)) if c and c.group(1) else 0
        if len(rows) < 100:
            break
        time.sleep(2)

    std = [int(x) for x in re.findall(r'class="gsc_rsb_std">(\d+)<', page)]
    if len(std) < 6 or not papers:
        raise RuntimeError("Scholar page did not contain the expected profile data "
                           "(probably a CAPTCHA / block page)")

    years = [int(y) for y in re.findall(r'class="gsc_g_t"[^>]*>(\d{4})<', page)]
    n = len(years)
    per_year = {y: 0 for y in years}
    # bars are positioned right-to-left: z-index 1 is the most recent year
    for z, v in re.findall(r'class="gsc_g_a"[^>]*z-index:(\d+)[^>]*>'
                           r'<span class="gsc_g_al">(\d+)<', page):
        idx = n - int(z)
        if 0 <= idx < n:
            per_year[years[idx]] = int(v)

    return {"citations": std[0], "h": std[2], "i10": std[4],
            "per_year": per_year, "papers": papers}


def fetch_serpapi(key: str) -> dict:
    papers: dict[str, int] = {}
    first = None
    for start in range(0, 1000, 100):
        q = urllib.parse.urlencode({"engine": "google_scholar_author", "author_id": USER_ID,
                                    "hl": "en", "num": 100, "start": start, "api_key": key})
        data = json.loads(_get("https://serpapi.com/search.json?" + q))
        if "error" in data:
            raise RuntimeError("SerpAPI: " + data["error"])
        first = first or data
        arts = data.get("articles", [])
        for a in arts:
            papers[a["citation_id"]] = int((a.get("cited_by") or {}).get("value") or 0)
        if len(arts) < 100:
            break
    table = first["cited_by"]["table"]
    get = lambda k: next(int(t[k]["all"]) for t in table if k in t)
    return {"citations": get("citations"), "h": get("h_index"), "i10": get("i10_index"),
            "per_year": {int(g["year"]): int(g["citations"]) for g in first["cited_by"]["graph"]},
            "papers": papers}


def fetch() -> dict:
    errors = []
    try:
        return fetch_scholar()
    except Exception as e:  # noqa: BLE001
        errors.append(f"scholar: {e}")
    key = os.environ.get("SERPAPI_KEY")
    if key:
        try:
            return fetch_serpapi(key)
        except Exception as e:  # noqa: BLE001
            errors.append(f"serpapi: {e}")
    else:
        errors.append("serpapi: SERPAPI_KEY not set")
    raise SystemExit("Could not fetch Scholar data:\n  " + "\n  ".join(errors))


# --------------------------------------------------------------------------- README
def _replace_last_cell(line: str, value: int) -> str:
    cells = line.rstrip("\n").split("|")
    # cells[0] == "" and cells[-1] == "" for "| a | b |"
    cell = cells[-2]
    inner = cell.strip()
    bold = inner.startswith("**") and inner.endswith("**")
    if value == 0 and not re.fullmatch(r"\**\d+\**", inner):
        return line  # keep "–" placeholders for uncited items
    text = f"**{value}**" if bold else str(value)
    width = len(cell)
    cells[-2] = text.center(max(width, len(text) + 2))
    return "|".join(cells) + ("\n" if line.endswith("\n") else "")


def journal_stats(readme: str) -> tuple[int, float]:
    count, ifsum, in_table = 0, 0.0, False
    for line in readme.splitlines():
        if line.startswith("|") and "| Article" in line and "IF" in line:
            in_table = True
            continue
        if in_table:
            if not line.startswith("|"):
                break
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            try:
                ifsum += float(cells[4].strip("*"))
                count += 1
            except (IndexError, ValueError):
                pass
    return count, ifsum


def update_readme(readme: str, d: dict, today: dt.date) -> tuple[str, list[str]]:
    misses = []
    out = []
    for line in readme.splitlines(keepends=True):
        m = re.search(r"citation_for_view=([\w:-]+)\)", line)
        if m and line.lstrip().startswith("|"):
            pid = m.group(1)
            if pid in d["papers"]:
                line = _replace_last_cell(line, d["papers"][pid])
            else:
                misses.append(pid)
        out.append(line)
    text = "".join(out)

    text = re.sub(r"Scholar-\d+_citations", f"Scholar-{d['citations']}_citations", text)
    text = re.sub(r"Cited = Google Scholar citations \([A-Z][a-z]{2} \d{4}\)",
                  f"Cited = Google Scholar citations ({today:%b %Y})", text)
    years = sorted(d["per_year"])
    jcount, _ = journal_stats(text)
    text = re.sub(r'alt="Google Scholar: [^"]*"',
                  f'alt="Google Scholar: {d["citations"]} citations, h-index {d["h"]}, '
                  f'i10-index {d["i10"]}; {jcount} journal articles; citations per year '
                  f'{years[0]}–{years[-1]}"', text)
    return text, misses


# --------------------------------------------------------------------------- SVG
SPEC = ["#7C3AED", "#2563EB", "#06B6D4", "#22C55E", "#EAB308", "#F97316", "#DC2626", "#7F1D1D"]
MONO = "font-family=\"'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace\""


def _card(x, y, color, value, label, size, label_size=14, ls=1, delay=0.2):
    return (f'<g class="fade" style="animation-delay:{delay:.2f}s">\n'
            f'<rect x="{x}" y="{y}" width="175" height="115" rx="14" fill="#0B1428" '
            f'stroke="{color}" stroke-opacity=".55"/>\n'
            f'<rect x="{x}" y="{y + 18}" width="4" height="40" rx="2" fill="{color}"/>\n'
            f'<text x="{x + 22}" y="{y + 62}" font-size="{size}" font-weight="800" '
            f'fill="{color}">{value}</text>\n'
            f'<text x="{x + 22}" y="{y + 92}" font-size="{label_size}" class="m" '
            f'letter-spacing="{ls}">{label}</text>\n</g>\n')


def _nice_step(maxv: float) -> int:
    for s in (5, 10, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000):
        if maxv / s <= 4.5:
            return s
    return 10000


def build_svg(prefix: str, d: dict, jcount: int, ifsum: float, today: dt.date) -> str:
    years = sorted(d["per_year"])
    vals = [d["per_year"][y] for y in years]
    partial = years[-1] == today.year
    full = [v for y, v in zip(years, vals) if not (partial and y == today.year)] or vals
    first_nz = next((v for v in full if v), 1)
    first_year = years[vals.index(first_nz)] if first_nz in vals else years[0]
    ratio = round(full[-1] / first_nz) if first_nz else 0

    s = [f'<text x="40" y="42" font-size="13" letter-spacing="3" class="a" {MONO}>'
         f'RESEARCH IMPACT · GOOGLE SCHOLAR</text>\n',
         f'<text x="40" y="70" font-size="22" font-weight="700" class="t">'
         f'Citations up {ratio}× since {first_year}</text>\n']
    s.append(_card(40, 100, "#38BDF8", d["citations"], "citations", 46, delay=0.20))
    s.append(_card(230, 100, "#22C55E", f'{d["h"]} · {d["i10"]}', "h-index · i10-index", 38, delay=0.35))
    s.append(_card(40, 230, "#EAB308", jcount, "journal articles", 46, delay=0.50))
    s.append(_card(230, 230, "#F97316", round(ifsum), "cumulative impact factor", 46,
                   label_size=12, ls=0, delay=0.65))

    x0, x1, base, top_h = 470, 1150, 340, 219.5
    maxv = max(vals) or 1
    scale = top_h / maxv
    s.append(f'<line x1="{x0}" y1="{base}" x2="{x1}" y2="{base}" stroke="#8B9BB4" stroke-opacity=".5"/>\n')
    step = _nice_step(maxv)
    g = step
    while g <= maxv:
        y = base - g * scale
        s.append(f'<line x1="{x0}" y1="{y:.0f}" x2="{x1}" y2="{y:.0f}" stroke="#8B9BB4" stroke-opacity=".12"/>\n'
                 f'<text x="{x0 - 8}" y="{y + 4:.0f}" font-size="10.5" text-anchor="end" class="m" {MONO}>{g}</text>\n')
        g += step

    n = len(vals)
    slot = (x1 - x0) / n
    bw = min(43.8, slot * 0.58)
    total = sum(vals) or 1
    cum, pts = 0, []
    for i, (y_, v) in enumerate(zip(years, vals)):
        ci = min(i, 7) if n <= 9 else round(i * 7 / (n - 1))
        col = SPEC[ci]
        cx = x0 + i * slot + slot / 2
        h = v * scale
        s.append(f'<rect x="{cx - bw / 2:.1f}" y="{base - h:.1f}" width="{bw:.1f}" height="{h:.1f}" rx="5" '
                 f'fill="url(#bar{i})" class="grow" style="animation-delay:{0.30 + 0.12 * i:.2f}s"/>\n'
                 f'<linearGradient id="bar{i}" x1="0" y1="0" x2="0" y2="1">\n'
                 f'<stop offset="0" stop-color="{col}"/>\n'
                 f'<stop offset="1" stop-color="{col}" stop-opacity=".25"/>\n</linearGradient>\n'
                 f'<text x="{cx:.1f}" y="{base - h - 8:.1f}" font-size="12" font-weight="700" '
                 f'text-anchor="middle" class="t fade" style="animation-delay:{1.10 + 0.12 * i:.2f}s">{v}</text>\n'
                 f'<text x="{cx:.1f}" y="358" font-size="11.5" text-anchor="middle" class="m" {MONO}>'
                 f'{y_}{"*" if partial and y_ == today.year else ""}</text>\n')
        cum += v
        pts.append(f"{cx:.1f},{base - 230 * cum / total:.1f}")
    s.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="#fff" stroke-opacity=".55" '
             f'stroke-width="2" stroke-dasharray="5 4" class="fade" style="animation-delay:2s"/>\n')
    legend = "— — cumulative share"
    if partial:
        legend += f"   ·   *{today.year} to date"
    s.append(f'<text x="{x1}" y="102" font-size="11" text-anchor="end" class="m">{legend}</text>\n</svg>\n')
    return prefix + "".join(s)


# --------------------------------------------------------------------------- main
def main() -> None:
    today = dt.date.today()
    d = fetch()
    print(f"citations={d['citations']} h={d['h']} i10={d['i10']} papers={len(d['papers'])} "
          f"years={d['per_year']}")

    with open(README, encoding="utf-8") as f:
        readme = f.read()
    new_readme, misses = update_readme(readme, d, today)
    linked = len(re.findall(r"citation_for_view=", readme))
    if misses:
        print(f"warning: {len(misses)} README entries not found on Scholar: {misses}")
    if linked and len(misses) > linked / 2:
        raise SystemExit("Too many README papers missing from Scholar data; refusing to write.")

    with open(SVG, encoding="utf-8") as f:
        svg = f.read()
    cut = svg.find('<text x="40" y="42"')
    if cut < 0:
        raise SystemExit("impact.svg: could not find the start of the generated section")
    jcount, ifsum = journal_stats(new_readme)
    new_svg = build_svg(svg[:cut], d, jcount, ifsum, today)

    for path, old, new in ((README, readme, new_readme), (SVG, svg, new_svg)):
        if old != new:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(new)
            print(f"updated {os.path.relpath(path, ROOT)}")
        else:
            print(f"unchanged {os.path.relpath(path, ROOT)}")


if __name__ == "__main__":
    main()
