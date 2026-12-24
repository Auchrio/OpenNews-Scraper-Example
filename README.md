# OpenNews-Scraper-Example

## How it works (NYT Example)
This script is designed to be run daily, at a set time, it scrapes all stories from https://www.nytimes.com/section/todayspaper and outputs the stories in a Auchrio/OpenNews compatible format.

## Run the example fetcher and processor

The fetcher uses `undetected-chromedriver` to retrieve the sample New York Times article through Unwall and saves the page source to `output.html`. Run the processor afterward to extract the story and images into `output_cleaned.md`.
Google Chrome or Chromium must be installed to run the fetcher.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe test.py
.\.venv\Scripts\python.exe processing.py
```

## Extract dated New York Times links

Run `utils.link_processing` to extract URLs matching either `https://www.nytimes.com/YYYY/MM/DD/...` or `https://unwall.app/www.nytimes.com/YYYY/MM/DD/...` from `output.html` and save them to `story_links.txt`, one per line. It removes duplicates by article path, ignoring URL query strings and the Unwall prefix. The bundled fetcher currently retrieves a single article, so link extraction requires an input page containing dated article links. The fetcher and story processor are also available under the `utils` package.

```powershell
.\.venv\Scripts\python.exe -m utils.link_processing
```

## Run the multi-story pipeline

Run `main.py` to fetch the configured today's-paper page, save extracted links to `links.temp.txt`, then fetch and convert each linked story to a numbered Markdown file in `output.temp`. The link processor only accepts dated New York Times URLs, so the configured page must contain matching links for story files to be produced.

```powershell
.\.venv\Scripts\python.exe main.py
```

## Build an OpenNews source

Run the source processor after the stories have been saved in `output.temp`. It writes `output.final/manifest.json` and copies each story to a randomly named Markdown file under `output.final/stories`. Metadata repeated in the story header—title, byline, publication date, preview, and thumbnail image—is removed from the copied story body.

```powershell
.\.venv\Scripts\python.exe -m utils.source_processing
```
