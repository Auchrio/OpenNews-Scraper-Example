from importlib import import_module
import re
import shutil
from time import sleep

import_module("setuptools")  # Provides distutils compatibility on Python 3.12+.

import undetected_chromedriver as uc


def _build_unwall_url(url: str, reader_mode: bool) -> str:
    if re.match(r"^https?://unwall\.app(?:/|$)", url, flags=re.IGNORECASE):
        return url

    source_url = re.sub(r"^https?://", "", url, count=1, flags=re.IGNORECASE)
    source_url = source_url.split("?", 1)[0]
    unwall_url = f"https://unwall.app/{source_url}"
    if reader_mode:
        return f"{unwall_url}?reader=1"
    return unwall_url


def fetch_story_html(url: str) -> str:
    chrome_executable = shutil.which("chrome") or uc.find_chrome_executable()
    if chrome_executable is None:
        raise FileNotFoundError(
            "Install Google Chrome or Chromium before running this script."
        )

    driver = uc.Chrome(headless=False, browser_executable_path=chrome_executable)
    try:
        driver.get(_build_unwall_url(url, reader_mode=True))
        sleep(10)
        return driver.page_source
    finally:
        driver.quit()


def fetch_html(url: str) -> str:
    chrome_executable = shutil.which("chrome") or uc.find_chrome_executable()
    if chrome_executable is None:
        raise FileNotFoundError(
            "Install Google Chrome or Chromium before running this script."
        )

    driver = uc.Chrome(headless=False, browser_executable_path=chrome_executable)
    try:
        driver.get(url)
        sleep(10)
        return driver.page_source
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