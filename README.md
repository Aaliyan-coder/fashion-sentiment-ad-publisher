# PK Fashion Sentiment

Collects YouTube comments about Pakistani clothing brands, links each video to a
specific product (and its PKR price), scores every comment's sentiment with a
multilingual transformer (English, Urdu, Roman Urdu), and shows it all on a
website: pick a brand, pick an item, see comment count, sentiment breakdown,
trend, aspects, top comments, source videos and a searchable comment table.

```
YouTube Data API v3 ──► collector ──┐                     ┌──► FastAPI ──► Next.js website
brand websites ───────► catalog ────┼──► PostgreSQL ──────┤      (reads summary views only)
                        matcher ────┤   (raw tables +     └──► CSV / Parquet export
                        sentiment ──┘    materialized views)
            worker container runs all of this on a daily schedule
```

| Folder | What's inside |
|---|---|
| `db/schema.sql` | **Stage 1** All tables, indexes, materialized views, dataset view |
| `backend/app/youtube/` | **Stage 2** API client (retries/backoff, key rotation), quota tracker, resumable collector |
| `backend/app/catalog/` | **Stage 3** Polite catalog scraper, robots.txt parser, price regex, fuzzy product matcher |
| `backend/app/nlp/` | **Stage 4** Cleaning, spam, language detection, transformer model, pipeline, evaluation and fine-tuning |
| `backend/app/api/` | **Stage 5** FastAPI backend |
| `backend/app/publisher/`, `frontend/app/publish/` | Ad publisher: upload ad videos from your computer to YouTube (see below) |
| `frontend/` | **Stage 6** Next.js + Tailwind + Recharts website |
| `docker-compose.yml`, `*/Dockerfile` | **Stage 7** Postgres, backend, worker, frontend |
| `config/brands.yaml` | Brands to track: **add new brands here** |
| `config/categories.yaml`, `config/aspects.yaml` | Category and aspect keyword rules (English, Roman Urdu, Urdu) |
| `backend/app/cli.py` | Every command (`python -m app.cli --help`) |
| `backend/tests/` | Unit tests (`python -m pytest -q`) |

---

## 1. Get YouTube API keys (free, about 5 minutes)

1. Go to <https://console.cloud.google.com/> and sign in with a Google account.
2. Top bar → project picker → **New project** (e.g. `pk-sentiment-1`) → **Create**.
3. Menu → **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.
4. **APIs & Services → Credentials → Create credentials → API key**. Copy the key.
5. Recommended: **Edit API key → API restrictions → Restrict key → YouTube Data API v3**.

Each **project** gets 10,000 quota units per day. Keys from the same project share
that quota, so for more quota create keys in *different* projects and list them all,
comma-separated. The collector rotates between them automatically.

## 2. Configure

In PowerShell, in the project folder:

```powershell
Copy-Item .env.example .env
notepad .env        # put your key(s) in YOUTUBE_API_KEYS=key1,key2
```

Also set `CATALOG_USER_AGENT` to include a real contact email (websites see this).

## 3a. Run everything with Docker (recommended)

Install **Docker Desktop for Windows** and start it. Then:

```powershell
docker compose up -d --build        # first build downloads ~2 GB (torch); takes several minutes
```

- Website: <http://localhost:3000>
- API docs: <http://localhost:8000/docs>

**First, the small sample run** (1 brand, 5 videos, about 100–130 quota units). It proves the whole
chain works: catalog → search → comments → matching → sentiment → summaries → CSV.

```powershell
docker compose exec worker python -m app.cli sample-run --brand sapphire --videos 5
docker compose cp worker:/srv/exports ./exports      # copy the CSV to Windows
```

The first sentiment run downloads the model (~1.1 GB) into the `models` volume.

**Then let it grow.** The `worker` container runs the full pipeline every day at 14:00 PKT,
just after YouTube's quota resets at midnight US-Pacific. It also scores new comments every
3 hours and refreshes product catalogs weekly. To run a full cycle right now:

```powershell
docker compose exec worker python -m app.cli daily
```

Docker uses named volumes, not folders on your disk, so it works even when Windows
file sharing is restricted (paths with `'` such as `C:\Users\Aaliyan's` can trip it).
**After editing `config/*.yaml`, run `docker compose up -d --build`** so the change is
baked into the images.

