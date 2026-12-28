# OpenNews-Scraper-Example

## How it works
This script is designed to be run daily, at a set time. It scrapes stories from several financial and political news sites and saves them as separate [OpenNews](https://github.com/Auchrio/OpenNews) sources, plus a central source that recommends all of them:

| Source slug | Site | Listing page(s) |
| --- | --- | --- |
| `nyt` | The New York Times | https://www.nytimes.com/section/todayspaper |
| `wsj` | The Wall Street Journal | https://www.wsj.com/print-edition/today |
| `ft` | Financial Times | https://www.ft.com/us and https://www.ft.com/world |
| `bloomberg` | Bloomberg | https://www.bloomberg.com/ai, https://www.bloomberg.com/finance, and https://www.bloomberg.com/politics |

Every linked story is fetched through the Unwall proxy in headless Chrome and saved as a single self-contained HTML file with stylesheets, fonts, and images embedded, using the [SingleFile](https://github.com/gildas-lormeau/SingleFile) library (`vendor/singlefile`).

The output follows the current OpenNews source format described in [how-to-create-a-source.md](./how-to-create-a-source.md): every story entry includes its `preview`, `publishedAt`, `thumbnail`, and `sourceUrl`, the newest stories are listed first, and older stories are split into lazily loaded archive chunks so the feed can render cards without fetching story files or the full history.

## Run the example fetcher and processor

The fetcher uses `undetected-chromedriver` to retrieve the sample New York Times article through Unwall and saves the raw page source to `output.html`. Run the processor afterward to save the decoded reader page as a single-file HTML archive in `output_single_file.html`.
Google Chrome or Chromium must be installed to run the fetcher.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m utils.url_fetch
.\.venv\Scripts\python.exe -m utils.single_file
```

## Extract story links

Run `utils.link_processing` to extract New York Times article links matching `https://www.nytimes.com/YYYY/MM/DD/...` or `https://unwall.app/www.nytimes.com/YYYY/MM/DD/...` from `output.html` and save them to `story_links.txt`, one per line. It removes duplicates by article path, ignoring URL query strings and the Unwall prefix. The module also provides source-specific extractors used by `main.py`:

- `extract_wsj_urls` matches WSJ article paths ending in an 8-character article ID (including `/www.wsj.com/...` links inside an Unwall reader frame).
- `extract_ft_urls` matches FT `/content/<uuid>` links.
- `extract_bloomberg_urls` matches Bloomberg `/news/articles/...`, `/news/features/...`, and `/opinion/articles/...` links.
- `extract_source_urls(source, html)` dispatches using the `nyt`, `wsj`, `ft`, and `bloomberg` slugs.

The fetcher and link processor are also available under the `utils` package.

```powershell
.\.venv\Scripts\python.exe -m utils.link_processing
```

## Run the multi-source pipeline

Run `main.py` as the single daily command. For each configured source it:

1. Loads the existing `output/<source>/manifest.json` if present, so stories from previous runs are kept.
2. Fetches the source's listing page(s), extracts article links, saves them to `output.temp/links_<source>.txt`, and fetches each linked story through Unwall in headless Chrome. The WSJ print-edition page is loaded through Unwall because the site blocks direct requests; if another listing page returns no links, the scraper retries that page through Unwall.
3. Saves a numbered single-file HTML copy in `output.temp/<source>/` (`story_001.html`, `story_002.html`, and so on).
4. Extracts title, byline, preview, publication date, and the first image (or `og:image` fallback) from each story, and adds new stories to `output/<source>/stories` and `output/<source>/images`. Stylesheet/script text is ignored and byline author links are used when available.
5. Keeps the newest 60 stories in `output/<source>/manifest.json` (newest first) and moves older stories into yearly archive files under `output/<source>/archive` (for example `archive/2026.json`, `archive/2025.json`), referenced from the manifest's `archives` array in newest-to-oldest order. Archive entries use paths relative to the archive file (`../stories/...`, `../images/...`) and keep their `preview` and `publishedAt`.
6. Updates the manifest and archive files after each new story, using atomic file writes.

After processing all sources, it writes the central `output/manifest.json`, whose `source.recommendedSources` lists `./<source>/manifest.json` for every available source, so a reader who adds the central manifest URL is offered each news site as a recommended source.

Duplicate stories are skipped per source, including stories already moved into archive files. Each story's original URL is stored in the manifest as `sourceUrl`, and stories are matched by normalized source URL and by title/date. New story IDs are deterministic UUIDs derived from the normalized source URL, so rerunning the script does not add the same story or files again. Fetch failures are logged and do not stop the remaining stories or sources.

The `output` directory can be hosted directly. Add `https://<your-host>/manifest.json` in OpenNews to get the bundle source, then add the recommended sources from its source page. If an older single-source `output/manifest.json` from the previous layout is found, its stories, images, and archives are migrated into `output/nyt` automatically.

```powershell
.\.venv\Scripts\python.exe main.py
```

## Docker

The Docker image includes Python 3.12, Debian Chromium, its matching ChromeDriver, fonts, and cron, so the Linux host does not need Chrome or Python installed.

Build and run one scrape:

```sh
docker build -t opennews-scraper .
docker run --rm -v "$PWD/output:/app/output" opennews-scraper
```

### Run on a schedule

`docker-compose.yml` runs the container continuously and executes `main.py` on a cron schedule. By default it runs daily at 06:00 UTC and persists `output` on the host. The intermediate `output.temp` directory stays inside the container.

```sh
docker compose up -d --build
docker compose logs -f
```

Configure the schedule and timezone through environment variables:

```sh
SCRAPE_SCHEDULE="0 5 * * *" TZ="Europe/London" docker compose up -d --build
```

`SCRAPE_SCHEDULE` accepts a standard cron expression or a special string such as `@daily`. To run once immediately with Compose:

```sh
SCRAPE_SCHEDULE="" docker compose run --rm scraper
```

For an external scheduler, invoke a one-shot container from host cron instead:

```cron
0 6 * * * cd /opt/opennews-scraper && docker compose run --rm -e SCRAPE_SCHEDULE= scraper >> /var/log/opennews-scraper.log 2>&1
```

Host the persistent `output` directory with your HTTP server as the OpenNews source.

### One-command server setup (scraper + hosting)

On a Linux server with Docker and git installed, `setup-opennews.sh` sets up both this scraper and the [OpenNews-Toolkit](https://github.com/Auchrio/OpenNews-Toolkit) host in `~/OpenNews`:

```sh
bash setup-opennews.sh
```

It clones (or updates) both repositories, picks a random unused 5-digit port for `onkit serve`, generates a passphrase for proxy mode (plaintext on disk, encrypted responses including the manifest), writes `docker-compose.yml` and `.env`, runs one scrape so `manifest.json` exists, and starts both containers. The scraper then runs daily at 06:00 UTC. Re-running the script keeps the chosen port, passphrase, and scraped stories; override the target directory with `OPENNEW_HOME=/some/dir`.
