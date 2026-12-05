"""Bounded authentication failures, never including credentials or provider bodies."""
from .errors import BusinessError


class AuthenticationError(BusinessError):
    def __init__(self, code: str, *, retryable: bool = False, details=None):
        super().__init__(code)
        self.retryable = retryable

