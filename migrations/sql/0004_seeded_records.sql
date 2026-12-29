-- 0004_seeded_records.sql
--
-- A place for records seeded by `muster seed`, so a freshly deployed stack can be
-- driven through the API instead of only from a local process.
--
-- This is deliberately not a connector. A real deployment supplies a RecordFetcher that
-- reads its own system of record, and leaves this column empty; the trusted-record rule
-- applies either way, which is why seeded records that no trusted process touched still
-- produce no lines.

ALTER TABLE record_sources
    ADD COLUMN IF NOT EXISTS sample_records JSONB NOT NULL DEFAULT '{}'::jsonb;
