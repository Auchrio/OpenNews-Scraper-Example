from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import re


class _ArticleMarkdownParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.stack: list[dict[str, object]] = []
        self.found_title = False
        self.found_body = False
        self.found_category = False
        self.found_hero = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        parent = self.stack[-1] if self.stack else {}
        in_article = any(
            node["tag"] == "article" and node["id"] == "story"
            for node in self.stack
        )
        in_reader_page = any(
            node["id"] == "readability-page-1" for node in self.stack
        )
        in_header = (in_article or in_reader_page) and any(
            node["tag"] == "header" for node in self.stack
        )
        in_body = any(node["article_body"] for node in self.stack)

        target = ""
        if tag == "h1" and not self.found_title:
            target = "title"
            self.found_title = True
        elif tag == "div" and "byline" in (attributes.get("class") or "").split():
            target = "byline"
        elif tag == "p" and attributes.get("id") == "article-summary":
            target = "summary"
        elif (
            tag == "p"
            and in_header
            and parent.get("tag") == "header"
            and not self.found_category
        ):
            target = "category"
            self.found_category = True
        elif tag == "time" and in_header:
            target = "published"
        elif tag == "figure" and in_header and not self.found_hero:
            target = "hero"
            self.found_hero = True

        article_body = attributes.get("name") == "articleBody" and (
            (
                tag == "section"
                and in_article
                and parent.get("tag") == "article"
            )
            or (tag == "div" and attributes.get("data-unwall-nyt") == "1")
        )
        if article_body:
            self.found_body = True

        skipped = tag in {"script", "style", "noscript"} or any(
            node["skipped"] for node in self.stack
        )
        captured = not skipped and (
            bool(target)
            or in_body
            or article_body
            or bool(parent.get("captured"))
        )
        node: dict[str, object] = {
            "tag": tag,
            "id": attributes.get("id", ""),
            "target": target,
            "captured": captured,
            "skipped": skipped,
            "article_body": article_body,
            "href": attributes.get("href", ""),
        }

        if captured:
            self._open(tag, attributes, target, article_body)

        if tag not in {
            "area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "param", "source", "track", "wbr",
        }:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag not in [node["tag"] for node in self.stack]:
            return

        index = len(self.stack) - 1 - next(
            i for i, node in enumerate(reversed(self.stack)) if node["tag"] == tag
        )
        node = self.stack[index]
        if node["captured"] and not node["skipped"]:
            self._close(tag, str(node["target"]))
        self.stack = self.stack[:index]

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1]["captured"] and not self.stack[-1]["skipped"]:
            self.parts.append(data)

    def _open(
        self,
        tag: str,
        attrs: dict[str, str | None],
        target: str,
        article_body: bool,
    ) -> None:
        if target == "title":
            self.parts.append("# ")
        elif target == "byline":
            self.parts.append("\n\nBy ")
        elif target == "category":
            self.parts.append("\n\n*")
        elif target == "summary":
            self.parts.append("\n\n")
        elif target == "published":
            self.parts.append("\n\nPublished: ")
        elif article_body:
            self.parts.append("\n\n")
        elif tag == "p":
            self.parts.append("\n\n")
        elif tag == "h2":
            self.parts.append("\n\n## ")
        elif tag == "h3":
            self.parts.append("\n\n### ")
        elif tag == "h4":
            self.parts.append("\n\n#### ")
        elif tag == "figure":
            self.parts.append("\n\n")
        elif tag == "figcaption":
            self.parts.append("\n*")
        elif tag == "blockquote":
            self.parts.append("\n\n> ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "img":
            src = attrs.get("src")
            if src:
                alt = (attrs.get("alt") or "").replace("]", r"\]")
                self.parts.append(f"![{alt}]({src})")
        elif tag in {"strong", "b"}:
            self.parts.append("**")
        elif tag in {"em", "i"}:
            self.parts.append("*")
        elif tag == "a" and attrs.get("href"):
            self.parts.append("[")
        elif tag == "code":
            self.parts.append("`")
        elif tag == "pre":
            self.parts.append("\n\n```\n")

    def _close(self, tag: str, target: str) -> None:
        if target == "title":
            self.parts.append("\n\n")
        elif target == "byline" or target == "summary" or target == "published":
            self.parts.append("\n\n")
        elif target == "category":
            self.parts.append("*\n\n")
        elif target == "hero" or tag == "figure":
            self.parts.append("\n\n")
        elif tag == "p":
            self.parts.append("\n\n")
        elif tag in {"h2", "h3", "h4", "li"}:
            self.parts.append("\n")
        elif tag == "figcaption":
            self.parts.append("*\n\n")
        elif tag == "blockquote":
            self.parts.append("\n\n")
        elif tag in {"strong", "b"}:
            self.parts.append("**")
        elif tag in {"em", "i"}:
            self.parts.append("*")
        elif tag == "a":
            href = next(
                (str(node["href"]) for node in reversed(self.stack) if node["tag"] == "a"),
                "",
            )
            if href:
                self.parts.append(f"]({href.replace(')', '%29')})")
        elif tag == "code":
            self.parts.append("`")
        elif tag == "pre":
            self.parts.append("\n```\n\n")


def clean_html(html: str) -> str:
    """Extract the reader article from page HTML and return it as Markdown."""
    srcdoc_marker = 'srcdoc="'
    srcdoc_start = html.find(srcdoc_marker)
    if srcdoc_start == -1:
        srcdoc = html
    else:
        srcdoc_start += len(srcdoc_marker)
        srcdoc_end = html.find('"', srcdoc_start)
        if srcdoc_end == -1:
            raise ValueError("Could not find the end of the srcdoc attribute")
        srcdoc = unescape(html[srcdoc_start:srcdoc_end])

    html_end = srcdoc.find("</html>")
    if html_end == -1:
        raise ValueError("Could not find the closing </html> tag")
    srcdoc = srcdoc[: html_end + len("</html>")]

    parser = _ArticleMarkdownParser()
    parser.feed(srcdoc)
    if not parser.found_title:
        raise ValueError("Could not find the article title")
    if not parser.found_body:
        raise ValueError("Could not find the article body")

    markdown = "".join(parser.parts).replace("\xa0", " ")
    markdown = re.sub(r"(?m)^[ \t]*Image[ \t]*$", "", markdown)
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    markdown = re.sub(r"\n[ \t]+", "\n", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    return markdown.strip() + "\n"


if __name__ == "__main__":
    page_html = Path("output.html").read_text(encoding="utf-8")
    markdown = clean_html(page_html)
    Path("output_cleaned.md").write_text(markdown, encoding="utf-8")
