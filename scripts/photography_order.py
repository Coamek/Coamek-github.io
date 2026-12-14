"""Shared gallery ordering and cover updates for the organizer and Instagram sync."""

from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re


BEST_HITS = "photography-best-hits.html"
ORDER_FILE = "data/photography-orders.json"
GALLERY = re.compile(r'(<div\b[^>]*\bclass="case-gallery photo-gallery(?: [^"]*)?"[^>]*>)(.*?)(</div>)', re.S)
FIGURE = re.compile(r'<figure\b[^>]*>.*?</figure>', re.S)
SOURCE = re.compile(r'\bsrc="([^"]+)"')
PREVIEW = re.compile(r'(<div class="photo-best-hits-preview">).*?(</div>)', re.S)
FILENAME = re.compile(r"photography-[a-z0-9-]+\.html")


def figures_from(page: str) -> dict[str, str]:
    match = GALLERY.search(page)
    if match is None:
        raise ValueError("The photo gallery could not be found.")
    figures = {}
    for figure in FIGURE.findall(match[2]):
        source = SOURCE.search(figure)
        if source is None or unescape(source[1]) in figures:
            raise ValueError("Every photograph must have one unique image source.")
        figures[unescape(source[1])] = figure
    return figures


def version(page: str) -> str:
    match = GALLERY.search(page)
    content = match[2] if match else page
    return sha256(content.replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()


def discover_galleries(root: Path) -> list[dict]:
    galleries = []
    for path in root.glob("photography-*.html"):
        if not FILENAME.fullmatch(path.name):
            continue
        page = path.read_text(encoding="utf-8")
        if GALLERY.search(page) is None:
            continue
        figures = figures_from(page)
        if not figures:
            continue
        heading = re.search(r'<h1\b[^>]*>(.*?)</h1>', page, re.S)
        title = unescape(re.sub(r"<[^>]+>", "", heading[1])) if heading else path.stem
        date = re.search(r'<time\b[^>]*datetime="(\d{4}-\d{2}-\d{2})"', page)
        date = date[1] if date else ""
        label = title + (f" - {date}" if date else "") + f" ({len(figures)})"
        galleries.append({"filename": path.name, "title": title, "label": label, "date": date})
    return sorted(galleries, key=lambda g: (g["filename"] != BEST_HITS, -int(g["date"].replace("-", "") or 0), g["title"]))


def validate_order(order: list[str], figures: dict[str, str]) -> None:
    if (not isinstance(order, list) or not all(isinstance(item, str) for item in order)
            or len(order) != len(figures) or set(order) != set(figures)):
        raise ValueError("The new order must include every current photograph exactly once.")


def reorder_page(page: str, order: list[str]) -> str:
    figures = figures_from(page)
    sources = [source for source in order if source in figures]
    selected = set(sources)
    sources.extend(source for source in figures if source not in selected)
    ordered = []
    for index, source in enumerate(sources):
        loading = "eager" if index < 4 else "lazy"
        ordered.append(re.sub(r'\bloading="[^"]*"', f'loading="{loading}"', figures[source]))
    match = GALLERY.search(page)
    body = "\n" + "\n".join("            " + figure for figure in ordered) + "\n        "
    page = page[:match.start(2)] + body + page[match.end(2):]
    if sources:
        image_url = "https://connoroamek.me/" + sources[0]
        page = re.sub(r'(<meta (?:property="og:image(?::secure_url)?"|name="twitter:image") content=")[^"]*(">)',
                      lambda m: m[1] + image_url + m[2], page)
    return page


def preview_image(figure: str) -> str:
    image = re.search(r'<img\b[^>]*>', figure)[0]
    image = re.sub(r'\sdata-no-lightbox\b', "", image).replace("<img ", "<img data-no-lightbox ", 1)
    return re.sub(r'\bloading="[^"]*"', 'loading="lazy"', image)


def update_cover(home: str, filename: str, page: str) -> str:
    figures = list(figures_from(page).values())
    if not figures:
        return home
    if filename == BEST_HITS:
        match = PREVIEW.search(home)
        if match is None:
            raise ValueError("The Best Hits category cover could not be found.")
        content = "\n" + "\n".join("                    " + preview_image(figure) for figure in figures[:4])
        content += f'\n                    <span class="photo-game-count">{len(figures)} photos</span>\n                '
        return home[:match.start()] + match[1] + content + match[2] + home[match.end():]
    card = re.compile(r'<a\b(?=[^>]*\bhref="' + re.escape(filename) + r'")[^>]*>.*?</a>', re.S)
    def replace(match):
        if "photo-game-card" not in match[0]:
            return match[0]
        return re.sub(r'<img\b[^>]*>', lambda _: preview_image(figures[0]), match[0], count=1)
    return card.sub(replace, home)


def load_orders(root: Path) -> dict[str, list[str]]:
    path = root / ORDER_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise ValueError("The saved photography orders could not be read.") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("galleries"), dict):
        raise ValueError("The saved photography orders have an invalid format.")
    for filename, order in data["galleries"].items():
        if (not FILENAME.fullmatch(filename) or not isinstance(order, list)
                or not all(isinstance(source, str) for source in order) or len(set(order)) != len(order)):
            raise ValueError("A saved photography order is invalid.")
    return data["galleries"]


def apply_saved_orders(root: Path, home: str, pages: dict[str, str]) -> str:
    for filename, order in load_orders(root).items():
        if filename in pages:
            page = pages[filename]
        elif (root / filename).is_file():
            page = (root / filename).read_bytes().decode("utf-8")
        else:
            continue
        updated = reorder_page(page, order)
        if updated != page or filename in pages:
            pages[filename] = updated
        home = update_cover(home, filename, updated)
    return home
