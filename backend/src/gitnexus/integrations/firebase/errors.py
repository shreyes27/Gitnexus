"""Safe error contracts for Firebase integration boundaries."""

from __future__ import annotations


class FirebaseIntegrationError(Exception):
    """Predictable Firebase error that never includes SDK response text."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category

