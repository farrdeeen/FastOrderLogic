-- 2026-08-01_add_marketing.sql
-- Marketing agent suite: three tables.
--
-- NOTE: services/marketing/store.py runs these same CREATE TABLE IF NOT EXISTS
-- statements on first use (see ensure_schema(), which copies the locked variant
-- in services/brain_db.py), so the feature self-provisions on a fresh deploy
-- even if this file is never run by hand. main.py's startup hook also calls it.
-- This file exists for schema documentation / review only.
-- (The repo .gitignore excludes *.sql; add with `git add -f`.)
--
-- Deliberately NOT here — agent configuration (model, autonomy, charter, daily
-- cap) and wallet policy (ceiling, kill switch, per-agent caps) live as JSON in
-- the existing brain_config key/value table, under the keys 'mkt_agents' and
-- 'mkt_wallet'. That store already carries a monotonic version stamp, which is
-- what makes an edit visible in every gunicorn worker within ~1s without a
-- restart, and it keeps the suite to three new tables instead of five.

-- One row per thing an agent is doing or produced. This single table is the
-- approval queue, the content calendar, the campaign registry, the manager's
-- task board, the metric history and the audit log — which is how four agents
-- fit in one table. `kind` says which of those a row is; `payload` carries the
-- kind-specific fields as JSON.
CREATE TABLE IF NOT EXISTS mkt_work (
    id            VARCHAR(36)  NOT NULL,
    kind          VARCHAR(24)  NOT NULL,  -- task|creative|post|campaign|metric|report
    agent         VARCHAR(24)  NOT NULL,  -- manager|social|content|ads
    parent_id     VARCHAR(36)  NULL,      -- campaign→post→creative, manager→delegated task
    title         VARCHAR(200) NULL,
    status        VARCHAR(24)  NOT NULL DEFAULT 'draft',
                  -- draft|queued|pending_approval|approved|scheduled|running|done|failed|rejected
    payload       LONGTEXT     NULL,      -- JSON
    external_ref  VARCHAR(120) NULL,      -- IG media id / Meta campaign id / reels.id
    connection_id VARCHAR(36)  NULL,
    scheduled_for DATETIME     NULL,      -- UTC, like every datetime here
    claimed_by    VARCHAR(64)  NULL,      -- host:pid of the worker that owns it
    claimed_at    DATETIME     NULL,      -- a stale claim is reclaimed after MKT_CLAIM_STALE_MINUTES
    approved_by   VARCHAR(64)  NULL,
    approved_at   DATETIME     NULL,
    error         TEXT         NULL,
    created_at    DATETIME     NOT NULL,
    updated_at    DATETIME     NOT NULL,
    PRIMARY KEY (id),
    KEY idx_mkt_work_queue (status, scheduled_for),
    KEY idx_mkt_work_agent (agent, kind, status),
    KEY idx_mkt_work_parent (parent_id),
    KEY idx_mkt_work_ext (external_ref),
    KEY idx_mkt_work_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- The single AI wallet ledger. Every LLM call, image, video, TTS and (later) ad
-- charge lands here — the four agents, the WhatsApp chat bot (services/
-- ai_service.py) and the reel pipeline alike. Before this, chat spend lived as
-- JSON inside chat_messages.meta and reel spend in reel_billing_events, with
-- separate ceilings that could not see each other; neither was a real ceiling.
-- reel_billing_events is retained as the reel-local record and mirrors into here.
CREATE TABLE IF NOT EXISTS mkt_wallet_events (
    id           VARCHAR(36)   NOT NULL,
    agent        VARCHAR(24)   NOT NULL,  -- manager|social|content|ads|chat|reels
    kind         VARCHAR(16)   NOT NULL,  -- llm|image|video|tts|ads_spend
    model        VARCHAR(120)  NULL,
    work_id      VARCHAR(36)   NULL,
    tokens_in    INT           NOT NULL DEFAULT 0,
    tokens_out   INT           NOT NULL DEFAULT 0,
    cost_usd     DECIMAL(12,6) NOT NULL DEFAULT 0,
    cost_inr     DECIMAL(12,4) NOT NULL DEFAULT 0,
    external_ref VARCHAR(120)  NULL,
    created_at   DATETIME      NOT NULL,
    PRIMARY KEY (id),
    KEY idx_mkt_wallet_created (created_at),
    KEY idx_mkt_wallet_agent (agent, created_at),
    KEY idx_mkt_wallet_kind (kind, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Ad/social accounts AND MCP tool servers share one shape, which is what lets a
-- single Connections screen cover both. secret_enc is a Fernet-encrypted JSON
-- bundle (key: MKT_SECRET_KEY); it is never returned by any route. config holds
-- the non-secret half, including the live_enabled flag that separates "these
-- credentials work" from "agents may act on this account".
CREATE TABLE IF NOT EXISTS mkt_connections (
    id          VARCHAR(36)  NOT NULL,
    kind        VARCHAR(24)  NOT NULL,  -- meta_ads|google_ads|instagram|facebook|youtube|whatsapp|mcp
    label       VARCHAR(120) NOT NULL,
    status      VARCHAR(16)  NOT NULL DEFAULT 'disconnected',
    account_ref VARCHAR(120) NULL,      -- ad account id / page id / ig user id / MCP base URL
    config      LONGTEXT     NULL,      -- JSON, non-secret
    secret_enc  LONGTEXT     NULL,      -- Fernet-encrypted JSON
    expires_at  DATETIME     NULL,
    last_error  TEXT         NULL,
    created_at  DATETIME     NOT NULL,
    updated_at  DATETIME     NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_mkt_conn (kind, account_ref),
    KEY idx_mkt_conn_kind (kind, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
