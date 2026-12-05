"""Build the website's update history page from CHANGELOG.md.

    python make_site_history.py              -> site/history/index.html
    python make_site_history.py --missing    -> the untranslated headlines, as JSON

The page lists every version, newest first, with the bold headline of each
change - the same headlines the in-app update dialog shows - in English and
in Czech. The CHANGELOG is the source; the Czech comes from
site_history_cs.json, keyed by the English headline. A headline with no
translation stops the build rather than turning up in English on the Czech
page: run --missing, add the lines it prints to the JSON, build again.

Both files live outside site/ so a folder sync of the site never publishes
them. Run it after the CHANGELOG section for a release has its version and
date, and upload site/history/index.html with the other pages.
"""

from __future__ import annotations

import html
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHANGELOG = ROOT / "CHANGELOG.md"
TRANSLATIONS = ROOT / "site_history_cs.json"
OUT = ROOT / "site" / "history" / "index.html"
FULL_CHANGELOG = "https://github.com/EmperorHeyman/SiteKeeper/blob/main/CHANGELOG.md"
RELEASES = "https://github.com/EmperorHeyman/SiteKeeper/releases"

#: Sections shown, in this order; anything else (Notes) is for developers.
SECTIONS = {
    "Fixed": ("Fixed", "Opravy"),
    "Added": ("New", "Novinky"),
    "Changed": ("Changed", "Změny"),
}
MONTHS_EN = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]
MONTHS_CS = [
    "ledna", "února", "března", "dubna", "května", "června", "července",
    "srpna", "září", "října", "listopadu", "prosince",
]


@dataclass
class Version:
    name: str
    date: str
    sections: list[tuple[str, list[str]]] = field(default_factory=list)


def parse(text: str) -> list[Version]:
    versions = []
    for found in re.finditer(
        r"^## \[([^\]]+)\][ -]*([^\n]*)\n(.*?)(?=^## \[|\Z)", text, re.M | re.S
    ):
        name, date, body = found.group(1), found.group(2).strip(), found.group(3)
        if name.lower() == "unreleased" or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            continue  # nothing released yet, or "earlier" with no date to show
        version = Version(name, date)
        parts = {}
        for part in re.split(r"^### ", body, flags=re.M)[1:]:
            title, _, rest = part.partition("\n")
            heads = [
                " ".join(h.split())
                for h in re.findall(r"^- \*\*(.+?)\*\*", rest, re.M | re.S)
            ]
            if heads:
                parts.setdefault(title.strip(), []).extend(heads)
        version.sections = [(s, parts[s]) for s in SECTIONS if s in parts]
        if version.sections:
            versions.append(version)
    return versions


def inline(text: str) -> str:
    """Markdown's inline bits to HTML - after escaping, so nothing leaks through."""
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<![\w*])\*([^*]+)\*(?![\w*])", r"<em>\1</em>", out)
    out = re.sub(r"\[([^\]]+)\]\((https://[^)\s]+)\)", r'<a href="\2">\1</a>', out)
    return out


def headline(text: str) -> str:
    # "Two things are deliberately not remembered:" introduced a list in the
    # CHANGELOG; standing on its own it ends like a sentence.
    return text[:-1] + "." if text.endswith(":") else text


def nbsp_cs(text: str) -> str:
    """Czech keeps a one-letter preposition or conjunction on the next word's line."""
    return re.sub(r"(?<!\w)([AIKOSUVZaikosuvz]) ", "\\1\u00a0", text)


def date_en(iso: str) -> str:
    y, m, d = (int(x) for x in iso.split("-"))
    return f"{d} {MONTHS_EN[m - 1]} {y}"


def date_cs(iso: str) -> str:
    y, m, d = (int(x) for x in iso.split("-"))
    return f"{d}.&nbsp;{MONTHS_CS[m - 1]} {y}"


def both(en: str, cs: str) -> str:
    return f'<span data-l="en">{en}</span><span data-l="cs">{cs}</span>'


