from base64 import b64decode
import binascii
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
from textwrap import shorten
from time import monotonic
from urllib import request as urllib_request
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import NAMESPACE_URL, uuid5

from utils.link_processing import extract_source_urls
from utils.url_fetch import (
    fetch_html,
    fetch_story_single_file,
    fetch_unwall_frame_html,
)


ROOT = Path(__file__).resolve().parent
TODAYSPAPER_URL = "https://www.nytimes.com/section/todayspaper"
TEMP_DIR = ROOT / "output.temp"
OUTPUT_DIR = ROOT / "output"
HUB_MANIFEST_FILE = OUTPUT_DIR / "manifest.json"
# Matches the reader's first page of story cards, so the initial feed renders
# from the manifest without requesting archive chunks.
RECENT_STORY_LIMIT = 60
_MAX_THUMBNAIL_BYTES = 10 * 1024 * 1024
_DOWNLOAD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class SourceConfig:
    slug: str
    title: str
    description: str
    author: str
    listing_urls: tuple[str, ...]
    extractor: str
    listing_via_unwall: bool = False

    def default_source(self) -> dict[str, str]:
        return {
            "title": self.title,
            "description": self.description,
            "author": self.author,
        }


SOURCES: tuple[SourceConfig, ...] = (
    SourceConfig(
        slug="nyt",
        title="The New York Times",
        description="New York Times stories prepared for OpenNews.",
        author="The New York Times",
        listing_urls=(TODAYSPAPER_URL,),
        extractor="nyt",
    ),
    SourceConfig(
        slug="wsj",
        title="The Wall Street Journal",
        description="Wall Street Journal print edition stories prepared for OpenNews.",
        author="The Wall Street Journal",
        listing_urls=("https://www.wsj.com/print-edition/today",),
        extractor="wsj",
        listing_via_unwall=True,
    ),
    SourceConfig(
        slug="ft",
        title="Financial Times",
        description="Financial Times US and world stories prepared for OpenNews.",
        author="Financial Times",
        listing_urls=("https://www.ft.com/us", "https://www.ft.com/world"),
        extractor="ft",
    ),
    SourceConfig(
        slug="bloomberg",
        title="Bloomberg",
        description=(
            "Bloomberg AI, finance, and politics stories prepared for OpenNews."
        ),
        author="Bloomberg",
        listing_urls=(
            "https://www.bloomberg.com/ai",
            "https://www.bloomberg.com/finance",
            "https://www.bloomberg.com/politics",
        ),
        extractor="bloomberg",
    ),
)


@dataclass(frozen=True)
class SourceLayout:
    slug: str
    root: Path

    @property
    def stories_dir(self) -> Path:
        return self.root / "stories"

    @property
    def images_dir(self) -> Path:
        return self.root / "images"

    @property
    def archive_dir(self) -> Path:
        return self.root / "archive"

    @property
    def manifest_file(self) -> Path:
        return self.root / "manifest.json"


@dataclass(frozen=True)
class SourceStats:
    added: int
    skipped: int
    failed: int
    total: int


def source_layout(slug: str) -> SourceLayout:
    return SourceLayout(slug=slug, root=OUTPUT_DIR / slug)

