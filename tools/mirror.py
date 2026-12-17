#!/usr/bin/env python3
"""Mirror www.classwargames.net (a WordPress site using ?p= style permalinks)
into a static folder that GitHub Pages can serve.

Query-string URLs are mapped to folders, e.g.
    /?p=5599              -> p/5599/index.html
    /?page_id=7           -> page_id/7/index.html
    /?cat=11&paged=2      -> cat/11/paged/2/index.html
Assets keep their path with the ?ver= query dropped. Every internal link is
rewritten as a relative path so the copy works under any base path
(e.g. https://<user>.github.io/classwargames/).

Usage: python3 tools/mirror.py OUTPUT_DIR
"""
import hashlib
import html
import os
import posixpath
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import requests

ORIGIN = "https://www.classwargames.net"
HOSTS = {"www.classwargames.net", "classwargames.net"}
UA = "Mozilla/5.0 (static-mirror script)"

# Query keys that identify a real, crawlable WordPress view, in path order.
PAGE_KEYS = ["p", "page_id", "attachment_id", "cat", "tag", "author", "m",
             "year", "monthnum", "day", "w", "paged", "page", "cpage"]
DROP_KEYS = {"replytocom"}  # harmless to drop: same page, form handled by #respond
SKIP_PATH_PREFIXES = ("/wp-admin", "/wp-login.php", "/xmlrpc.php", "/wp-json",
                      "/wp-cron.php", "/wp-comments-post.php", "/wp-trackback.php")
MAX_ASSET_BYTES = 90 * 1024 * 1024  # GitHub rejects files over 100 MB

# Absolute URLs, both plain and JSON-escaped (https:\/\/www...).
ABS_RE = re.compile(
    r"(?:https?:)?//(?:www\.)?classwargames\.net(?:/[^\"'\s<>()\\]*)?")
ESC_RE = re.compile(
    r"https?:\\/\\/(?:www\.)?classwargames\.net((?:\\/[^\"'\s<>()\\]*)*)")
# Root-relative URLs inside attributes and CSS url().
ROOTREL_RE = re.compile(
    r"""((?:href|src|srcset|data-src|data-srcset|action|content)\s*=\s*["']|url\(\s*["']?)(/[^/"'\s<>()][^"'\s<>()]*)""")
PAGEREL_RE = re.compile(
    r"""((?:href|src|srcset|data-src)\s*=\s*["'])(?:\./|(?:\.\./)+)?((?:wp-content|wp-includes)/[^"'\s<>]*)""")
CSS_URL_RE = re.compile(r"""url\(\s*(["']?)([^"')]+)\1\s*\)|@import\s+(["'])([^"']+)\3""")

session = requests.Session()
session.headers["User-Agent"] = UA


def clean_entities(u):
    return u.replace("&#038;", "&").replace("&amp;", "&").replace("&#38;", "&")


def classify(url):
    """Return ('page', relpath) | ('asset', relpath) | (None, None) for a URL
    on this site. relpath is relative to the mirror root, without fragment."""
    url = clean_entities(url)
    if url.startswith("//"):
        url = "https:" + url
    parts = urllib.parse.urlsplit(url)
    if parts.hostname and parts.hostname not in HOSTS:
        return None, None
    path = parts.path or "/"
    if path.startswith(SKIP_PATH_PREFIXES):
        return None, None
    prefix = []
    m = re.fullmatch(r"/index\.php/nggallery/(\w+)/?", path)
    if m:  # NextGEN gallery views, e.g. /index.php/nggallery/thumbnails?page_id=7
        prefix, path = ["nggallery", m.group(1)], "/"
    if path in ("/", "/index.php"):
        q = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        q = [(k, v) for k, v in q if k not in DROP_KEYS]
        if any(k not in PAGE_KEYS for k, _ in q):
            return None, None  # feeds, search, rest_route, share links ...
        q.sort(key=lambda kv: PAGE_KEYS.index(kv[0]))
        segs = []
        for k, v in q:
            segs += [k, v.strip().replace("/", "%2F") or "_"]
        rel = "/".join(prefix + segs + ["index.html"])
        return "page", rel
    # Anything else on the host is treated as a static file. Folder URLs and
    # JS template placeholders are not files.
    rel = urllib.parse.unquote(path.lstrip("/"))
    if "{" in rel:
        return None, None
    if "." not in posixpath.basename(rel):
        # A folder such as /wp-content/plugins used as a base URL by scripts.
        if rel.startswith(("wp-content", "wp-includes")) and not parts.query:
            return "dir", rel.rstrip("/")
        return None, None
    if parts.query and not re.fullmatch(r"(ver|v|version|t)=[^&]*", parts.query):
        root, ext = posixpath.splitext(rel)
        rel = f"{root}.{hashlib.sha1(parts.query.encode()).hexdigest()[:8]}{ext}"
    return "asset", rel


