from datetime import date
from pathlib import Path
import re


_NYT_URL_PATTERN = re.compile(
    r"(?:https://www\.nytimes\.com/|https://unwall\.app/www\.nytimes\.com/)"
    r"(?P<year>\d{4})/(?P<month>\d{2})/(?P<day>\d{2})(?!\d)"
    r"(?:/[^\s\"'<>?#]*)?(?:\?[^\s\"'<>#]*)?(?:\#[^\s\"'<>]*)?"
)
_TRAILING_PUNCTUATION = ".,;:!?)]}"
_UNWALL_PREFIX = "https://unwall.app/www.nytimes.com/"


def _story_url_key(url: str) -> str:
    key = url.split("?", 1)[0].split("#", 1)[0]
    if key.startswith(_UNWALL_PREFIX):
        key = "https://www.nytimes.com/" + key[len(_UNWALL_PREFIX):]
    return key.rstrip("/")


def extract_story_urls(html: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    for match in _NYT_URL_PATTERN.finditer(html):
        try:
            date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        except ValueError:
            continue

        url = match.group().rstrip(_TRAILING_PUNCTUATION)
        key = _story_url_key(url)
        if url and key not in seen:
            seen.add(key)
            urls.append(url)

    return urls


if __name__ == "__main__":
    page_html = Path("output.html").read_text(encoding="utf-8")
    urls = extract_story_urls(page_html)
    Path("story_links.txt").write_text(
        "\n".join(urls) + ("\n" if urls else ""),
        encoding="utf-8",
    )
    print(f"Wrote {len(urls)} unique story URLs to story_links.txt")