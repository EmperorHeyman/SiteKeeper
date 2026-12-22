# The Sitekeeper website

This folder is the site at <https://sitekeeper.em-production.eu/>, file for
file. Static HTML, no build step, nothing server-side.

```
site/
  index.html        the home page - English and Czech in one file
  wiki/index.html   the handbook - English and Czech in one file
  .htaccess         HTTPS, /download/ and /download/mac -> newest version, cache rules
  favicon.ico       the app's icon.ico
  assets/
    fonts.css       Archivo, IBM Plex Sans, IBM Plex Mono (latin + latin-ext)
    fonts/          the woff2 files and their OFL licences
    og.png          the 1200x630 preview link unfurlers show
```

The installers are not in the repository. They live on the server in
`/download/`, uploaded from `installer/` (see below).

## Two languages, one file

Both pages carry every text twice, `data-l="en"` and `data-l="cs"`, and the
stylesheet shows the one matching `<html lang>`. A small script in `<head>`
picks it before anything paints: `?lang=cs` / `?lang=en` first (and remembers
it), then the visitor's earlier choice (`localStorage`, shared by both pages),
then the browser's language. Nothing flashes and the switch is instant.

The app itself is English, so the Czech text quotes its menus, buttons and
settings in English, exactly as they appear on screen (*Settings ▸ Transfers*,
**Test connection**). Translate the sentence around a label, never the label.

When you edit a section of the handbook, edit both halves of it. Each
`<section id="...">` holds a `<div data-l="en">` and a `<div data-l="cs">`
with the same markup; the rail, the filter and the "On this page" box read
whichever is showing.

## Fonts

Served from `assets/fonts/`, not from Google: an EU site that loads Google
Fonts sends every visitor's address to Google. `latin-ext` is what carries the
Czech diacritics - drop it and every ř and ě falls back to Segoe UI.

## Deploying

The site is `/subdomains/sitekeeper` on the `em-production` SFTP profile.
Through Sitekeeper's MCP server:

```
upload_folder  local_dir=site  remote_dir=/subdomains/sitekeeper  skip_identical=true
```

It merges and never deletes, and `.deployignore` keeps this README off the
server. Or arm `site/` as a synced folder on that connection, on git commit,
and let Sitekeeper deploy its own website.

## Releasing a new version

1. Upload `installer/Sitekeeper-X.Y.Z-Setup.exe` to `/download/` first, so
   the links work the moment the page names it. Old installers stay: their
   names never change, and `.exe`, `.dmg` and `.zip` are cached as immutable.
   When the Mac build on GitHub is done, take its `.dmg` (what the page
   offers) and `.zip` (what installed Macs update from) off the release
   (`gh release download X.Y.Z -D release`) and upload both the same way.
2. `.htaccess` - the `/download/` and `/download/mac` redirects name the
   newest installer and disk image.
3. `index.html` - search for the old version number. It is in the hero's meta
   line, the two download boxes, Windows and Mac (headings, the buttons' file
   names, the facts lists, the release date in both languages), the FAQ's `Get-FileHash` line and the
   footer. Replace the size, the **SHA-256**
   (`Get-FileHash` on the installer and on the `.dmg`) and the
   "What's new" list, in both languages.
4. `wiki/index.html` - the version appears in the title block, the badge in
   the top bar, the footer and the `User-Agent:` line of the example
   provisioning request (the app builds that header from `__version__`, so a
   stale one is a lie about what a panel will see). The title block and the
   example request exist once per language, so twice each. Update "Handbook
   last revised" in both languages too.

Historical mentions - "new in 1.12.0", the availability column in the delivery
table - are facts about when something arrived and stay as they are.

The provider contract is the part of the handbook most worth keeping honest -
if `mysql_runner/storage/provisioning.py` and the page ever disagree, the code
is right and the page is stale. It is the same material as
[`../HOSTING_PROVIDERS.md`](../HOSTING_PROVIDERS.md), written for reading.

## House style

No em dashes anywhere, in either language: a spaced hyphen ` - ` where a dash
would go. Grep `site/` for U+2014 before shipping.
