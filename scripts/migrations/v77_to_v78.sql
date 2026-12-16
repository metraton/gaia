-- gaia-compat: breaking
-- Migration v77 -> v78: a signed script runs once; no standing script grant survives.
--
-- approval_grants rows of scope SCOPE_SCRIPT were written on every signed run
-- of a script file and freed any later run of the unchanged file, with any
-- arguments, from any turn. The code no longer writes or reads them; every
-- one still live is revoked here, with the reason in failure_reason, so
-- `gaia approvals list` shows none live and says why.
--
-- Breaking: it rewrites existing rows. Older code still writes and honours
-- new SCOPE_SCRIPT rows, which is the behaviour this version withdraws.

UPDATE approval_grants
SET status = 'REVOKED',
    revoked_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
    failure_reason = 'revoked by migration v78: a signed script runs once and frees no later run'
WHERE scope = 'SCOPE_SCRIPT' AND status = 'PENDING';