def page_url(rel):
    """Inverse of classify for pages: mirror path -> original URL."""
    segs = rel.split("/")[:-1]
    path = "/"
    if segs[:1] == ["nggallery"]:
        path, segs = "/index.php/nggallery/" + segs[1], segs[2:]
    if not segs:
        return ORIGIN + path
    q = [(segs[i], urllib.parse.unquote(segs[i + 1])) for i in range(0, len(segs), 2)]
    return ORIGIN + path + "?" + urllib.parse.urlencode(q)


def relative(from_file, to_file, is_page):
    """Relative URL from one mirror file to another; pages link to their folder."""
    target = to_file
    if is_page:
        target = posixpath.dirname(to_file)
        target = (target + "/") if target else ""
    start = posixpath.dirname(from_file) or "."
    if not target:
        r = posixpath.relpath(".", start)
        return "./" if r == "." else r + "/"
    r = posixpath.relpath(target.rstrip("/") or ".", start)
    if is_page:
        r = r + "/" if r != "." else "./"
    return urllib.parse.quote(r, safe="/")


def find_urls(text, base_url):
    """All site URLs referenced by an HTML/CSS/JS text."""
    found = set()
    for m in ABS_RE.finditer(text):
        found.add(m.group(0))
    for m in ESC_RE.finditer(text):
        found.add(ORIGIN + m.group(1).replace("\\/", "/"))
    for m in ROOTREL_RE.finditer(text):
        found.add(ORIGIN + m.group(2))
    for m in PAGEREL_RE.finditer(text):
        found.add(ORIGIN + "/" + m.group(2))
    return found


def rewrite(text, cur_rel, known_pages, known_assets):
    """Rewrite site URLs in text to relative links from cur_rel."""

    def target_for(raw):
        raw_clean = clean_entities(raw)
        frag = ""
        if "#" in raw_clean:
            raw_clean, frag = raw_clean.split("#", 1)
            frag = "#" + frag
        kind, rel = classify(raw_clean)
        if kind == "page" and rel in known_pages:
            return relative(cur_rel, rel, True) + frag
        if kind == "asset" and rel in known_assets:
            return relative(cur_rel, rel, False) + frag
        if kind == "dir":
            r = relative(cur_rel, rel + "/index.html", True)
            return (r if raw_clean.endswith("/") else r.rstrip("/")) + frag
        return None

    def abs_sub(m):
        start = m.start()
        # Leave form targets (search, comments) pointing at the live site.
        if re.search(r"action\s*=\s*[\"']$", text[max(0, start - 12):start]):
            return m.group(0)
        t = target_for(m.group(0))
        return t if t is not None else m.group(0)

    def esc_sub(m):
        t = target_for(ORIGIN + m.group(1).replace("\\/", "/"))
        return t.replace("/", "\\/") if t is not None else m.group(0)

    def rootrel_sub(m):
        if m.group(1).startswith("action"):
            return m.group(0)
        t = target_for(ORIGIN + m.group(2))
        return m.group(1) + t if t is not None else m.group(0)

    text = PAGEREL_RE.sub(lambda m: m.group(1) + ORIGIN + "/" + m.group(2), text)
    text = ESC_RE.sub(esc_sub, text)
    text = ABS_RE.sub(abs_sub, text)
    text = ROOTREL_RE.sub(rootrel_sub, text)
    return text


CACHE = os.environ.get("MIRROR_CACHE")


class Cached:
    def __init__(self, status_code, headers):
        self.status_code, self.headers, self.encoding = status_code, headers, None


def fetch(url, tries=4):
    """Fetch with an optional on-disk cache (set MIRROR_CACHE to a folder)."""
    key = hashlib.sha1(url.encode()).hexdigest()
    if CACHE:
        meta = os.path.join(CACHE, key + ".meta")
        if os.path.exists(meta):
            status, ctype = open(meta).read().split("\n", 1)
            data = os.path.join(CACHE, key + ".body")
            body = open(data, "rb").read() if os.path.exists(data) else None
            return Cached(int(status), {"content-type": ctype}), body
    r, body = _fetch(url, tries)
    if CACHE and r is not None:
        os.makedirs(CACHE, exist_ok=True)
        if body is not None:
            with open(os.path.join(CACHE, key + ".body"), "wb") as f:
                f.write(body)
        with open(os.path.join(CACHE, key + ".meta"), "w") as f:
            f.write(f"{r.status_code}\n{r.headers.get('content-type', '')}")
    return r, body


