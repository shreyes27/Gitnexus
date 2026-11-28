from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gitnexus.config import firebase as firebase_config
from gitnexus.config.firebase import FirebaseConfigurationError, FirebaseSettings
from gitnexus.core.contracts.contribution import ContributionCommitPage, ContributionRequest
from gitnexus.core.contracts.repo_health import RepoHealthReport
from gitnexus.core.services.contribution_analyzer import contribution_analyzer
from gitnexus.integrations.firebase.admin import FirebaseAdminGateway, FirebaseSDK
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.firestore_repository import FirestoreRepository
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity, _IDENTITY_ISSUER


class FakeSnapshot:
    def __init__(self, doc_id, data):
        self.id = doc_id
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return self._data


class FakeDocument:
    def __init__(self, client, path):
        self.client = client
        self.path = path

    @property
    def id(self):
        return self.path[-1]

    def get(self):
        if self.client.failure:
            raise self.client.failure
        return FakeSnapshot(self.id, self.client.data.get(self.path))

    def set(self, value, merge=False):
        if self.client.failure:
            raise self.client.failure
        if merge and self.path in self.client.data:
            self.client.data[self.path] = {**self.client.data[self.path], **value}
        else:
            self.client.data[self.path] = dict(value)

    def delete(self):
        if self.client.failure:
            raise self.client.failure
        self.client.data.pop(self.path, None)

    def collection(self, name):
        return FakeCollection(self.client, self.path + (name,))


class FakeCollection:
    def __init__(self, client, path):
        self.client = client
        self.path = path
        self.max_items = None

    def document(self, doc_id):
        return FakeDocument(self.client, self.path + (doc_id,))

    def limit(self, limit):
        self.max_items = limit
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def stream(self):
        if self.client.failure:
            raise self.client.failure
        depth = len(self.path) + 1
        docs = [
            FakeSnapshot(path[-1], value)
            for path, value in self.client.data.items()
            if len(path) == depth and path[:-1] == self.path
        ]
        return iter(docs[: self.max_items])


class FakeFirestoreClient:
    def __init__(self):
        self.data = {}
        self.failure = None

    def collection(self, name):
        return FakeCollection(self, (name,))


class FakeAdmin:
    def __init__(self):
        self.app = None
        self.initialize_calls = []

    def get_app(self):
        if self.app is None:
            raise ValueError("no default app")
        return self.app

    def initialize_app(self, credential, options):
        self.initialize_calls.append((credential, options))
        self.app = SimpleNamespace(project_id=options["projectId"])
        return self.app


class FakeAuth:
    def __init__(self):
        self.calls = []
        self.claims = {"uid": "firebase-user-1"}
        self.failure = None

    def verify_id_token(self, token, *, app, check_revoked):
        self.calls.append((token, app, check_revoked))
        if self.failure:
            raise self.failure
        return self.claims


class FakeCredentials:
    def __init__(self):
        self.calls = 0

    def ApplicationDefault(self):
        self.calls += 1
        return "fake-adc"


class FakeFirestoreModule:
    SERVER_TIMESTAMP = object()
    Query = SimpleNamespace(DESCENDING="DESCENDING")

    def __init__(self):
        self.client_value = FakeFirestoreClient()
        self.calls = []

    def client(self, *, app):
        self.calls.append(app)
        return self.client_value


class FakeSDK:
    def __init__(self):
        self.admin = FakeAdmin()
        self.auth = FakeAuth()
        self.credentials = FakeCredentials()
        self.firestore = FakeFirestoreModule()

    def as_sdk(self):
        return FirebaseSDK(self.admin, self.auth, self.credentials, self.firestore)


def settings():
    return FirebaseSettings("gitnexus-test-123")


def identity(gateway):
    return gateway.verify_id_token("mock.jwt.token")


