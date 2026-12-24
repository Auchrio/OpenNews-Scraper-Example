from pathlib import Path

from utils.link_processing import extract_story_urls
from utils.story_processing import clean_html
from utils.url_fetch import fetch_html, fetch_story_html


ROOT = Path(__file__).resolve().parent
TODAYSPAPER_URL = "https://www.nytimes.com/section/todayspaper"


def main() -> None:
    page_html = fetch_html(TODAYSPAPER_URL)
    links = extract_story_urls(page_html)

    links_file = ROOT / "links.temp.txt"
    links_file.write_text(
        "".join(f"{link}\n" for link in links),
        encoding="utf-8",
    )

    output_dir = ROOT / "output.temp"
    output_dir.mkdir(parents=True, exist_ok=True)

    for index, link in enumerate(links, start=1):
        article_html = fetch_story_html(link)
        markdown = clean_html(article_html)
        output_file = output_dir / f"story_{index:03}.md"
        output_file.write_text(markdown, encoding="utf-8")

    print(f"Saved {len(links)} links to {links_file.name}")
    print(f"Saved processed stories to {output_dir.name}")


if __name__ == "__main__":
    main()
