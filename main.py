from base64 import b64decode
import binascii
from datetime import date, datetime
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from textwrap import shorten
from time import monotonic
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import NAMESPACE_URL, uuid5

from utils.link_processing import extract_story_urls
from utils.url_fetch import fetch_html, fetch_story_single_file


ROOT = Path(__file__).resolve().parent
TODAYSPAPER_URL = "https://www.nytimes.com/section/todayspaper"
LINKS_FILE = ROOT / "links.temp.txt"
TEMP_DIR = ROOT / "output.temp"
OUTPUT_DIR = ROOT / "output.final"
STORIES_DIR = OUTPUT_DIR / "stories"
IMAGES_DIR = OUTPUT_DIR / "images"
MANIFEST_FILE = OUTPUT_DIR / "manifest.json"
DEFAULT_SOURCE = {
    "title": "The New York Times",
    "description": "New York Times stories prepared for OpenNews.",
    "author": "The New York Times",
}

_PUBLISHED_DATE_PATTERN = re.compile(
    r"\b(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
    r"(?P<day>\d{1,2}),?\s+(?P<year>\d{4})(?!\d)",
    re.IGNORECASE,
)
_URL_DATE_PATTERN = re.compile(
    r"/(?P<year>\d{4})/(?P<month>\d{2})/(?P<day>\d{2})(?:/|[?#]|$)"
)
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_PREVIEW_LIMIT = 280
_DATA_URI_PATTERN = re.compile(
    r"^data:(?P<mime>image/[^;,]+)(?P<params>(?:;[^,]*)?),(?P<data>.*)$",
    re.DOTALL | re.IGNORECASE,
)
_IMAGE_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/avif": "avif",
    "image/svg+xml": "svg",
    "image/bmp": "bmp",
    "image/x-icon": "ico",
}
_SKIP_PARAGRAPH_TAGS = {"figure", "figcaption", "header", "aside", "footer"}
_P_CLOSING_TAGS = {
    "address", "article", "aside", "blockquote", "details", "div", "dl",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hgroup", "hr", "main", "nav", "ol", "p",
    "pre", "section", "table", "ul",
}
_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