def test_firebase_configuration_is_optional_but_validated(monkeypatch, tmp_path):
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    with pytest.raises(FirebaseConfigurationError, match="FIREBASE_PROJECT_ID"):
        FirebaseSettings.from_environment({})

    with pytest.raises(FirebaseConfigurationError, match="invalid"):
        FirebaseSettings.from_environment({"FIREBASE_PROJECT_ID": "../secret-project"})

    missing = tmp_path / "missing-credential-config.json"
    with pytest.raises(FirebaseConfigurationError, match="existing credential"):
        FirebaseSettings.from_environment({
            "FIREBASE_PROJECT_ID": "gitnexus-test-123",
            "GOOGLE_APPLICATION_CREDENTIALS": str(missing),
        })

    config_file = tmp_path / "adc-config.json"
    config_file.write_text("{}", encoding="utf-8")
    configured = FirebaseSettings.from_environment({
        "FIREBASE_PROJECT_ID": "gitnexus-test-123",
        "GOOGLE_APPLICATION_CREDENTIALS": str(config_file),
    })
    assert configured.project_id == "gitnexus-test-123"
    assert configured.credentials_path == config_file

    project_credential = Path(__file__).resolve().parents[2] / "test-service-account.json"
    project_credential.write_text("{}", encoding="utf-8")
    try:
        with pytest.raises(FirebaseConfigurationError, match="outside the project checkout"):
            FirebaseSettings("gitnexus-test-123", project_credential)
    finally:
        project_credential.unlink()


def test_admin_gateway_is_lazy_injected_and_initializes_once():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    assert fake.admin.initialize_calls == [] and fake.firestore.calls == []

    session = gateway.initialize()
    assert gateway.initialize() is session
    assert fake.credentials.calls == 1
    assert fake.admin.initialize_calls[0][1] == {"projectId": "gitnexus-test-123"}
    assert fake.firestore.calls == [session.app]


def test_missing_configuration_fails_before_sdk_initialization(monkeypatch):
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.setattr(firebase_config, "load_dotenv", lambda **_kwargs: False)
    fake = FakeSDK()
    with pytest.raises(FirebaseIntegrationError) as caught:
        FirebaseAdminGateway(sdk=fake.as_sdk()).initialize()
    assert caught.value.category == "invalid_configuration"
    assert fake.admin.initialize_calls == []


def test_admin_initialization_failure_is_sanitized():
    fake = FakeSDK()

    def fail(*_args, **_kwargs):
        raise RuntimeError("simulated SDK initialization failure")

    fake.admin.initialize_app = fail
    with pytest.raises(FirebaseIntegrationError) as caught:
        FirebaseAdminGateway(settings(), sdk=fake.as_sdk()).initialize()
    assert caught.value.category == "initialization_failed"
    assert "simulated SDK initialization failure" not in str(caught.value)


def test_missing_optional_firebase_sdk_fails_only_when_requested(monkeypatch):
    def missing_sdk():
        raise FirebaseIntegrationError("dependency_missing", "Install the optional Firebase backend dependency to enable Firebase integration.")

    monkeypatch.setattr(FirebaseAdminGateway, "_load_sdk", staticmethod(missing_sdk))
    with pytest.raises(FirebaseIntegrationError) as caught:
        FirebaseAdminGateway(settings()).initialize()
    assert caught.value.category == "dependency_missing"


def test_existing_default_app_for_different_project_is_rejected():
    fake = FakeSDK()
    fake.admin.app = SimpleNamespace(project_id="different-project")
    with pytest.raises(FirebaseIntegrationError) as caught:
        FirebaseAdminGateway(settings(), sdk=fake.as_sdk()).initialize()
    assert caught.value.category == "project_mismatch"
    assert fake.firestore.calls == []


def test_id_token_verification_checks_revocation_and_returns_only_uid():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    verified = gateway.verify_id_token("mock.jwt.token")
    assert verified.uid == "firebase-user-1"
    assert fake.auth.calls[0][0] == "mock.jwt.token"
    assert fake.auth.calls[0][2] is True

    from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity
    with pytest.raises(TypeError):
        VerifiedFirebaseIdentity("client-chosen-uid", "gitnexus-test-123")
    with pytest.raises(TypeError):
        VerifiedFirebaseIdentity._from_verified_claims("client-chosen-uid", "gitnexus-test-123")


def test_invalid_or_failed_id_token_is_safe_and_not_echoed(caplog):
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    with pytest.raises(FirebaseIntegrationError) as malformed:
        gateway.verify_id_token("token with whitespace")
    assert malformed.value.category == "invalid_token"
    assert fake.auth.calls == []

    class ExpiredIdTokenError(Exception):
        pass

    fake.auth.failure = ExpiredIdTokenError("secret token payload")
    with pytest.raises(FirebaseIntegrationError) as expired:
        gateway.verify_id_token("mock.jwt.token")
    assert expired.value.category == "invalid_token"
    assert "secret token payload" not in str(expired.value)
    assert "exception_class=ExpiredIdTokenError" in caplog.text
    assert "reason=expired" in caplog.text
    assert "secret token payload" not in caplog.text