def render(versions: list[Version], cs: dict[str, str]) -> str:
    jump = "\n".join(
        f'    <a class="pill" href="#v{v.name.replace(".", "-")}">{v.name}</a>'
        for v in versions
    )
    blocks = []
    for index, v in enumerate(versions):
        anchor = "v" + v.name.replace(".", "-")
        latest = (
            ' <span class="pill new">' + both("latest", "nejnovější") + "</span>"
            if index == 0 else ""
        )
        parts = []
        for section, heads in v.sections:
            en_label, cs_label = SECTIONS[section]
            items = "\n".join(
                "        <li>"
                + both(inline(headline(h)), inline(nbsp_cs(headline(cs[h]))))
                + "</li>"
                for h in heads
            )
            parts.append(
                f'      <h3 class="kind-{section.lower()}">{both(en_label, cs_label)}</h3>\n'
                f"      <ul>\n{items}\n      </ul>"
            )
        blocks.append(
            f'  <article class="release" id="{anchor}">\n'
            f'    <header>\n'
            f'      <h2><a href="#{anchor}">{v.name}</a>{latest}</h2>\n'
            f'      <p class="date">{both(date_en(v.date), date_cs(v.date))}</p>\n'
            f"    </header>\n"
            f'    <div class="changes">\n' + "\n".join(parts) + "\n    </div>\n"
            f"  </article>"
        )
    return TEMPLATE.format(
        latest=versions[0].name,
        count=len(versions),
        first=versions[-1].name,
        jump=jump,
        releases="\n\n".join(blocks),
        full=FULL_CHANGELOG,
        github=RELEASES,
    )


def main() -> int:
    versions = parse(CHANGELOG.read_text(encoding="utf-8"))
    cs = json.loads(TRANSLATIONS.read_text(encoding="utf-8")) if TRANSLATIONS.exists() else {}
    missing = {
        h: "" for v in versions for _, heads in v.sections for h in heads if not cs.get(h)
    }
    if "--missing" in sys.argv:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(missing, ensure_ascii=False, indent=2))
        return 0
    if missing:
        print(
            f"{len(missing)} headline(s) have no Czech translation in "
            f"{TRANSLATIONS.name}; run with --missing to list them.",
            file=sys.stderr,
        )
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(render(versions, cs).encode("utf-8"))
    print(f"Wrote {OUT.relative_to(ROOT)}: {len(versions)} versions, newest {versions[0].name}")
    return 0


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Update history - Sitekeeper</title>
<meta name="description" content="What changed in each version of Sitekeeper, newest first.">
<link rel="icon" href="../favicon.ico">
<link rel="canonical" href="https://sitekeeper.em-production.eu/history/">
<link rel="preload" href="../assets/fonts/ibm-plex-sans-var-latin.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="../assets/fonts.css">
<!-- Generated by make_site_history.py from CHANGELOG.md - edit those, not this. -->
<script>
/* Same choice as the other pages, made before anything paints: ?lang= wins and
   is remembered, then an earlier choice, then the browser's language. */
(function () {{
  var key = "sitekeeper.site.lang", lang = null;
  var asked = /[?&]lang=(cs|en)\\b/.exec(location.search);
  try {{
    if (asked) {{ localStorage.setItem(key, asked[1]); }}
    lang = localStorage.getItem(key);
  }} catch (e) {{}}
  if (asked) {{ lang = asked[1]; }}
  if (lang !== "cs" && lang !== "en") {{
    lang = /^(cs|sk)\\b/i.test(navigator.language || "") ? "cs" : "en";
  }}
  document.documentElement.lang = lang;
}}());
</script>
<style>
/* The handbook's palette and type (wiki/index.html), trimmed to what a list
   of releases needs. */
