-- 05_api.sql
-- Служебные объекты, необходимые backend-приложению.

-- Инвалидация JWT access-токенов при logout (ТЗ п.1).
CREATE TABLE IF NOT EXISTS "revoked_tokens" (
  "jti" uuid PRIMARY KEY,
  "user_id" bigint,
  "expires_at" timestamptz NOT NULL,
  "revoked_at" timestamptz NOT NULL DEFAULT (now())
);

ALTER TABLE "revoked_tokens"
  ADD FOREIGN KEY ("user_id") REFERENCES "users" ("user_id") ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS idx_revoked_tokens_expires ON revoked_tokens (expires_at);