_PUBLISHED_DATE_PATTERN = re.compile(
    r"\b(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
    r"(?P<day>\d{1,2}),?\s+(?P<year>\d{4})(?!\d)",
    re.IGNORECASE,
)
_URL_DATE_PATTERN = re.compile(
    r"/(?P<year>\d{4})[/-](?P<month>\d{2})[/-](?P<day>\d{2})(?:/|[?#]|$)"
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
_IMAGE_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
}
_IGNORED_DATA_TAGS = {"script", "style", "noscript", "template"}
_PUBLISHED_META_NAMES = {
    "article.published",
    "article:published",
    "article:published_time",
    "og:article:published_time",
    "datepublished",
    "date",
    "publish-date",
    "pubdate",
    "parsely-pub-date",
    "sailthru.date",
    "dc.date.issued",
}
_SKIP_PARAGRAPH_TAGS = {
    "figure", "figcaption", "header", "aside", "footer", "nav",
}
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
        self.author_links: list[str] = []
        self.paragraphs: list[str] = []
        self.published_datetime = ""
        self.published_meta = ""
        self.published_text_parts: list[str] = []
        self.thumbnail_data_uri = ""
        self.og_image = ""
        self._in_title = False
        self._title_done = False
        self._in_document_title = False
        self._author_depth = 0
        self._author_skip_depth = 0
        self._author_done = False
        self._author_link_parts: list[str] | None = None
        self._author_link_seen: set[str] = set()
        self._ignored_depth = 0
        self._skip_depth = 0
        self._paragraph_parts: list[str] | None = None
        self._p_open = False
        self._in_time = False
        self._time_done = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _IGNORED_DATA_TAGS:
            self._ignored_depth += 1
            return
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
        if (
            tag == "a"
            and self._author_depth > 0
            and self._author_skip_depth == 0
            and self._author_link_parts is None
            and self._is_author_link(attributes)
        ):
            self._author_link_parts = []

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

        if tag == "meta":
            self._handle_meta(attributes)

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
        if tag in _IGNORED_DATA_TAGS:
            if self._ignored_depth > 0:
                self._ignored_depth -= 1
            return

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

        if tag == "a" and self._author_link_parts is not None:
            name = _normalize_text("".join(self._author_link_parts))
            key = name.casefold()
            if name and key not in self._author_link_seen:
                self._author_link_seen.add(key)
                self.author_links.append(name)
            self._author_link_parts = None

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
        if self._ignored_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._in_document_title:
            self.document_title_parts.append(data)
        if self._author_link_parts is not None:
            self._author_link_parts.append(data)
        if self._author_depth > 0 and self._author_skip_depth == 0:
            self.author_parts.append(data)
        if self._paragraph_parts is not None:
            self._paragraph_parts.append(data)
        if self._in_time:
            self.published_text_parts.append(data)

    def _handle_meta(self, attributes: dict[str, str]) -> None:
        name = (
            attributes.get("name")
            or attributes.get("property")
            or attributes.get("itemprop")
            or ""
        ).strip().lower()
        content = attributes.get("content", "").strip()
        if not content:
            return
        if not self.published_meta and name in _PUBLISHED_META_NAMES:
            self.published_meta = content
        elif (
            not self.og_image
            and name in {"og:image", "twitter:image"}
            and content.lower().startswith(("http://", "https://"))
        ):
            self.og_image = content

    @staticmethod
    def _is_byline(attributes: dict[str, str]) -> bool:
        for name in attributes.get("class", "").split():
            lowered = name.lower()
            if "byline" in lowered and "location" not in lowered:
                return True
        for key in ("data-testid", "data-component"):
            value = attributes.get(key, "").lower()
            if "byline" in value and "location" not in value:
                return True
        return False

    @staticmethod
    def _is_author_link(attributes: dict[str, str]) -> bool:
        for name in attributes.get("class", "").split():
            lowered = name.lower()
            if "author" in lowered or "byline" in lowered:
                return True
        for key in ("rel", "itemprop", "data-testid", "data-component"):
            value = attributes.get(key, "").lower()
            if "author" in value or "byline" in value:
                return True
        href = attributes.get("href", "").lower()
        return bool(re.search(r"/(?:author|authors|by)(?:/|$)", href))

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
    usable: list[str] = []
    for paragraph in paragraphs:
        if re.match(r"^(By\s|By$|Published|Updated)", paragraph):
            continue
        if paragraph.casefold().startswith("copyright"):
            continue
        if "Credit..." in paragraph:
            continue
        usable.append(paragraph)

    for min_length, min_words in ((80, 12), (40, 6)):
        for paragraph in usable:
            if len(paragraph) >= min_length and len(paragraph.split()) >= min_words:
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

    if parser.author_links:
        author = ", ".join(parser.author_links)
    else:
        author = _normalize_text("".join(parser.author_parts))
        author = re.sub(r"^By\s+", "", author, count=1, flags=re.IGNORECASE)
        author = author.strip()
    if author:
        metadata["author"] = author

    published = _published_date(
        parser.published_datetime or parser.published_meta,
        " ".join(parser.published_text_parts),
        source_url,
    )
    if published:
        metadata["publishedAt"] = published

    return metadata, parser.thumbnail_data_uri or parser.og_image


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


def _root_relative(value: object) -> object:
    if isinstance(value, str) and value.startswith("../"):
        return "./" + value[3:]
    return value


def _archive_relative(value: object) -> object:
    if isinstance(value, str) and value.startswith("./"):
        return "../" + value[2:]
    return value


def _convert_story_links(
    story: dict[str, object],
    convert,
) -> dict[str, object]:
    entry = dict(story)
    for key in ("link", "thumbnail"):
        if key in entry:
            entry[key] = convert(entry[key])
    return entry