:root {{
  --bg: #fbfbfc; --panel: #ffffff; --panel-alt: #f7f7f9; --card: #f2f2f5;
  --border: #dcdce1; --border-soft: #e9e9ee;
  --text: #17171a; --text-dim: #56565e; --text-faint: #86868f;
  --primary: #2563eb; --primary-soft: #e8efff; --primary-edge: #b9cdfb;
  --red: #c9252d; --green: #0c7a4f; --code-bg: #f4f4f7;
  --display: "Archivo", "Segoe UI", system-ui, sans-serif;
  --body: "IBM Plex Sans", "Segoe UI", system-ui, sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
  --bar: 56px;
  color-scheme: light;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0e0e0f; --panel: #141415; --panel-alt: #1a1a1c; --card: #202023;
    --border: #333338; --border-soft: #28282c;
    --text: #e6e6e8; --text-dim: #a2a2a8; --text-faint: #6e6e74;
    --primary: #3d7eff; --primary-soft: #16223d; --primary-edge: #2a3f6e;
    --red: #e5484d; --green: #3ecf8e; --code-bg: #1a1a1c;
    color-scheme: dark;
  }}
}}
*, *::before, *::after {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font: 400 15px/1.65 var(--body);
  -webkit-text-size-adjust: 100%;
}}
a {{ color: var(--primary); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
:focus-visible {{ outline: 2px solid var(--primary); outline-offset: 2px; border-radius: 3px; }}
html[lang="cs"] [data-l="en"],
html:not([lang="cs"]) [data-l="cs"] {{ display: none !important; }}
html {{ scroll-behavior: smooth; }}
@media (prefers-reduced-motion: reduce) {{ html {{ scroll-behavior: auto; }} }}

.topbar {{
  position: sticky; top: 0; z-index: 40;
  display: flex; align-items: center; gap: 14px;
  height: var(--bar); padding: 0 16px;
  background: color-mix(in srgb, var(--panel) 88%, transparent);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border-soft);
}}
.brand {{
  display: flex; align-items: center; gap: 9px;
  font: 700 16px/1 var(--display); letter-spacing: -.01em;
  color: var(--text); white-space: nowrap;
}}
.brand:hover {{ text-decoration: none; }}
.bar-link {{ font-size: 13.5px; color: var(--text-dim); white-space: nowrap; }}
.bar-spacer {{ flex: 1; }}
.lang {{
  display: inline-flex; flex: none; padding: 2px;
  background: var(--card); border: 1px solid var(--border); border-radius: 8px;
}}
.lang button {{
  font: 600 11px/1 var(--mono); letter-spacing: .04em;
  color: var(--text-faint); background: none; border: 0; border-radius: 6px;
  padding: 7px 7px; cursor: pointer;
}}
.lang button[aria-pressed="true"] {{ color: var(--text); background: var(--panel); box-shadow: 0 0 0 1px var(--border-soft); }}
.get {{
  display: inline-flex; align-items: center; gap: 7px; flex: none;
  font: 600 13px/1 var(--body); color: var(--text);
  background: var(--panel); border: 1px solid var(--border); border-radius: 7px;
  padding: 9px 11px; white-space: nowrap;
}}
.get:hover {{ text-decoration: none; border-color: var(--text-faint); }}

main {{ max-width: 860px; margin: 0 auto; padding: 40px 20px 72px; }}
.eyebrow {{
  font: 600 10.5px/1 var(--body); letter-spacing: .12em; text-transform: uppercase;
  color: var(--text-faint); margin: 0 0 9px;
}}
h1 {{
  font: 700 clamp(30px, 5vw, 42px)/1.1 var(--display);
  letter-spacing: -.025em; margin: 0 0 14px;
}}
.lede {{ max-width: 62ch; font-size: 17px; color: var(--text-dim); margin: 0 0 18px; }}
.jump {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 40px; }}
.pill {{
  display: inline-flex; align-items: center;
  font: 500 11px/1 var(--mono); color: var(--text-dim);
  border: 1px solid var(--border); border-radius: 999px; padding: 4px 9px;
  white-space: nowrap; vertical-align: middle;
}}
a.pill:hover {{ text-decoration: none; color: var(--text); border-color: var(--text-faint); }}
.pill.new {{ color: var(--primary); border-color: var(--primary-edge); background: var(--primary-soft); }}

.release {{
  display: grid; grid-template-columns: 150px minmax(0, 1fr); gap: 4px 28px;
  padding: 26px 0; border-top: 1px solid var(--border-soft);
  scroll-margin-top: calc(var(--bar) + 12px);
}}
.release header {{ min-width: 0; }}
.release h2 {{
  font: 700 22px/1.2 var(--display); letter-spacing: -.015em; margin: 0 0 4px;
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
}}
.release h2 a {{ color: var(--text); }}
.date {{ margin: 0; font-size: 13px; color: var(--text-faint); }}
.changes h3 {{
  font: 600 10.5px/1 var(--body); letter-spacing: .12em; text-transform: uppercase;
  color: var(--text-faint); margin: 4px 0 8px;
}}
.changes h3.kind-fixed {{ color: var(--red); }}
.changes h3.kind-added {{ color: var(--green); }}
.changes ul {{ margin: 0 0 18px; padding-left: 18px; }}
.changes ul:last-child {{ margin-bottom: 0; }}
.changes li {{ margin-bottom: 5px; }}
code {{
  font: 400 .87em/1.5 var(--mono); background: var(--code-bg);
  border: 1px solid var(--border-soft); border-radius: 4px; padding: .1em .34em;
}}
.more {{ border-top: 1px solid var(--border-soft); padding-top: 22px; color: var(--text-dim); }}
footer {{
  max-width: 860px; margin: 0 auto; padding: 22px 20px 32px;
  border-top: 1px solid var(--border-soft);
  font-size: 13px; color: var(--text-faint);
  display: flex; flex-wrap: wrap; gap: 8px 20px;
}}
@media (max-width: 700px) {{
  .release {{ grid-template-columns: minmax(0, 1fr); }}
  .bar-link {{ display: none; }}
}}
@media (max-width: 560px) {{
  .brand span {{ display: none; }}
  .get .get-label {{ display: none; }}
}}
</style>
</head>
<body>

