# classwargames

A static copy of [www.classwargames.net](https://www.classwargames.net/) (a
WordPress site), served with GitHub Pages.

## Layout

- `docs/`: the site itself. Open `docs/index.html` through a local web server
  (see below) to preview it.
- `tools/mirror.py`: the script that downloaded the live site and rewrote it
  for static hosting.
- `tools/optimize_images.py`: shrinks oversized photos so the site stays under
  the 1 GB GitHub Pages limit.
- `.github/workflows/pages.yml`: publishes `docs/` to GitHub Pages on every
  push to `main` that changes it.

## How the copy maps WordPress URLs

The live site uses query-string links, which a static host cannot serve, so
each one became a folder:

| Live site            | This copy               |
| -------------------- | ----------------------- |
| `/?p=5599`           | `p/5599/`               |
| `/?page_id=7`        | `page_id/7/`            |
| `/?cat=11&paged=2`   | `cat/11/paged/2/`       |
| `/?tag=games`        | `tag/games/`            |
| `/index.php/nggallery/thumbnails?page_id=2051` | `nggallery/thumbnails/page_id/2051/` |

Every internal link is relative, so the site works at any address, including
`https://<user>.github.io/classwargames/` and a custom domain.

## Preview locally

```sh
cd docs && python3 -m http.server 8000
# then open http://localhost:8000/
```

## Publishing

In the repository's **Settings → Pages**, set **Source** to **GitHub
Actions**. The workflow then deploys `docs/` whenever it changes on `main`
(or run it by hand from the Actions tab).

## Re-mirroring

```sh
pip install requests pillow
python3 tools/mirror.py docs          # downloads into docs/
python3 tools/optimize_images.py docs # resizes photos over 1 MB to 1920 px
```

Set `MIRROR_CACHE=/some/folder` to cache downloads between runs. Re-mirroring
overwrites `docs/`, so do not run it after editing the site by hand.

## What still points at the live site

These need a server, so they still use www.classwargames.net:

- the search box and the comment forms;
- RSS feeds, the WordPress REST API and oEmbed links in each page's `<head>`;
- Jetpack and Webarchitects visitor statistics scripts (visits to this copy
  are counted in the original site's stats).

Third-party resources (Vimeo embeds, Google Fonts, a jQuery plugin the theme
loads from cdnjs, Facebook links) are unchanged, as on the live site.
