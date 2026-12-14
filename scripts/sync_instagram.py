#!/usr/bin/env python3
"""Import the owner's Instagram photos into the existing static portfolio.

Requires Pillow for new image downloads. Authentication stays in the
INSTAGRAM_ACCESS_TOKEN environment variable and is never written to the site.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from html import escape, unescape
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
from statistics import median
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from photography_order import apply_saved_orders


CATEGORIES = ("basketball", "hockey", "media-day", "personal")
MARKER_KEYS = ("basketball", "hockey", "media-day", "personal-vertical", "personal-wide")
ASSET_DIRECTORY = "assets/photography/web/instagram"
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_IMAGE_PIXELS = 60_000_000
MAX_JSON_BYTES = 10 * 1024 * 1024
MEDIA_FIELDS = "id,caption,media_type,media_url,permalink,timestamp,alt_text"
CHILD_FIELDS = "id,media_type,media_url,alt_text"
UNKNOWN_CATEGORY_REASON = "No clear category; add a #portfolio_ category tag or an ID override."


class SyncError(Exception):
    """A safe, user-readable import failure."""


class APIError(SyncError):
    def __init__(self, message: str, unsupported_caption: bool = False):
        super().__init__(message)
        self.unsupported_caption = unsupported_caption


def numeric_id(value: object) -> str:
    result = str(value)
    if not re.fullmatch(r"[0-9]{1,40}", result):
        raise SyncError("Instagram returned an invalid media or account ID.")
    return result


def read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SyncError(f"Missing required file: {path.name}") from None
    except (UnicodeError, json.JSONDecodeError):
        raise SyncError(f"Invalid JSON in {path.name}.") from None


def load_config(path: Path) -> dict:
    config = read_json(path)
    if not isinstance(config, dict):
        raise SyncError("Instagram config must be a JSON object.")
    username = config.get("username", "")
    version = config.get("api_version", "v27.0")
    overrides = config.get("category_overrides", {})
    splits = config.get("image_splits", {})
    games = config.get("game_overrides", {})
    login_method, account_id = login_settings(config.get("login_method", "instagram"),
                                              config.get("instagram_account_id"))
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username):
        raise SyncError("Set a valid Instagram username in instagram-config.json.")
    if not isinstance(version, str) or not re.fullmatch(r"v[0-9]+\.[0-9]+", version):
        raise SyncError("Instagram api_version must look like v27.0.")
    if not isinstance(overrides, dict):
        raise SyncError("category_overrides must map media IDs to categories or skip.")
    for media_id, category in overrides.items():
        numeric_id(media_id)
        if category not in (*CATEGORIES, "skip"):
            raise SyncError("Every category override must be basketball, hockey, media-day, personal, or skip.")
    if not isinstance(splits, dict):
        raise SyncError("image_splits must map media IDs to split settings.")
    for media_id, settings in splits.items():
        numeric_id(media_id)
        if settings is False:
            continue
        if (not isinstance(settings, dict) or type(settings.get("at")) not in (int, float)
                or not 0 < settings["at"] < 1
                or any(not isinstance(settings.get(key, ""), str) for key in ("alt_top", "alt_bottom"))):
            raise SyncError("Each image split needs an at fraction between 0 and 1, or false to keep the image whole.")
        trims = settings.get("trim_rows", {})
        if not isinstance(trims, dict) or set(trims) - {"top", "bottom"}:
            raise SyncError("Split trim_rows must map top or bottom to [first rows, last rows].")
        for trim in trims.values():
            validate_trim_rows(trim)
    if not isinstance(games, dict):
        raise SyncError("game_overrides must map post IDs to game titles and dates.")
    for post_id, game in games.items():
        numeric_id(post_id)
        validate_game(game)
    return {"username": username, "api_version": version, "category_overrides": overrides,
            "login_method": login_method, "instagram_account_id": account_id, "image_splits": splits,
            "game_overrides": games}


def validate_trim_rows(trim: object) -> None:
    if (not isinstance(trim, list) or len(trim) != 2
            or any(type(value) is not int or value < 0 for value in trim)):
        raise SyncError("Split trim_rows must contain two nonnegative integer row counts.")


def validate_game(game: object) -> None:
    if (not isinstance(game, dict) or not isinstance(game.get("title"), str)
            or not game["title"].strip() or len(game["title"]) > 160
            or not isinstance(game.get("date"), str)):
        raise SyncError("Each game needs a title and a date in YYYY-MM-DD format.")
    try:
        if date.fromisoformat(game["date"]).isoformat() != game["date"]:
            raise ValueError
    except ValueError:
        raise SyncError("Each game date must be a valid date in YYYY-MM-DD format.") from None


def game_from_caption(caption: str) -> dict | None:
    """Use a caption's event date, never its Instagram publication date."""
    match = re.search(
        r"\b(vs\.?|at)\s+(.+?)\s+[-\u2013\u2014]\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})\b",
        caption, re.IGNORECASE)
    if not match:
        return None
    relation, opponent, month, day, year = match.groups()
    try:
        event_date = date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day))
    except ValueError:
        return None
    opponent = opponent.strip().title().replace("Uw-", "UW-")
    return {"title": f"Wisconsin {'at' if relation.lower() == 'at' else 'vs.'} {opponent}",
            "date": event_date.isoformat()}


def login_settings(login_method: object, account_id: object) -> tuple[str, str | None]:
    if login_method not in ("instagram", "unified"):
        raise SyncError("Instagram login_method must be instagram or unified.")
    if login_method == "unified" or account_id is not None:
        if (isinstance(account_id, bool) or not isinstance(account_id, (str, int))
                or not re.fullmatch(r"[0-9]{1,40}", str(account_id))):
            raise SyncError("Unified Login requires a numeric instagram_account_id in instagram-config.json.")
        account_id = str(account_id)
    return login_method, account_id


def timestamp_key(value: object) -> datetime:
    if not isinstance(value, str):
        raise SyncError("A photo is missing its Instagram timestamp.")
    try:
        normalized = re.sub(r"([+-][0-9]{2})([0-9]{2})$", r"\1:\2", value.replace("Z", "+00:00"))
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except ValueError:
        raise SyncError("A photo has an invalid Instagram timestamp.") from None


def clean_permalink(value: object) -> str:
    if not isinstance(value, str):
        raise SyncError("An Instagram photo is missing its post link.")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.netloc not in ("instagram.com", "www.instagram.com")
            or not re.fullmatch(r"/(?:[A-Za-z0-9_.]+/)?(?:p|reel|tv)/[A-Za-z0-9_-]+/?", parsed.path)):
        raise SyncError("An Instagram photo has an invalid post link.")
    return urlunsplit(("https", parsed.netloc, parsed.path.rstrip("/") + "/", "", ""))