<header class="topbar">
  <a class="brand" href="../">
    <svg width="19" height="19" viewBox="0 0 20 20" fill="none" aria-hidden="true">
      <rect x="1.4" y="1.4" width="17.2" height="17.2" rx="4.4" stroke="currentColor" stroke-width="1.5"/>
      <path d="M6.4 7.6 L9.3 10 L6.4 12.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M10.8 12.9 H14" stroke="#3d7eff" stroke-width="1.6" stroke-linecap="round"/>
    </svg>
    <span>Sitekeeper</span>
  </a>
  <a class="bar-link" href="../wiki/"><span data-l="en">Handbook</span><span data-l="cs">Příručka</span></a>
  <span class="bar-spacer"></span>
  <div class="lang" role="group" aria-label="Language / Jazyk">
    <button type="button" data-lang="en" aria-pressed="true">EN</button>
    <button type="button" data-lang="cs" aria-pressed="false">CS</button>
  </div>
  <a class="get" href="../#download">
    <svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M10 3.2v9.6M6.2 9.2 10 13l3.8-3.8M4 16.6h12"/>
    </svg>
    <span class="get-label"><span data-l="en">Download {latest}</span><span data-l="cs">Stáhnout {latest}</span></span>
  </a>
</header>

<main>
  <p class="eyebrow"><span data-l="en">Sitekeeper · {count} releases</span><span data-l="cs">Sitekeeper · {count} vydání</span></p>
  <h1><span data-l="en">Update history</span><span data-l="cs">Historie verzí</span></h1>
  <p class="lede">
    <span data-l="en">What changed in each version, newest first. Installed copies update themselves from 1.16.0 on; the full story of every change is in the <a href="{full}">CHANGELOG</a>.</span>
    <span data-l="cs">Co se změnilo v&nbsp;jednotlivých verzích, od nejnovější. Nainstalované kopie se od verze 1.16.0 aktualizují samy; podrobný popis každé změny najdete v&nbsp;souboru <a href="{full}">CHANGELOG</a>.</span>
  </p>
  <nav class="jump" aria-label="Versions">
{jump}
  </nav>

{releases}

  <p class="more">
    <span data-l="en">Before {first}: see the <a href="{full}">CHANGELOG</a>. Mac builds are on the <a href="{github}">GitHub releases page</a>.</span>
    <span data-l="cs">Před verzí {first}: viz <a href="{full}">CHANGELOG</a>. Verze pro Mac najdete na <a href="{github}">stránce vydání na GitHubu</a>.</span>
  </p>
</main>

<footer>
  <span>Sitekeeper {latest} · <span data-l="en">MIT licensed</span><span data-l="cs">licence MIT</span></span>
  <a href="https://rapl-group.eu/">RAPL Group, s.r.o.</a>
  <a href="../"><span data-l="en">Sitekeeper home</span><span data-l="cs">Domů na web Sitekeeperu</span></a>
  <a href="../wiki/"><span data-l="en">Handbook</span><span data-l="cs">Příručka</span></a>
</footer>

<script>
(function () {{
  "use strict";
  var KEY = "sitekeeper.site.lang", root = document.documentElement;
  var TITLE = {{ en: "Update history - Sitekeeper", cs: "Historie verzí - Sitekeeper" }};
  var buttons = Array.prototype.slice.call(document.querySelectorAll(".lang [data-lang]"));
  function apply(next) {{
    root.lang = next;
    document.title = TITLE[next];
    buttons.forEach(function (b) {{
      b.setAttribute("aria-pressed", String(b.getAttribute("data-lang") === next));
    }});
  }}
  buttons.forEach(function (b) {{
    b.addEventListener("click", function () {{
      var next = b.getAttribute("data-lang");
      try {{ localStorage.setItem(KEY, next); }} catch (e) {{}}
      apply(next);
    }});
  }});
  apply(root.lang === "cs" ? "cs" : "en");
}}());
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())
