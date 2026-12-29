"""First boot on a host with no shell: a workspace, its first admin, an agent key.

Everything comes from secrets the operator sets, and the keys are stored only as
peppered hashes -- nothing here prints a credential. Running it on every boot is safe:
it adds what is missing and changes nothing that exists.

    MUSTER_BOOTSTRAP_WORKSPACE=acme
    MUSTER_BOOTSTRAP_ADMIN_EMAIL=you@acme.com
    MUSTER_BOOTSTRAP_ADMIN_KEY=msk_...      # sign in to the console with this
    MUSTER_BOOTSTRAP_AGENT_KEY=msk_...      # optional: what your agent authenticates with
    MUSTER_SEED_DEMO=true                   # optional: the demo returns queue and people
"""

from __future__ import annotations

from typing import Any

from muster.api.auth import KEY_PREFIX, hash_key
from muster.api.deps import Runtime
from muster.errors import ConfigError
from muster.journal.repo import WorkspaceRepo
from muster.logging import get_logger

logger = get_logger(__name__)

ADMIN_ROLES = ["admin", "signer", "reviewer", "auditor"]


def _check_key(name: str, value: str) -> None:
    if not value.startswith(KEY_PREFIX) or len(value) < len(KEY_PREFIX) + 32:
        raise ConfigError(f"{name} must start with {KEY_PREFIX} and carry at least 32 characters")


async def bootstrap(runtime: Runtime) -> dict[str, Any]:
    settings = runtime.settings
    workspace_id = settings.bootstrap_workspace
    if not workspace_id:
        return {"bootstrapped": False}
    done: dict[str, Any] = {"bootstrapped": True, "workspace_id": workspace_id}

    if settings.seed_demo:
        from muster.demo import seed

        done["demo"] = await seed(runtime, workspace_id=workspace_id)

    pepper = settings.secret_key.get_secret_value()
    async with runtime.database.session(workspace_id) as session:
        repo = WorkspaceRepo(session)
        await repo.ensure(workspace_id=workspace_id, name=workspace_id)
        if settings.bootstrap_admin_email and settings.bootstrap_admin_key:
            raw = settings.bootstrap_admin_key.get_secret_value()
            _check_key("MUSTER_BOOTSTRAP_ADMIN_KEY", raw)
            admin = await repo.add_actor(
                workspace_id=workspace_id,
                email=settings.bootstrap_admin_email.lower(),
                roles=ADMIN_ROLES,
            )
            digest = hash_key(raw, pepper=pepper)
            if await repo.api_key_by_hash(digest) is None:
                await repo.create_api_key(
                    workspace_id=workspace_id,
                    name="bootstrap-admin",
                    role="admin",
                    key_hash=digest,
                    actor_id=admin.id,
                )
                done["admin_key"] = "created"
            done["admin"] = admin.email
        if settings.bootstrap_agent_key:
            raw = settings.bootstrap_agent_key.get_secret_value()
            _check_key("MUSTER_BOOTSTRAP_AGENT_KEY", raw)
            digest = hash_key(raw, pepper=pepper)
            if await repo.api_key_by_hash(digest) is None:
                await repo.create_api_key(
                    workspace_id=workspace_id, name="bootstrap-agent", role="agent", key_hash=digest
                )
                done["agent_key"] = "created"
    logger.info("bootstrap complete", **{k: v for k, v in done.items() if k != "demo"})
    return done
