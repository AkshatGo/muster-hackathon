-- 0006_api_key_lookup.sql
--
-- Finding an API key by its hash.
--
-- Every other query knows its tenant before it runs. Authenticating a key does not: the
-- key is what says which workspace the caller belongs to. Under tenant isolation alone
-- that lookup sees nothing, and no key could ever authenticate as a role without
-- BYPASSRLS.
--
-- This adds a second, read-only policy to api_keys only. It applies while the
-- transaction-local setting muster.key_lookup is 'on', which the application sets for
-- the single SELECT by hash and clears immediately after; it never permits a write,
-- and it opens no other table. Only peppered hashes are stored, so what it can expose
-- is a row of hashes and metadata, never a usable key.

DROP POLICY IF EXISTS key_lookup ON api_keys;
CREATE POLICY key_lookup ON api_keys
    FOR SELECT
    USING (current_setting('muster.key_lookup', true) = 'on');
