-- Mac Payment Approvals (services/mac_payment_service.py).
-- The service runs these same CREATE TABLE IF NOT EXISTS on first use and at
-- startup, so this file is documentation, like the rest of this directory.
--
-- mac_payment_settings: ONE row (id=1). `enabled` ships 0. `enabled_at` starts
--   the current enablement period: only requests created after it are ever
--   offered to the worker, so switching on cannot approve a backlog.
--   token_hash is sha256 of the worker credential; NULL = no worker / revoked.
-- mac_payment_audit: who flipped the switch / rotated the credential, and when.
-- mac_payment_requests: one row per "Full amount received" UTR submission.
--   credited_utr is set only on approval and is UNIQUE, so a UTR can credit
--   exactly one order, ever. receipt_status is tracked apart from the payment,
--   so a failed WhatsApp send is retried without touching the money.
--
-- mac_worker_log: the worker's own log lines, shipped with each heartbeat
--   (request ids, outcomes, banks, error types — never SMS text). Kept 14 days.
--
-- Rollback: UPDATE mac_payment_settings SET enabled = 0, token_hash = NULL;
-- the tables can then be dropped at leisure — nothing else reads them.

CREATE TABLE IF NOT EXISTS mac_payment_settings (
    id TINYINT PRIMARY KEY,
    enabled TINYINT(1) NOT NULL DEFAULT 0,
    enabled_at DATETIME NULL,
    token_hash CHAR(64) NULL,
    token_created_at DATETIME NULL,
    last_seen_at DATETIME NULL,
    last_seen_info VARCHAR(255) NULL,
    last_event VARCHAR(255) NULL,
    last_event_at DATETIME NULL,
    updated_by VARCHAR(191) NULL,
    updated_at DATETIME NULL);
INSERT IGNORE INTO mac_payment_settings (id, enabled) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS mac_payment_audit (
    id INTEGER PRIMARY KEY AUTO_INCREMENT,
    action VARCHAR(32) NOT NULL,
    actor VARCHAR(191) NOT NULL,
    at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS mac_payment_requests (
    id INTEGER PRIMARY KEY AUTO_INCREMENT,
    order_id VARCHAR(64) NOT NULL,
    utr VARCHAR(64) NOT NULL,
    amount_paise BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    version INT NOT NULL DEFAULT 1,
    reason VARCHAR(64) NULL,
    created_at DATETIME NOT NULL,
    decided_at DATETIME NULL,
    credited_utr VARCHAR(64) NULL UNIQUE,
    sms_fingerprint CHAR(64) NULL UNIQUE,
    receipt_status VARCHAR(12) NULL,
    receipt_error VARCHAR(255) NULL,
    receipt_attempts INT NOT NULL DEFAULT 0,
    sms_at DATETIME NULL,       -- when the bank SMS arrived; sms_* added 2026-11-26 (v3 worker),
    sms_sender VARCHAR(32) NULL, -- the service ALTERs them onto an existing table
    sms_bank VARCHAR(16) NULL,
    sms_account VARCHAR(8) NULL,
    KEY idx_status (status, created_at),
    KEY idx_order (order_id),
    KEY idx_utr (utr));

CREATE TABLE IF NOT EXISTS mac_worker_log (
    id INTEGER PRIMARY KEY AUTO_INCREMENT,
    at DATETIME NOT NULL,
    level VARCHAR(8) NOT NULL,
    msg VARCHAR(300) NOT NULL,
    received_at DATETIME NOT NULL,
    KEY idx_received (received_at));
