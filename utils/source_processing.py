from datetime import date
import json
from pathlib import Path
import re
from textwrap import shorten
from uuid import uuid4


ROOT = Path(__file__).resolve().parent.parent
INPUT_DIR = ROOT / "output.temp"
LINKS_FILE = ROOT / "links.temp.txt"
OUTPUT_DIR = ROOT / "output.final"
STORIES_DIR = OUTPUT_DIR / "stories"

_IMAGE_PATTERN = re.compile(r"!\[[^\]]*\]\((?P<url>[^)\s]+)(?:\s+[^)]*)?\)")
_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_PUBLISHED_DATE_PATTERN = re.compile(
    r"\b(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
    r"(?P<day>\d{1,2}),?\s+(?P<year>\d{4})(?!\d)",
    re.IGNORECASE,
)
_URL_DATE_PATTERN = re.compile(r"/(?P<year>\d{4})/(?P<month>\d{2})/(?P<day>\d{2})(?:/|[?#]|$)")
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


def _iso_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _published_date(markdown: str, source_url: str | None) -> str | None:
    for line in markdown.splitlines()[:40]:
        if line.startswith("Published:"):
            match = _PUBLISHED_DATE_PATTERN.search(line)
            if not match:
                raise ValueError(f"Could not parse publication date: {line}")
            month = _MONTHS[match.group("month")[:3].lower()]
            published = _iso_date(
                int(match.group("year")),
                month,
                int(match.group("day")),
            )
            if published is None:
                raise ValueError(f"Invalid publication date: {line}")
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


def _preview_block(markdown: str) -> str:
    for block in re.split(r"\n\s*\n", markdown):
        block = block.strip()
        if (
            not block
            or "![" in block
            or re.search(r"(?m)^#{1,6}\s", block)
            or re.match(r"^(By\s|Published:\s)", block)
            or "Credit..." in block
            or re.fullmatch(r"[*_`~\s]+", block)
            or (block.startswith("*") and block.endswith("*"))
        ):
            continue

        text = _plain_text(block)
        if len(text) >= 40 and len(text.split()) >= 6:
            return block

    raise ValueError("Could not find a preview paragraph")


def _plain_text(markdown: str) -> str:
    text = _LINK_PATTERN.sub(r"\1", markdown)
    text = re.sub(r"[*_`>#]", "", text)
    return " ".join(text.split())


def _preview(markdown: str) -> str:
    return shorten(
        _plain_text(_preview_block(markdown)),
        width=_PREVIEW_LIMIT,
        placeholder="...",
    )


def _is_image_caption(block: str) -> bool:
    if _IMAGE_PATTERN.search(block):
        return False
    return (
        len(block) > 2
        and block.startswith("*")
        and block.endswith("*")
    ) or "Credit..." in block


def clean_story_markdown(markdown: str, metadata: dict[str, str]) -> str:
    preview_block = _preview_block(markdown)
    author = metadata.get("author")
    cleaned_blocks: list[str] = []
    removed_title = False
    removed_author = False
    removed_preview = False
    removed_date = False
    removed_thumbnail = False
    skip_thumbnail_caption = False

    for block in re.split(r"\n\s*\n", markdown.strip()):
        block = re.sub(r"(?m)^[ \t]*\*[ \t]*$", "", block).strip()
        if not block:
            continue

        if skip_thumbnail_caption:
            if _is_image_caption(block):
                skip_thumbnail_caption = False
                continue
            if _IMAGE_PATTERN.search(block):
                skip_thumbnail_caption = False
            elif not (
                block == "*"
                or block == preview_block
                or block.startswith("Published:")
                or (author and block == f"By {author}")
                or re.match(r"^#{1,6}\s", block)
            ):
                skip_thumbnail_caption = False

        if not removed_title and re.match(r"^#\s+", block):
            removed_title = True
            continue
        if author and not removed_author and block == f"By {author}":
            removed_author = True
            continue
        if not removed_date and block.startswith("Published:"):
            removed_date = True
            continue
        if not removed_preview and block == preview_block:
            removed_preview = True
            continue

        if not removed_thumbnail:
            without_image, count = _IMAGE_PATTERN.subn("", block, count=1)
            if count:
                removed_thumbnail = True
                skip_thumbnail_caption = True
                without_image = without_image.strip()
                if without_image and not _is_image_caption(without_image):
                    cleaned_blocks.append(without_image)
                continue

        cleaned_blocks.append(block)

    return "\n\n".join(cleaned_blocks).strip() + "\n"


def extract_metadata(markdown: str, source_url: str | None = None) -> dict[str, str]:
    title_match = re.search(r"(?m)^#\s+(.+?)\s*$", markdown)
    if not title_match:
        raise ValueError("Could not find a story title")

    metadata = {
        "title": title_match.group(1).strip(),
        "preview": _preview(markdown),
    }

    author_match = re.search(r"(?m)^By\s+(.+?)\s*$", markdown)
    if author_match:
        metadata["author"] = author_match.group(1).strip()

    image_match = _IMAGE_PATTERN.search(markdown)
    if image_match:
        metadata["thumbnail"] = image_match.group("url")

    published = _published_date(markdown, source_url)
    if published:
        metadata["publishedAt"] = published

    return metadata


def build_source() -> dict[str, object]:
    story_files = sorted(INPUT_DIR.glob("story_*.md"))
    if not story_files:
        raise FileNotFoundError(f"No story Markdown files found in {INPUT_DIR}")

    source_links = (
        LINKS_FILE.read_text(encoding="utf-8").splitlines()
        if LINKS_FILE.exists()
        else []
    )
    previous_manifest_path = OUTPUT_DIR / "manifest.json"
    previous_story_ids: dict[str, str] = {}
    if previous_manifest_path.exists():
        previous_manifest = json.loads(
            previous_manifest_path.read_text(encoding="utf-8")
        )
        previous_story_ids = {
            story["title"]: story["id"]
            for story in previous_manifest.get("stories", [])
            if story.get("title") and story.get("id")
        }
    STORIES_DIR.mkdir(parents=True, exist_ok=True)

    stories: list[dict[str, str]] = []
    used_ids: set[str] = set()
    for story_file in story_files:
        index_match = re.fullmatch(r"story_(\d+)", story_file.stem)
        source_url = None
        if index_match:
            index = int(index_match.group(1)) - 1
            if 0 <= index < len(source_links):
                source_url = source_links[index]

        source_markdown = story_file.read_text(encoding="utf-8")
        metadata = extract_metadata(source_markdown, source_url)
        clean_markdown = clean_story_markdown(source_markdown, metadata)
        story_id = previous_story_ids.get(metadata["title"], uuid4().hex)
        while story_id in used_ids:
            story_id = uuid4().hex
        used_ids.add(story_id)

        story_name = f"{story_id}.md"
        (STORIES_DIR / story_name).write_text(
            clean_markdown,
            encoding="utf-8",
        )
        story = {
            "id": story_id,
            **metadata,
            "link": f"./stories/{story_name}",
        }
        stories.append(story)

    manifest: dict[str, object] = {
        "source": {
            "title": "The New York Times",
            "description": "New York Times stories prepared for OpenNews.",
            "author": "The New York Times",
        },
        "stories": stories,
    }
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


if __name__ == "__main__":
    manifest = build_source()
    print(
        f"Wrote {len(manifest['stories'])} stories to "
        f"{OUTPUT_DIR / 'manifest.json'}"
    )
