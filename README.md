# UniSync

UniSync is a Flask and MySQL student information platform. Administrators configure real public web sources. A Python maintenance process fetches permitted pages, extracts page text with BeautifulSoup, turns clearly structured public notice cards into evidence-backed proposals without AI credits, and uses an explicitly configured OpenAI-compatible LLM only for unstructured extraction and optional review. Human approval is required before anything is published. The application starts with no sources and no student records.

## Architecture

HTML/CSS/vanilla JS use Flask routes and JSON APIs. Flask-SQLAlchemy persists admins, sources, published records, proposals, scan runs, and review events in MySQL. Requests and BeautifulSoup perform extraction; the Discovery and Review agents use the shared real LLM client. APScheduler runs separately from the Flask process. A scan failure is persisted as a failed run and never becomes a fabricated record.

## Requirements and setup

Use Python 3.11 or newer and a running MySQL 8 compatible server. From PowerShell in this directory:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env`. Set `DATABASE_URL` to a MySQL SQLAlchemy URL, for example `mysql+pymysql://unisync_user:your_password@127.0.0.1:3306/unisync?charset=utf8mb4` (create the database and a least-privilege database user in MySQL first). Set a random `SECRET_KEY`, e.g. generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Provide your actual provider-issued `LLM_API_KEY`, `LLM_MODEL`, and `LLM_BASE_URL`. The base URL is the OpenAI-compatible API root, normally ending `/v1`. Leave credential fields empty until you have genuine credentials; extraction will fail visibly while unconfigured. For HTTPS deployment set `ADMIN_SESSION_COOKIE_SECURE=true`.

## Initialize and create the administrator

```powershell
flask --app run.py init-db
flask --app run.py create-admin
```

The table initialization creates an empty data store. Admin creation prompts for a username and password (at least 12 characters); it does not seed a default account. If you already created the database before a UniSync update, preserve your data and add new fields with:

```powershell
flask --app run.py upgrade-db
```

## Run the application

In one PowerShell window:

```powershell
flask --app run.py run
```

Open `http://127.0.0.1:5000`. Sign in at `/admin/login`, configure one or more genuine public URLs, and use Test or Scan. The Test action makes a real HTTP request and reports its result. Clearly structured notice-card pages can be scanned without an LLM. Other page types need a functioning MySQL database and, for AI extraction, an LLM API. Review proposals at `/admin/proposals`; accept, reject, or flag them. Only accepted proposals are visible in public listings.

In a second window, run the independent scheduler:

```powershell
python -m app.scheduler.scheduler
```

`CHECK_INTERVAL_MINUTES` controls the interval (minimum 5); `TIMEZONE` defaults to `Asia/Kolkata`. The scheduler checks configured enabled sources and writes run history. Manual maintenance is available from the admin overview. Starting this process is required for recurring checks; Flask does not start background schedulers.

## Vercel deployment

Vercel uses `run:app` as the Flask entrypoint, declared in `pyproject.toml`. Add `DATABASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL`, `SECRET_KEY`, `CHECK_INTERVAL_MINUTES`, and `TIMEZONE` as encrypted Vercel environment variables before deploying. Do not upload `.env`.

Vercel serverless functions do not run UniSync's persistent APScheduler process. Use Vercel Cron or another external scheduler to call a protected maintenance trigger if recurring production scans are required. Manual scans remain available through the administrator dashboard. Your MySQL database must be hosted on a publicly reachable managed service; a local `127.0.0.1` MySQL server cannot be reached by Vercel.

## Sources and extraction

Add the actual source URL through the admin UI; UniSync has no invented/preloaded URLs. URLs must resolve to public IP addresses. Robots rules are checked when available; requests have timeouts; every redirect destination is revalidated and redirects to private addresses are blocked. Pages that require login, CAPTCHA bypass, paywalls, or client-side rendering are unsupported and recorded as failed. Optional CSS selectors can target a relevant page section. The fetcher collects the configured page and follows at most three keyword-relevant same-domain links per scan, with robots and URL checks on each page. It does not crawl unrelated domains. The extraction agent works from actual configured page text, caps each LLM request at 15,000 characters, and requires exact evidence quotes. Missing facts remain null.

Each successful scan stores a SHA-256 hash of cleaned page text. If a source is unchanged from its last successful scan, UniSync records a successful zero-proposal scan and skips LLM work. Structured notice-card pages also bypass AI review and show **Human review required**, keeping the human-in-the-loop workflow while avoiding one AI call per notice.

## Optional Telegram notifications

Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_STUDENT_CHAT_ID`, `TELEGRAM_ADMIN_CHAT_ID`, and a long random `TELEGRAM_WEBHOOK_SECRET` in `.env` to enable Telegram. UniSync sends student alerts only after an administrator accepts a proposal and sends administrator alerts when a scan creates proposals. If these values are absent, Telegram is silently disabled. The webhook supports `/latest`, `/internships`, `/scholarships`, `/notices`, and `/search <keyword>` against approved records.

## API

- `GET /api/records?q=keyword&category=notice&sort=newest&page=1`
- `GET /api/records/<id>` (approved/current only)
- `GET /api/categories`
- `POST /api/admin/discover-sources` (administrator only; JSON body: `{ "query": "..." }`)
- `POST /api/admin/telegram/test` (administrator only)
- `POST /api/telegram/webhook` (Telegram webhook using `X-Telegram-Bot-Api-Secret-Token`)

Search, categories, sorting, pagination, detail views, and counts are database-backed. No local JavaScript record fixtures are used.

## Tests

```powershell
pytest -q
```

Tests use isolated in-memory SQLite only in the test process where possible; it is not an application or production storage option. Live MySQL, source site access, and LLM credentials are external integrations and require separate configured verification.

## Troubleshooting

- **Database configuration missing/unavailable:** verify `DATABASE_URL`, MySQL service, schema/database existence, and credentials; run `flask --app run.py init-db` after configuration.
- **LLM not configured/authentication/rate limit:** structured notice-card sources still create proposals without AI. For unstructured sources, set a valid provider key/model/base URL or retry later; UniSync never fabricates AI results.
- **Source failed:** inspect Scan history for the HTTP, robots, connectivity, or parsing error. A successful fetch with zero relevant records is different from a failed fetch.
- **Scheduler not running:** start `python -m app.scheduler.scheduler` as a separate long-running process.
- **Can't sign in:** create an account with `flask --app run.py create-admin`; no default credentials exist.

## Current limits

The source parser handles ordinary accessible HTML; JavaScript-rendered pages may not expose their content. Automated page crawling is deliberately bounded to the configured URL and same-domain link discovery; linked detail-page fetching and selector-specific per-record parsing are not yet implemented. Source maintenance proposes adds and supported updates; archival detection is limited to explicit deadline expiry. Human review is mandatory, including when the Review Agent is unavailable (the proposal is flagged).