def _fetch(url, tries):
    for i in range(tries):
        try:
            r = session.get(url, timeout=60, stream=True)
            size = int(r.headers.get("content-length") or 0)
            if size > MAX_ASSET_BYTES:
                r.close()
                return r, None
            body = r.content
            return r, body
        except requests.RequestException as e:
            if i == tries - 1:
                print(f"  ! {url}: {e}", file=sys.stderr)
                return None, None
            time.sleep(2 * (i + 1))


def main(out):
    pages = {}       # rel -> html text
    page_status = {}
    assets = {}      # rel -> source url
    page_queue = ["index.html"]
    seen_pages = {"index.html"}
    asset_queue = []
    seen_assets = set()
    skipped = set()

    def enqueue_from(text, base):
        for u in find_urls(text, base):
            u = clean_entities(u)
            kind, rel = classify(u.split("#", 1)[0])
            if kind == "page" and rel not in seen_pages:
                seen_pages.add(rel)
                page_queue.append(rel)
            elif kind == "asset" and rel not in seen_assets:
                seen_assets.add(rel)
                asset_queue.append((rel, clean_entities(u.split("#", 1)[0])))
            elif kind is None:
                skipped.add(u)

    # 1. Crawl pages.
    while page_queue:
        batch, page_queue[:] = page_queue[:8], page_queue[8:]
        with ThreadPoolExecutor(4) as ex:
            results = list(ex.map(lambda rel: (rel, fetch(page_url(rel))), batch))
        for rel, (r, body) in results:
            if r is None or body is None:
                continue
            page_status[rel] = r.status_code
            ctype = r.headers.get("content-type", "")
            if r.status_code != 200:
                print(f"  {r.status_code} {page_url(rel)}")
                continue
            if "html" not in ctype:
                # e.g. an attachment that serves a file directly
                assets_rel = rel
                pages[rel] = None
                os.makedirs(os.path.join(out, os.path.dirname(rel)), exist_ok=True)
                with open(os.path.join(out, rel), "wb") as f:
                    f.write(body)
                continue
            text = body.decode(r.encoding or "utf-8", errors="replace")
            pages[rel] = text
            enqueue_from(text, page_url(rel))
        print(f"pages: {len(pages)} done, {len(page_queue)} queued, assets seen {len(seen_assets)}")

    # 2. Download assets (CSS may reference more assets).
    while asset_queue:
        batch, asset_queue[:] = asset_queue[:32], asset_queue[32:]
        with ThreadPoolExecutor(8) as ex:
            results = list(ex.map(lambda ru: (ru, fetch(ru[1])), batch))
        for (rel, url), (r, body) in results:
            if r is None:
                continue
            if body is None:
                print(f"  too large, left on live site: {url}")
                continue
            if r.status_code != 200:
                print(f"  {r.status_code} {url}")
                continue
            assets[rel] = url
            dest = os.path.join(out, rel)
            os.makedirs(os.path.dirname(dest) or out, exist_ok=True)
            with open(dest, "wb") as f:
                f.write(body)
            if rel.endswith(".css"):
                text = body.decode("utf-8", errors="replace")
                for m in CSS_URL_RE.finditer(text):
                    ref = m.group(2) or m.group(4)
                    if ref.startswith("data:"):
                        continue
                    absu = urllib.parse.urljoin(url, ref.strip())
                    kind, arel = classify(absu.split("#", 1)[0])
                    if kind == "asset" and arel not in seen_assets:
                        seen_assets.add(arel)
                        asset_queue.append((arel, absu.split("#", 1)[0]))
        print(f"assets: {len(assets)} saved, {len(asset_queue)} queued")

    known_pages = {r for r, t in pages.items() if t is not None}
    known_assets = set(assets)

    # 3. Rewrite CSS: absolute site URLs become relative; relative ones already work.
    for rel in known_assets:
        if rel.endswith(".css"):
            p = os.path.join(out, rel)
            with open(p, encoding="utf-8", errors="surrogateescape") as f:
                text = f.read()
            new = rewrite(text, rel, known_pages, known_assets)
            if new != text:
                with open(p, "w", encoding="utf-8", errors="surrogateescape") as f:
                    f.write(new)

    # 4. Write pages.
    for rel, text in pages.items():
        if text is None:
            continue
        new = rewrite(text, rel, known_pages, known_assets)
        dest = os.path.join(out, rel)
        os.makedirs(os.path.dirname(dest) or out, exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(new)

    with open(os.path.join(out, ".nojekyll"), "w"):
        pass
    print(f"\nDone: {len(known_pages)} pages, {len(known_assets)} assets.")
    print(f"Non-200 pages: {sum(1 for s in page_status.values() if s != 200)}")
    print("Site URLs left pointing at the live site (sample):")
    for u in sorted(skipped)[:60]:
        print("   ", u)
    print(f"   ... {len(skipped)} total")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "docs")
