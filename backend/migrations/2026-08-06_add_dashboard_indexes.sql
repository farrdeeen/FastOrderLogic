-- Dashboard read indexes: every period filter on the dashboard is currently a
-- full table scan.
--
-- ALREADY APPLIED to production on 2026-08-06 (orders 150 ms, chat_messages
-- 276 ms). Kept here as the record of the change and for any other environment.
--
-- Run manually against the FOL database (this repo has no Alembic).
--
--   mysql -u <user> -p <db> < 2026-08-06_add_dashboard_indexes.sql
--
-- Safe on a live table: both are plain secondary indexes, created in place by
-- InnoDB's online DDL, and the tables are small (orders ~8.9k rows,
-- chat_messages ~44.5k). Expect this to finish in well under a second. Nothing
-- reads these by name, so dropping them again is equally safe.
--
-- Why these two specifically (measured 2026-08-06 against production):
--   * orders has NO index on created_at. It appears as the 4th column of
--     idx_orders_wa_notify (send_whatsapp, whatsapp_notified, order_status,
--     created_at), which cannot serve a bare `created_at >= ?` — so every
--     period-filtered query in /dashboard/sales-overview scans the whole table.
--   * chat_messages is indexed on (session_id, timestamp) but not on timestamp
--     alone, so the AI-spend query — `timestamp >= ?` with no session — scans
--     all 44.5k rows (measured 49-61 ms of a ~400 ms endpoint).
--
-- Measured effect: orders went from scanning 8,333 rows to a 477-row range seek.
-- chat_messages only helps the SHORT windows: "Today" drops from 43,942 rows to
-- 364, but at 15 days the filter already covers 37% of the table (and 99% at 90
-- days), so the optimiser correctly ignores the index and scans. That is the
-- right plan, not a failure — and Today is the one period every non-super-admin
-- sees, so the index earns its place on the busiest query.
--
-- MySQL 8.0 does not support IF NOT EXISTS on CREATE INDEX. Re-running this
-- errors with "Duplicate key name", which is harmless — it means the index is
-- already there.

CREATE INDEX idx_orders_created ON orders (created_at);

CREATE INDEX idx_msg_timestamp ON chat_messages (timestamp);