def load_manifest(path: Path) -> dict:
    manifest = read_json(path) if path.exists() else {"version": 1, "photos": [], "pending": []}
    if (not isinstance(manifest, dict) or manifest.get("version") != 1
            or not isinstance(manifest.get("photos"), list)
            or not isinstance(manifest.get("pending"), list)):
        raise SyncError("instagram-photos.json must contain version 1, photos, and pending.")
    seen = set()
    for photo in manifest["photos"]:
        if not isinstance(photo, dict):
            raise SyncError("The Instagram manifest contains an invalid photo.")
        media_id = numeric_id(photo.get("id"))
        numeric_id(photo.get("post_id"))
        if "carousel_position" in photo and (type(photo["carousel_position"]) is not int or photo["carousel_position"] < 0):
            raise SyncError("The Instagram manifest contains an invalid carousel position.")
        if media_id in seen:
            raise SyncError("The Instagram manifest contains duplicate photo IDs.")
        seen.add(media_id)
        if photo.get("category") not in CATEGORIES:
            raise SyncError("The Instagram manifest contains an invalid photo category.")
        if photo.get("src") != f"{ASSET_DIRECTORY}/{media_id}.jpg":
            raise SyncError("The Instagram manifest contains an invalid image path.")
        for dimension in ("width", "height"):
            if type(photo.get(dimension)) is not int or not 1 <= photo[dimension] <= 1800:
                raise SyncError("The Instagram manifest contains invalid image dimensions.")
        if not isinstance(photo.get("alt"), str):
            raise SyncError("The Instagram manifest contains invalid image alt text.")
        if "game" in photo:
            validate_game(photo["game"])
        if "split_at" in photo and (type(photo["split_at"]) not in (int, float) or not 0 < photo["split_at"] < 1):
            raise SyncError("The Instagram manifest contains an invalid split position.")
        split_source = photo.get("split_source", photo)
        if "split_source" in photo:
            if (not isinstance(split_source, dict)
                    or split_source.get("src") != f"{ASSET_DIRECTORY}/{media_id}-source.png"
                    or any(type(split_source.get(key)) is not int or not 1 <= split_source[key] <= MAX_IMAGE_PIXELS
                           for key in ("width", "height"))
                    or split_source["width"] * split_source["height"] > MAX_IMAGE_PIXELS):
                raise SyncError("The Instagram manifest contains an invalid full-resolution split source.")
        if "parts" in photo:
            parts = photo["parts"]
            if not isinstance(parts, list) or len(parts) != 2:
                raise SyncError("A split photograph must have top and bottom image parts.")
            for part, name in zip(parts, ("top", "bottom")):
                if (not isinstance(part, dict) or part.get("part") != name
                        or part.get("src") != f"{ASSET_DIRECTORY}/{media_id}-{name}.png"
                        or part.get("width") != split_source["width"]
                        or type(part.get("height")) is not int or not 0 < part["height"] < split_source["height"]
                        or not isinstance(part.get("alt"), str)):
                    raise SyncError("The Instagram manifest contains an invalid split image part.")
                validate_trim_rows(part.get("trim_rows", [0, 0]))
            covered_height = sum(part["height"] + sum(part.get("trim_rows", [0, 0])) for part in parts)
            if covered_height != split_source["height"]:
                raise SyncError("Split image parts and trimmed rows must cover the entire source photograph.")
            if any("trim_rows" in part for part in parts):
                if "split_at" not in photo:
                    raise SyncError("Trimmed image parts need a saved split position.")
                boundary = round(split_source["height"] * photo["split_at"])
                if parts[0]["height"] + sum(parts[0].get("trim_rows", [0, 0])) != boundary:
                    raise SyncError("Trimmed image parts must match the saved split position.")
        clean_permalink(photo.get("permalink"))
        timestamp_key(photo.get("timestamp"))
    for pending in manifest["pending"]:
        if not isinstance(pending, dict):
            raise SyncError("The Instagram manifest contains an invalid pending photo.")
        media_id = numeric_id(pending.get("id"))
        if "post_id" in pending:
            numeric_id(pending["post_id"])
        if media_id in seen:
            raise SyncError("The Instagram manifest contains duplicate media IDs.")
        seen.add(media_id)
        clean_permalink(pending.get("permalink"))
        if not all(isinstance(pending.get(key), str) for key in ("caption", "reason")):
            raise SyncError("The Instagram manifest contains an invalid pending photo.")
    return manifest


def classify_caption(caption: str) -> tuple[str | None, str]:
    """Prefer explicit portfolio tags, then unambiguous caption keywords."""
    text = caption.casefold()
    tags = set(re.findall(r"(?<!\w)#portfolio_(basketball|hockey|media_day|personal)(?!\w)", text))
    if len(tags) == 1:
        return tags.pop().replace("_", "-"), ""
    if tags:
        return None, "Conflicting #portfolio_ category tags; choose one tag or add an ID override."
    if re.search(r"\bmedia[\s_-]*day\b", text):
        return "media-day", ""
    basketball = bool(re.search(r"\b(?:basketball|hoops|bball|mbb|wbb)\b", text))
    hockey = bool(re.search(r"\b(?:hockey|whky|mhky|puck)\b", text))
    if basketball and hockey:
        return None, "Both basketball and hockey appear; add a #portfolio_ category tag or an ID override."
    if basketball:
        return "basketball", ""
    if hockey:
        return "hockey", ""
    if re.search(r"\b(?:personal|landscapes?|nature|travel|travels)\b", text):
        return "personal", ""
    return None, UNKNOWN_CATEGORY_REASON


def photo_alt(alt_text: object, caption: str, category: str, username: str) -> str:
    text = alt_text if isinstance(alt_text, str) and alt_text.strip() else caption
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        text = f"{category.replace('-', ' ').capitalize()} photograph by @{username}"
    return text if len(text) <= 240 else text[:237].rstrip() + "..."


def validate_markers(html: str) -> None:
    spans = []
    unified = '<!-- photography:galleries:' in html
    marker_pairs = [("galleries", "<!-- photography:galleries:start -->", "<!-- photography:galleries:end -->")] if unified else [
        (key, f"<!-- instagram:{key}:start -->", f"<!-- instagram:{key}:end -->") for key in MARKER_KEYS
    ]
    for key, start, end in marker_pairs:
        if html.count(start) != 1 or html.count(end) != 1:
            raise SyncError(f"photography.html needs exactly one Instagram marker pair for {key}.")
        first, last = html.index(start), html.index(end)
        if first >= last:
            raise SyncError(f"The Instagram marker pair for {key} is out of order.")
        spans.append((first, last + len(end)))
    start, end = "<!-- photography:game-index:start -->", "<!-- photography:game-index:end -->"
    if start in html or end in html:
        if html.count(start) != 1 or html.count(end) != 1 or html.index(start) >= html.index(end):
            raise SyncError("photography.html needs exactly one ordered game index marker pair.")
        spans.append((html.index(start), html.index(end) + len(end)))
    spans.sort()
    if any(right[0] < left[1] for left, right in zip(spans, spans[1:])):
        raise SyncError("Instagram marker blocks must not overlap or nest.")


def sorted_photos(photos: list[dict]) -> list[dict]:
    """Keep newest posts first and preserve each carousel's supplied slide order."""
    posts = {}
    for photo in sorted(photos, key=lambda item: timestamp_key(item["timestamp"]), reverse=True):
        posts.setdefault(photo["post_id"], []).append(photo)
    ordered = []
    for items in posts.values():
        # Stable sorting preserves the saved sequence when legacy positions are unknown.
        items.sort(key=lambda item: item.get("carousel_position", sys.maxsize))
        ordered.extend(items)
    return ordered