class _StoryHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.document_title_parts: list[str] = []
        self.author_parts: list[str] = []
        self.paragraphs: list[str] = []
        self.published_datetime = ""
        self.published_text_parts: list[str] = []
        self.thumbnail_data_uri = ""
        self._in_title = False
        self._title_done = False
        self._in_document_title = False
        self._author_depth = 0
        self._author_skip_depth = 0
        self._author_done = False
        self._skip_depth = 0
        self._paragraph_parts: list[str] | None = None
        self._p_open = False
        self._in_time = False
        self._time_done = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = {key.lower(): value or "" for key, value in attrs}

        if self._p_open and tag in _P_CLOSING_TAGS:
            self.handle_endtag("p")
        if tag == "p":
            self._p_open = True

        if tag == "h1" and not self._title_done and not self._in_title:
            self._in_title = True
        if tag == "title" and not self._in_document_title:
            self._in_document_title = True

        if not self._author_done:
            if self._author_depth > 0:
                if tag not in _VOID_TAGS:
                    self._author_depth += 1
                if self._author_skip_depth > 0:
                    if tag not in _VOID_TAGS:
                        self._author_skip_depth += 1
                elif self._is_byline_location(attributes):
                    self._author_skip_depth = 1
            elif self._is_byline(attributes):
                self._author_depth = 1

        if tag in _SKIP_PARAGRAPH_TAGS:
            self._skip_depth += 1

        if tag == "p" and self._paragraph_parts is None and self._skip_depth == 0:
            self._paragraph_parts = []
        elif tag == "br" and self._paragraph_parts is not None:
            self._paragraph_parts.append(" ")

        if tag == "time" and not self._time_done and not self._in_time:
            self._in_time = True
            if not self.published_datetime:
                self.published_datetime = attributes.get("datetime", "")

        if tag == "img" and not self.thumbnail_data_uri:
            src = attributes.get("src", "").strip()
            if src.lower().startswith("data:image/"):
                self.thumbnail_data_uri = src
            else:
                match = re.search(
                    r"data:image/[^,;\s]+(?:;[^,\s]+)*,[^\s,]+",
                    attributes.get("srcset", ""),
                    re.IGNORECASE,
                )
                if match:
                    self.thumbnail_data_uri = match.group(0)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()

        if tag == "h1" and self._in_title:
            self._in_title = False
            self._title_done = True
        if tag == "title" and self._in_document_title:
            self._in_document_title = False

        if self._author_skip_depth > 0 and tag not in _VOID_TAGS:
            self._author_skip_depth -= 1
        if self._author_depth > 0 and tag not in _VOID_TAGS:
            self._author_depth -= 1
            if self._author_depth == 0:
                self._author_done = True

        if tag in _SKIP_PARAGRAPH_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)

        if tag == "p":
            self._p_open = False
            if self._paragraph_parts is not None:
                text = _normalize_text("".join(self._paragraph_parts))
                if text:
                    self.paragraphs.append(text)
                self._paragraph_parts = None

        if tag == "time" and self._in_time:
            self._in_time = False
            self._time_done = True

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._in_document_title:
            self.document_title_parts.append(data)
        if self._author_depth > 0 and self._author_skip_depth == 0:
            self.author_parts.append(data)
        if self._paragraph_parts is not None:
            self._paragraph_parts.append(data)
        if self._in_time:
            self.published_text_parts.append(data)

    @staticmethod
    def _is_byline(attributes: dict[str, str]) -> bool:
        classes = attributes.get("class", "").split()
        if any(
            name.lower() == "byline" or name.lower().startswith("byline-container")
            for name in classes
        ):
            return True
        test_id = attributes.get("data-testid", "").lower()
        return test_id in {"byline", "byline-container"}

    @staticmethod
    def _is_byline_location(attributes: dict[str, str]) -> bool:
        if attributes.get("id", "").lower() == "enhanced-byline":
            return True
        classes = attributes.get("class", "").lower()
        test_id = attributes.get("data-testid", "").lower()
        return "byline-location" in classes or "byline-location" in test_id


def _normalize_text(text: str) -> str:
    return " ".join(text.split())


def _iso_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _published_date(
    datetime_value: str,
    text: str,
    source_url: str | None,
) -> str | None:
    if datetime_value:
        value = datetime_value.strip()
        try:
            return datetime.fromisoformat(value).date().isoformat()
        except ValueError:
            match = re.match(
                r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})",
                value,
            )
            if match:
                published = _iso_date(
                    int(match.group("year")),
                    int(match.group("month")),
                    int(match.group("day")),
                )
                if published:
                    return published

    if text:
        match = _PUBLISHED_DATE_PATTERN.search(text)
        if match:
            month = _MONTHS[match.group("month")[:3].lower()]
            published = _iso_date(
                int(match.group("year")),
                month,
                int(match.group("day")),
            )
            if published:
                return published

    if source_url:
        match = _URL_DATE_PATTERN.search(source_url)
        if match:
            return _iso_date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
    return None


def _preview(paragraphs: list[str]) -> str:
    for paragraph in paragraphs:
        if re.match(r"^(By\s|Published:\s)", paragraph) or "Credit..." in paragraph:
            continue
        if len(paragraph) >= 40 and len(paragraph.split()) >= 6:
            return shorten(
                paragraph,
                width=_PREVIEW_LIMIT,
                placeholder="...",
            )

    raise ValueError("Could not find a preview paragraph")


def parse_story_html(
    html: str,
    source_url: str | None = None,
) -> tuple[dict[str, str], str]:
    parser = _StoryHTMLParser()
    parser.feed(html)
    parser.close()

    title = _normalize_text("".join(parser.title_parts))
    if not title:
        title = _normalize_text("".join(parser.document_title_parts))
    if not title:
        raise ValueError("Could not find a story title")

    metadata = {
        "title": title,
        "preview": _preview(parser.paragraphs),
    }

    author = _normalize_text("".join(parser.author_parts))
    author = re.sub(r"^By\s+", "", author, count=1, flags=re.IGNORECASE).strip()
    if author:
        metadata["author"] = author

    published = _published_date(
        parser.published_datetime,
        " ".join(parser.published_text_parts),
        source_url,
    )
    if published:
        metadata["publishedAt"] = published

    return metadata, parser.thumbnail_data_uri


