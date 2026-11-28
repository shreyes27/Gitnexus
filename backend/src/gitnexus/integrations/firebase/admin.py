"""Lazy Firebase Admin initialization and server-side ID-token verification."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any

from gitnexus.config.firebase import FirebaseConfigurationError, FirebaseSettings
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity, _IDENTITY_ISSUER


_JWT = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class FirebaseSDK:
    """Injectable SDK modules, allowing tests to avoid Firebase initialization."""

    admin: Any
    auth: Any
    credentials: Any
    firestore: Any


@dataclass(frozen=True)
class FirebaseSession:
    app: Any
    firestore_client: Any
    auth: Any
    firestore: Any


class FirebaseAdminGateway:
    """Initializes Admin services on demand and verifies user ID tokens."""

    def __init__(
        self,
        settings: FirebaseSettings | None = None,
        *,
        sdk: FirebaseSDK | None = None,
    ) -> None:
        self._settings = settings
        self._sdk = sdk
        self._session: FirebaseSession | None = None

    def initialize(self) -> FirebaseSession:
        """Create the Admin app and Firestore client once, on explicit use."""
        if self._session is not None:
            return self._session
        try:
            settings = self._settings or FirebaseSettings.from_environment()
        except FirebaseConfigurationError:
            raise FirebaseIntegrationError(
                "invalid_configuration", "Firebase configuration is missing or invalid."
            ) from None

        sdk = self._sdk or self._load_sdk()
        try:
            credential = sdk.credentials.ApplicationDefault()
            try:
                app = sdk.admin.get_app()
            except ValueError:
                app = None
            if app is not None:
                if getattr(app, "project_id", None) != settings.project_id:
                    _LOGGER.error(
                        "Firebase Admin initialization failed (exception_class=ProjectMismatch, reason=configured_project_mismatch)"
                    )
                    raise FirebaseIntegrationError(
                        "project_mismatch", "The initialized Firebase app targets a different project."
                    )
            else:
                app = sdk.admin.initialize_app(
                    credential, {"projectId": settings.project_id}
                )
            firestore_client = sdk.firestore.client(app=app)
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            _LOGGER.error(
                "Firebase Admin initialization failed (exception_class=%s, reason=%s)",
                type(error).__name__,
                _initialization_failure_reason(error),
            )
            raise FirebaseIntegrationError(
                "initialization_failed", "Firebase Admin could not be initialized."
            ) from None

        self._sdk = sdk
        self._session = FirebaseSession(
            app=app,
            firestore_client=firestore_client,
            auth=sdk.auth,
            firestore=sdk.firestore,
        )
        return self._session

    def verify_id_token(self, token: str) -> VerifiedFirebaseIdentity:
        """Verify a Firebase ID token with revocation checks and return its UID."""
        if not isinstance(token, str) or len(token) > 8_192 or not _JWT.fullmatch(token):
            _LOGGER.warning(
                "Firebase ID-token verification rejected (exception_class=InputValidation, reason=malformed_token_shape)"
            )
            raise FirebaseIntegrationError("invalid_token", "Firebase ID token is invalid.")
        session = self.initialize()
        try:
            claims = session.auth.verify_id_token(
                token, app=session.app, check_revoked=True
            )
        except Exception as error:
            category = _token_error_category(error)
            reason = _token_error_reason(error)
            _LOGGER.warning(
                "Firebase ID-token verification failed (exception_class=%s, cause_class=%s, reason=%s)",
                type(error).__name__,
                _token_cause_class(error),
                reason,
            )
            if reason in {"audience_mismatch", "issuer_mismatch"}:
                category = "project_mismatch"
            raise FirebaseIntegrationError(category, "Firebase ID token could not be verified.") from None
        if not isinstance(claims, dict):
            raise FirebaseIntegrationError("invalid_token", "Firebase ID token could not be verified.")
        uid = claims.get("uid")
        if uid is None:
            uid = claims.get("sub")
        try:
            return VerifiedFirebaseIdentity._from_verified_claims(
                uid, getattr(session.app, "project_id", None), issuer=_IDENTITY_ISSUER
            )
        except ValueError as error:
            _LOGGER.warning(
                "Firebase ID-token verification failed (exception_class=%s, reason=verified_subject_invalid)",
                type(error).__name__,
            )
            raise FirebaseIntegrationError("invalid_token", "Firebase ID token could not be verified.") from None

    @staticmethod
    def _load_sdk() -> FirebaseSDK:
        try:
            import firebase_admin
            from firebase_admin import auth, credentials, firestore
        except ImportError:
            raise FirebaseIntegrationError(
                "dependency_missing", "Install the optional Firebase backend dependency to enable Firebase integration."
            ) from None
        except Exception:
            raise FirebaseIntegrationError(
                "dependency_unavailable", "Firebase Admin SDK could not be loaded safely."
            ) from None
        return FirebaseSDK(
            admin=firebase_admin,
            auth=auth,
            credentials=credentials,
            firestore=firestore,
        )


def _token_error_category(error: Exception) -> str:
    name = type(error).__name__
    if name in {
        "InvalidIdTokenError", "ExpiredIdTokenError", "RevokedIdTokenError",
        "UserDisabledError", "UserNotFoundError", "InvalidArgumentError",
    }:
        return "invalid_token"
    if name in {
        "CertificateFetchError", "TransportError", "RefreshError",
        "DefaultCredentialsError", "GoogleAuthError",
    }:
        return "auth_service_unavailable"
    if name in {"PermissionDenied", "Forbidden"}:
        return "permission_denied"
    return "auth_service_unavailable"


def _token_error_reason(error: Exception) -> str:
    """Return a fixed diagnostic label from SDK errors without logging their text."""
    errors = _exception_chain(error)
    names = {type(item).__name__ for item in errors}
    messages = " ".join(str(item).casefold() for item in errors)
    if "ExpiredIdTokenError" in names:
        return "expired"
    if "RevokedIdTokenError" in names:
        return "revoked"
    if "UserDisabledError" in names:
        return "user_disabled"
    if "CertificateFetchError" in names:
        return "certificate_fetch_or_network_failure"

    # Firebase Admin's InvalidIdTokenError includes the failed claim/type in its
    # message or nested cause. Inspect text only to select a fixed label; never emit it.
    if "audience" in messages or '"aud"' in messages:
        return "audience_mismatch"
    if "issuer" in messages or '"iss"' in messages:
        return "issuer_mismatch"
    if any(phrase in messages for phrase in ("too early", "issued in the future", "issued at", '"iat"', "iat claim")):
        return "issued_at_or_clock_skew"
    if "expired" in messages:
        return "expired"
    if "signature" in messages or "no matching key" in messages or '"kid"' in messages:
        return "signature_verification_failure"
    if "algorithm" in messages:
        return "unsupported_token_algorithm"
    if "subject" in messages or '"sub"' in messages:
        return "invalid_subject"
    if "segment" in messages or "decode" in messages or "malformed" in messages:
        return "malformed_jwt"
    if "custom token" in messages:
        return "custom_token_used_instead_of_id_token"
    if names.intersection({"InvalidIdTokenError", "ExpiredIdTokenError", "RevokedIdTokenError"}):
        return "invalid_id_token"
    if names.intersection({"DefaultCredentialsError", "RefreshError", "InvalidValue"}):
        return "credential_configuration_or_refresh_failure"
    return "firebase_verification_service_failure"


def _exception_chain(error: Exception) -> tuple[Exception, ...]:
    chain: list[Exception] = []
    seen: set[int] = set()
    current: Exception | None = error
    while isinstance(current, Exception) and id(current) not in seen and len(chain) < 6:
        chain.append(current)
        seen.add(id(current))
        nested = getattr(current, "cause", None) or current.__cause__ or current.__context__
        current = nested if isinstance(nested, Exception) else None
    return tuple(chain)


def _token_cause_class(error: Exception) -> str:
    chain = _exception_chain(error)
    return type(chain[-1]).__name__ if len(chain) > 1 else "None"


def _initialization_failure_reason(error: Exception) -> str:
    name = type(error).__name__
    if name in {"DefaultCredentialsError", "RefreshError", "InvalidValue"}:
        return "application_default_credentials_failure"
    if name in {"TransportError", "CertificateFetchError", "ConnectionError", "Timeout"}:
        return "google_service_network_failure"
    return "admin_initialization_failure"
