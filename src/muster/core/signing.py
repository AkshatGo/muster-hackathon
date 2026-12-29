"""Ed25519 signatures over the plan a person signed.

The approval hash proves a work order has not changed since it was signed, but a hash
alone can be recomputed by anyone able to edit the database. The signature cannot: it
needs a key that lives outside the database, and an auditor can check it with the public
half without being trusted with anything secret.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

PLAN_DOMAIN = b"muster.plan.v1\n"
EXPORT_SIGNATURE_DOMAIN = b"muster.evidence.v1\n"


class PlanSigner:
    """Signs with a key derived from the deployment's secret, so nothing new to manage."""

    def __init__(self, secret: str) -> None:
        seed = HKDF(
            algorithm=SHA256(), length=32, salt=None, info=b"muster.ed25519.plan-signer.v1"
        ).derive(secret.encode())
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        raw = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.public_key = base64.b64encode(raw).decode()
        self.key_id = hashlib.sha256(raw).hexdigest()[:16]

    def sign(self, message: str, *, domain: bytes = PLAN_DOMAIN) -> dict[str, str]:
        return {
            "algorithm": "Ed25519",
            "key_id": self.key_id,
            "value": base64.b64encode(self._key.sign(domain + message.encode())).decode(),
        }

    def verify(self, message: str, signature: Any, *, domain: bytes = PLAN_DOMAIN) -> bool:
        return verify(message, signature, public_key=self.public_key, domain=domain)

    def describe(self) -> dict[str, str]:
        return {
            "algorithm": "Ed25519",
            "key_id": self.key_id,
            "public_key": self.public_key,
            "plan_domain": PLAN_DOMAIN.decode(),
            "evidence_domain": EXPORT_SIGNATURE_DOMAIN.decode(),
        }


def verify(message: str, signature: Any, *, public_key: str, domain: bytes = PLAN_DOMAIN) -> bool:
    """Check a signature with only the public key -- what an outside auditor runs."""
    if not isinstance(signature, dict) or signature.get("algorithm") != "Ed25519":
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key))
        key.verify(base64.b64decode(str(signature.get("value"))), domain + message.encode())
    except (InvalidSignature, ValueError):
        return False
    return True
