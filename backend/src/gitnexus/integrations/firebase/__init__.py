"""Firebase Admin and Firestore integration adapters."""

from gitnexus.integrations.firebase.admin import FirebaseAdminGateway, FirebaseSDK, FirebaseSession
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.firestore_repository import (
    FirestoreRepository,
    SavedAnalysisReport,
    SavedRepository,
)
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity

__all__ = [
    "FirebaseAdminGateway",
    "FirebaseIntegrationError",
    "FirebaseSDK",
    "FirebaseSession",
    "FirestoreRepository",
    "SavedAnalysisReport",
    "SavedRepository",
    "VerifiedFirebaseIdentity",
]
