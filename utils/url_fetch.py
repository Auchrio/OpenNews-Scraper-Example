from functools import lru_cache
from importlib import import_module
import logging
import os
from pathlib import Path
import re
import shutil
from time import monotonic, sleep

try:
    from .single_file import save_current_page
except ImportError:
    from single_file import save_current_page

import_module("setuptools")  # Provides distutils compatibility on Python 3.12+.

import undetected_chromedriver as uc


class _UCWarningFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "could not detect version_main" not in record.getMessage()


logging.getLogger("uc").addFilter(_UCWarningFilter())


class _QuietChrome(uc.Chrome):
    def __init__(self, *args, **kwargs) -> None:
        self._closed = False
        super().__init__(*args, **kwargs)

    def quit(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            super().quit()
        except Exception:
            pass

    def __del__(self) -> None:
        try:
            if not getattr(self, "_closed", False):
                self.quit()
        except Exception:
            pass


def _build_unwall_url(url: str) -> str:
    if re.match(r"^https?://unwall\.app(?:/|$)", url, flags=re.IGNORECASE):
        return url.split("?", 1)[0].split("#", 1)[0]

    source_url = re.sub(r"^https?://", "", url, count=1, flags=re.IGNORECASE)
    source_url = source_url.split("?", 1)[0].split("#", 1)[0]
    return f"https://unwall.app/{source_url}"


def _find_chrome_executable() -> str | None:
    env_chrome = os.environ.get("CHROME_EXECUTABLE")
    if env_chrome and Path(env_chrome).is_file():
        return env_chrome

    candidates: list[str | None] = [
        uc.find_chrome_executable(),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    if os.name == "nt":
        for env_var, relative_path in (
            ("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
            ("ProgramFiles(x86)", "Google/Chrome/Application/chrome.exe"),
            ("LocalAppData", "Google/Chrome/Application/chrome.exe"),
        ):
            base = os.environ.get(env_var)
            if base:
                candidates.append(str(Path(base) / relative_path))
        candidates.extend([
            str(Path.home() / "scoop/apps/googlechrome/current/chrome.exe"),
            str(Path.home() / "scoop/apps/chrome/current/chrome.exe"),
            str(Path.home() / "scoop/apps/chromium/current/chrome.exe"),
        ])
    candidates.extend([shutil.which("chrome"), shutil.which("chrome.exe")])
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _selenium_manager_driver_path(chrome_executable: str, offline: bool) -> str | None:
    from selenium.webdriver.common.selenium_manager import SeleniumManager

    args = [
        "--browser", "chrome",
        "--browser-path", chrome_executable,
        "--avoid-browser-download",
        "--avoid-stats",
        "--timeout", "60",
        "--log-level", "error",
    ]
    if offline:
        args.append("--offline")
    try:
        result = SeleniumManager().binary_paths(args)
    except Exception:
        return None
    driver_path = result.get("driver_path")
    if isinstance(driver_path, str) and Path(driver_path).is_file():
        return driver_path
    return None


@lru_cache(maxsize=None)
def _resolve_chromedriver(chrome_executable: str) -> str | None:
    env_driver = os.environ.get("CHROMEDRIVER_PATH")
    if env_driver and Path(env_driver).is_file():
        return env_driver
    driver_path = _selenium_manager_driver_path(chrome_executable, offline=True)
    if driver_path:
        return driver_path
    return _selenium_manager_driver_path(chrome_executable, offline=False)


def _version_main_from_driver_path(driver_path: str | None) -> int | None:
    if not driver_path:
        return None
    match = re.search(r"(?<!\d)(\d+)\.\d+\.\d+\.\d+", driver_path)
    return int(match.group(1)) if match else None


def _apply_normal_user_agent(driver) -> None:
    user_agent = driver.execute_script("return navigator.userAgent")
    if not isinstance(user_agent, str):
        return
    normalized = user_agent.replace("HeadlessChrome", "Chrome").replace(
        "HeadlessChromium", "Chrome"
    )
    if normalized == user_agent:
        return
    driver.execute_cdp_cmd(
        "Network.setUserAgentOverride",
        {"userAgent": normalized},
    )


def create_driver(headless: bool = True) -> _QuietChrome:
    chrome_executable = _find_chrome_executable()
    if chrome_executable is None:
        raise FileNotFoundError(
            "Install Google Chrome or Chromium before running this script."
        )

    driver_executable = _resolve_chromedriver(chrome_executable)
    options = uc.ChromeOptions()
    options.add_argument("--disable-dev-shm-usage")
    if headless:
        options.add_argument("--disable-gpu")
    driver = _QuietChrome(
        options=options,
        headless=headless,
        no_sandbox=True,
        browser_executable_path=chrome_executable,
        driver_executable_path=driver_executable,
        version_main=_version_main_from_driver_path(driver_executable),
    )
    if headless:
        _apply_normal_user_agent(driver)
    return driver


_ARTICLE_STATE_SCRIPT = """
const iframe = document.querySelector("iframe[title='Article content'], iframe[srcdoc], iframe");
const bodyText = (document.body && document.body.innerText) || "";
if (!iframe) {
    if (/Couldn.t open this page|isn.t available in UnWall yet/i.test(bodyText)) {
        return {
            status: "unavailable",
            title: document.title,
            text: bodyText.trim().slice(0, 160),
        };
    }
    return { status: "waiting", reason: "article frame not found" };
}
let doc;
try {
    doc = iframe.contentDocument;
} catch (error) {
    return { status: "waiting", reason: "article frame not accessible" };
}
if (!doc) {
    return { status: "waiting", reason: "article frame document not ready" };
}
const text = (doc.body && doc.body.innerText) || "";
const heading = doc.querySelector("h1");
if (doc.readyState === "complete" && (heading || text.trim().length > 500)) {
    return {
        status: "ready",
        title: doc.title || (heading && heading.textContent) || "",
        textLength: text.trim().length,
    };
}
return { status: "waiting", reason: `article frame ${doc.readyState || "loading"}` };
"""

_WAIT_FOR_DOCUMENT_SCRIPT = """
const timeout = arguments[0];
const done = arguments[arguments.length - 1];
const started = Date.now();
const deadline = started + timeout;
const stableMs = 1000;
let lastLinks = -1;
let lastTextLength = -1;
let stableSince = 0;
const check = () => {
    const now = Date.now();
    const ready = document.readyState === "complete";
    const textLength = (document.body && document.body.innerText || "").trim().length;
    const links = document.querySelectorAll("a[href]").length;
    if (ready && (links !== lastLinks || textLength !== lastTextLength)) {
        lastLinks = links;
        lastTextLength = textLength;
        stableSince = now;
    }
    const stable = ready && stableSince > 0 && now - stableSince >= stableMs;
    if (stable || now >= deadline) {
        done({
            ready: stable,
            waitedMs: now - started,
            textLength: textLength,
            links: links,
        });
        return;
    }
    setTimeout(check, 100);
};
check();
"""


def _wait_for_article_page(driver, timeout: float = 30.0) -> dict[str, object]:
    deadline = monotonic() + timeout
    state: dict[str, object] = {}
    while True:
        state = driver.execute_script(_ARTICLE_STATE_SCRIPT) or {}
        status = state.get("status")
        if status == "ready":
            return state
        if status == "unavailable":
            raise RuntimeError(
                "UnWall reports this page isn't available yet: "
                f"{state.get('text', '')}"
            )
        if monotonic() >= deadline:
            raise TimeoutError(
                "Timed out waiting for the UnWall article page: "
                f"{state.get('reason', 'unknown state')}"
            )
        sleep(0.25)


def fetch_story_html(url: str, headless: bool = True) -> str:
    print(
        f"    Launching Chrome ({'headless' if headless else 'headed'})...",
        flush=True,
    )
    driver = create_driver(headless=headless)
    try:
        unwall_url = _build_unwall_url(url)
        print(f"    Opening {unwall_url}", flush=True)
        started = monotonic()
        driver.get(unwall_url)
        state = _wait_for_article_page(driver)
        elapsed = monotonic() - started
        print(
            f"    Article page loaded in {elapsed:.2f}s "
            f"(title: {state.get('title', '')})",
            flush=True,
        )
        return driver.page_source
    finally:
        driver.quit()


def fetch_html(url: str, headless: bool = True) -> str:
    print(
        f"    Launching Chrome ({'headless' if headless else 'headed'})...",
        flush=True,
    )
    driver = create_driver(headless=headless)
    try:
        print(f"    Opening {url}", flush=True)
        started = monotonic()
        driver.get(url)
        driver.set_script_timeout(35)
        state = driver.execute_async_script(_WAIT_FOR_DOCUMENT_SCRIPT, 30000) or {}
        elapsed = monotonic() - started
        status = "fully loaded" if state.get("ready") else "loaded with timeout"
        print(
            f"    Page {status} in {elapsed:.2f}s "
            f"({state.get('links', 0)} links, {state.get('textLength', 0)} chars)",
            flush=True,
        )
        return driver.page_source
    finally:
        driver.quit()


def _find_article_frame(driver, timeout: float = 5.0):
    deadline = monotonic() + timeout
    while True:
        frames = driver.find_elements("css selector", "iframe[srcdoc]")
        if not frames:
            frames = driver.find_elements(
                "css selector", 'iframe[title="Article content"]'
            )
        if not frames:
            frames = driver.find_elements("tag name", "iframe")
        if frames:
            return frames[0]
        if monotonic() >= deadline:
            return None
        sleep(0.25)


def fetch_unwall_frame_html(url: str, headless: bool = True) -> str:
    """Load a page through Unwall and return the rendered reader frame HTML."""
    print(
        f"    Launching Chrome ({'headless' if headless else 'headed'})...",
        flush=True,
    )
    driver = create_driver(headless=headless)
    try:
        unwall_url = _build_unwall_url(url)
        print(f"    Opening {unwall_url}", flush=True)
        started = monotonic()
        driver.get(unwall_url)
        state = _wait_for_article_page(driver)
        elapsed = monotonic() - started
        print(
            f"    Page rendered in {elapsed:.2f}s "
            f"(title: {state.get('title', '')})",
            flush=True,
        )
        frame = _find_article_frame(driver)
        if frame is None:
            raise RuntimeError("Could not find the UnWall article frame")
        driver.switch_to.frame(frame)
        html = driver.execute_script(
            "return document.documentElement "
            "? document.documentElement.outerHTML : ''"
        )
        if not isinstance(html, str) or not html:
            raise RuntimeError("Could not read the UnWall article frame")
        return html
    finally:
        driver.quit()


def fetch_story_single_file(url: str, headless: bool = True) -> str:
    print(
        f"    Launching Chrome ({'headless' if headless else 'headed'})...",
        flush=True,
    )
    driver = create_driver(headless=headless)
    try:
        unwall_url = _build_unwall_url(url)
        print(f"    Opening {unwall_url}", flush=True)
        started = monotonic()
        driver.get(unwall_url)
        state = _wait_for_article_page(driver)
        elapsed = monotonic() - started
        print(
            f"    Article page loaded in {elapsed:.2f}s "
            f"(title: {state.get('title', '')})",
            flush=True,
        )
        frame = _find_article_frame(driver)
        if frame is None:
            raise RuntimeError("Could not find the UnWall article frame")
        driver.switch_to.frame(frame)
        print("    Article frame ready; capturing page", flush=True)
        return save_current_page(driver)
    finally:
        driver.quit()


if __name__ == "__main__":
    sample_url = (
        "https://www.nytimes.com/2026/12/22/movies/clint-eastwood-dead.html"
    )
    html = fetch_story_html(sample_url)
    print(html)
    with open("output.html", "w", encoding="utf-8") as f:
        f.write(html)