@pytest.mark.parametrize(("error_name", "message", "category", "reason"), [
    ("ExpiredIdTokenError", "sensitive token text", "invalid_token", "expired"),
    ("RevokedIdTokenError", "sensitive token text", "invalid_token", "revoked"),
    ("InvalidIdTokenError", "invalid token signature: sensitive", "invalid_token", "signature_verification_failure"),
    ("InvalidIdTokenError", 'incorrect "aud" (audience) claim: secret-project', "project_mismatch", "audience_mismatch"),
    ("InvalidIdTokenError", 'incorrect "iss" (issuer) claim: secret-project', "project_mismatch", "issuer_mismatch"),
    ("CertificateFetchError", "certificate request contained sensitive details", "auth_service_unavailable", "certificate_fetch_or_network_failure"),
])
def test_sdk_failure_categories_and_logs_are_sanitized(error_name, message, category, reason, caplog):
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    error_type = type(error_name, (Exception,), {})
    fake.auth.failure = error_type(message)

    with pytest.raises(FirebaseIntegrationError) as caught:
        gateway.verify_id_token("mock.jwt.token")

    assert caught.value.category == category
    assert f"exception_class={error_name}" in caplog.text
    assert f"reason={reason}" in caplog.text
    assert message not in caplog.text


def test_nested_invalid_token_cause_reports_clock_skew_without_logging_cause_text(caplog):
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    error_type = type("InvalidIdTokenError", (Exception,), {})
    error = error_type("The provided ID token is invalid")
    error.cause = ValueError("Token used too early; synthetic sensitive claim")
    fake.auth.failure = error

    with pytest.raises(FirebaseIntegrationError) as caught:
        gateway.verify_id_token("mock.jwt.token")

    assert caught.value.category == "invalid_token"
    assert "exception_class=InvalidIdTokenError" in caplog.text
    assert "cause_class=ValueError" in caplog.text
    assert "reason=issued_at_or_clock_skew" in caplog.text
    assert "synthetic sensitive claim" not in caplog.text


def test_invalid_adc_credentials_log_safe_initialization_diagnostic(caplog):
    fake = FakeSDK()

    class DefaultCredentialsError(Exception):
        pass

    def fail_adc():
        raise DefaultCredentialsError("private key payload must not be logged")

    fake.credentials.ApplicationDefault = fail_adc
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())

    with pytest.raises(FirebaseIntegrationError) as caught:
        gateway.initialize()

    assert caught.value.category == "initialization_failed"
    assert "exception_class=DefaultCredentialsError" in caplog.text
    assert "reason=application_default_credentials_failure" in caplog.text
    assert "private key payload" not in caplog.text


@pytest.mark.parametrize("error_name", [
    "InvalidIdTokenError", "ExpiredIdTokenError", "RevokedIdTokenError",
    "InvalidArgumentError", "UserDisabledError", "UserNotFoundError",
])
def test_invalid_expired_revoked_and_claim_mismatch_tokens_are_rejected(error_name):
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    error_type = type(error_name, (Exception,), {})
    fake.auth.failure = error_type("sensitive token details")
    with pytest.raises(FirebaseIntegrationError) as caught:
        gateway.verify_id_token("mock.jwt.token")
    assert caught.value.category == "invalid_token"
    assert "sensitive token details" not in str(caught.value)


def test_firestore_records_are_scoped_to_verified_uid_and_minimize_profile_data():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    verified = identity(gateway)
    session = gateway.initialize()
    repository = FirestoreRepository(session)

    repository.ensure_user_profile(verified)
    root = fake.firestore.client_value.data[("users", verified.uid)]
    assert root == {"schema_version": 1, "created_at": session.firestore.SERVER_TIMESTAMP}
    assert "email" not in root and "github_token" not in root

    repository.save_repository(verified, "Facebook", "React")
    saved = repository.list_repositories(verified)
    assert [(item.owner, item.repository) for item in saved] == [("Facebook", "React")]
    path = ("users", verified.uid, "repositories", "facebook__react")
    assert fake.firestore.client_value.data[path]["owner"] == "Facebook"
    assert "token" not in str(fake.firestore.client_value.data[path]).lower()

    fake.auth.claims = {"uid": "another-user"}
    other_identity = identity(gateway)
    fake.auth.claims = {"uid": "firebase-user-1"}
    repository.save_repository(other_identity, "acme", "repo")
    assert len(repository.list_repositories(verified)) == 1
    assert len(repository.list_repositories(other_identity)) == 1

    other_project_fake = FakeSDK()
    other_project_gateway = FirebaseAdminGateway(FirebaseSettings("other-project"), sdk=other_project_fake.as_sdk())
    other_project_identity = identity(other_project_gateway)
    with pytest.raises(FirebaseIntegrationError) as project_scope:
        repository.list_repositories(other_project_identity)
    assert project_scope.value.category == "unauthenticated"


