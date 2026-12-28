from datetime import date
from html.parser import HTMLParser
from pathlib import Path
import re


_NYT_URL_PATTERN = re.compile(
    r"(?:https://www\.nytimes\.com/|https://unwall\.app/www\.nytimes\.com/)"
    r"(?P<year>\d{4})/(?P<month>\d{2})/(?P<day>\d{2})(?!\d)"
    r"(?:/[^\s\"'<>?#]*)?(?:\?[^\s\"'<>#]*)?(?:\#[^\s\"'<>]*)?"
)
_TRAILING_PUNCTUATION = ".,;:!?)]}"
_UNWALL_PREFIX = "https://unwall.app/www.nytimes.com/"
_WSJ_URL_PATTERN = re.compile(
    r"(?:https?://(?:(?:www\.)?wsj\.com|unwall\.app/www\.wsj\.com)|/www\.wsj\.com)?"
    r"(?P<path>/[A-Za-z0-9][A-Za-z0-9/_-]*-(?:[0-9a-fA-F]{8}|\d{10,}))"
    r"(?:[?#].*)?$"
)
_FT_URL_PATTERN = re.compile(
    r"(?:https?://(?:(?:www\.)?ft\.com|unwall\.app/www\.ft\.com))?"
    r"(?P<path>/content/(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{12}))"
    r"(?:[?#].*)?$",
    re.IGNORECASE,
)
_BLOOMBERG_URL_PATTERN = re.compile(
    r"(?:https?://(?:(?:www\.)?bloomberg\.com|unwall\.app/www\.bloomberg\.com))?"
    r"(?P<path>/(?:news/(?:articles|features)|opinion/articles)/"
    r"(?:\d{4}-\d{2}-\d{2}/)?[a-z0-9][a-z0-9-]*)"
    r"(?:[?#].*)?$",
    re.IGNORECASE,
)


class _HrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for key, value in attrs:
            if key.lower() == "href" and value and value.strip():
                self.hrefs.append(value.strip())


def _extract_hrefs(html: str) -> list[str]:
    parser = _HrefParser()
    parser.feed(html)
    parser.close()
    return parser.hrefs


def _collect_urls(
    html: str,
    pattern: re.Pattern[str],
    build_url,
) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for href in _extract_hrefs(html):
        match = pattern.match(href)
        if not match:
            continue
        url = build_url(match)
        key = url.casefold()
        if key not in seen:
            seen.add(key)
            urls.append(url)
    return urls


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


def extract_wsj_urls(html: str) -> list[str]:
    return _collect_urls(
        html,
        _WSJ_URL_PATTERN,
        lambda match: f"https://www.wsj.com{match.group('path')}",
    )


def extract_ft_urls(html: str) -> list[str]:
    return _collect_urls(
        html,
        _FT_URL_PATTERN,
        lambda match: f"https://www.ft.com{match.group('path')}",
    )


def extract_bloomberg_urls(html: str) -> list[str]:
    return _collect_urls(
        html,
        _BLOOMBERG_URL_PATTERN,
        lambda match: f"https://www.bloomberg.com{match.group('path')}",
    )


SOURCE_EXTRACTORS = {
    "nyt": extract_story_urls,
    "wsj": extract_wsj_urls,
    "ft": extract_ft_urls,
    "bloomberg": extract_bloomberg_urls,
}


def extract_source_urls(source: str, html: str) -> list[str]:
    extractor = SOURCE_EXTRACTORS.get(source.strip().lower())
    if extractor is None:
        raise ValueError(f"Unknown source: {source}")
    return extractor(html)


if __name__ == "__main__":
    page_html = Path("output.html").read_text(encoding="utf-8")
    urls = extract_story_urls(page_html)
    Path("story_links.txt").write_text(
        "\n".join(urls) + ("\n" if urls else ""),
        encoding="utf-8",
    )
    print(f"Wrote {len(urls)} unique story URLs to story_links.txt")