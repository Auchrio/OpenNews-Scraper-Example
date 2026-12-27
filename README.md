# OpenNews-Scraper-Example

## How it works (NYT Example)
This script is designed to be run daily, at a set time, it scrapes all stories from https://www.nytimes.com/section/todayspaper and saves them in an Auchrio/OpenNews compatible source format.

Each story is saved as a single self-contained HTML file with stylesheets, fonts, and images embedded, using the [SingleFile](https://github.com/gildas-lormeau/SingleFile) library (`vendor/singlefile`).

## Run the example fetcher and processor

The fetcher uses `undetected-chromedriver` to retrieve the sample New York Times article through Unwall and saves the raw page source to `output.html`. Run the processor afterward to save the decoded reader page as a single-file HTML archive in `output_single_file.html`.
Google Chrome or Chromium must be installed to run the fetcher.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m utils.url_fetch
.\.venv\Scripts\python.exe -m utils.single_file
```

## Extract dated New York Times links

Run `utils.link_processing` to extract URLs matching either `https://www.nytimes.com/YYYY/MM/DD/...` or `https://unwall.app/www.nytimes.com/YYYY/MM/DD/...` from `output.html` and save them to `story_links.txt`, one per line. It removes duplicates by article path, ignoring URL query strings and the Unwall prefix. The bundled fetcher currently retrieves a single article, so link extraction requires an input page containing dated article links. The fetcher and link processor are also available under the `utils` package.

```powershell
.\.venv\Scripts\python.exe -m utils.link_processing
```

## Run the multi-story pipeline

Run `main.py` as the single daily command. It:

1. Loads the existing `output/manifest.json` if present, so stories from previous runs are kept.
2. Fetches the today's-paper page, saves extracted links to `links.temp.txt`, and fetches each linked story through Unwall in headless Chrome.
3. Saves a numbered single-file HTML copy in `output.temp` (`story_001.html`, `story_002.html`, and so on).
4. Extracts title, byline, preview, publication date, and the first embedded image from each story, and adds new stories to `output/stories` and `output/images`.
5. Updates `output/manifest.json` after each new story, using atomic file writes.

Duplicate stories are skipped. Each story's original URL is stored in the manifest as `sourceUrl`, and stories are matched by normalized source URL and by title/date. New story IDs are deterministic UUIDs derived from the normalized source URL, so rerunning the script does not add the same story or files again. Fetch failures are logged and do not stop the remaining stories.

The `output` directory can be hosted directly as the OpenNews source.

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