## 3b. Or run it natively on Windows (for development)

Needs Python 3.12, Node.js 20+, and Docker Desktop (for Postgres only).

```powershell
docker compose up -d postgres

cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt -r requirements-ml.txt
python -m app.cli init-db
python -m app.cli sample-run --brand sapphire --videos 5
uvicorn app.api.main:app --port 8000   # keep this window open
```

New PowerShell window:

```powershell
cd frontend
npm install
npm run dev                            # http://localhost:3000
```

### Try the website before you have an API key

```powershell
python -m app.cli seed-demo     # synthetic data, every name starts with "DEMO"
python -m app.cli purge-demo    # removes all of it
```

---

## Commands

Run from `backend/` (natively) or prefix with `docker compose exec worker`.

| Command | What it does |
|---|---|
| `init-db` | Create/upgrade schema (idempotent) and sync brands |
| `sample-run --brand X --videos 5` | Small end-to-end proof run |
| `daily` | Full pipeline: catalog (if due) → collect → match → sentiment → refresh |
| `collect [--brand X] [--comments-only] [--max-videos N]` | YouTube discovery + comments (resumable) |
| `catalog [--brand X] [--max-products N] [--force]` | Scrape product catalogs from brand websites |
| `catalog-import file.csv` | Load products from CSV (see `config/catalog_import_example.csv`) |
| `match [--rematch-all]` | Link videos/comments to products or "General / category" |
| `sentiment [--limit N] [--rescore]` | Score unscored comments (`--rescore` = everything again) |
| `refresh` | Refresh the summary views the website reads |
| `export --format csv\|parquet [--brand X]` | Dataset, one row per comment |
| `quota` | Today's quota use per key |
| `status` | Row counts, progress, recent runs |
| `label`, `label-export`, `label-import`, `evaluate`, `finetune` | Evaluation workflow (below) |

---

## How it works

