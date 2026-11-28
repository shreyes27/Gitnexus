"""UID-scoped Firestore data access; no Firebase SDK import at module load."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import hashlib
import re
from dataclasses import fields
from typing import Any, Mapping

from gitnexus.core.contracts.ci_failure import CIFailureReport
from gitnexus.core.contracts.commit_impact import CommitImpactReport
from gitnexus.core.contracts.contribution import ContributionReport
from gitnexus.core.contracts.duplicate_issues import DuplicateIssueReport
from gitnexus.core.contracts.pr_review import PRReviewReport
from gitnexus.core.contracts.repo_health import RepoHealthReport
from gitnexus.integrations.firebase.admin import FirebaseSession
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity


_OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,37}[A-Za-z0-9]$|^[A-Za-z0-9]$")
_REPOSITORY = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_DOCUMENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_TOOLS = {
    "repo_health_check", "duplicate_issue_detector", "commit_impact_analyzer",
    "ci_failure_diagnoser", "pr_review_analyzer", "contribution_analyzer",
}
_REPORT_CONTRACTS = {
    "repo_health_check": RepoHealthReport,
    "duplicate_issue_detector": DuplicateIssueReport,
    "commit_impact_analyzer": CommitImpactReport,
    "ci_failure_diagnoser": CIFailureReport,
    "pr_review_analyzer": PRReviewReport,
    "contribution_analyzer": ContributionReport,
}
_FORBIDDEN_FIELD_PARTS = (
    "token", "secret", "password", "passwd", "privatekey", "apikey",
    "credential", "serviceaccount", "authorization",
)
_SECRET_VALUE = re.compile(
    r'''(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._~+/=-]{8,}|[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b|-----BEGIN [^-]*PRIVATE KEY-----|(?:password|passwd|secret|api[_-]?key|access[_-]?token|private[_-]?key|credential)\s*[:=]\s*(?:"[^"\r\n]+"|'[^'\r\n]+'|[^\s,;]+)'''
)
_MAX_REPORT_BYTES = 512 * 1024


@dataclass(frozen=True)
class SavedRepository:
    owner: str
    repository: str
    updated_at: Any = None


@dataclass(frozen=True)
class SavedAnalysisReport:
    report_id: str
    tool: str
    repository: str
    created_at: Any
    report: dict[str, Any]
    already_saved: bool = False


class FirestoreRepository:
    """Small persistence boundary rooted at `users/{verified_uid}`."""

    def __init__(self, session: FirebaseSession) -> None:
        self._client = session.firestore_client
        self._project_id = getattr(session.app, "project_id", None)
        self._server_timestamp = session.firestore.SERVER_TIMESTAMP
        # The Firestore query API accepts the documented direction string;
        # avoid relying on Query being re-exported by firebase_admin.firestore.
        self._descending = "DESCENDING"

    def ensure_user_profile(self, identity: VerifiedFirebaseIdentity) -> None:
        """Create an identity-owned root marker without collecting profile PII."""
        user_ref = self._user_ref(identity)
        try:
            snapshot = user_ref.get()
            if snapshot.exists:
                data = snapshot.to_dict()
                if not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("created_at") is None:
                    raise FirebaseIntegrationError("invalid_data", "Stored user record is malformed.")
            else:
                user_ref.set({"schema_version": 1, "created_at": self._server_timestamp})
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None

    def save_repository(
        self, identity: VerifiedFirebaseIdentity, owner: str, repository: str
    ) -> SavedRepository:
        _validate_repository(owner, repository)
        record = {"owner": owner, "repository": repository}
        try:
            self.ensure_user_profile(identity)
            self._user_ref(identity).collection("repositories").document(
                _repository_id(owner, repository)
            ).set({**record, "updated_at": self._server_timestamp}, merge=True)
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None
        return SavedRepository(owner, repository)

    def list_repositories(
        self, identity: VerifiedFirebaseIdentity, *, limit: int = 100
    ) -> tuple[SavedRepository, ...]:
        _validate_limit("repository limit", limit, 1, 100)
        try:
            snapshots = self._user_ref(identity).collection("repositories").limit(limit).stream()
            values: list[SavedRepository] = []
            for snapshot in snapshots:
                data = snapshot.to_dict()
                if not isinstance(data, dict):
                    raise FirebaseIntegrationError("invalid_data", "Stored repository data is malformed.")
                owner, repository = data.get("owner"), data.get("repository")
                _validate_repository(owner, repository)
                if snapshot.id != _repository_id(owner, repository):
                    raise FirebaseIntegrationError("invalid_data", "Stored repository data is malformed.")
                values.append(SavedRepository(owner, repository, data.get("updated_at")))
            return tuple(sorted(values, key=lambda item: (item.owner.casefold(), item.repository.casefold())))
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None

    def save_report(
        self,
        identity: VerifiedFirebaseIdentity,
        report: Mapping[str, Any] | Any,
    ) -> SavedAnalysisReport:
        """Persist an explicit structured report after ownership and size checks."""
        if hasattr(report, "to_dict") and callable(report.to_dict):
            report = report.to_dict()
        elif hasattr(report, "__dataclass_fields__"):
            report = asdict(report)
        if not isinstance(report, Mapping):
            raise FirebaseIntegrationError("invalid_input", "Analysis report must be a structured object.")
        _validate_json_shape(report)
        try:
            serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
            normalized = json.loads(serialized)
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise FirebaseIntegrationError("invalid_input", "Analysis report is not valid bounded JSON data.") from None
        if not isinstance(normalized, dict):
            raise FirebaseIntegrationError("invalid_input", "Analysis report must be a structured object.")
        if len(json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > _MAX_REPORT_BYTES:
            raise FirebaseIntegrationError("size_limit", "Analysis report exceeds the Firestore storage limit.")
        if _contains_credential_field(normalized) or _SECRET_VALUE.search(serialized):
            raise FirebaseIntegrationError("sensitive_data", "Analysis reports cannot contain credential fields.")
        tool, repository = normalized.get("tool"), normalized.get("repository")
        if tool not in _REPORT_CONTRACTS or not isinstance(repository, str) or repository.count("/") != 1:
            raise FirebaseIntegrationError("invalid_input", "Analysis report does not match a supported report contract.")
        _validate_report_contract(tool, normalized)
        owner, repository_name = repository.split("/", 1)
        _validate_repository(owner, repository_name)

        identity_data = dict(normalized)
        # The health analyzer's timestamp describes when it ran, not report identity.
        identity_data.pop("analyzed_at", None)
        identity_json = json.dumps(
            identity_data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        report_id = "report_" + hashlib.sha256(identity_json.encode("utf-8")).hexdigest()
        report_ref = self._user_ref(identity).collection("analysis_reports").document(report_id)

        record = {
            "report_id": report_id,
            "tool": tool,
            "repository": repository,
            "created_at": self._server_timestamp,
            "report": normalized,
        }
        try:
            self.ensure_user_profile(identity)
            snapshot = report_ref.get()
            if snapshot.exists:
                return _parse_report_record(report_id, snapshot.to_dict(), already_saved=True)
            report_ref.set(record)
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None
        return SavedAnalysisReport(report_id, tool, repository, None, normalized)

    def get_report(
        self, identity: VerifiedFirebaseIdentity, report_id: str
    ) -> SavedAnalysisReport | None:
        if not isinstance(report_id, str) or not _DOCUMENT_ID.fullmatch(report_id):
            raise FirebaseIntegrationError("invalid_input", "Analysis report identifier is invalid.")
        try:
            snapshot = self._user_ref(identity).collection("analysis_reports").document(report_id).get()
            if not snapshot.exists:
                return None
            return _parse_report_record(report_id, snapshot.to_dict())
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None

    def list_reports(
        self, identity: VerifiedFirebaseIdentity, *, limit: int = 50
    ) -> tuple[SavedAnalysisReport, ...]:
        _validate_limit("report limit", limit, 1, 100)
        try:
            query = self._user_ref(identity).collection("analysis_reports")
            snapshots = query.order_by("created_at", direction=self._descending).limit(limit).stream()
            return tuple(_parse_report_record(snapshot.id, snapshot.to_dict()) for snapshot in snapshots)
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None

    def delete_report(
        self, identity: VerifiedFirebaseIdentity, report_id: str
    ) -> bool:
        if not isinstance(report_id, str) or not _DOCUMENT_ID.fullmatch(report_id):
            raise FirebaseIntegrationError("invalid_input", "Analysis report identifier is invalid.")
        try:
            report_ref = self._user_ref(identity).collection("analysis_reports").document(report_id)
            snapshot = report_ref.get()
            if not snapshot.exists:
                return False
            _parse_report_record(report_id, snapshot.to_dict())
            report_ref.delete()
            return True
        except FirebaseIntegrationError:
            raise
        except Exception as error:
            raise _safe_firestore_error(error) from None

    def _user_ref(self, identity: VerifiedFirebaseIdentity) -> Any:
        if not isinstance(identity, VerifiedFirebaseIdentity):
            raise FirebaseIntegrationError(
                "unauthenticated", "A verified Firebase identity is required."
            )
        if not self._project_id:
            raise FirebaseIntegrationError(
                "invalid_configuration", "Firestore project context is unavailable."
            )
        if identity.project_id != self._project_id:
            raise FirebaseIntegrationError(
                "unauthenticated", "A verified Firebase identity for this Firebase project is required."
            )
        return self._client.collection("users").document(identity.uid)


def _parse_report_record(
    report_id: str, raw: Any, *, already_saved: bool = False
) -> SavedAnalysisReport:
    if not isinstance(raw, dict) or set(raw) != {
        "report_id", "tool", "repository", "created_at", "report"
    }:
        raise FirebaseIntegrationError("invalid_data", "Stored analysis report is malformed.")
    tool, repository, report = raw.get("tool"), raw.get("repository"), raw.get("report")
    if (
        raw.get("report_id") != report_id or tool not in _TOOLS
        or tool not in _REPORT_CONTRACTS
        or not isinstance(repository, str) or repository.count("/") != 1
        or not isinstance(report, dict) or report.get("tool") != tool
        or report.get("repository") != repository or _contains_credential_field(report)
        or raw.get("created_at") is None
    ):
        raise FirebaseIntegrationError("invalid_data", "Stored analysis report is malformed.")
    try:
        _validate_json_shape(report)
        _validate_report_contract(tool, report)
    except FirebaseIntegrationError:
        raise FirebaseIntegrationError("invalid_data", "Stored analysis report is malformed.") from None
    owner, name = repository.split("/", 1)
    try:
        _validate_repository(owner, name)
        serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
        if len(serialized.encode("utf-8")) > _MAX_REPORT_BYTES or _SECRET_VALUE.search(serialized):
            raise ValueError
    except FirebaseIntegrationError:
        raise FirebaseIntegrationError("invalid_data", "Stored analysis report is malformed.") from None
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise FirebaseIntegrationError("invalid_data", "Stored analysis report is malformed.") from None
    return SavedAnalysisReport(report_id, tool, repository, raw.get("created_at"), report, already_saved)


def _contains_credential_field(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            (isinstance(key, str) and _is_sensitive_field_name(key))
            or _contains_credential_field(child)
            for key, child in value.items()
        )
    if isinstance(value, list):
        return any(_contains_credential_field(item) for item in value)
    return False


def _is_sensitive_field_name(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
    return any(part in normalized for part in _FORBIDDEN_FIELD_PARTS)


def _validate_report_contract(tool: str, report: Mapping[str, Any]) -> None:
    expected = {field.name for field in fields(_REPORT_CONTRACTS[tool])}
    if set(report) != expected:
        raise FirebaseIntegrationError(
            "invalid_input", "Analysis report does not match its supported tool contract."
        )


def _validate_json_shape(value: Any) -> None:
    """Bound nested report validation before serialization or Firestore writes."""
    pending = [(value, 0)]
    visited = 0
    text_size = 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        if visited > 50_000 or depth > 32:
            raise FirebaseIntegrationError("size_limit", "Analysis report exceeds the storage limits.")
        if isinstance(current, Mapping):
            for key, child in current.items():
                if not isinstance(key, str):
                    raise FirebaseIntegrationError("invalid_input", "Analysis report keys must be strings.")
                try:
                    text_size += len(key.encode("utf-8"))
                except UnicodeError:
                    raise FirebaseIntegrationError("invalid_input", "Analysis report contains invalid text.") from None
                pending.append((child, depth + 1))
        elif isinstance(current, (list, tuple)):
            pending.extend((child, depth + 1) for child in current)
        elif isinstance(current, str):
            try:
                text_size += len(current.encode("utf-8"))
            except UnicodeError:
                raise FirebaseIntegrationError("invalid_input", "Analysis report contains invalid text.") from None
        elif current is not None and not isinstance(current, (bool, int, float)):
            raise FirebaseIntegrationError("invalid_input", "Analysis report contains unsupported data.")
        if text_size > _MAX_REPORT_BYTES:
            raise FirebaseIntegrationError("size_limit", "Analysis report exceeds the storage limit.")


def _validate_repository(owner: Any, repository: Any) -> None:
    if (
        not isinstance(owner, str) or not _OWNER.fullmatch(owner)
        or not isinstance(repository, str) or repository in {".", ".."}
        or not _REPOSITORY.fullmatch(repository)
    ):
        raise FirebaseIntegrationError("invalid_input", "Repository identity is invalid.")


def _repository_id(owner: str, repository: str) -> str:
    return f"{owner.casefold()}__{repository.casefold()}"


def _validate_limit(name: str, value: Any, minimum: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise FirebaseIntegrationError("invalid_input", f"{name} must be between {minimum} and {maximum}.")


def _safe_firestore_error(error: Exception) -> FirebaseIntegrationError:
    name = type(error).__name__
    if name in {"PermissionDenied", "Forbidden"}:
        return FirebaseIntegrationError("permission_denied", "Firestore access was denied.")
    if name in {"NotFound", "DocumentMissing"}:
        return FirebaseIntegrationError("not_found", "The Firestore resource was not found.")
    if name in {"Unavailable", "DeadlineExceeded", "ServiceUnavailable", "RetryError"}:
        return FirebaseIntegrationError("service_unavailable", "Firestore is temporarily unavailable.")
    if name in {"InvalidArgument", "FailedPrecondition"}:
        return FirebaseIntegrationError("invalid_data", "Firestore rejected the data operation.")
    return FirebaseIntegrationError("provider_error", "Firestore operation failed safely.")