def test_firestore_report_round_trip_and_missing_report():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    verified = identity(gateway)
    report = RepoHealthReport(
        tool="repo_health_check", repository="acme/repo", analyzed_at="2026-01-01T00:00:00Z",
        activity_window_days=30, findings=(), sources=(), limitations=(),
    ).to_dict()

    written = repository.save_report(verified, report)
    assert written.report["findings"] == []
    assert written.report["tool"] == report["tool"]
    assert repository.get_report(verified, written.report_id).report == written.report
    assert repository.get_report(verified, "missing-report") is None
    assert repository.list_reports(verified, limit=10)[0].report_id == written.report_id


def test_firestore_report_identity_prevents_duplicates_and_delete_is_uid_scoped():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    verified = identity(gateway)
    report = RepoHealthReport(
        tool="repo_health_check", repository="acme/repo", analyzed_at="2026-01-01T00:00:00Z",
        activity_window_days=30, findings=(), sources=(), limitations=(),
    ).to_dict()

    first = repository.save_report(verified, report)
    repeated_report = {**report, "analyzed_at": "2026-02-01T00:00:00Z"}
    repeated = repository.save_report(verified, repeated_report)
    assert first.report_id == repeated.report_id
    assert repeated.already_saved is True
    report_documents = [path for path in fake.firestore.client_value.data if path[-2:] == ("analysis_reports", first.report_id)]
    assert len(report_documents) == 1

    other_identity = VerifiedFirebaseIdentity._from_verified_claims(
        "another-user", gateway.initialize().app.project_id, issuer=_IDENTITY_ISSUER
    )
    assert repository.get_report(other_identity, first.report_id) is None
    assert repository.delete_report(other_identity, first.report_id) is False
    assert repository.get_report(verified, first.report_id) is not None
    assert repository.delete_report(verified, first.report_id) is True
    assert repository.get_report(verified, first.report_id) is None
    assert repository.delete_report(verified, first.report_id) is False


@pytest.mark.parametrize("secret", [
    "ghp_" + "A" * 24,
    "AIza" + "A" * 35,
    "AKIA" + "A" * 16,
    "headersegment123.payloadsegment123.signature123",
    "-----BEGIN RSA PRIVATE KEY-----",
    "password=private-placeholder",
])
def test_nested_report_secret_patterns_are_rejected(secret):
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    report = RepoHealthReport(
        tool="repo_health_check", repository="acme/repo", analyzed_at="2026-01-01T00:00:00Z",
        activity_window_days=30, findings=(), sources=(), limitations=(secret,),
    ).to_dict()
    with pytest.raises(FirebaseIntegrationError) as caught:
        repository.save_report(identity(gateway), report)
    assert caught.value.category == "sensitive_data"


def test_nested_camelcase_and_punctuated_secret_keys_are_rejected():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    report = RepoHealthReport(
        tool="repo_health_check", repository="acme/repo", analyzed_at="2026-01-01T00:00:00Z",
        activity_window_days=30,
        findings=({"nested": [{"githubToken": "opaque-placeholder"}]},),
        sources=(), limitations=(),
    ).to_dict()
    with pytest.raises(FirebaseIntegrationError) as caught:
        repository.save_report(identity(gateway), report)
    assert caught.value.category == "sensitive_data"


@pytest.mark.parametrize("report", [
    {"tool": "unknown_tool", "repository": "acme/repo"},
    {"tool": "repo_health_check", "repository": "../repo"},
    {"tool": "repo_health_check", "repository": "acme/repo", "github_token": "do-not-store"},
    {"tool": "repo_health_check", "repository": "acme/repo", "details": "Bearer TEST_PLACEHOLDER_VALUE"},
    {"tool": "repo_health_check", "repository": "acme/repo", "details": "password=private-value"},
    {"tool": "repo_health_check", "repository": "acme/repo", "private_key": "sensitive-placeholder"},
    {"tool": "repo_health_check", "repository": "acme/repo", "metadata": [{"githubToken": "unrecognized-secret-value"}]},
    {"tool": "repo_health_check", "repository": "acme/repo", "metadata": {"nested": {"api.key": "unrecognized-secret-value"}}},
])
def test_invalid_or_credential_bearing_reports_are_rejected(report):
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    with pytest.raises(FirebaseIntegrationError):
        repository.save_report(identity(gateway), report)