def _archive_path(layout: SourceLayout, ref: object) -> Path | None:
    if isinstance(ref, dict):
        ref = ref.get("url") or ref.get("link")
    if not isinstance(ref, str):
        return None
    value = ref.strip()
    if not value or re.match(r"^[a-z][a-z0-9+.-]*:", value, re.IGNORECASE):
        return None
    candidate = (layout.root / value).resolve()
    try:
        candidate.relative_to(layout.root.resolve())
    except ValueError:
        return None
    return candidate


def _load_archive_stories(
    layout: SourceLayout,
    manifest: dict[str, object],
) -> list[dict[str, object]]:
    refs = manifest.get("archives")
    if not isinstance(refs, list):
        return []
    stories: list[dict[str, object]] = []
    for ref in refs:
        path = _archive_path(layout, ref)
        if path is None or not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(
                f"Could not read existing archive {path}: {error}"
            ) from error
        if isinstance(data, dict):
            data = data.get("stories")
        if not isinstance(data, list):
            raise RuntimeError(
                f"Existing archive {path} is not a JSON array or story object"
            )
        stories.extend(
            _convert_story_links(story, _root_relative)
            for story in data
            if isinstance(story, dict)
        )
    return stories


def _load_manifest(
    layout: SourceLayout,
    default_source: dict[str, str],
) -> dict[str, object]:
    manifest_file = layout.manifest_file
    if not manifest_file.exists():
        return {"source": dict(default_source), "stories": []}

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"Could not read existing manifest {manifest_file}: {error}"
        ) from error
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Existing manifest {manifest_file} is not a JSON object")

    source = manifest.get("source")
    if isinstance(source, dict):
        source = {**default_source, **source}
    else:
        source = dict(default_source)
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


def _save_manifest(layout: SourceLayout, manifest: dict[str, object]) -> None:
    _atomic_write_text(
        layout.manifest_file,
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )


def _write_archive_files(
    layout: SourceLayout,
    archive_groups: dict[str, list[dict[str, object]]],
) -> list[str]:
    refs: list[str] = []
    kept_paths: set[Path] = set()
    for year in sorted(archive_groups, reverse=True):
        stories = [
            _convert_story_links(story, _archive_relative)
            for story in archive_groups[year]
        ]
        path = layout.archive_dir / f"{year}.json"
        text = json.dumps({"stories": stories}, ensure_ascii=False, indent=2) + "\n"
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != text:
            _atomic_write_text(path, text)
        kept_paths.add(path)
        refs.append(f"./archive/{year}.json")

    if layout.archive_dir.exists():
        for stale in layout.archive_dir.glob("*.json"):
            if stale not in kept_paths:
                try:
                    stale.unlink()
                except OSError:
                    pass
    return refs


def _save_source(
    layout: SourceLayout,
    manifest: dict[str, object],
    existing: _ExistingStories,
) -> None:
    ordered = sorted(
        existing.stories,
        key=_story_published,
        reverse=True,
    )
    recent: list[dict[str, object]] = []
    archive_groups: dict[str, list[dict[str, object]]] = {}
    for story in ordered:
        published = _story_published(story)
        year = published[:4]
        is_dated = len(year) == 4 and year.isdigit()
        if len(recent) < RECENT_STORY_LIMIT or not is_dated:
            recent.append(story)
        else:
            archive_groups.setdefault(year, []).append(story)

    manifest["stories"] = [
        _convert_story_links(story, _root_relative) for story in recent
    ]
    archives = _write_archive_files(layout, archive_groups)
    if archives:
        manifest["archives"] = archives
    else:
        manifest.pop("archives", None)
    _save_manifest(layout, manifest)


def _image_extension(mime: str) -> str:
    mime = mime.lower()
    extension = _IMAGE_EXTENSIONS.get(mime)
    if not extension:
        extension = mime.split("/", 1)[-1].split("+", 1)[0]
        extension = re.sub(r"[^a-z0-9]", "", extension) or "img"
    return extension


