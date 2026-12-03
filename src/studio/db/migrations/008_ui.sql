-- Phase 6: operator actions (idempotency and one-shot repay authorizations).
-- Statements are separated by semicolons. Migration comments must never contain
-- one (migrate.py splits the file on it), and no string literal may either.
--
-- CHECK audit:
--   exports.profile : already present in 007_assembly.sql ('sandbox','draft','final')
--   operator_actions.status : new table, CHECK ('started','succeeded','failed')
--   operator_actions.payload_json : CHECK (json_valid(payload_json))
--   operator_actions.result_json : CHECK (result_json IS NULL OR json_valid(result_json))
-- No existing table CHECK constraint is widened.

CREATE TABLE operator_actions(
  id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE,
  action TEXT NOT NULL,
  subject_kind TEXT NOT NULL,
  subject_id TEXT NOT NULL,
  payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
  result_json TEXT CHECK (result_json IS NULL OR json_valid(result_json)),
  status TEXT NOT NULL CHECK (status IN ('started','succeeded','failed')),
  consumed_at TEXT,
  created_at TEXT NOT NULL,
  finished_at TEXT
);

CREATE INDEX ix_operator_actions_lookup
  ON operator_actions(action, subject_kind, subject_id, status, consumed_at);
