from functools import lru_cache
from html import escape, unescape
from pathlib import Path
import re
import tempfile
from time import monotonic


SINGLE_FILE_DIR = Path(__file__).resolve().parent.parent / "vendor" / "singlefile"
SINGLE_FILE_OPTIONS = {
    "removeHiddenElements": True,
    "removeUnusedStyles": True,
    "removeUnusedFonts": True,
    "removeImports": True,
    "blockScripts": True,
    "blockAudios": True,
    "blockVideos": True,
    "compressHTML": True,
    "removeAlternativeFonts": True,
    "removeAlternativeMedias": True,
    "removeAlternativeImages": True,
    "groupDuplicateImages": True,
    "removeFrames": True,
    # Deferred-content scrolling can hang on full publisher pages.
    "loadDeferredContent": False,
    "insertCanonicalLink": False,
    "insertSingleFileComment": True,
}

_WAIT_FOR_PAGE_SCRIPT = """
const timeout = arguments[0];
const done = arguments[arguments.length - 1];
const started = Date.now();
const deadline = started + timeout;
const check = () => {
    const images = Array.from(document.images || []);
    const pendingImages = images.filter((image) => !image.complete).length;
    const fonts = document.fonts ? document.fonts.status : "unavailable";
    const documentReady = document.readyState === "complete";
    const ready = documentReady && fonts !== "loading";
    if (ready || Date.now() >= deadline) {
        done({
            ready: ready,
            waitedMs: Date.now() - started,
            images: images.length,
            pendingImages: pendingImages,
            fonts: fonts,
            readyState: document.readyState,
        });
        return;
    }
    setTimeout(check, 100);
};
check();
"""

_SAVE_PAGE_SCRIPT = """
const options = arguments[0];
const done = arguments[arguments.length - 1];
(async () => {
    if (!globalThis.singlefile || typeof singlefile.getPageData !== "function") {
        throw new Error("SingleFile library did not load.");
    }
    const data = await singlefile.getPageData(options);
    done({ content: data.content });
})().catch((error) => done({ error: String((error && error.stack) || error) }));
"""


@lru_cache(maxsize=None)
def _single_file_script(name: str) -> str:
    return (SINGLE_FILE_DIR / name).read_text(encoding="utf-8")


def extract_reader_html(html: str) -> str:
    """Return the decoded UnWall reader document from an UnWall page."""
    srcdoc_marker = 'srcdoc="'
    srcdoc_start = html.find(srcdoc_marker)
    if srcdoc_start != -1:
        srcdoc_start += len(srcdoc_marker)
        srcdoc_end = html.find('"', srcdoc_start)
        if srcdoc_end == -1:
            raise ValueError("Could not find the end of the srcdoc attribute")
        html = unescape(html[srcdoc_start:srcdoc_end])

    html_end = html.find("</html>")
    if html_end == -1:
        raise ValueError("Could not find the closing </html> tag")
    return html[: html_end + len("</html>")]


def _insert_base_href(html: str, base_url: str) -> str:
    if re.search(r"<base\b[^>]*\bhref\s*=", html, flags=re.IGNORECASE):
        return html
    base_tag = f'<base href="{escape(base_url, quote=True)}">'
    head = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if head:
        return html[: head.end()] + base_tag + html[head.end():]
    root = re.search(r"<html\b[^>]*>", html, flags=re.IGNORECASE)
    if root:
        return html[: root.end()] + f"<head>{base_tag}</head>" + html[root.end():]
    return f"{base_tag}{html}"


def wait_for_page_ready(driver, timeout_ms: int = 15000) -> dict[str, object]:
    driver.set_script_timeout(timeout_ms / 1000 + 5)
    return driver.execute_async_script(_WAIT_FOR_PAGE_SCRIPT, timeout_ms) or {}


def inject_single_file(driver) -> None:
    driver.execute_script(_single_file_script("single-file-bootstrap.js"))
    driver.execute_script(_single_file_script("single-file.js"))


def save_current_page(driver) -> str:
    """Save the document loaded in the driver's current frame as one HTML file."""
    print("    Waiting for document and fonts...", flush=True)
    status = wait_for_page_ready(driver)
    waited = status.get("waitedMs", 0) / 1000
    pending_images = status.get("pendingImages", 0)
    if status.get("ready"):
        pending_text = (
            f", {pending_images} deferred" if pending_images else ""
        )
        print(
            f"    Page ready in {waited:.2f}s "
            f"({status.get('images', 0)} images{pending_text}, "
            f"fonts {status.get('fonts', 'unknown')})",
            flush=True,
        )
    else:
        print(
            f"    Page readiness wait timed out after {waited:.2f}s "
            f"(readyState {status.get('readyState', '?')}, "
            f"fonts {status.get('fonts', 'unknown')})",
            flush=True,
        )

    print("    Running SingleFile capture...", flush=True)
    started = monotonic()
    inject_single_file(driver)
    driver.set_script_timeout(180)
    result = driver.execute_async_script(_SAVE_PAGE_SCRIPT, SINGLE_FILE_OPTIONS)
    if result.get("error"):
        raise RuntimeError(f"SingleFile could not save the page: {result['error']}")
    content = result.get("content")
    if not isinstance(content, str) or not content:
        raise RuntimeError("SingleFile returned no page content")
    elapsed = monotonic() - started
    embedded_images = content.count("data:image/")
    print(
        f"    SingleFile captured {len(content):,} bytes in {elapsed:.2f}s "
        f"({embedded_images} embedded image references)",
        flush=True,
    )
    return content


def save_html_as_single_file(html: str, base_url: str | None = None) -> str:
    """Load page HTML in Chrome and save it as a self-contained HTML file."""
    try:
        from .url_fetch import create_driver
    except ImportError:
        from url_fetch import create_driver

    reader_html = extract_reader_html(html)
    if base_url:
        reader_html = _insert_base_href(reader_html, base_url)

    driver = create_driver()
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            page_file = Path(temp_dir) / "page.html"
            page_file.write_text(reader_html, encoding="utf-8")
            driver.get(page_file.as_uri())
            return save_current_page(driver)
    finally:
        driver.quit()


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    page_html = (root / "output.html").read_text(encoding="utf-8")
    saved_html = save_html_as_single_file(page_html)
    output_file = root / "output_single_file.html"
    output_file.write_text(saved_html, encoding="utf-8")
    print(f"Wrote single-file HTML to {output_file.name}")