### Collection and quota (`backend/app/youtube/`)
- **Official API only.** `channels.list` (resolve the brand's handle, 1 unit), `playlistItems.list`
  (official uploads, 1 unit per 50 videos), `search.list` for hauls/reviews/unboxings (100 units),
  `videos.list` (stats, 1 unit per 50), `commentThreads.list` + `comments.list` (100 per page,
  1 unit, follows `nextPageToken` to the end).
- **Quota tracker**: usage per key per Pacific day lives in `api_quota_usage` and is recorded
  *before* each call, since failed calls cost quota too. The tracker picks the key with the most
  quota left. A `quotaExceeded` response switches keys, and invalid keys are skipped.
  `YOUTUBE_DISCOVERY_SHARE` (default 50%) caps quota spent on expensive searches; the rest goes to
  comments (1 unit = up to 100 comments).
- **Resume**: each search query, uploads playlist and video has a row in `collection_progress`
  holding its next page token. Every page is committed together with its checkpoint, so a stop
  (quota, Ctrl+C, crash) resumes from the last saved page.
- **Retries**: exponential backoff with jitter for 429/5xx/rate-limit errors and network failures.
- **Dedup**: comments are upserted by `comment_id`. Edited comments are re-scored.
- **Growth**: finished videos are re-checked (every 2 days if under 30 days old, else every 30),
  newest-first, stopping at the first page with nothing new. Searches re-run weekly for videos
  published since the last run.

Rough capacity: one key gives 10,000 units a day. With half spent on comments, that is
about 5,000 pages ≈ up to 500k comments a day, though most videos have far fewer.
Each extra key (from another Cloud project) adds the same again.

### Prices and catalogs (`backend/app/catalog/`)
- Strategies: Shopify `/products.json` feed, or sitemap → product page → schema.org JSON-LD →
  GA4 ecommerce dataLayer → OpenGraph price tags.
- Polite: robots.txt checked for every URL (its own parser, which supports `*` and `$` wildcards),
  Crawl-delay honoured, at least 2 s between requests per host, responses cached for 20 h, and
  any host that answers 429 is backed off and then left alone for the run.
- Prices are also extracted from video titles and descriptions ("Rs 4,990", "PKR 5k", "5,500 PKR",
  "3.5k rupees", "price: 2500", "4990/-") and used when no catalog product matches.

**Catalog results from testing on 2026-11-01** (websites change, so re-check):

| Brand | Result |
|---|---|
| Sapphire | ✅ works (sitemap + GA4 data: name, price, SKU, category) |
| Khaadi | ❌ product listings load by JavaScript and its sitemap has only collection pages, so no catalog. Use video-description prices or `catalog-import`. |
| Limelight, Maria B, Alkaram (Shopify) | ⚠️ the stores answer automated clients with HTTP 429. The scraper backs off and leaves them; use `catalog-import`. |
| J., Gul Ahmed, Bonanza, Nishat, Sana Safinaz | not tested; `auto` tries Shopify, then sitemap |

When a store blocks automated access, the scraper respects that and does not disguise itself.
To add those catalogs, save the product list as CSV (columns in
`config/catalog_import_example.csv`) and run `catalog-import`.

### Item matching (`catalog/matcher.py`)
Each video's title, tags and description are compared with that brand's catalog using rapidfuzz:
- An exact product code or SKU (e.g. `LSM24-101`, with or without separators) gives confidence 0.97.
- Otherwise the score is 0.65 × coverage of the product name's *distinctive* words plus
  0.35 × title similarity. Distinctive means not generic words like lawn, suit, printed or colours.
  Typos are tolerated.
- A score ≥ `MATCH_THRESHOLD` (0.72) is a specific product.
- When 3+ products tie (e.g. a collection name shared by many suits), the result is "ambiguous"
  and goes to the category.
- Otherwise the item is **"General / <category>"**, with the category detected from
  title → tags → description.

`match_confidence` and `match_method` are stored on every video.

### Sentiment (`backend/app/nlp/`)
1. **Clean**: remove URLs, @mentions, timestamps and long character repeats. Emojis are kept and
   converted to words with the `emoji` library (❤️ → "red heart"). Spam (promo phrases, phone
   numbers, link-only) is flagged and excluded.
2. **Language**: Urdu script by Unicode range; English vs Roman Urdu by word lists (ambiguous words
   like *is, me, to* excluded). Result is `english | urdu | roman_urdu | mixed | unknown`
   (emoji only).
3. **Model**: `cardiffnlp/twitter-xlm-roberta-base-sentiment`, batched, sorted by length,
   GPU with fp16 if available, otherwise CPU. Only comments with `needs_scoring` are processed.
4. Stored: `label`, `score` (0 = very negative … 1 = very positive, = (p_pos − p_neg + 1) / 2),
   `confidence` and all three probabilities.
5. **Aspects**: keyword rules (`config/aspects.yaml`) for quality, price, delivery, design and
   size_fit, in English, Roman Urdu and Urdu.

`SENTIMENT_TEXT_MODE=raw` feeds the model the original emoji characters instead of words. The
twitter-trained model knows emojis, so compare both with `evaluate --text-mode raw`.

### Evaluation and fine-tuning

```powershell
python -m app.cli label --target 500      # terminal: 1=neg 2=neu 3=pos, s=skip, q=quit (saves as you go)
#   or: label-export → fill the "label" column in Excel → label-import data\to_label.csv
python -m app.cli evaluate                # accuracy + macro-F1 per language → reports/
python -m app.cli finetune                # only runs if Roman Urdu macro-F1 < 0.65 (or --force)
```

The sample is stratified by language. Labels get a fixed 80/20 train/test split. `finetune` trains
on the train split (Roman Urdu and mixed examples weighted ×2), keeps the best epoch on the test
split, prints before/after F1 per language and saves to `models/sentiment-finetuned`. To use it:
set `SENTIMENT_MODEL=../models/sentiment-finetuned` (Docker: `/srv/models/sentiment-finetuned`),
then run `sentiment --rescore` and `refresh`.

### Database (`db/schema.sql`)
- Tables: `brands`, `products`, `videos`, `comments`, `sentiment`, `collection_progress`, plus
  `api_quota_usage`, `run_log` and `labels`.
- `comments.brand_id` and `product_id` are denormalised, so item pages never join videos.
- Indexes on brand, product, video, sentiment label, published_at, language, likes, a GIN
  full-text index (`simple` config, which works for Urdu and Roman Urdu) and a partial index for
  unscored comments.
- **Materialized views**: `mv_item_summary`, `mv_brand_summary`, `mv_item_monthly`,
  `mv_brand_monthly`, `mv_item_aspects`, `mv_brand_aspects`. These are refreshed `CONCURRENTLY`
  after every pipeline run, so the website never counts raw rows.
- `v_comment_dataset` is the flat export: brand, item, item_category, price, price_source,
  video_*, comment_*, language, sentiment, sentiment_score, aspects, match_confidence.

### API (`backend/app/api/main.py`)
`/api/brands`, `/api/brands/{slug}/items`, `/api/brands/{slug}/categories`,
`/api/summary?brand=&product_id=`, `/api/top-comments`, `/api/videos`,
`/api/comments` (server-side pagination, filters for sentiment, language, aspect and date range,
full-text `search`, sort), `/api/compare?brands=a,b,c`.
Aggregates come from the views; responses are cached in memory (`API_CACHE_TTL`) and gzipped.
Comment counts with filters are capped at 10,000 ("10,000+") so deep filters stay fast.
Measured locally: 3–30 ms per request.

---

## Troubleshooting

- **"path is not shared from the host"**: fixed already, because the compose file uses no bind mounts.
- **Urdu shows as `???` in the terminal**: the CLI switches its output to UTF-8. Use Windows
  Terminal; CSV exports include a BOM so Excel shows Urdu correctly.
- **`localhost` is slow (≈200 ms) from scripts**: Windows tries IPv6 first; use `127.0.0.1`.
- **GPU**: `pip install torch==2.5.1 --index-url https://download.pytorch.org/whl/cu121` in the venv.
  The model then runs on CUDA with fp16 automatically.
- **Wrong official channel**: the `youtube_handle` values in `brands.yaml` are best guesses. If
  one is wrong, a warning is logged and that brand's official uploads are skipped (search still
  works). Fix the handle and run `sync-brands`.
