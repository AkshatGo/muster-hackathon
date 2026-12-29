-- 0005_journal_guard.sql
--
-- The journal is append-only, enforced by a trigger as well as by grants.
--
-- 0002 makes it append-only for the muster_app role by never granting UPDATE or DELETE.
-- That only works where roles exist. On hosted Postgres the application often connects
-- as the table owner, and an owner holds every privilege on its own tables -- so
-- "append-only" would quietly become a convention again. This trigger holds whoever is
-- connected:
--
-- * DELETE of a row is refused. Retention drops whole monthly partitions
--   (muster_drop_journal_partitions_before), which a row trigger does not see.
-- * UPDATE is refused unless it is a GDPR redaction: only payload and redacted_at
--   change, and redacted_at goes from empty to set. The hash chain still verifies
--   because the redacted payload keeps the digest the chain committed to.
-- * TRUNCATE is refused.

CREATE OR REPLACE FUNCTION muster_journal_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'the journal is append-only: rows cannot be deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'the journal is append-only: it cannot be truncated'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.redacted_at IS NULL
       AND NEW.redacted_at IS NOT NULL
       AND (to_jsonb(NEW) - 'payload' - 'redacted_at') = (to_jsonb(OLD) - 'payload' - 'redacted_at')
    THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'the journal is append-only: only a one-time redaction may change a row'
        USING ERRCODE = 'insufficient_privilege';
END
$$;

DROP TRIGGER IF EXISTS journal_append_only ON journal;
CREATE TRIGGER journal_append_only
    BEFORE UPDATE OR DELETE ON journal
    FOR EACH ROW EXECUTE FUNCTION muster_journal_guard();

DROP TRIGGER IF EXISTS journal_no_truncate ON journal;
CREATE TRIGGER journal_no_truncate
    BEFORE TRUNCATE ON journal
    FOR EACH STATEMENT EXECUTE FUNCTION muster_journal_guard();
