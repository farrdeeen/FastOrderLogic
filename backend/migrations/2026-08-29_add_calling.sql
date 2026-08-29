-- Calling module — four tables.
--
-- Run manually against the FOL database (this repo has no Alembic):
--   mysql -u <user> -p <db> < 2026-08-29_add_calling.sql
--
-- NOTE: services/calling/store.py runs these same CREATE TABLE IF NOT EXISTS
-- statements behind a lock on first use, so the feature self-provisions on a
-- fresh deploy even if this file is never run by hand. This file exists for
-- schema documentation / review, same as the rest of this directory.
--
-- WHY FOUR TABLES AND NOT NINE
--   The spec sketched nine. Three pairs are strictly 1:1 or append-only variants
--   of each other, and this repo already made the same call once (see
--   services/marketing/store.py, six tables folded into one):
--
--     call_recordings      → columns on `calls`. Exactly one recording per call.
--     call_latency_metrics → columns on `calls` + latency_ms on `call_events`.
--                            Stage timestamps ARE the call row; per-turn timings
--                            are per-event, which is where they can be measured.
--     call_transcripts     → `call_events` rows with event_type='transcript'.
--     call_devices         → `call_events` rows (device_ringing / device_silenced /
--                            device_declined / device_answered). Per-device ring
--                            state is a fold over those, so it can never disagree
--                            with the event log that produced it.
--     calling_gateways +
--     asterisk_integrations → `calling_integrations`, split by `kind`. Same shape,
--                            same screen, same secret handling.
--
-- WHY THE STATE LIVES HERE AT ALL
--   The backend runs `gunicorn --workers 2`. A call held in one worker's memory is
--   invisible to the other, so half of all staff browsers would never see it. The
--   `calls` row IS the state, and `UPDATE calls SET status=? WHERE id=? AND
--   status IN (?)` is what makes first-answer-wins and single-takeover race-safe:
--   InnoDB serialises the row, so exactly one concurrent caller gets rowcount 1.

