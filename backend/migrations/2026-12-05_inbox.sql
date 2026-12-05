-- 2026-12-05 — Super-admin Inbox (sales@ mail + WhatsApp coexistence number).
--
-- Every table here is also created on demand by the code
-- (services/wa_inbox.ensure_tables, services/mail_store.ensure_tables), so this
-- file is for review / manual provisioning; running it twice is harmless.
--
-- WhatsApp (coexistence number — never seen by the AI bot):
--   wa_inbox_config     single row: phone number id, WABA, encrypted token
--   wa_inbox_messages   one row per WhatsApp message id (webhook, phone echoes, history sync)
--   wa_inbox_contacts   name + read marker per customer
--
-- Mail (what Gmail does that IMAP cannot):
--   mail_settings       shared settings: signature, undo-send seconds, vacation responder, view prefs
--   mail_outbox         every send: held for Undo, or until its scheduled time
--   mail_snoozes        snoozed messages and when they return
--   mail_contacts       To/Cc/Bcc autocomplete
--   mail_label_prefs    label colour + show/hide
--   mail_filters        Gmail-style filters
--   mail_blocked        blocked senders
--   mail_muted          muted conversations
--   mail_vacation_log   vacation auto-reply sent (once per sender per 4 days)

CREATE TABLE IF NOT EXISTS wa_inbox_config (
      id               TINYINT      NOT NULL PRIMARY KEY,
      phone_number_id  VARCHAR(64)  NULL,
      waba_id          VARCHAR(64)  NULL,
      display_number   VARCHAR(32)  NULL,
      verified_name    VARCHAR(191) NULL,
      token_enc        TEXT         NULL,
      es_config_id     VARCHAR(64)  NULL,
      connected_at     DATETIME     NULL,
      updated_by       VARCHAR(191) NULL,
      updated_at       TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS wa_inbox_messages (
      wamid      VARCHAR(191) NOT NULL PRIMARY KEY,
      contact    VARCHAR(32)  NOT NULL,
      direction  VARCHAR(3)   NOT NULL,
      source     VARCHAR(16)  NOT NULL,
      msg_type   VARCHAR(24)  NOT NULL,
      body       TEXT         NULL,
      media_id   VARCHAR(128) NULL,
      mime       VARCHAR(128) NULL,
      filename   VARCHAR(255) NULL,
      status     VARCHAR(16)  NULL,
      ts         BIGINT       NOT NULL,
      created_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
      KEY idx_contact_ts (contact, ts),
      KEY idx_ts (ts),
      KEY idx_media (media_id)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS wa_inbox_contacts (
      wa_id        VARCHAR(32)  NOT NULL PRIMARY KEY,
      name         VARCHAR(191) NULL,
      last_read_ts BIGINT       NOT NULL DEFAULT 0,
      last_in_ts   BIGINT       NOT NULL DEFAULT 0,
      updated_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_settings (
      k           VARCHAR(64)  NOT NULL PRIMARY KEY,
      v           MEDIUMTEXT   NULL,
      updated_by  VARCHAR(191) NULL,
      updated_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_outbox (
      id          BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
      status      VARCHAR(12)  NOT NULL DEFAULT 'queued',
      send_at     DATETIME     NOT NULL,
      scheduled   TINYINT(1)   NOT NULL DEFAULT 0,
      raw         LONGBLOB     NOT NULL,
      subject     VARCHAR(500) NULL,
      to_summary  VARCHAR(1000) NULL,
      draft_uid   BIGINT       NULL,
      attempts    INT          NOT NULL DEFAULT 0,
      error       TEXT         NULL,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
      sent_at     DATETIME     NULL,
      KEY idx_due (status, send_at)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_snoozes (
      msgid        VARCHAR(32)  NOT NULL PRIMARY KEY,
      thread_id    VARCHAR(32)  NULL,
      subject      VARCHAR(500) NULL,
      from_summary VARCHAR(300) NULL,
      source_label VARCHAR(255) NOT NULL DEFAULT 'INBOX',
      until        DATETIME     NOT NULL,
      status       VARCHAR(12)  NOT NULL DEFAULT 'snoozed',
      created_by   VARCHAR(191) NULL,
      created_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
      KEY idx_due (status, until)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_contacts (
      email           VARCHAR(255) NOT NULL PRIMARY KEY,
      name            VARCHAR(255) NULL,
      times_contacted INT          NOT NULL DEFAULT 0,
      last_contacted  DATETIME     NULL,
      last_seen       DATETIME     NULL,
      KEY idx_name (name)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_label_prefs (
      label_id  VARCHAR(255) NOT NULL PRIMARY KEY,
      color     VARCHAR(16)  NULL,
      hidden    TINYINT(1)   NOT NULL DEFAULT 0
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_filters (
      id          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
      criteria    TEXT         NOT NULL,
      actions     TEXT         NOT NULL,
      enabled     TINYINT(1)   NOT NULL DEFAULT 1,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_blocked (
      email       VARCHAR(255) NOT NULL PRIMARY KEY,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_muted (
      thread_id   VARCHAR(32)  NOT NULL PRIMARY KEY,
      subject     VARCHAR(500) NULL,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS mail_vacation_log (
      email       VARCHAR(255) NOT NULL PRIMARY KEY,
      replied_at  DATETIME     NOT NULL
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