- **Quota exhausted**: the run stops cleanly and resumes after the reset. Check with `quota`.


## Ad publisher: upload ad videos to YouTube

The **Publish ads** page (`/publish`) uploads an ad video from your computer to your YouTube
channel, with title, description, tags, visibility and optional scheduling.

```
/publish page ──(step 1: file in 8 MB pieces)──► FastAPI /api/publisher ──► data/ad_uploads/
                                                        │ ad_uploads queue (Postgres)
                                                        └─(step 2: runner thread)──► YouTube resumable upload
```

### Set up (once, about 10 minutes)

**1. Admin password.** In `.env`:

```env
PUBLISHER_ADMIN_PASSWORD=a-long-password-you-choose
PUBLISHER_SECRET_KEY=<output of: python -c "import secrets; print(secrets.token_urlsafe(48))">
```

**2. Google sign-in.** In the Google Cloud project that already has **YouTube Data API v3** enabled:

1. **APIs & Services → OAuth consent screen**: fill in the app name and your email. Under
   **Audience**, either publish the app or add the Google account that owns the channel as a
   **test user**.
2. **Credentials → Create credentials → OAuth client ID → Web application**. Under **Authorized
   redirect URIs** add exactly `http://localhost:8000/api/publisher/oauth/callback`
   (on a server: `https://your-api-domain/api/publisher/oauth/callback`).
3. Copy the client ID and secret:

```env
GOOGLE_OAUTH_CLIENT_ID=...apps.googleusercontent.com
GOOGLE_OAUTH_CLIENT_SECRET=...
GOOGLE_OAUTH_REDIRECT_URI=http://localhost:8000/api/publisher/oauth/callback
```

**3. Website address.** If the website does not run on the first address in `CORS_ORIGINS`
(for example Docker on this machine serves it on port 3001), set
`PUBLISHER_FRONTEND_URL=http://localhost:3001` so Google sign-in returns to the right place.

**4. Restart.** `docker compose up -d --build backend frontend` (or restart `uvicorn` and
`npm run dev`). Open the website → **Publish ads** → sign in → **Connect YouTube channel**.

### Using it

