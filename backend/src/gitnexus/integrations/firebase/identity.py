"""Identity value created only after Firebase Admin verifies an ID token."""

from __future__ import annotations

from dataclasses import dataclass
import re


_UID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_IDENTITY_ISSUER = object()


@dataclass(frozen=True, init=False)
class VerifiedFirebaseIdentity:
    """A verified Firebase subject, not a client-supplied user identifier."""

    uid: str
    project_id: str

    @classmethod
    def _from_verified_claims(
        cls, uid: object, project_id: object, *, issuer: object
    ) -> VerifiedFirebaseIdentity:
        if issuer is not _IDENTITY_ISSUER:
            raise ValueError("identity must be issued by the Firebase verifier")
        if not isinstance(uid, str) or not _UID.fullmatch(uid):
            raise ValueError("verified Firebase identity has an invalid subject")
        if not isinstance(project_id, str) or not project_id:
            raise ValueError("verified Firebase identity has an invalid project")
        identity = object.__new__(cls)
        object.__setattr__(identity, "uid", uid)
        object.__setattr__(identity, "project_id", project_id)
        return identity

