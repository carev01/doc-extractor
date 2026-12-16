"""Application configuration."""

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """App settings loaded from environment variables."""

    # Database — required; set DOCEXTRACTOR_DATABASE_URL and DOCEXTRACTOR_DATABASE_URL_SYNC
    database_url: str
    database_url_sync: str

    # Firecrawl — required; set DOCEXTRACTOR_FIRECRAWL_API_URL
    firecrawl_api_url: str
    firecrawl_api_key: str = ""
    # Base URL Firecrawl can call back for webhook events (e.g. http://172.16.255.190:8000).
    # Leave empty to disable webhooks and use cursor polling for progress instead.
    webhook_base_url: str = ""

    # CORS — comma-separated or JSON list via DOCEXTRACTOR_CORS_ORIGINS
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    # Export
    export_dir: str = "exports"
    max_articles_per_file: int = 50
    max_file_size_bytes: int = 10 * 1024 * 1024  # 10 MB
    max_tokens_per_file: int = 500_000
    # Export retention — generated export dirs are purged once older than this many
    # days, and the total export footprint is capped (oldest-first eviction) so the
    # exports volume can't fill from accumulation. 0 days disables the age sweep.
    export_retention_days: int = 7
    export_max_total_bytes: int = 3 * 1024 * 1024 * 1024  # 3 GiB

    # Image storage — canonical (source-of-truth) images live in media_dir,
    # kept separate from generated exports/. Served over HTTP at media_url_prefix
    # so the frontend can render them and exports can rewrite to relative paths.
    media_dir: str = "media"
    media_url_prefix: str = "/media"

    # LLM fallback profile — off by default; requires an API key.
    # Set DOCEXTRACTOR_LLM_FALLBACK_ENABLED=true to enable. When enabled,
    # unrecognized sites are analysed by the LLM before falling back to the
    # generic sitemap profile. The derived spec is cached in
    # source.profile_config["llm_spec"] so subsequent runs skip re-derivation.
    #
    # Provider selection:
    #   DOCEXTRACTOR_LLM_PROVIDER   — "anthropic" (default) | "openai"
    #   DOCEXTRACTOR_LLM_BASE_URL   — override endpoint (blank → provider default)
    #   DOCEXTRACTOR_LLM_API_KEY    — API key (Anthropic sk-ant-... or OpenAI sk-...)
    #   DOCEXTRACTOR_LLM_MODEL      — model name (blank → provider default)
    #   DOCEXTRACTOR_LLM_MAX_TOKENS — response token budget for spec derivation.
    #     Reasoning models (e.g. gpt-oss) spend tokens thinking before emitting
    #     the JSON spec, so this needs headroom above the raw spec size.
    llm_fallback_enabled: bool = False
    llm_provider: str = "anthropic"   # "anthropic" | "openai"
    llm_base_url: str = ""            # blank → provider default
    llm_api_key: str = ""
    llm_model: str = ""               # blank → provider default
    llm_max_tokens: int = 2048

    # Browserless — a real Chrome with a JS-execution API, used by profiles that
    # need shadow-DOM-rendered content Firecrawl can't serialize (e.g. Salesforce
    # Help, a Lightning Web Components SPA). The in-cluster service is the default;
    # the token is supplied at deploy (DOCEXTRACTOR_BROWSERLESS_TOKEN).
    browserless_url: str = "http://browserless.browserless.svc.cluster.local:3000"
    browserless_token: str = ""
    # Browserless' Chromium advertises "HeadlessChrome/<ver>" by default, which
    # docs.cohesity.com (and likely other edges) hard-403 — a 49-byte error page
    # with no DOM, so a profile waiting on its selector just times out. Every
    # page is navigated as non-headless Chrome instead. Empty (the default) =
    # the browser's own UA with HeadlessChrome -> Chrome (see
    # BrowserlessClient._with_user_agent): a fixed one drifts from the real
    # Chrome and Akamai blocks the mismatch. Set only to force a specific UA.
    browserless_user_agent: str = ""
    # Per-article render budget (ms) and concurrency for browserless content scraping.
    browserless_wait_ms: int = 9000
    browserless_concurrency: int = 4
    # TOC expansion clicks every parent in a lazy sidebar (e.g. a
    # ~9,670-node tree). The page renders once, then each toggle is a cheap
    # in-page click (~200ms), but a very large section still needs a long
    # session. The index build splits into one session per top-level section
    # (each checkpointed for resume), so this caps a single section's walk.
    browserless_toc_timeout_ms: int = 1_800_000  # 30 min

    # raw_http content engine — direct httpx GET + local body scoping for
    # statically-served docs (no Firecrawl/Browserless). Fetches are cheap, so
    # this concurrency is higher than the browserless one. The failure guard
    # aborts a run when too large a fraction of pages fail to fetch/scope (a site
    # that changed structure or started bot-gating) rather than silently storing
    # a partial doc set; min-attempts avoids tripping on tiny sources.
    raw_http_concurrency: int = 8
    raw_http_max_failure_rate: float = 0.3
    raw_http_min_attempts: int = 10

    # Pace for sources behind an auth realm (raw_http and Browserless content
    # scrapes). Every request carries one person's vendor session, so the
    # vendor's logs attribute the whole run to that account: fetch one page at
    # a time with a pause before each, and cap a page's parallel image
    # downloads. A profile that is already slower keeps its own pace, and public
    # sources are unaffected. Off by default: 0 means no cap / no pause. A
    # gentle setting is concurrency 1, delay 1.0 s, images 2 (roughly 2-3x
    # slower: a ~1h Rubrik SaaS run becomes ~2.5-3h, spanning several ~1h
    # SAML tokens, so expect more pauses for a fresh cookie).
    # Extraction lanes in the worker. 2 = a side lane beside the main one, for
    # runs of browser-free sources (no Firecrawl/Browserless, no login realm, no
    # PDF) of a vendor with nothing else running; 1 = one extraction at a time.
    worker_extraction_lanes: int = Field(default=2, ge=1, le=2)
    # Download a queued login-walled PDF while its session is live and convert
    # the staged copy on its turn (pdf_prefetch): conversions run one at a time
    # for hours, a vendor session can last 30 minutes.
    pdf_prefetch_enabled: bool = True
    # Separate enrichment worker (Helm: the -enricher deployment). When enabled,
    # the extraction worker leaves enrich/escalate runs to it and stops
    # describing images inline at the end of an extraction (a completed one
    # queues a "followup" enrich run instead). Off by default: without an
    # enricher running, those runs would never be claimed.
    enrichment_worker_enabled: bool = False
    # The enricher deployment the scheduler scales 0 <-> 1 ("" = don't scale),
    # and how long it stays up with nothing to do.
    enrichment_deployment: str = ""
    enrichment_scale_down_idle_minutes: int = 10
    kube_api_url: str = "https://kubernetes.default.svc"
    kube_sa_dir: str = "/var/run/secrets/kubernetes.io/serviceaccount"
    # Daily backlog drain (scheduler): once a day, at/after this UTC hour, queue
    # a "Describe missing images" (enrich) run and/or a PDF "Retry escalation"
    # run for every source with that backlog. See app/services/backlog_drain.py.
    backlog_drain_enabled: bool = True
    backlog_drain_hour_utc: int = Field(default=1, ge=0, le=23)
    realm_max_concurrency: int = 0
    realm_request_delay: float = 0.0
    realm_image_concurrency: int = 0

    # TOC-collapse guard — data-loss protection. If a run's rebuilt TOC has fewer
    # scrapable pages than ``toc_collapse_min_ratio`` of the source's currently-live
    # article count (and that prior count is at least ``toc_collapse_min_prior``),
    # TOC discovery almost certainly failed (an unavailable Firecrawl/Browserless,
    # an upstream change, a transient empty nav). The run is aborted BEFORE the
    # destructive TOC rebuild + removal reconcile, so good content is never wiped.
    # A genuine large shrink then needs a human re-trigger.
    toc_collapse_min_ratio: float = 0.5
    toc_collapse_min_prior: int = 20

    # Bot-protection (Akamai/Cloudflare) blocked-page auto-retry. When a run
    # finishes with some pages blocked but the blocked fraction is at or below
    # this percentage of the total scrapable pages, the run does one in-line
    # second pass over just the blocked URLs before completing (a fresh
    # Firecrawl/Browserless session often clears a transient challenge). Above
    # the threshold the run completes with a blocked warning and the pages can be
    # retried manually. 0 disables the automatic pass (manual retry still works).
    blocked_retry_max_pct: float = 5.0

    # PDF source import — uploaded PDFs live on a local volume (a PVC in k8s),
    # mirroring media_dir/export_dir. Uploads larger than the cap are rejected.
    pdf_dir: str = "pdf_uploads"
    pdf_max_upload_bytes: int = 100 * 1024 * 1024  # 100 MiB
    # Converted-doc cache: when a PDF run finishes with pages still pending VLM
    # escalation, its converted markdown (+ page offsets + image blobs) is cached
    # here keyed by the PDF's content hash, so a retry re-escalates just the
    # leftover pages and re-splits WITHOUT redoing the (often >1h) Layer-A
    # conversion. A subdir of pdf_dir so it rides the existing pdf PVC (persisted
    # across restarts); if it isn't persisted, a retry simply falls back to a full
    # re-conversion.
    pdf_cache_dir: str = "pdf_uploads/cache"

    # Backoff-and-retry for transient PDF download failures (e.g. Dell's CDN
    # intermittently serving a non-PDF shell). A failed download requeues the run
    # with an exponential delay (base * 2^(attempts-1), capped) instead of failing;
    # after this many total attempts it fails for real.
    pdf_download_max_attempts: int = 5
    pdf_download_retry_base_seconds: int = 120      # first retry ~2 min later
    pdf_download_retry_max_seconds: int = 1800      # cap the backoff at 30 min

    # PDF conversion engine (Layer A) and VLM escalation (Layer B).
    # pdf_converter: "docling" (default, remote docling-serve) | "pymupdf"
    # (in-process fallback engine). docling-serve is consumed over HTTP — no
    # docling/torch is embedded in this image.
    pdf_converter: str = "docling"
    docling_serve_url: str = "http://docling.home.lan"
    docling_serve_api_key: str = ""          # X-Api-Key (env only — .env is tracked)
    docling_serve_timeout: float = 600.0     # per-request read timeout (s)
    docling_serve_poll_interval: float = 3.0  # async convert: status poll cadence (s)
    # How long to keep retrying a transient docling-serve error (e.g. an ingress
    # 502 while the pod restarts) before giving up on the request. Sized to ride
    # out a worker restart so a brief blip doesn't dump a whole document to the
    # pymupdf fallback. Capped by docling_serve_timeout.
    docling_serve_transient_window: float = 120.0
    # If docling-serve restarts mid-conversion it drops its in-memory job
    # registry, so polling the task id returns 404. Resubmit a fresh convert job
    # (up to this many times) rather than abandoning the document to pymupdf.
    docling_serve_max_resubmits: int = 2
    # Large PDFs are converted through docling in page-range batches of this many
    # pages, so docling-serve doesn't load a whole 150+ page doc at once (OOM).
    # A doc with <= this many pages is converted in a single call.
    pdf_convert_batch_pages: int = 80
    # VLM escalation runs through docling-serve's VLM pipeline, pointed at an
    # OpenAI-compatible remote model (OpenRouter). The app forwards the endpoint,
    # bearer key, and model name in the convert request — never calls Anthropic.
    pdf_vlm_escalation_enabled: bool = True
    pdf_vlm_base_url: str = "https://openrouter.ai/api/v1/chat/completions"
    pdf_vlm_api_key: str = ""                 # Bearer key (env only)
    pdf_vlm_model: str = "qwen/qwen3.8-flash"
    # Hybrid models (qwen3.8-flash) think by default. Transcribing a page needs no
    # reasoning — measured on real pages, word recall was 96-98% with it off vs
    # 99-100% on, at ~2/3 the latency and cost — so it is sent disabled.
    pdf_vlm_reasoning: bool = False
    # A segment's page range is VLM-escalated in batches of this many pages, for
    # the same reason standard conversion batches (docling-serve rejects a large
    # upload as "Input document is not valid"). Smaller than pdf_convert_batch_pages
    # because the VLM pipeline is far heavier per page. A segment spanning more
    # than this is converted batch-by-batch and stitched, so a large low-confidence
    # section (e.g. a 100+ page chapter) can be escalated instead of failing wholesale.
    pdf_vlm_batch_pages: int = 25
    # A segment spanning >= 2 pages with fewer than this many characters of
    # markdown per page is treated as near-empty ("empty_pages") — the standard
    # pipeline extracted almost nothing (typically image-only pages with no text
    # layer, which sparse_text can't catch), so it is a VLM-escalation candidate.
    pdf_min_chars_per_page: int = 30
    # Per-run VLM escalation page budget, as a percentage of the document's total
    # page count (scales with document size instead of a fixed cap). e.g. 10.0 =>
    # up to ~10% of pages may be VLM-re-converted per run; rounded up, min 1 page.
    pdf_vlm_max_pages_pct: float = 10.0
    # Circuit breaker: if this many escalation segments fail consecutively (e.g.
    # docling-serve's VLM pipeline is misconfigured or its upstream model is
    # down), stop escalating for the rest of the run instead of hammering the
    # shared service with dozens of doomed conversions.
    pdf_vlm_max_consecutive_failures: int = 5
    # Per-page escalation retries. Default 0 (no retry): the dominant docling-serve
    # failure is a DETERMINISTIC per-page error ("tile cannot extend outside image",
    # a docling-internal PIL bug) that fails identically on every re-submit, so
    # retrying only wastes VLM budget and time. docling returns only a generic
    # "task failed" (no error detail) so we cannot tell a deterministic failure from
    # a transient one and retry selectively — so we don't retry at all. Left as a
    # setting (raise it) in case a future docling release makes failures transient.
    # Backoff applies only when retries > 0.
    pdf_vlm_page_retries: int = 0
    pdf_vlm_page_retry_backoff: float = 3.0

    # ── Image VLM description (Spec 2, opt-in) ──
    # OpenAI-compatible vision chat-completions endpoint (OpenRouter by default),
    # kept separate from pdf_vlm_* so image and PDF budgets tune independently.
    image_vlm_enabled: bool = False
    image_vlm_base_url: str = "https://openrouter.ai/api/v1/chat/completions"
    image_vlm_api_key: str = ""                 # Bearer key (env only)
    image_vlm_model: str = "qwen/qwen3.8-flash"
    image_vlm_max_per_run: int = 100            # budget: max NEW descriptions per run
    image_vlm_max_consecutive_failures: int = 5  # circuit breaker (counts calls failed after retries)
    image_vlm_retries: int = 5                   # per-call retries of 429/5xx/timeouts, with backoff
    image_vlm_max_tokens: int = 300
    # Must stay off for a hybrid-thinking model: reasoning tokens count against
    # image_vlm_max_tokens, and on qwen3.8-flash 3 of 8 real screenshots spent the
    # whole 300-token budget thinking and returned empty/truncated JSON — each a
    # "failure" that feeds the circuit breaker. Off: 8/8 described, ~2.3s each.
    image_vlm_reasoning: bool = False
    # Concurrent VLM describe calls per article (the calls are network-bound;
    # DB writes stay serialized). 1 = the old one-at-a-time behavior.
    image_vlm_concurrency: int = 5
    # Selection thresholds: images smaller than either are treated as decorative.
    image_min_dimension: int = 100
    image_min_bytes: int = 3072
    # Before a VLM call, an image is normalized to fit the endpoint's limits:
    # animated frames collapse to the first frame, and the image is downscaled so
    # its longest side is <= image_vlm_max_dimension, then re-encoded so the raw
    # bytes stay <= image_vlm_max_bytes. An image that still can't fit (e.g. a
    # huge animated GIF) is dropped from the backlog instead of 413/400-failing
    # on every run.
    image_vlm_max_dimension: int = 1536
    image_vlm_max_bytes: int = 4 * 1024 * 1024
    # Hard pixel-count ceiling: an image with more pixels than this is never
    # fully decoded (decoding one 129 MP "decompression-bomb"-scale image can
    # allocate ~400 MB, and several at once OOM-killed the worker). Such an image
    # can't be usefully described anyway — the VLM downscales to ~1.5k px — so it
    # is treated as decorative. Comfortably above real documentation imagery
    # (a 4K screenshot is ~8 MP) and below PIL's ~89 MP bomb-warning threshold.
    image_max_pixels: int = 60_000_000

    # Master key for encrypting credentials/sessions at rest (Fernet, urlsafe
    # base64, 32 bytes). Required only when auth_realm rows exist. Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    secret_key: str = ""

    # Generic outbound webhook for operator alerts (e.g. a realm session expired
    # mid-run). Blank disables. POSTs JSON {title,message,text,content,...}.
    notify_webhook_url: str = ""

    # User-configured content-change webhooks (see webhook_dispatcher) POST to
    # URLs the operator supplies. Loopback and link-local targets (incl. the
    # 169.254.169.254 cloud-metadata address) are always rejected. Private LAN
    # ranges (10/8, 172.16/12, 192.168/16) are allowed by default because this
    # is an internal tool whose webhook targets (ntfy/Slack relays) usually live
    # on the LAN; set this False to lock delivery to public targets only.
    webhook_allow_private_targets: bool = True

    # ── API authentication ──────────────────────────────────────────────
    # JWT signing key for access/refresh tokens. When EMPTY, authentication is
    # DISABLED (the API is open — dev only). Set it to require auth. Generate:
    #   python -c "import secrets; print(secrets.token_urlsafe(48))"
    auth_jwt_secret: str = ""
    auth_jwt_algorithm: str = "HS256"
    auth_access_token_expire_minutes: int = 30
    auth_refresh_token_expire_days: int = 7
    # Work factor for password hashes. Tests drop it to bcrypt's minimum (4); every
    # user an auth test created cost ~0.25s at 12.
    auth_bcrypt_rounds: int = 12

    # OAuth2 providers — set client_id/client_secret to enable each provider.
    # Redirect URL pattern: {base}/api/auth/oauth/{provider}/callback
    auth_oauth_redirect_base: str = "http://localhost:5173"
    auth_google_client_id: str = ""
    auth_google_client_secret: str = ""
    auth_okta_client_id: str = ""
    auth_okta_client_secret: str = ""
    auth_okta_domain: str = ""

    model_config = {
        "env_prefix": "DOCEXTRACTOR_",
        "case_sensitive": False,
        "env_file": ".env",
        "env_file_encoding": "utf-8",
    }


settings = Settings()