def _download_image(url: str) -> tuple[bytes, str] | None:
    try:
        request = urllib_request.Request(
            url,
            headers={"User-Agent": _DOWNLOAD_USER_AGENT},
        )
        with urllib_request.urlopen(request, timeout=30) as response:
            content_type = (
                (response.headers.get("Content-Type") or "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            data = response.read(_MAX_THUMBNAIL_BYTES + 1)
    except (OSError, ValueError):
        return None
    if not data or len(data) > _MAX_THUMBNAIL_BYTES:
        return None
    mime = content_type if content_type in _IMAGE_EXTENSIONS else ""
    if not mime:
        suffix = Path(urlsplit(url).path).suffix.lower()
        mime = _IMAGE_MIME_BY_SUFFIX.get(suffix, "")
    if not mime:
        return None
    return data, mime


def _write_thumbnail(
    layout: SourceLayout,
    image_ref: str,
    story_id: str,
) -> str | None:
    value = image_ref.strip()
    match = _DATA_URI_PATTERN.match(value)
    if match:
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
    elif value.lower().startswith(("http://", "https://")):
        downloaded = _download_image(value)
        if downloaded is None:
            return None
        data, mime = downloaded
    else:
        return None

    file_name = f"{story_id}.{_image_extension(mime)}"
    _atomic_write_bytes(layout.images_dir / file_name, data)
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
    entry["format"] = "html"
    entry["sourceUrl"] = source_url
    return entry


def _save_hub_manifest() -> None:
    slugs = [
        source.slug
        for source in SOURCES
        if source_layout(source.slug).manifest_file.exists()
    ]
    hub = {
        "source": {
            "title": "OpenNews Daily Bundle",
            "description": (
                "Financial and political news sources prepared for OpenNews."
            ),
            "recommendedSources": [
                f"./{slug}/manifest.json" for slug in slugs
            ],
        },
        "stories": [],
    }
    _atomic_write_text(
        HUB_MANIFEST_FILE,
        json.dumps(hub, ensure_ascii=False, indent=2) + "\n",
    )


def _migrate_legacy_output() -> None:
    """Move a pre-multi-source output manifest and files into the nyt source."""
    nyt_layout = source_layout("nyt")
    if not HUB_MANIFEST_FILE.exists() or nyt_layout.manifest_file.exists():
        return
    try:
        manifest = json.loads(HUB_MANIFEST_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(manifest, dict) or not isinstance(
        manifest.get("stories"), list
    ):
        return
    source = manifest.get("source")
    if isinstance(source, dict) and isinstance(
        source.get("recommendedSources"), list
    ):
        return

    nyt_layout.root.mkdir(parents=True, exist_ok=True)
    for name in ("stories", "images", "archive"):
        legacy_dir = OUTPUT_DIR / name
        target_dir = nyt_layout.root / name
        if not legacy_dir.is_dir():
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        for child in legacy_dir.iterdir():
            destination = target_dir / child.name
            if not destination.exists():
                shutil.move(str(child), str(destination))
        try:
            legacy_dir.rmdir()
        except OSError:
            pass
    _save_manifest(nyt_layout, manifest)
    print(
        f"Migrated existing source from {OUTPUT_DIR.name}/ into "
        f"{nyt_layout.root.relative_to(ROOT)}",
        flush=True,
    )


def _collect_listing_links(source: SourceConfig) -> list[str]:
    links: list[str] = []
    seen: set[str] = set()
    for listing_url in source.listing_urls:
        print(f"Fetching listing page: {listing_url}", flush=True)
        found: list[str] = []
        try:
            if source.listing_via_unwall:
                page_html = fetch_unwall_frame_html(listing_url)
            else:
                page_html = fetch_html(listing_url)
            found = extract_source_urls(source.extractor, page_html)
        except Exception as error:
            print(f"    ERROR: {type(error).__name__}: {error}", flush=True)
        if not found and not source.listing_via_unwall:
            print(
                "    No story links found; retrying via Unwall",
                flush=True,
            )
            try:
                page_html = fetch_unwall_frame_html(listing_url)
                found = extract_source_urls(source.extractor, page_html)
            except Exception as error:
                print(
                    f"    ERROR: {type(error).__name__}: {error}",
                    flush=True,
                )
        print(f"    Found {len(found)} story links", flush=True)
        for link in found:
            key = _canonical_story_url(link)
            if key not in seen:
                seen.add(key)
                links.append(link)
    return links


def _scrape_source(source: SourceConfig) -> SourceStats:
    layout = source_layout(source.slug)
    had_manifest = layout.manifest_file.exists()
    manifest = _load_manifest(layout, source.default_source())
    existing, removed_duplicates = _dedupe_existing_stories(
        [
            *manifest["stories"],  # type: ignore[misc]
            *_load_archive_stories(layout, manifest),
        ]
    )

    layout.stories_dir.mkdir(parents=True, exist_ok=True)
    layout.images_dir.mkdir(parents=True, exist_ok=True)
    if removed_duplicates:
        print(
            f"Removed {removed_duplicates} duplicate entries from "
            f"{layout.manifest_file.relative_to(ROOT)}",
            flush=True,
        )
        _save_source(layout, manifest, existing)
    if had_manifest:
        print(
            f"Loaded {len(existing.stories)} existing stories from "
            f"{layout.manifest_file.relative_to(ROOT)}",
            flush=True,
        )
    else:
        print(
            f"Starting a new OpenNews source in "
            f"{layout.root.relative_to(ROOT)}",
            flush=True,
        )

    links = _collect_listing_links(source)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    links_file = TEMP_DIR / f"links_{source.slug}.txt"
    links_file.write_text(
        "".join(f"{link}\n" for link in links),
        encoding="utf-8",
    )
    print(
        f"Saved {len(links)} links to {links_file.relative_to(ROOT)}",
        flush=True,
    )
    temp_dir = TEMP_DIR / source.slug
    temp_dir.mkdir(parents=True, exist_ok=True)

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
            temp_file = temp_dir / f"story_{index:03}.html"
            _atomic_write_text(temp_file, story_html)
            print(
                f"    Saved temporary copy to {temp_file.relative_to(ROOT)} "
                f"({len(story_html):,} bytes) in "
                f"{monotonic() - story_started:.1f}s",
                flush=True,
            )

            metadata, thumbnail_image = parse_story_html(story_html, link)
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
                    "    Skipping: story ID already exists in the final source",
                    flush=True,
                )
                skipped_count += 1
                continue

            story_name = f"{story_id}.html"
            _atomic_write_text(layout.stories_dir / story_name, story_html)
            thumbnail = (
                _write_thumbnail(layout, thumbnail_image, story_id)
                if thumbnail_image
                else None
            )
            entry = _story_entry(story_id, metadata, link, thumbnail)
            existing.add(entry)
            _save_source(layout, manifest, existing)
            added_count += 1
            story_label = "story" if len(existing.stories) == 1 else "stories"
            print(
                f"    Added {layout.slug}/stories/{story_name} and updated "
                f"{layout.slug}/manifest.json "
                f"(source now has {len(existing.stories)} {story_label})",
                flush=True,
            )
        except Exception as error:
            failed_count += 1
            print(
                f"    ERROR: {type(error).__name__}: {error}",
                flush=True,
            )

    _save_source(layout, manifest, existing)
    added_label = "story" if added_count == 1 else "stories"
    total_label = "story" if len(existing.stories) == 1 else "stories"
    recent_count = len(manifest["stories"])  # type: ignore[arg-type]
    archived_count = len(existing.stories) - recent_count
    archive_text = (
        f", {archived_count} in archives" if archived_count else ""
    )
    print(
        f"\n{source.title}: added {added_count} new {added_label}, "
        f"skipped {skipped_count} existing stories, failed {failed_count}",
        flush=True,
    )
    print(
        f"{source.title} source now has {len(existing.stories)} {total_label} "
        f"({recent_count} recent{archive_text})",
        flush=True,
    )
    return SourceStats(
        added=added_count,
        skipped=skipped_count,
        failed=failed_count,
        total=len(existing.stories),
    )


def main() -> None:
    started = monotonic()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_output()

    results: list[tuple[SourceConfig, SourceStats | None]] = []
    for source in SOURCES:
        print(f"\n{'=' * 70}", flush=True)
        print(f"{source.title} ({source.slug})", flush=True)
        print("=" * 70, flush=True)
        try:
            stats = _scrape_source(source)
        except Exception as error:
            print(
                f"ERROR scraping {source.title}: "
                f"{type(error).__name__}: {error}",
                flush=True,
            )
            results.append((source, None))
            continue
        results.append((source, stats))

    _save_hub_manifest()

    print(f"\n=== Run summary ({monotonic() - started:.1f}s) ===", flush=True)
    for source, stats in results:
        if stats is None:
            print(f"{source.slug}: failed", flush=True)
            continue
        print(
            f"{source.slug}: {stats.total} stories "
            f"(+{stats.added} new, {stats.skipped} skipped, "
            f"{stats.failed} failed)",
            flush=True,
        )
    print(
        f"Central manifest: {HUB_MANIFEST_FILE.relative_to(ROOT)} "
        f"(recommended sources for {len(SOURCES)} sites)",
        flush=True,
    )


if __name__ == "__main__":
    main()
