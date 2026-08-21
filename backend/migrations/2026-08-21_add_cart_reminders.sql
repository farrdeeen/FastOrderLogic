-- Send ledger for the abandoned-cart WhatsApp reminder
-- (services/abandoned_cart_poller.py).
--
-- Run manually against the FOL database (this repo has no Alembic):
--   mysql -u <user> -p <db> < 2026-08-21_add_cart_reminders.sql
--
-- NOTE: services/abandoned_cart_poller.py runs this same CREATE TABLE IF NOT
-- EXISTS on first use, so the feature self-provisions on a fresh deploy even if
-- this file is never run by hand. This file exists for schema documentation /
-- review, same as the other files in this directory.
--
-- WHY THE PRIMARY KEY IS (cart_id, cart_updated_at) AND NOT cart_id:
--   `carts` holds exactly ONE row per customer (verified on live: 1210 carts,
--   1210 distinct customer_ids) and is reused forever — the store empties the
--   items on conversion instead of deleting the cart. So cart_id alone would
--   mean "this customer may be reminded once, ever". Keying on the cart's
--   activity watermark instead makes the claim self-scoping: the same
--   abandonment can never be sent twice (identical PK), while a genuinely new
--   abandonment months later moves updated_at and is a new row.
--
--   That composite key is also what makes the claim race-safe with no locking.
--   Schedulers run in EVERY Gunicorn worker, so a check-then-insert would
--   duplicate; a plain INSERT IGNORE cannot — exactly one worker gets
--   rowcount 1 and owns the send.

CREATE TABLE IF NOT EXISTS cart_reminders (
  cart_id          INT NOT NULL,
  cart_updated_at  DATETIME NOT NULL COMMENT 'the carts.updated_at watermark this reminder was sent for',
  customer_id      INT NULL,
  phone            VARCHAR(20) NULL COMMENT 'normalised 91XXXXXXXXXX actually messaged',
  status           VARCHAR(20) NOT NULL DEFAULT 'sending' COMMENT 'sending | sent | failed | not_on_whatsapp | skipped',
  product_label    VARCHAR(255) NULL COMMENT 'template {{2}} as sent, for auditing what the customer saw',
  wa_message_id    VARCHAR(128) NULL,
  error            VARCHAR(500) NULL,
  claimed_at       DATETIME NOT NULL,
  sent_at          DATETIME NULL,
  PRIMARY KEY (cart_id, cart_updated_at),
  KEY idx_cart_reminders_claimed (claimed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