CREATE TABLE IF NOT EXISTS calls (
  id                 VARCHAR(36)  NOT NULL,
  external_call_id   VARCHAR(120) NULL COMMENT 'provider channel id (Asterisk phase)',
  provider           VARCHAR(24)  NOT NULL DEFAULT 'test' COMMENT 'test | asterisk',
  direction          VARCHAR(12)  NOT NULL DEFAULT 'inbound',
  mode               VARCHAR(12)  NOT NULL DEFAULT 'test' COMMENT 'test | live — drives the TEST MODE badge',
  caller_number      VARCHAR(24)  NULL,
  customer_id        INT          NULL COMMENT 'customer OR offline_customer id; no new customer table',
  customer_name      VARCHAR(160) NULL,
  status             VARCHAR(24)  NOT NULL DEFAULT 'INCOMING',
  scenario           VARCHAR(40)  NULL COMMENT 'test scenario that produced this call',
  language           VARCHAR(8)   NULL COMMENT 'detected caller language (services/language.py code)',
  intent             VARCHAR(80)  NULL,
  outcome            VARCHAR(40)  NULL,
  summary            TEXT         NULL,
  order_id           VARCHAR(64)  NULL COMMENT 'order generated on this call, if any',
  answered_by        VARCHAR(64)  NULL COMMENT 'Clerk user id',
  answered_by_name   VARCHAR(160) NULL,
  answered_device    VARCHAR(64)  NULL,
  takeover_reason    VARCHAR(400) NULL,
  created_at         DATETIME     NOT NULL,
  ai_started_at      DATETIME     NULL,
  human_requested_at DATETIME     NULL,
  human_answered_at  DATETIME     NULL,
  ended_at           DATETIME     NULL,
  duration_sec       INT          NULL,
  recording_path     VARCHAR(400) NULL COMMENT 'file on disk; audio is never stored in the DB',
  recording_bytes    INT          NULL,
  recording_mime     VARCHAR(60)  NULL,
  recording_sha256   CHAR(64)     NULL,
  recording_seconds  INT          NULL,
  audio_token        VARCHAR(64)  NULL COMMENT 'AudioSocket handshake token — in MySQL so either gunicorn worker can answer',
  updated_at         DATETIME     NOT NULL,
  PRIMARY KEY (id),
  KEY idx_calls_status (status),
  KEY idx_calls_created (created_at),
  KEY idx_calls_phone (caller_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Append-only. Live feed AND history AND audit log AND per-device ring state.
-- MAX(id) is also the module's version stamp — the number the websocket carries.
CREATE TABLE IF NOT EXISTS call_events (
  id         BIGINT      NOT NULL AUTO_INCREMENT,
  call_id    VARCHAR(36) NOT NULL,
  event_type VARCHAR(32) NOT NULL COMMENT 'transcript | call.* | audit.*',
  speaker    VARCHAR(16) NULL COMMENT 'customer | ai | staff',
  text       MEDIUMTEXT  NULL,
  staff_id   VARCHAR(64) NULL,
  device_id  VARCHAR(64) NULL,
  latency_ms INT         NULL COMMENT 'measured, never estimated',
  meta       LONGTEXT    NULL COMMENT 'JSON: tool args/results, takeover context',
  created_at DATETIME(3) NOT NULL COMMENT 'millisecond precision — turns are sub-second',
  PRIMARY KEY (id),
  KEY idx_call_events_call (call_id, id),
  KEY idx_call_events_type (event_type, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Staff presence. device_type is generic from day one so an Android or desktop
-- staff client can register later without a schema change; only 'web' is used now.
CREATE TABLE IF NOT EXISTS calling_devices (
  device_id   VARCHAR(64)  NOT NULL,
  staff_id    VARCHAR(64)  NOT NULL COMMENT 'Clerk user id',
  staff_name  VARCHAR(160) NULL,
  device_type VARCHAR(16)  NOT NULL DEFAULT 'web' COMMENT 'web | android | desktop',
  platform    VARCHAR(120) NULL,
  push_token  VARCHAR(400) NULL,
  status      VARCHAR(16)  NOT NULL DEFAULT 'ONLINE' COMMENT 'ONLINE|AVAILABLE|BUSY|OFFLINE',
  last_seen   DATETIME     NOT NULL COMMENT 'stale > 45s = treated as OFFLINE, never rung',
  created_at  DATETIME     NOT NULL,
  PRIMARY KEY (device_id),
  KEY idx_calling_devices_staff (staff_id),
  KEY idx_calling_devices_live (status, last_seen)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- SIM gateways and Asterisk. Secrets are Fernet-encrypted through the existing
-- services/marketing/crypto.py (MKT_SECRET_KEY) and never leave the server.
CREATE TABLE IF NOT EXISTS calling_integrations (
  id             VARCHAR(36)  NOT NULL,
  kind           VARCHAR(16)  NOT NULL COMMENT 'gateway | asterisk',
  ext_id         VARCHAR(120) NULL COMMENT 'gateway_id for a SIM gateway, host for Asterisk',
  name           VARCHAR(120) NOT NULL,
  enabled        TINYINT(1)   NOT NULL DEFAULT 1,
  config         LONGTEXT     NULL COMMENT 'JSON, non-secret fields only',
  secret_enc     LONGTEXT     NULL COMMENT 'Fernet blob — passwords, never plaintext',
  status         VARCHAR(24)  NOT NULL DEFAULT 'DISCONNECTED',
  telemetry      LONGTEXT     NULL COMMENT 'JSON heartbeat: SIM, operator, signal, battery, SIP',
  last_seen      DATETIME     NULL,
  last_tested_at DATETIME     NULL,
  last_error     VARCHAR(500) NULL,
  created_at     DATETIME     NOT NULL,
  updated_at     DATETIME     NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_calling_integrations_ext (kind, ext_id),
  KEY idx_calling_integrations_kind (kind, enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
