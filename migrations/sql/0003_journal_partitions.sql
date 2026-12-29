-- 0003_journal_partitions.sql
--
-- The journal grows for as long as a customer keeps evidence, and every query against
-- it is bounded by time (an audit window, a task's entries, a retention sweep). So it
-- is partitioned by month: retention becomes DROP PARTITION rather than a long DELETE,
-- and a 400-day export never scans years of history.
--
-- Run this before volume grows. It rebuilds the table, so it takes a lock proportional
-- to the data already present; on an empty or small install it is instant.
--
-- Every step is guarded, because an unguarded version of this file is dangerous: run
-- twice, it renamed the partitioned journal out of the way, built a fresh one, found
-- the partition names already taken, and left a partitioned table with no partitions --
-- at which point every write fails with "no partition of relation journal found". The
-- migration ledger should stop a second run, but a migration this destructive must not
-- rely on bookkeeping to be safe.

-- Step 1: rename the old table out of the way, but only if it is still an ordinary
-- table. If the journal is already partitioned there is nothing to convert.
DO $$
BEGIN
    IF (SELECT relkind FROM pg_class WHERE relname = 'journal' AND relnamespace = current_schema()::regnamespace) = 'r' THEN
        EXECUTE 'ALTER TABLE journal RENAME TO journal_unpartitioned';
        EXECUTE 'ALTER TABLE journal_unpartitioned RENAME CONSTRAINT pk_journal TO pk_journal_unpartitioned';
        EXECUTE 'ALTER TABLE journal_unpartitioned RENAME CONSTRAINT uq_journal_workspace_id_task_id_seq TO uq_journal_unpartitioned_seq';
        EXECUTE 'ALTER INDEX IF EXISTS ix_journal_task RENAME TO ix_journal_unpartitioned_task';
        EXECUTE 'ALTER INDEX IF EXISTS ix_journal_idempotency RENAME TO ix_journal_unpartitioned_idem';
        EXECUTE 'ALTER INDEX IF EXISTS ix_journal_type_created RENAME TO ix_journal_unpartitioned_type';
        EXECUTE 'ALTER INDEX IF EXISTS ix_journal_drill RENAME TO ix_journal_unpartitioned_drill';
    END IF;
END
$$;

-- Step 2: the partitioned journal.
CREATE TABLE IF NOT EXISTS journal (
    id BIGSERIAL NOT NULL,
    workspace_id VARCHAR(64) NOT NULL,
    task_id VARCHAR(64) NOT NULL,
    seq INTEGER NOT NULL,
    type VARCHAR(40) NOT NULL,
    line_id VARCHAR(64),
    idempotency_key VARCHAR(64),
    intent_id VARCHAR(64),
    work_order_id VARCHAR(64),
    drill_id VARCHAR(64),
    actor_id VARCHAR(64),
    tool VARCHAR(100),
    target VARCHAR(300),
    payload JSONB NOT NULL,
    payload_hash VARCHAR(64) NOT NULL,
    prev_hash VARCHAR(64) NOT NULL,
    entry_hash VARCHAR(64) NOT NULL,
    cost_usd NUMERIC(18, 6) NOT NULL,
    amount_usd NUMERIC(18, 6),
    is_drill BOOLEAN NOT NULL,
    redacted_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_journal PRIMARY KEY (id, created_at),
    -- The sequence is unique per task, which is what stops two writers forking a chain.
    CONSTRAINT uq_journal_workspace_id_task_id_seq
        UNIQUE (workspace_id, task_id, seq, created_at)
) PARTITION BY RANGE (created_at);

CREATE INDEX IF NOT EXISTS ix_journal_task ON journal (workspace_id, task_id, seq);
CREATE INDEX IF NOT EXISTS ix_journal_idempotency ON journal (workspace_id, idempotency_key);
CREATE INDEX IF NOT EXISTS ix_journal_type_created ON journal (workspace_id, type, created_at);
CREATE INDEX IF NOT EXISTS ix_journal_drill ON journal (workspace_id, is_drill);

-- Create the partition a timestamp belongs to, if it does not exist yet. Called by the
-- maintenance job each month and by the writer as a safety net.
-- `SET search_path FROM CURRENT` pins the schema this migration ran in into the
-- function, so the partitions it creates always land beside the journal it belongs to
-- rather than wherever a later caller's search_path happens to point.
CREATE OR REPLACE FUNCTION muster_ensure_journal_partition(at timestamptz)
RETURNS text LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    start_at date := date_trunc('month', at)::date;
    end_at date := (date_trunc('month', at) + interval '1 month')::date;
    name text := format('journal_%s', to_char(start_at, 'YYYY_MM'));
BEGIN
    -- Attached already: nothing to do.
    IF EXISTS (
        SELECT 1
        FROM pg_inherits i
        JOIN pg_class child ON child.oid = i.inhrelid
        JOIN pg_class parent ON parent.oid = i.inhparent
        WHERE parent.relname = 'journal' AND child.relname = name
    ) THEN
        RETURN name;
    END IF;

    -- A relation of that name exists but is not a partition of this journal. Creating
    -- one would fail; ignoring it would leave a month with nowhere to write. Say so.
    IF to_regclass(name) IS NOT NULL THEN
        RAISE EXCEPTION
            'relation % exists but is not a partition of journal; detach or drop it before continuing',
            name;
    END IF;

    EXECUTE format(
        'CREATE TABLE %I PARTITION OF journal FOR VALUES FROM (%L) TO (%L)',
        name, start_at, end_at
    );
    PERFORM muster_grant_if_role(format('GRANT SELECT, INSERT ON %I TO muster_app', name), 'muster_app');
    PERFORM muster_grant_if_role(format('GRANT SELECT ON %I TO muster_readonly', name), 'muster_readonly');
    RETURN name;
END
$$;

-- Drop whole months once they are past the retention window. Evidence a customer has
-- committed to keeping lives in their export, not only in the live table.
CREATE OR REPLACE FUNCTION muster_drop_journal_partitions_before(cutoff date)
RETURNS integer LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    partition record;
    dropped integer := 0;
BEGIN
    FOR partition IN
        SELECT c.relname AS name
        FROM pg_class c
        JOIN pg_inherits i ON i.inhrelid = c.oid
        JOIN pg_class parent ON parent.oid = i.inhparent
        WHERE parent.relname = 'journal'
          AND c.relname < format('journal_%s', to_char(cutoff, 'YYYY_MM'))
    LOOP
        EXECUTE format('DROP TABLE %I', partition.name);
        dropped := dropped + 1;
    END LOOP;
    RETURN dropped;
END
$$;

-- This month, next month, and the month the existing rows came from.
SELECT muster_ensure_journal_partition(now());
SELECT muster_ensure_journal_partition(now() + interval '1 month');

-- Step 3: a partition for every month the existing rows came from, then copy them
-- across and drop the old table. All of it is skipped when there is nothing to convert.
DO $$
DECLARE
    moment timestamptz;
BEGIN
    IF to_regclass('journal_unpartitioned') IS NULL THEN
        RETURN;
    END IF;

    FOR moment IN
        SELECT DISTINCT date_trunc('month', created_at) FROM journal_unpartitioned
    LOOP
        PERFORM muster_ensure_journal_partition(moment);
    END LOOP;

    INSERT INTO journal (
        workspace_id, task_id, seq, type, line_id, idempotency_key, intent_id,
        work_order_id, drill_id, actor_id, tool, target, payload, payload_hash,
        prev_hash, entry_hash, cost_usd, amount_usd, is_drill, redacted_at, created_at
    )
    SELECT
        workspace_id, task_id, seq, type, line_id, idempotency_key, intent_id,
        work_order_id, drill_id, actor_id, tool, target, payload, payload_hash,
        prev_hash, entry_hash, cost_usd, amount_usd, is_drill, redacted_at, created_at
    FROM journal_unpartitioned;

    DROP TABLE journal_unpartitioned;
END
$$;

ALTER TABLE journal ENABLE ROW LEVEL SECURITY;
ALTER TABLE journal FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON journal;
CREATE POLICY tenant_isolation ON journal
    USING (workspace_id = muster_current_workspace())
    WITH CHECK (workspace_id = muster_current_workspace());
SELECT muster_grant_if_role('GRANT SELECT, INSERT ON journal TO muster_app', 'muster_app');
SELECT muster_grant_if_role('GRANT SELECT ON journal TO muster_readonly', 'muster_readonly');
SELECT muster_grant_if_role(
    'GRANT UPDATE (payload, redacted_at) ON journal TO muster_migrator', 'muster_migrator'
);