1. On **Publish ads**, drag a video onto the page or press **Choose video from computer**
   (`.mp4`, `.mov`, `.m4v`, `.webm`, `.mkv`, `.avi` and similar).
2. Fill in the details and press **Upload to YouTube**.
3. **Upload history** shows two steps: *sending to server* (keep the tab open), then *sending to
   YouTube* (the tab can be closed; the server finishes on its own).
4. When it is done, **Watch** opens the video and **Edit in Studio** opens it in YouTube Studio
   (thumbnail, end screens, and so on).

New uploads default to **Private**. For ad campaigns in Google Ads, **Unlisted** is the usual choice.

### Good to know

- **Resumable, both steps.** If the connection drops during step 1 the page retries by itself; if
  the tab was closed, press **Resume** and choose the same file to continue where it stopped.
  Step 2 saves its progress after every chunk and continues after a backend restart. A failed
  upload can be retried with one click.
- **No accidental duplicates.** A file with the same name and size as one already on YouTube asks
  for confirmation first.
- **Server copy is temporary.** The video is stored in `data/ad_uploads/` (Docker: the `appdata`
  volume) only until it is on YouTube, then deleted. Unfinished browser uploads are removed after
  24 hours, failed ones after 7 days. The server needs free disk space for the video plus 1 GB.
- **Limits.** The YouTube API allows 100 video uploads per day per Google Cloud project (resets at
  midnight US Pacific), and YouTube has its own per-channel daily limit. Maximum file size is 256 GB.
- **Sign-in expires after 7 days while the OAuth app is in “Testing”.** That is Google's rule for
  unpublished apps: the page then shows **Reconnect**. Publish the app on the consent screen to
  avoid it.
- **Brand channels.** When connecting, pick the brand account on Google's account chooser, not your
  personal one.
- **Security.** Every publisher route needs the admin session; wrong passwords are rate-limited.
  The Google refresh token and upload session are stored encrypted in Postgres, and the app only
  asks Google for permission to upload videos and read the channel name. Before putting this on the
  internet, serve the website and API over HTTPS and set `CORS_ORIGINS`, `PUBLISHER_FRONTEND_URL`
  and `GOOGLE_OAUTH_REDIRECT_URI` to the real addresses.
- **Code.** `backend/app/publisher/` (uploader, queue, OAuth), `backend/app/api/publisher.py`
  (routes), `frontend/app/publish/` (page), tests in `backend/tests/test_publisher.py`.

### Optional: publish straight from a Cloudflare R2 bucket

Not needed for normal use. If ad videos are already stored in Cloudflare R2, the page can also
list that bucket and send a video from R2 to YouTube without it passing through your computer.
Create an R2 API token with **Object Read only** permission for the bucket and set:

```env
R2_ACCOUNT_ID=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_BUCKET=my-ads-bucket
R2_PREFIX=ads/          # optional: only this folder is visible to the app
```

After a restart a **Videos in Cloudflare R2** section appears on the page. Leave these empty and
the section stays hidden.

## Fashion AI Assistant chatbot

The website includes a floating Gemini-powered assistant. It answers questions using live PostgreSQL project data (brand sentiment aggregates, aspect summaries, and a small selection of high-engagement analyzed comments). It supports English, Urdu, and Roman Urdu responses.

### Configure Gemini

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey).
2. Add the following to the project-root `.env` file (do not put the key in `frontend/.env` or any `NEXT_PUBLIC_*` variable):

   ```env
   GEMINI_API_KEY=your_google_gemini_api_key
   GEMINI_MODEL=gemini-2.5-flash
   ```

3. Restart/rebuild the backend so it reads the new environment variables. With Docker Compose, run `docker compose up -d --build backend frontend`.
4. Open the website and use the floating ✦ button in the bottom-right corner.

The chat endpoint is `POST /api/chat` and accepts `{ "message": "...", "history": [] }`. The API key is only used by FastAPI and is never sent to the browser. Without a configured key, the endpoint returns a clear 503 configuration message. For brand-specific replies, a small number of public customer-comment excerpts may be sent to Google Gemini along with aggregate project metrics; do not use this feature with private or sensitive comment data. Gemini usage is subject to Google's API quota and billing terms.