def test_oversized_or_excessively_nested_report_is_rejected():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    with pytest.raises(FirebaseIntegrationError) as oversized:
        repository.save_report(identity(gateway), {
            "tool": "repo_health_check", "repository": "acme/repo", "value": "x" * (600 * 1024),
        })
    assert oversized.value.category == "size_limit"

    nested = {"value": None}
    for _ in range(40):
        nested = {"child": nested}
    with pytest.raises(FirebaseIntegrationError):
        repository.save_report(identity(gateway), nested)


def test_malformed_stored_documents_and_invalid_identity_are_rejected():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    verified = identity(gateway)

    fake.firestore.client_value.data[("users", verified.uid, "repositories", "bad__record")] = {
        "owner": "acme", "repository": "repo",
    }
    with pytest.raises(FirebaseIntegrationError) as malformed:
        repository.list_repositories(verified)
    assert malformed.value.category == "invalid_data"

    fake.firestore.client_value.data[("users", verified.uid, "analysis_reports", "broken")] = {
        "report_id": "broken", "tool": "repo_health_check", "repository": "acme/repo",
        "created_at": session_timestamp(), "report": {"tool": "different_tool", "repository": "acme/repo"},
    }
    with pytest.raises(FirebaseIntegrationError) as malformed_report:
        repository.get_report(verified, "broken")
    assert malformed_report.value.category == "invalid_data"

    valid_report = RepoHealthReport(
        tool="repo_health_check", repository="acme/repo", analyzed_at="2026-01-01T00:00:00Z",
        activity_window_days=30, findings=(), sources=(), limitations=(),
    ).to_dict()
    fake.firestore.client_value.data[("users", verified.uid, "analysis_reports", "unexpected")] = {
        "report_id": "unexpected", "tool": "repo_health_check", "repository": "acme/repo",
        "created_at": session_timestamp(), "report": valid_report, "extra": "unexpected",
    }
    with pytest.raises(FirebaseIntegrationError) as unexpected_stored:
        repository.get_report(verified, "unexpected")
    assert unexpected_stored.value.category == "invalid_data"

    with pytest.raises(FirebaseIntegrationError) as unauthenticated:
        repository.list_repositories("client-supplied-uid")
    assert unauthenticated.value.category == "unauthenticated"


def test_firestore_permission_and_service_errors_are_sanitized():
    fake = FakeSDK()
    gateway = FirebaseAdminGateway(settings(), sdk=fake.as_sdk())
    repository = FirestoreRepository(gateway.initialize())
    verified = identity(gateway)

    class PermissionDenied(Exception):
        pass

    fake.firestore.client_value.failure = PermissionDenied("private credential value")
    with pytest.raises(FirebaseIntegrationError) as denied:
        repository.list_repositories(verified)
    assert denied.value.category == "permission_denied"
    assert "private credential value" not in str(denied.value)
    with pytest.raises(FirebaseIntegrationError) as denied_write:
        repository.save_repository(verified, "acme", "repo")
    assert denied_write.value.category == "permission_denied"

    class Unavailable(Exception):
        pass

    fake.firestore.client_value.failure = Unavailable("internal endpoint data")
    with pytest.raises(FirebaseIntegrationError) as unavailable:
        repository.list_reports(verified)
    assert unavailable.value.category == "service_unavailable"
    assert "internal endpoint data" not in str(unavailable.value)


def session_timestamp():
    return "server timestamp"


def test_existing_analysis_works_without_firebase_configuration(monkeypatch):
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    request = ContributionRequest(
        "acme", "repo", datetime(2025, 1, 1, tzinfo=timezone.utc),
        datetime(2025, 1, 2, tzinfo=timezone.utc),
    )

    class Source:
        def list_commits(self, owner, repository, **kwargs):
            return ContributionCommitPage(
                "/repos/acme/repo/commits", (), 1, False, kwargs["max_commits"]
            )

    result = contribution_analyzer(request, Source())
    assert result.total_observed_commits == 0
