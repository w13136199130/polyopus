"""Double-submit CSRF cookie/header constants (LV1-02)."""

from __future__ import annotations

import secrets

CSRF_COOKIE = "poly_csrf"
CSRF_HEADER = "X-CSRF-Token"
CSRF_MAX_AGE = 30 * 86400


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


__all__ = ["CSRF_COOKIE", "CSRF_HEADER", "CSRF_MAX_AGE", "new_csrf_token"]