def _canonical_story_url(url: str) -> str:
    value = url.strip()
    match = re.match(r"^https?://unwall\.app/(.*)$", value, re.IGNORECASE)
    if match:
        value = "https://" + match.group(1)
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/")
    return f"https://{host}{path}" if host else path


def _normalized_title(title: object) -> str:
    if not isinstance(title, str):
        return ""
    return " ".join(title.split()).casefold()


def _story_published(story: dict[str, object]) -> str:
    for key in ("publishedAt", "date", "published"):
        value = story.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:10]
    return ""


def _story_source_url(story: dict[str, object]) -> str:
    for key in ("sourceUrl", "source_url", "originalUrl"):
        value = story.get(key)
        if isinstance(value, str) and value.strip():
            return _canonical_story_url(value)
    return ""


class _ExistingStories:
    def __init__(self) -> None:
        self.stories: list[dict[str, object]] = []
        self.urls: set[str] = set()
        self.ids: set[str] = set()
        self.title_dates: dict[str, set[str]] = {}

    def add(self, story: dict[str, object]) -> bool:
        source_url = _story_source_url(story)
        title = _normalized_title(story.get("title"))
        published = _story_published(story)
        if source_url and source_url in self.urls:
            return False
        if title and self.matches_title(title, published):
            return False

        self.stories.append(story)
        if source_url:
            self.urls.add(source_url)
        story_id = story.get("id")
        if isinstance(story_id, str) and story_id:
            self.ids.add(story_id)
        if title:
            self.title_dates.setdefault(title, set()).add(published)
        return True

    def matches_title(self, title: str, published: str) -> bool:
        dates = self.title_dates.get(title)
        if not dates:
            return False
        return not published or "" in dates or published in dates


def _load_manifest() -> dict[str, object]:
    if not MANIFEST_FILE.exists():
        return {"source": dict(DEFAULT_SOURCE), "stories": []}

    try:
        manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"Could not read existing manifest {MANIFEST_FILE}: {error}"
        ) from error
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Existing manifest {MANIFEST_FILE} is not a JSON object")

    source = manifest.get("source")
    if isinstance(source, dict):
        source = {**DEFAULT_SOURCE, **source}
    else:
        source = dict(DEFAULT_SOURCE)
    stories = manifest.get("stories")
    if not isinstance(stories, list):
        stories = []
    manifest["source"] = source
    manifest["stories"] = [
        story for story in stories if isinstance(story, dict)
    ]
    return manifest


def _dedupe_existing_stories(
    stories: list[dict[str, object]],
) -> tuple[_ExistingStories, int]:
    existing = _ExistingStories()
    added = 0
    for story in stories:
        if existing.add(story):
            added += 1
    return existing, len(stories) - added


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_bytes(data)
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def _save_manifest(manifest: dict[str, object]) -> None:
    _atomic_write_text(
        MANIFEST_FILE,
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )


def _write_thumbnail(data_uri: str, story_id: str) -> str | None:
    match = _DATA_URI_PATTERN.match(data_uri.strip())
    if not match:
        return None

    mime = match.group("mime").lower()
    payload = match.group("data")
    try:
        if ";base64" in match.group("params").lower():
            data = b64decode(payload)
        else:
            data = unquote_to_bytes(payload)
    except (ValueError, binascii.Error):
        return None
    if not data:
        return None

    extension = _IMAGE_EXTENSIONS.get(mime)
    if not extension:
        extension = mime.split("/", 1)[-1].split("+", 1)[0]
        extension = re.sub(r"[^a-z0-9]", "", extension) or "img"

    file_name = f"{story_id}.{extension}"
    _atomic_write_bytes(IMAGES_DIR / file_name, data)
    return f"./images/{file_name}"


def _story_entry(
    story_id: str,
    metadata: dict[str, str],
    source_url: str,
    thumbnail: str | None,
) -> dict[str, object]:
    entry: dict[str, object] = {"id": story_id}
    entry.update(metadata)
    if thumbnail:
        entry["thumbnail"] = thumbnail
    entry["link"] = f"./stories/{story_id}.html"
    entry["sourceUrl"] = source_url
    return entry


