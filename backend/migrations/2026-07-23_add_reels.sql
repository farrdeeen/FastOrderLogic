-- AI Product Intro Video (reel) feature. Three tables backing routes/reels.py.
--
-- NOTE: services/reels/store.py runs these same CREATE TABLE IF NOT EXISTS
-- statements on first use (see ensure_tables()), so the feature self-provisions
-- on a fresh deploy even if this file is never run by hand — same pattern as
-- 2026-07-18_add_daily_chat_summaries.sql. This file exists for schema
-- documentation / review only.
--
-- Run manually against the FOL database if you prefer (this repo has no Alembic):
--   mysql -u <user> -p <db> < 2026-07-23_add_reels.sql
--
-- (The repo .gitignore excludes *.sql; if this should be tracked, add with
--  `git add -f backend/migrations/2026-07-23_add_reels.sql`.)

CREATE TABLE IF NOT EXISTS reels (
  id                VARCHAR(36) PRIMARY KEY,
  user_id           VARCHAR(64) NULL,
  title             VARCHAR(200) NULL,
  script            TEXT NULL,
  status            VARCHAR(24) NOT NULL DEFAULT 'pending'
                    COMMENT 'pending|generating|assembling|compositing|ready|needs_review|failed|halted',
  pre_overlay_url   VARCHAR(500) NULL COMMENT 'assembled AI footage WITHOUT text (retained for re-edits)',
  final_video_url   VARCHAR(500) NULL COMMENT 'pre_overlay + composited text overlays (what the player shows)',
  total_cost        DECIMAL(10,4) NOT NULL DEFAULT 0 COMMENT 'INR spend summed from segments',
  budget_ceiling    DECIMAL(10,2) NULL,
  over_budget       TINYINT(1) NOT NULL DEFAULT 0,
  error             TEXT NULL,
  created_at        DATETIME NOT NULL,
  updated_at        DATETIME NOT NULL,
  INDEX idx_reels_user (user_id),
  INDEX idx_reels_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- If the reels table already existed before pre_overlay_url was added:
--   ALTER TABLE reels ADD COLUMN pre_overlay_url VARCHAR(500) NULL AFTER final_video_url;
-- (store.ensure_tables() runs this automatically via an information_schema check.)

CREATE TABLE IF NOT EXISTS reel_segments (
  id                   VARCHAR(36) PRIMARY KEY,
  reel_id              VARCHAR(36) NOT NULL,
  seg_order            INT NOT NULL,
  raw_photo_url        VARCHAR(500) NULL COMMENT 'original upload',
  source_photo_url     VARCHAR(500) NULL COMMENT 'canonical (preprocessed) photo fed to the model',
  prompt_template      VARCHAR(50) NULL COMMENT 'pre-approved motion template id',
  prompt_flavor        VARCHAR(500) NULL,
  script_line          TEXT NULL COMMENT 'Hindi VO line for this segment',
  generated_video_url  VARCHAR(500) NULL COMMENT 'video only (audio off)',
  audio_url            VARCHAR(500) NULL COMMENT 'Hindi TTS track',
  muxed_video_url      VARCHAR(500) NULL COMMENT 'segment with VO muxed in',
  drift_score          DECIMAL(6,4) NULL COMMENT 'perceptual similarity vs canonical photo (0..1)',
  duration_seconds     INT NULL,
  status               VARCHAR(24) NOT NULL DEFAULT 'pending'
                       COMMENT 'pending|generating|drift_check|tts|muxing|ready|needs_review|failed|billing_disabled',
  cost                 DECIMAL(10,4) NOT NULL DEFAULT 0 COMMENT 'INR (video + TTS) for this segment',
  retry_count          INT NOT NULL DEFAULT 0,
  error                TEXT NULL,
  created_at           DATETIME NOT NULL,
  updated_at           DATETIME NOT NULL,
  INDEX idx_seg_reel (reel_id, seg_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Fixed intro/outro clips: pre-rendered ONCE, reused for every reel, never
-- AI-generated or re-billed per request.
CREATE TABLE IF NOT EXISTS reel_assets (
  id          VARCHAR(36) PRIMARY KEY,
  asset_type  VARCHAR(10) NOT NULL COMMENT 'intro|outro',
  video_url   VARCHAR(500) NOT NULL,
  is_active   TINYINT(1) NOT NULL DEFAULT 1,
  created_at  DATETIME NOT NULL,
  INDEX idx_asset_type (asset_type, is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Single-row runtime settings backing the spend KILL SWITCH. Seed one row id=1.
CREATE TABLE IF NOT EXISTS reel_settings (
  id                INT PRIMARY KEY,
  kill_switch       TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'manual halt of ALL generation',
  kill_reason       VARCHAR(255) NULL,
  spend_ceiling_inr DECIMAL(12,2) NULL COMMENT 'auto-engage the switch once spend reaches this',
  updated_by        VARCHAR(64) NULL,
  updated_at        DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO reel_settings (id, kill_switch, spend_ceiling_inr, updated_at)
  SELECT 1, 0, 5000.00, NOW()
  FROM DUAL WHERE NOT EXISTS (SELECT 1 FROM reel_settings WHERE id = 1);

-- Immutable ledger of every REAL OpenRouter charge (video/tts). Text-overlay
-- edits NEVER write here — that's the proof the compositing layer is free.
CREATE TABLE IF NOT EXISTS reel_billing_events (
  id          VARCHAR(36) PRIMARY KEY,
  reel_id     VARCHAR(36) NULL,
  segment_id  VARCHAR(36) NULL,
  kind        VARCHAR(16) NOT NULL COMMENT 'video|tts',
  model       VARCHAR(80) NULL,
  cost_inr    DECIMAL(10,4) NOT NULL DEFAULT 0,
  created_at  DATETIME NOT NULL,
  INDEX idx_billing_reel (reel_id),
  INDEX idx_billing_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Reusable text styles (Addendum 8.2) — brand consistency across reels.
CREATE TABLE IF NOT EXISTS overlay_styles (
  id               VARCHAR(36) PRIMARY KEY,
  name             VARCHAR(80) NOT NULL,
  font_family      VARCHAR(80) NULL,
  font_size        INT NOT NULL DEFAULT 48,
  color            VARCHAR(24) NOT NULL DEFAULT 'white',
  background_color VARCHAR(24) NULL COMMENT 'pill/badge background',
  animation        VARCHAR(24) NULL COMMENT 'fade | slide-up | none',
  is_active        TINYINT(1) NOT NULL DEFAULT 1,
  created_at       DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Editable on-screen text (Addendum 8.2): tied to the reel timeline (spans
-- segments), burned in by the ffmpeg compositing step. Soft-deleted (status).
CREATE TABLE IF NOT EXISTS text_overlays (
  id            VARCHAR(36) PRIMARY KEY,
  reel_id       VARCHAR(36) NOT NULL,
  text_content  VARCHAR(400) NOT NULL,
  style_id      VARCHAR(36) NULL,
  start_time_ms INT NOT NULL DEFAULT 0,
  end_time_ms   INT NOT NULL DEFAULT 0 COMMENT '<= start => show for whole video',
  position      VARCHAR(32) NOT NULL DEFAULT 'bottom-center',
  z_order       INT NOT NULL DEFAULT 0,
  status        VARCHAR(12) NOT NULL DEFAULT 'active' COMMENT 'active|archived (soft-delete)',
  created_at    DATETIME NOT NULL,
  updated_at    DATETIME NOT NULL,
  INDEX idx_overlay_reel (reel_id, status, z_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