def render_game_dates(dates: set[str]) -> str:
    ordered = sorted(date.fromisoformat(value) for value in dates)
    first, last = ordered[0], ordered[-1]
    if len(ordered) == 1:
        return f'<time datetime="{first.isoformat()}">{first:%B} {first.day}, {first.year}</time>'
    if len(ordered) == 2:
        start = f'{first:%B} {first.day}'
        if first.year != last.year:
            start += f', {first.year}'
        end = f'{last:%B} {last.day}' if (first.year, first.month) != (last.year, last.month) else str(last.day)
        separator = '\u2013' if (last - first).days == 1 else ' &amp; '
        return (f'<span class="photo-game-dates"><time datetime="{first.isoformat()}">{start}</time>'
                f'{separator}<time datetime="{last.isoformat()}">{end}, {last.year}</time></span>')
    return '<span class="photo-game-dates">' + ' &amp; '.join(
        f'<time datetime="{value.isoformat()}">{value:%B} {value.day}, {value.year}</time>' for value in ordered
    ) + '</span>'


def game_gallery_id(category: str, game: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", game["title"].casefold()).strip("-")
    return f'{category}-game-{game["date"]}-{slug}'


def load_game_extras(root: Path) -> dict[str, list[str]]:
    """Keep portfolio-only game photographs separate from Instagram's media records."""
    extras = {}
    for category in ("basketball", "hockey"):
        for path in sorted((root / "data").glob(f"photography-{category}-game-*.html")):
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                raise SyncError(f"A readable {path.name} is required for its portfolio-only photographs.") from None
            figures = re.findall(r'<figure\b[^>]*>.*?</figure>', source, re.DOTALL)
            if not figures:
                raise SyncError(f"{path.name} must contain its portfolio-only photograph figures.")
            gallery_date = re.match(r'photography-(?:basketball|hockey)-game-(\d{4}-\d{2}-\d{2})-', path.stem)
            for figure in figures:
                for value in re.findall(r'\bdata-photo-date="([^"]*)"', figure):
                    try:
                        date.fromisoformat(value)
                    except ValueError:
                        raise SyncError(f"{path.name} contains an invalid photograph date.") from None
                    if gallery_date and value != gallery_date[1]:
                        raise SyncError(f"{path.name} contains a photograph from a different game date.")
                for value in re.findall(r'\bdata-instagram-post-url="([^"]*)"', figure):
                    clean_permalink(unescape(value))
                    position = re.search(r'\bdata-instagram-position="([0-9]+)"', figure)
                    if position is None:
                        raise SyncError(f"{path.name} needs a carousel position for each saved Instagram photograph.")
            extras[path.stem.removeprefix("photography-")] = figures
    return extras


def render_game_groups(photos: list[dict], category: str, overrides: dict,
                       extras: dict[str, list[str]] | None = None) -> list[str]:
    groups = {}
    for photo in photos:
        game = overrides.get(photo["post_id"]) or photo.get("game") or game_from_caption(photo["alt"])
        key = (game["title"].casefold(), game["date"]) if game else photo["post_id"]
        if key not in groups:
            groups[key] = {"game": game, "photos": [], "dates": set()}
        if game:
            groups[key]["dates"].add(game["date"])
        groups[key]["photos"].append(photo)
    # A locally saved game can appear before its authenticated Instagram import.
    known_ids = {game_gallery_id(category, group["game"]) for group in groups.values() if group["game"]}
    for target, figures in (extras or {}).items():
        if not target.startswith(f'{category}-game-') or target in known_ids:
            continue
        event_date = re.match(rf'{category}-game-(\d{{4}}-\d{{2}}-\d{{2}})-', target)
        title = re.search(r'\bdata-game-title="([^"]+)"', '\n'.join(figures))
        if not event_date or not title:
            raise SyncError(f"{target} needs a dated filename and data-game-title to create its own gallery.")
        game = {"title": unescape(title[1]), "date": event_date[1]}
        validate_game(game)
        if game_gallery_id(category, game) != target:
            raise SyncError(f"{target} must match its game title and date.")
        groups[(game["title"].casefold(), game["date"])] = {"game": game, "photos": [], "dates": {game["date"]}}
    lines = []
    ordered = sorted(groups.values(), key=lambda group: (
        max(group["dates"]) if group["game"] else timestamp_key(group["photos"][0]["timestamp"]).date().isoformat()
    ), reverse=True)
    for group in ordered:
        game = group["game"]
        heading_id = game_gallery_id(category, game) if game else f'{category}-game-{group["photos"][0]["post_id"]}'
        title = game["title"] if game else f'{category.capitalize()} photographs'
        supplemental = (extras or {}).get(heading_id, [])
        saved_post_figures, portfolio_figures = [], []
        saved_positions = set()
        for figure in supplemental:
            source = re.search(r'\bdata-instagram-post-url="([^"]*)"', figure)
            if source:
                position = int(re.search(r'\bdata-instagram-position="([0-9]+)"', figure)[1])
                key = (urlsplit(unescape(source[1])).path.rstrip("/"), position)
                # Keep the saved framing and split photographs when the API imports this slide later.
                saved_positions.add(key)
                saved_post_figures.append(figure)
            else:
                portfolio_figures.append(figure)
        lines.extend([f'<section class="photo-game" aria-labelledby="{heading_id}">',
                      '    <div class="photo-game-heading">',
                      f'        <h3 id="{heading_id}" tabindex="-1">{escape(title)}</h3>'])
        if game:
            lines.append('        ' + render_game_dates(group["dates"]))
        lines.extend(['    </div>', f'    <div class="case-gallery photo-gallery {category}-gallery">'])
        imported_figures = [render_photo(photo) for photo in group["photos"]
                            if (urlsplit(photo["permalink"]).path.rstrip("/"), photo.get("carousel_position")) not in saved_positions]
        gallery_figures = saved_post_figures + imported_figures + portfolio_figures
        gallery_figures.sort(key=lambda figure: not bool(re.search(r'<figure\b[^>]*\bdata-gallery-first(?=[\s=>])', figure)))
        lines.extend('        ' + figure for figure in gallery_figures)
        lines.extend(['    </div>', '</section>'])
    return lines


def render_photo(photo: dict) -> str:
    attr = lambda value: escape(str(value), quote=True)
    classes = "instagram-photo"
    if photo["category"] != "personal" and photo["width"] > photo["height"]:
        classes += " instagram-photo-horizontal"
    part_attribute = f' data-instagram-part="{attr(photo["part"])}"' if "part" in photo else ""
    return (
        f'<figure class="{classes}" data-instagram-id="{attr(photo["id"])}"{part_attribute}>'
        f'<img src="{attr(photo["src"])}" alt="{attr(photo["alt"])}" '
        f'width="{photo["width"]}" height="{photo["height"]}" loading="lazy" decoding="async"></figure>'
    )


class GameIndexParser(HTMLParser):
    """Read the rendered game headings, including hand-curated galleries and date ranges."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.games = []
        self.current = None
        self.in_heading = False
        self.in_title = False

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        classes = attrs.get("class", "").split()
        if ((tag == "section" and "photo-game" in classes)
                or (tag == "a" and "photo-game-card" in classes)):
            self.current = {"target": attrs.get("aria-labelledby", attrs.get("id", "")),
                            "href": attrs.get("href", ""), "title": [], "date": []}
        elif self.current and tag == "div" and "photo-game-heading" in classes:
            self.in_heading = True
        elif self.in_heading and tag == "h3":
            self.in_title = True
        elif self.in_heading and tag == "time":
            self.current["sort_date"] = max(self.current.get("sort_date", ""), attrs.get("datetime", ""))

    def handle_data(self, data):
        if self.in_heading and self.current:
            self.current["title" if self.in_title else "date"].append(data)

    def handle_endtag(self, tag):
        if tag == "h3":
            self.in_title = False
        elif tag == "div" and self.in_heading:
            self.games.append({key: " ".join("".join(value).split()) if isinstance(value, list) else value
                               for key, value in self.current.items()})
            self.current = None
            self.in_heading = False


def render_game_index(html: str) -> str:
    start, end = "<!-- photography:game-index:start -->", "<!-- photography:game-index:end -->"
    if start not in html:
        return html
    parser = GameIndexParser()
    parser.feed(html)
    games = sorted(parser.games, key=lambda game: game.get("sort_date", ""), reverse=True)
    lines = ['<div class="game-index-group">', '    <ul>'] if games else []
    for game in games:
        title = escape(game["title"].removeprefix("Wisconsin "))
        href = game["href"] or f'#{game["target"]}'
        lines.extend([f'        <li><a href="{escape(href, quote=True)}">',
                      f'            <span><span class="game-index-matchup">{title}</span>'
                      f'<span class="game-index-date">{escape(game["date"])}</span></span>',
                      '            <span class="game-index-arrow" aria-hidden="true"><svg class="site-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M7 7l10 10M7 17h10V7"/></svg></span>',
                      '        </a></li>'])
    if games:
        lines.extend(['    </ul>', '</div>'])
    newline = "\r\n" if "\r\n" in html else "\n"
    prefix = html[html.rfind("\n", 0, html.index(start)) + 1:html.index(start)]
    indent = prefix if not prefix.strip() else ""
    content = newline + newline.join(indent + line for line in lines) + newline + indent
    return html[:html.index(start) + len(start)] + content + html[html.index(end):]


GAME_SECTION = re.compile(r'<section class="photo-game"\s[^>]*>.*?</section>', re.DOTALL)


def collection_from_caption(caption: str, category: str) -> tuple[str, str]:
    """Name a collection from its caption and show only an explicit shoot date."""
    text = re.sub(r'(?<!\w)#\w+', '', caption).strip()
    match = re.search(r'\s*(?:[-\u2013\u2014|]\s*)?(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})\s*$', text)
    dates = ''
    if match:
        month, day, year = match.groups()
        try:
            event_date = date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day))
        except ValueError:
            pass
        else:
            dates = render_game_dates({event_date.isoformat()})
            text = text[:match.start()].strip()
    text = re.sub(r'\s+', ' ', text)
    title = text[:97].rstrip() + '...' if len(text) > 100 else text
    if not title:
        title = 'Media Day' if category == 'media-day' else 'Personal photographs'
    # Keep already styled captions intact; capitalize captions written in lowercase.
    if title.islower():
        small_words = {'a', 'an', 'and', 'at', 'by', 'for', 'in', 'of', 'on', 'or', 'the', 'to', 'with'}
        title = ' '.join(word if index and word in small_words else word.capitalize()
                         for index, word in enumerate(title.split()))
    return title, dates


def render_collection_groups(photos: list[dict]) -> list[str]:
    """Each Media Day post is one collection, across all orientations."""
    posts: dict[str, list[dict]] = {}
    for photo in photos:
        posts.setdefault(photo['post_id'], []).append(photo)
    lines = []
    for post_id, items in posts.items():
        category = items[0]['category']
        heading_id = f'{category}-gallery-{post_id}'
        title, dates = collection_from_caption(items[0]['alt'], category)
        lines.extend([
            f'<section class="photo-game" aria-labelledby="{heading_id}">',
            '    <div class="photo-game-heading">',
            f'        <h3 id="{heading_id}">{escape(title)}</h3>',
            *([f'        {dates}'] if dates else []),
            '    </div>',
            f'    <div class="case-gallery photo-gallery {category}-gallery">',
            *['        ' + render_photo(photo) for photo in items],
            '    </div>',
            '</section>',
        ])
    return lines


def render_personal_collection(photos: list[dict], curated_figures: str) -> list[str]:
    if not photos and not curated_figures.strip():
        return []
    figures = [render_photo(photo) for photo in photos]
    first_post = re.search(r'\bdata-gallery-first-post="(\d+)"', curated_figures)
    if first_post:
        post_id = first_post[1]
        selected = [(photo.get('carousel_position', sys.maxsize), render_photo(photo))
                    for photo in photos if photo['post_id'] == post_id]
        remaining = [render_photo(photo) for photo in photos if photo['post_id'] != post_id]
        for figure in re.findall(r'<figure\b[^>]*>.*?</figure>', curated_figures, re.DOTALL):
            source_post = re.search(r'<figure\b[^>]*\bdata-instagram-post-id="(\d+)"', figure)
            if source_post and source_post[1] == post_id:
                position = re.search(r'<figure\b[^>]*\bdata-instagram-position="(\d+)"', figure)
                selected.append((int(position[1]) if position else sys.maxsize, figure))
            else:
                remaining.append(figure)
        # Stable sorting also keeps split photographs together at their slide's position.
        figures = [figure for _, figure in sorted(selected, key=lambda item: item[0])] + remaining
    else:
        figures.append(curated_figures)
    return [
        '<section class="photo-game" aria-labelledby="personal-gallery-collection">',
        '    <div class="photo-game-heading">',
        '        <h3 id="personal-gallery-collection">Personal Photography</h3>',
        '    </div>',
        '    <div class="case-gallery photo-gallery personal-gallery">',
        *['        ' + figure for figure in figures],
        '    </div>',
        '</section>',
    ]


def load_curated_personal(root: Path, html: str) -> str:
    if '<!-- photography:curated-personal -->' not in html:
        return ''
    try:
        figures = (root / 'data/photography-personal.html').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        raise SyncError('A readable data/photography-personal.html is required for the Personal gallery.') from None
    if not re.search(r'<figure\b[^>]*>.*?</figure>', figures, re.DOTALL):
        raise SyncError('The curated Personal gallery must contain its photographs.')
    return figures


def game_details(section: str) -> tuple[dict, str, str, list[str]]:
    parser = GameIndexParser()
    parser.feed(section)
    if len(parser.games) != 1:
        raise SyncError("Each photo gallery must have exactly one heading.")
    game = parser.games[0]
    if not re.fullmatch(r'(?:(?:basketball|hockey)-game|(?:media-day|personal)-gallery)-[a-zA-Z0-9-]+', game["target"]):
        raise SyncError("Each photo gallery needs a valid category and identifier.")
    heading = re.search(r'<div class="photo-game-heading">(.*?)</div>', section, re.DOTALL)
    dates = re.sub(r'.*?</h3>\s*', '', heading[1], count=1, flags=re.DOTALL).strip()
    figures = re.findall(r'<figure\b[^>]*>.*?</figure>', section, re.DOTALL)
    if not figures:
        raise SyncError("Each photo gallery needs at least one photograph.")
    return game, f'photography-{game["target"]}.html', dates, figures


def gallery_cover_image(figures: list[str]) -> str:
    # A pinned cover survives new imports without changing the gallery's photo order.
    selected = next((figure for figure in figures
                     if re.search(r'<figure\b[^>]*\bdata-gallery-cover(?=[\s=>])', figure)), figures[0])
    return re.search(r'<img\b[^>]*>', selected)[0]


def render_game_card(section: str) -> str:
    game, filename, dates, figures = game_details(section)
    cover = gallery_cover_image(figures)
    # A cover is a page link; the shared lightbox must leave it alone.
    cover = cover.replace('<img ', '<img data-no-lightbox ', 1)
    count = len(figures)
    return '\n'.join([
        f'<a class="photo-game-card project" id="{game["target"]}" href="{filename}">',
        f'    <div class="photo-game-cover">{cover}',
        f'        <span class="photo-game-count">{count} {"photo" if count == 1 else "photos"}</span>',
        '    </div>',
        '    <div class="photo-game-heading">',
        f'        <h3>{escape(game["title"])}</h3>',
        *([f'        {dates}'] if dates else []),
        '    </div>',
        '    <span class="photo-game-open">View gallery <span aria-hidden="true">↗</span></span>',
        '</a>',
    ])


def render_game_page(html: str, section: str, intro: str = '') -> tuple[str, str]:
    game, filename, dates, figures = game_details(section)
    category = re.split(r'-(?:game|gallery)-', game['target'], maxsplit=1)[0]
    label = {'basketball': 'Basketball', 'hockey': 'Hockey', 'media-day': 'Media Day', 'personal': 'Personal'}[category]
    title = f'{game["title"]} | Photography | Connor Oamek'
    description = f'{game["title"]} photographs by Connor Oamek.'
    prefix = html.split('<main class="case-main">', 1)[0]
    prefix = prefix.replace('photography-index-page', 'photography-game-page')
    prefix = re.sub(r'<title>.*?</title>', lambda _: f'<title>{escape(title)}</title>', prefix)
    cover = re.search(r'\bsrc="([^"]+)"', gallery_cover_image(figures))[1]
    for key, value in {
        'description': description, 'og:title': title, 'og:description': description,
        'og:url': f'https://connoroamek.me/{filename}',
        'og:image': 'https://connoroamek.me/' + unescape(cover),
        'og:image:secure_url': 'https://connoroamek.me/' + unescape(cover),
        'twitter:title': title, 'twitter:description': description,
        'twitter:image': 'https://connoroamek.me/' + unescape(cover),
    }.items():
        prefix = re.sub(r'(<meta (?:name|property)="' + re.escape(key) + r'" content=")[^"]*(">)',
                        lambda match: match[1] + escape(value, quote=True) + match[2], prefix)
    prefix = re.sub(r'\s*<meta property="og:image:(?:type|width|height)"[^>]*>', '', prefix)
    back = f'photography.html#{game["target"]}'
    count = len(figures)
    # Show the first gallery image promptly; defer the rest of the collection.
    figures = [re.sub(r'loading="(?:lazy|eager)"', f'loading="{"eager" if i == 0 else "lazy"}"', figure)
               for i, figure in enumerate(figures)]
    page = prefix + '\n'.join([
        '<main class="case-main">',
        '    <section class="case-hero" aria-labelledby="case-title">',
        f'        <a class="photo-gallery-back" href="{back}">← Back to Photography</a>',
        '        <p class="case-kicker">Photography</p>',
        '        <div class="case-hero-copy">',
        f'            <h1 id="case-title">{escape(game["title"])}</h1>',
        *([f'            <p class="case-lede photo-gallery-date">{dates}</p>'] if dates else []),
        f'            <p class="photo-gallery-total">{count} {"photograph" if count == 1 else "photographs"}</p>',
        '        </div>',
        '    </section>',
        f'    <section class="case-section" aria-label="{label} photographs"' +
        ('>' if category == 'media-day' else ' data-lightbox-caption="false">'),
        *(['        ' + intro] if intro else []),
        f'        <div class="case-gallery photo-gallery {category}-gallery">',
        *['            ' + figure for figure in figures],
        '        </div>',
        '    </section>',
        '    <div class="footer-bottom">',
        '        <a href="index.html#top">Connor Oamek © 2026</a>',
        f'        <a href="{back}">← Back to Photography</a>',
        '        <a class="back-to-top" href="#top">Back to top ↑</a>',
        '    </div>',
        '</main>',
        '<script src="photography.js"></script>',
        '<script src="script.js"></script>',
        '</body>',
        '</html>', '',
    ])
    # Generated files must be identical on Windows and the Linux publish runner.
    return filename, page.replace('\r\n', '\n')


def render_html(html: str, photos: list[dict], game_overrides: dict | None = None,
                game_pages: dict[str, str] | None = None, personal_figures: str = '',
                game_extras: dict[str, list[str]] | None = None) -> str:
    validate_markers(html)
    collection_pages = 'photography-index-page' in html
    groups: dict[str, list[dict]] = {key: [] for key in MARKER_KEYS}
    for source in sorted_photos(photos):
        for part in source.get("parts", [{}]):
            photo = {**source, **part}
            key = photo["category"]
            if key == "personal":
                key += "-wide" if not collection_pages and photo["width"] > photo["height"] else "-vertical"
            groups[key].append(photo)
    newline = "\r\n" if "\r\n" in html else "\n"
    unified = '<!-- photography:galleries:start -->' in html
    cards = []
    if unified:
        # Curated cards remain the source for collections that are maintained by hand.
        for card in re.findall(r'<a\b(?=[^>]*\bdata-curated-gallery(?:\s|>))[^>]*>.*?</a>', html, re.DOTALL):
            lines = card.splitlines()
            indent = re.match(r'[ \t]*', lines[-1])[0]
            cards.append('\n'.join([lines[0], *[line.removeprefix(indent) for line in lines[1:]]]))
    for key in MARKER_KEYS:
        start = f"<!-- instagram:{key}:start -->"
        end = f"<!-- instagram:{key}:end -->"
        if key in ("basketball", "hockey"):
            figures = render_game_groups(groups[key], key, game_overrides or {}, game_extras)
        elif collection_pages and key == 'personal-vertical':
            figures = render_personal_collection(groups[key], personal_figures)
        elif collection_pages:
            figures = render_collection_groups(groups[key])
        else:
            figures = [render_photo(photo) for photo in groups[key]]
        if collection_pages:
            sections = GAME_SECTION.findall('\n'.join(figures))
            if game_pages is not None:
                for section in sections:
                    filename, page = render_game_page(html, section)
                    game_pages[filename] = page
            figures = [render_game_card(section) for section in sections]
        if unified:
            cards.extend(figures)
            continue
        start_pos = html.index(start) + len(start)
        end_pos = html.index(end)
        line_start = html.rfind("\n", 0, html.index(start)) + 1
        prefix = html[line_start:html.index(start)]
        indent = prefix if not prefix.strip() else ""
        figures = [indent + line for figure in figures for line in figure.splitlines()]
        content = newline + (newline.join(figures) + newline if figures else "") + indent
        html = html[:start_pos] + content + html[end_pos:]
    if unified:
        # Use the event/shoot date. Undated
        # collections stay at the end rather than acquiring an invented date.
        cards.sort(key=lambda card: max(re.findall(r'<time\b[^>]*\bdatetime="(\d{4}-\d{2}-\d{2})"', card), default=""), reverse=True)
        start, end = '<!-- photography:galleries:start -->', '<!-- photography:galleries:end -->'
        prefix = html[html.rfind("\n", 0, html.index(start)) + 1:html.index(start)]
        indent = prefix if not prefix.strip() else ""
        content = newline + newline.join(indent + line if line.strip() else ''
                                        for card in cards for line in card.splitlines()) + newline + indent
        html = html[:html.index(start) + len(start)] + content + html[html.index(end):]
    return render_game_index(html)


def read_bounded(response, maximum: int) -> bytes:
    data = response.read(maximum + 1)
    if len(data) > maximum:
        raise SyncError("Instagram returned a response larger than the import limit.")
    return data


def api_error(payload: object, status: int | None = None, context: str = "") -> APIError:
    detail = payload.get("error", {}) if isinstance(payload, dict) else {}
    message = str(detail.get("message", "")).casefold() if isinstance(detail, dict) else ""
    unsupported = (isinstance(detail, dict) and detail.get("code") == 100 and "caption" in message
                   and any(word in message for word in ("nonexisting field", "non-existing field", "unknown field", "unsupported field", "does not exist")))
    suffix = f" (HTTP {status})" if status is not None else ""
    selected = f" using {context}" if context else ""
    return APIError(f"Instagram API request failed{suffix}{selected}; check the selected login method's token, account access, and app permissions.", unsupported)


def normalize_token(token: str) -> str:
    token = token.strip()
    if not token:
        raise SyncError("Set INSTAGRAM_ACCESS_TOKEN to sync Instagram, or use --render-only for existing local photos.")
    if re.search(r"[^\x21-\x7e]", token):
        raise SyncError("INSTAGRAM_ACCESS_TOKEN contains invalid whitespace or control characters.")
    return token


class GraphRedirectHandler(HTTPRedirectHandler):
    """Keep bearer-authenticated API redirects on the selected Graph host."""

    def __init__(self, host: str):
        super().__init__()
        self.host = host

    def redirect_request(self, request, response, code, message, headers, new_url):
        parsed = urlsplit(new_url)
        if parsed.scheme != "https" or parsed.netloc != self.host:
            raise SyncError("Instagram returned an unexpected API redirect host.")
        return super().redirect_request(request, response, code, message, headers, new_url)


class InstagramAPI:
    def __init__(self, token: str, version: str = "v27.0", opener=None,
                 login_method: str = "instagram", account_id: str | None = None):
        self.token = normalize_token(token)
        self.login_method, self.account_id = login_settings(login_method, account_id)
        self.host = "graph.facebook.com" if self.login_method == "unified" else "graph.instagram.com"
        self.base_url = f"https://{self.host}/{version}/"
        self.context = (f"Unified Login on {self.host} for configured Instagram account {self.account_id}"
                        if self.login_method == "unified" else f"Instagram Login on {self.host}")
        self.opener = opener or build_opener(GraphRedirectHandler(self.host)).open

    def request_json(self, url: str) -> dict:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != self.host:
            raise SyncError("Instagram returned an unexpected API request host.")
        request = Request(url, headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"})
        try:
            with self.opener(request, timeout=30) as response:
                data = read_bounded(response, MAX_JSON_BYTES)
        except HTTPError as error:
            try:
                payload = json.loads(error.read(MAX_JSON_BYTES))
            except (ValueError, UnicodeError, OSError):
                payload = {}
            raise api_error(payload, error.code, self.context) from None
        except (URLError, TimeoutError, OSError):
            raise SyncError("Could not reach Instagram; no portfolio files were changed.") from None
        try:
            payload = json.loads(data)
        except (ValueError, UnicodeError):
            raise SyncError("Instagram returned invalid JSON; no portfolio files were changed.") from None
        if not isinstance(payload, dict):
            raise SyncError("Instagram returned an unexpected API response.")
        if "error" in payload:
            raise api_error(payload, context=self.context)
        return payload

    def url(self, endpoint: str, **params) -> str:
        return self.base_url + endpoint + "?" + urlencode(params)

    def verify_account(self, expected_username: str) -> str:
        unified = self.login_method == "unified"
        endpoint = self.account_id if unified else "me"
        fields = "id,username" if unified else "user_id,username"
        payload = self.request_json(self.url(endpoint, fields=fields))
        identity = payload.get("data", payload)
        if isinstance(identity, list):
            identity = identity[0] if len(identity) == 1 else {}
        if not isinstance(identity, dict) or str(identity.get("username", "")).casefold() != expected_username.casefold():
            raise SyncError("The Instagram token belongs to a different account; the portfolio was not changed.")
        if unified:
            if str(identity.get("id", "")) != self.account_id:
                raise SyncError("Unified Login returned a different Instagram account ID; the portfolio was not changed.")
            return self.account_id
        return numeric_id(identity.get("user_id", identity.get("id")))

    def safe_next_url(self, value: object) -> str | None:
        if not value:
            return None
        if not isinstance(value, str):
            raise SyncError("Instagram returned an invalid pagination link.")
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.netloc != self.host:
            raise SyncError("Instagram returned an unexpected pagination host.")
        params = [(key, val) for key, val in parse_qsl(parsed.query) if key.casefold() != "access_token"]
        return urlunsplit(("https", self.host, parsed.path, urlencode(params), ""))

    def collection(self, endpoint: str, fields: str) -> list[dict]:
        url = self.url(endpoint, fields=fields, limit=100)
        results = []
        visited = set()
        while url:
            if url in visited:
                raise SyncError("Instagram pagination repeated a page; the portfolio was not changed.")
            visited.add(url)
            payload = self.request_json(url)
            items = payload.get("data")
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise SyncError("Instagram returned an invalid media collection.")
            results.extend(items)
            paging = payload.get("paging", {})
            if not isinstance(paging, dict):
                raise SyncError("Instagram returned invalid pagination data.")
            url = self.safe_next_url(paging.get("next"))
        return results

    def media(self, user_id: str) -> list[dict]:
        try:
            return self.collection(f"{numeric_id(user_id)}/media", MEDIA_FIELDS)
        except APIError as error:
            if not error.unsupported_caption:
                raise
            return self.collection(f"{numeric_id(user_id)}/media", MEDIA_FIELDS.replace(",caption", ""))

    def children(self, post_id: str) -> list[dict]:
        return self.collection(f"{numeric_id(post_id)}/children", CHILD_FIELDS)


def download_image(url: object, *, opener=None, sleeper=None) -> bytes:
    if not isinstance(url, str):
        raise SyncError("An Instagram photo is missing its download URL.")
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or not any(host == domain or host.endswith("." + domain) for domain in ("cdninstagram.com", "fbcdn.net"))):
        raise SyncError("Instagram returned an unexpected image download host.")
    request = Request(url, headers={"User-Agent": "PortfolioInstagramImporter/1.0"})
    open_image = opener or urlopen
    wait = sleeper or time.sleep
    for attempt in range(3):
        retry = True
        try:
            with open_image(request, timeout=60) as response:
                return read_bounded(response, MAX_IMAGE_BYTES)
        except HTTPError as error:
            cause = f"HTTP {error.code}"
            retry = error.code in (408, 429, 500, 502, 503, 504)
        except (URLError, TimeoutError, OSError) as error:
            underlying = error.reason if isinstance(error, URLError) else error
            cause = "network timeout" if isinstance(underlying, TimeoutError) else "network error"
        if not retry or attempt == 2:
            attempts = attempt + 1
            count = "attempt" if attempts == 1 else "attempts"
            raise SyncError(f"An Instagram image could not be downloaded ({cause} after {attempts} {count}); the portfolio was not changed.") from None
        wait(attempt + 1)


def decoded_image(data: bytes):
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        raise SyncError("Install Pillow before importing images: python3 -m pip install Pillow") from None
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise SyncError("An Instagram image exceeds the supported pixel limit.")
            image = ImageOps.exif_transpose(source)
            if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = image.convert("RGB")
            image.info.clear()
            return image
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise SyncError("An Instagram image could not be processed; the portfolio was not changed.") from None


def optimize_image(data: bytes, output: Path) -> tuple[int, int]:
    image = decoded_image(data)
    from PIL import Image
    image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    try:
        image.save(output, "JPEG", quality=85, optimize=True, progressive=True, exif=b"")
    except OSError:
        raise SyncError("An Instagram image could not be saved; the portfolio was not changed.") from None
    return image.size


def detect_stacked_photos(image) -> int | None:
    """Find a strong central scene cut, conservatively leaving uncertain portraits whole."""
    from PIL import Image, ImageChops
    width, height = image.size
    if min(width, height) < 240 or not 0.6 <= width / height <= 0.9:
        return None
    # Keep vertical coordinates intact; only the analysis copy is reduced in width.
    probe = image.convert("RGB").resize((256, height), Image.Resampling.BOX)
    differences = ImageChops.difference(probe.crop((0, 0, 256, height - 1)), probe.crop((0, 1, 256, height)))
    scores = differences.resize((1, height - 1), Image.Resampling.BOX).convert("L").tobytes()
    boundary = max(range(round(height * 0.45), round(height * 0.55) + 1), key=lambda y: scores[y - 1])
    score = scores[boundary - 1]
    neighborhood = max(12, round(height * 0.025))
    nearby = scores[boundary - neighborhood:boundary - 5] + scores[boundary + 4:boundary + neighborhood]
    baseline = max(1, median(nearby))
    changed = differences.crop((0, boundary - 1, 256, boundary)).convert("L").tobytes()
    coverage = sum(value >= 12 for value in changed) / len(changed)
    if score < 24 or score < 5 * baseline or coverage < 0.25:
        return None
    # JPEG resampling can spread an exactly centered cut over adjacent rows.
    if abs(boundary - height / 2) <= max(2, round(height * 0.003)):
        boundary = round(height / 2)
    if min(width / boundary, width / (height - boundary)) < 1.2:
        return None
    return boundary


def prepare_split_source(data: bytes, output: Path, settings: dict | bool | None = None) -> dict | None:
    """Cache full downloaded pixels before preview resizing or JPEG recompression."""
    if settings is False:
        return None
    image = decoded_image(data)
    boundary = round(image.height * settings["at"]) if settings else detect_stacked_photos(image)
    if boundary is None:
        return None
    if not 0 < boundary < image.height:
        raise SyncError("The split position must leave two nonempty photographs.")
    try:
        image.save(output, "PNG", optimize=True, exif=b"")
    except OSError:
        raise SyncError("A full-resolution split source could not be saved; the portfolio was not changed.") from None
    return {"width": image.width, "height": image.height, "at": boundary / image.height}


def apply_image_splits(root: Path, manifest: dict, splits: dict,
                       staging: Path, staged_files: dict[Path, Path]) -> None:
    """Detect or restore stacked photos and export each half without resizing pixels."""
    for photo in manifest["photos"]:
        settings = splits.get(photo["id"])
        if settings is False:
            photo.pop("parts", None)
            photo.pop("split_at", None)
            continue
        try:
            from PIL import Image, UnidentifiedImageError
        except ImportError:
            raise SyncError("Install Pillow before splitting photographs.") from None
        source_info = photo.get("split_source", photo)
        source_path = root / source_info["src"]
        try:
            with Image.open(staged_files.get(source_path, source_path)) as source:
                at = settings["at"] if settings else photo.get("split_at")
                if at is None and photo.get("parts"):
                    at = photo["parts"][0]["height"] / source_info["height"]
                boundary = round(source.height * at) if at is not None else detect_stacked_photos(source)
                if boundary is None:
                    continue
                if source.size != (source_info["width"], source_info["height"]):
                    raise SyncError("A split photograph's source dimensions do not match its manifest.")
                if not 0 < boundary < source.height:
                    raise SyncError("The split position must leave two nonempty photographs.")
                parts = []
                for name, top, bottom in (("top", 0, boundary), ("bottom", boundary, source.height)):
                    trim = (settings or {}).get("trim_rows", {}).get(name, [0, 0])
                    top += trim[0]
                    bottom -= trim[1]
                    if top >= bottom:
                        raise SyncError("Split trim_rows must leave a nonempty photograph.")
                    relative = f'{ASSET_DIRECTORY}/{photo["id"]}-{name}.png'
                    staged = staging / Path(relative).name
                    cropped = source.crop((0, top, source.width, bottom))
                    # Preserve existing PNG bytes when their pixels already match.
                    unchanged = False
                    try:
                        with Image.open(root / relative) as existing:
                            unchanged = existing.size == cropped.size and existing.mode == cropped.mode and existing.tobytes() == cropped.tobytes()
                    except (OSError, ValueError):
                        pass
                    if not unchanged:
                        cropped.info.clear()
                        cropped.save(staged, "PNG", optimize=True, exif=b"")
                        staged_files[root / relative] = staged
                    parts.append({"part": name, "src": relative, "width": source.width,
                                  "height": bottom - top,
                                  "alt": (settings or {}).get(f"alt_{name}") or f'{photo["alt"]} ({name} photograph)'})
                    if any(trim):
                        parts[-1]["trim_rows"] = trim
                photo["parts"] = parts
                photo["split_at"] = boundary / source.height
        except (UnidentifiedImageError, OSError, ValueError) as error:
            if (isinstance(error, UnidentifiedImageError) and settings is None
                    and not photo.get("parts") and not photo.get("split_source")):
                continue
            raise SyncError(f'Could not split Instagram media {photo["id"]}; the portfolio was not changed.') from None


def stage_sync(root: Path, manifest: dict, config: dict, api: InstagramAPI,
               staging: Path, downloader=download_image, optimizer=optimize_image,
               source_preparer=prepare_split_source) -> tuple[dict, dict[Path, Path]]:
    user_id = api.verify_account(config["username"])
    posts = api.media(user_id)
    photos = {photo["id"]: dict(photo) for photo in manifest["photos"]}
    pending = {photo["id"]: dict(photo) for photo in manifest["pending"]}
    overrides = config["category_overrides"]
    staged_files: dict[Path, Path] = {}
    processed = set()

    for post in posts:
        post_id = numeric_id(post.get("id"))
        if post_id in processed:
            continue
        processed.add(post_id)
        permalink = clean_permalink(post.get("permalink"))
        if overrides.get(post_id) == "skip":
            photos = {key: photo for key, photo in photos.items() if photo["post_id"] != post_id and key != post_id}
            pending = {key: photo for key, photo in pending.items()
                       if key != post_id and photo.get("post_id") != post_id and photo["permalink"] != permalink}
            continue
        media_type = post.get("media_type")
        if media_type == "CAROUSEL_ALBUM":
            items = api.children(post_id)
        elif media_type == "IMAGE":
            items = [post]
        else:
            continue
        caption = post.get("caption") or post.get("alt_text") or ""
        if not isinstance(caption, str):
            raise SyncError("Instagram returned a non-text photo caption.")
        for position, item in enumerate(items):
            if item.get("media_type") != "IMAGE":
                continue
            media_id = numeric_id(item.get("id"))
            if media_id in processed and media_id != post_id:
                continue
            processed.add(media_id)
            category = overrides.get(media_id, overrides.get(post_id))
            if category == "skip":
                photos.pop(media_id, None)
                pending.pop(media_id, None)
                continue
            reason = ""
            item_alt = item.get("alt_text") if isinstance(item.get("alt_text"), str) else ""
            if category is None:
                category, reason = classify_caption(caption or item_alt)
                if category is None and reason == UNKNOWN_CATEGORY_REASON and item_alt:
                    category, reason = classify_caption(item_alt)
            if category is None:
                photos.pop(media_id, None)
                pending[media_id] = {"id": media_id, "post_id": post_id, "permalink": permalink,
                                     "caption": (caption or item_alt)[:2200], "reason": reason}
                continue
            old = photos.get(media_id)
            src = f"{ASSET_DIRECTORY}/{media_id}.jpg"
            destination = root / src
            reuse_preview = old and destination.is_file()
            settings = config["image_splits"].get(media_id)
            retained = {key: old[key] for key in ("parts", "split_source", "split_at") if old and key in old}
            native = retained.get("split_source")
            needs_native = (old and settings is not False and (settings or retained.get("parts"))
                            and (not native or not (root / native["src"]).is_file()))
            if reuse_preview:
                width, height = old["width"], old["height"]
            if not reuse_preview or needs_native:
                staged = staging / f"{media_id}.jpg"
                try:
                    downloaded = downloader(item.get("media_url"))
                except SyncError as error:
                    raise SyncError(f"Instagram media {media_id}: {error}") from None
                source_output = staging / f"{media_id}-source.png"
                source_settings = settings
                if source_settings is None and retained.get("split_at"):
                    source_settings = {"at": retained["split_at"]}
                original = source_preparer(downloaded, source_output, source_settings)
                if original:
                    relative = f"{ASSET_DIRECTORY}/{media_id}-source.png"
                    retained["split_source"] = {"src": relative, "width": original["width"], "height": original["height"]}
                    retained["split_at"] = original["at"]
                    staged_files[root / relative] = source_output
                if not reuse_preview:
                    width, height = optimizer(downloaded, staged)
                    staged_files[destination] = staged
            photos[media_id] = {
                "id": media_id, "post_id": post_id, "category": category, "src": src,
                "width": width, "height": height,
                "alt": photo_alt(item.get("alt_text"), caption, category, config["username"]),
                "permalink": permalink, "timestamp": post.get("timestamp"),
                "carousel_position": position,
            }
            if category in ("basketball", "hockey"):
                game = (config["game_overrides"].get(post_id) or game_from_caption(caption)
                        or (old or {}).get("game"))
                if game:
                    photos[media_id]["game"] = game
            for key in ("split_source", "split_at", "parts"):
                if key in retained:
                    photos[media_id][key] = retained[key]
            timestamp_key(photos[media_id]["timestamp"])
            pending.pop(media_id, None)
    result = {"version": 1, "photos": sorted_photos(list(photos.values())),
              "pending": sorted(pending.values(), key=lambda photo: int(photo["id"]), reverse=True)}
    return result, staged_files


def atomic_write(path: Path, data: bytes) -> None:
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    descriptor, temporary = tempfile.mkstemp(prefix=".instagram-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def commit_sync(staged_files: dict[Path, Path], html_path: Path, html: str,
                manifest_path: Path | None = None, manifest: dict | None = None,
                game_pages: dict[str, str] | None = None) -> None:
    updates = [(path, staged.read_bytes()) for path, staged in staged_files.items()]
    updates.extend((html_path.parent / filename, page.encode("utf-8"))
                   for filename, page in (game_pages or {}).items())
    if manifest_path is not None:
        updates.append((manifest_path, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")))
    updates.append((html_path, html.encode("utf-8")))
    originals = {path: path.read_bytes() if path.exists() else None for path, _ in updates}
    written = []
    try:
        for path, data in updates:
            atomic_write(path, data)
            written.append(path)
    except OSError:
        for path in reversed(written):
            previous = originals[path]
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, previous)
        raise SyncError("Could not save the Instagram update; previous portfolio files were restored.") from None


def run(root: Path, render_only: bool = False, token: str | None = None, api=None,
        downloader=download_image, optimizer=optimize_image, source_preparer=prepare_split_source) -> dict:
    html_path = root / "photography.html"
    try:
        html = html_path.read_bytes().decode("utf-8")
    except (FileNotFoundError, UnicodeError):
        raise SyncError("A readable photography.html is required in the repository root.") from None
    validate_markers(html)
    personal_figures = load_curated_personal(root, html)
    game_extras = load_game_extras(root)
    manifest_path = root / "data/instagram-photos.json"
    manifest = load_manifest(manifest_path)
    config = load_config(root / "data/instagram-config.json")
    if render_only:
        for photo in manifest["photos"]:
            if not (root / photo["src"]).is_file():
                raise SyncError("A manifest image is missing locally; run an authenticated sync to restore it.")
        original_photos = [dict(photo) for photo in manifest["photos"]]
        with tempfile.TemporaryDirectory(prefix="portfolio-instagram-") as staging:
            staged_files = {}
            apply_image_splits(root, manifest, config["image_splits"], Path(staging), staged_files)
            changed = manifest["photos"] != original_photos
            game_pages = {}
            output = render_html(html, manifest["photos"], config["game_overrides"], game_pages, personal_figures, game_extras)
            try:
                output = apply_saved_orders(root, output, game_pages)
            except ValueError as error:
                raise SyncError(str(error)) from None
            commit_sync(staged_files, html_path, output,
                        manifest_path if changed else None, manifest if changed else None, game_pages)
        return manifest
    access_token = token if token is not None else os.environ.get("INSTAGRAM_ACCESS_TOKEN", "")
    access_token = normalize_token(access_token)
    api = api or InstagramAPI(access_token, config["api_version"], login_method=config["login_method"],
                             account_id=config["instagram_account_id"])
    with tempfile.TemporaryDirectory(prefix="portfolio-instagram-") as staging:
        updated, staged = stage_sync(root, manifest, config, api, Path(staging), downloader, optimizer, source_preparer)
        apply_image_splits(root, updated, config["image_splits"], Path(staging), staged)
        game_pages = {}
        output = render_html(html, updated["photos"], config["game_overrides"], game_pages, personal_figures, game_extras)
        try:
            output = apply_saved_orders(root, output, game_pages)
        except ValueError as error:
            raise SyncError(str(error)) from None
        commit_sync(staged, html_path, output, manifest_path, updated, game_pages)
    return updated


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render-only", action="store_true", help="render downloaded photos without contacting Instagram")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="portfolio repository root (defaults to this script's repository)")
    args = parser.parse_args(argv)
    try:
        result = run(args.root.resolve(), args.render_only)
    except (SyncError, OSError) as error:
        message = f"Instagram sync: {error}"
        print(message, file=sys.stderr)
        if isinstance(error, SyncError) and os.environ.get("GITHUB_ACTIONS") == "true":
            annotation = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error::{annotation}", file=sys.stderr)
        return 1
    print(f"Instagram gallery: {len(result['photos'])} imported photos; {len(result['pending'])} need a category.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