def main() -> None:
    started = monotonic()
    had_manifest = MANIFEST_FILE.exists()
    manifest = _load_manifest()
    existing, removed_duplicates = _dedupe_existing_stories(
        manifest["stories"]  # type: ignore[arg-type]
    )
    manifest["stories"] = existing.stories

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    STORIES_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    if removed_duplicates:
        print(
            f"Removed {removed_duplicates} duplicate entries from "
            f"{MANIFEST_FILE.relative_to(ROOT)}",
            flush=True,
        )
        _save_manifest(manifest)
    if had_manifest:
        print(
            f"Loaded {len(existing.stories)} existing stories from "
            f"{MANIFEST_FILE.relative_to(ROOT)}",
            flush=True,
        )
    else:
        print("Starting a new OpenNews source in output.final", flush=True)

    print(f"Fetching today's paper page: {TODAYSPAPER_URL}", flush=True)
    page_html = fetch_html(TODAYSPAPER_URL)
    links = extract_story_urls(page_html)
    print(f"Found {len(links)} story links", flush=True)

    LINKS_FILE.write_text(
        "".join(f"{link}\n" for link in links),
        encoding="utf-8",
    )
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    added_count = 0
    skipped_count = 0
    failed_count = 0

    for index, link in enumerate(links, start=1):
        print(f"\n[{index}/{len(links)}] {link}", flush=True)
        source_url_key = _canonical_story_url(link)
        if source_url_key in existing.urls:
            print(
                "    Skipping: story already exists in the final source",
                flush=True,
            )
            skipped_count += 1
            continue

        try:
            story_started = monotonic()
            story_html = fetch_story_single_file(link)
            temp_file = TEMP_DIR / f"story_{index:03}.html"
            _atomic_write_text(temp_file, story_html)
            print(
                f"    Saved temporary copy to {temp_file.relative_to(ROOT)} "
                f"({len(story_html):,} bytes) in "
                f"{monotonic() - story_started:.1f}s",
                flush=True,
            )

            metadata, thumbnail_data_uri = parse_story_html(story_html, link)
            title_key = _normalized_title(metadata["title"])
            published = metadata.get("publishedAt", "")
            if title_key and existing.matches_title(title_key, published):
                print(
                    "    Skipping: a story with the same title and date "
                    "already exists in the final source",
                    flush=True,
                )
                skipped_count += 1
                continue

            story_id = uuid5(NAMESPACE_URL, source_url_key).hex
            if story_id in existing.ids:
                print(
                    "    Skipping: story ID already exists in manifest",
                    flush=True,
                )
                skipped_count += 1
                continue

            story_name = f"{story_id}.html"
            _atomic_write_text(STORIES_DIR / story_name, story_html)
            thumbnail = (
                _write_thumbnail(thumbnail_data_uri, story_id)
                if thumbnail_data_uri
                else None
            )
            entry = _story_entry(story_id, metadata, link, thumbnail)
            existing.add(entry)
            _save_manifest(manifest)
            added_count += 1
            story_label = "story" if len(existing.stories) == 1 else "stories"
            print(
                f"    Added stories/{story_name} and updated manifest.json "
                f"(source now has {len(existing.stories)} {story_label})",
                flush=True,
            )
        except Exception as error:
            failed_count += 1
            print(
                f"    ERROR: {type(error).__name__}: {error}",
                flush=True,
            )

    _save_manifest(manifest)
    print(f"\nSaved {len(links)} links to {LINKS_FILE.name}", flush=True)
    added_label = "story" if added_count == 1 else "stories"
    total_label = "story" if len(existing.stories) == 1 else "stories"
    print(
        f"Added {added_count} new {added_label}, skipped {skipped_count} existing "
        f"stories, failed {failed_count}",
        flush=True,
    )
    print(
        f"Final OpenNews source in {OUTPUT_DIR.name} now has "
        f"{len(existing.stories)} {total_label} "
        f"(completed in {monotonic() - started:.1f}s)",
        flush=True,
    )


if __name__ == "__main__":
    main()
