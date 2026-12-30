"""P1-08: single governed model-routing port for production callers.

``Registry`` remains the configuration adapter (providers/models/env/fake).
``ModelRouter`` is the port every chat and auxiliary path resolves through:
it adds caps-aware fallback, shared provider limits, deadlines and the
process-wide health registry used by the admin API.
"""

from __future__ import annotations

from polyopus.domains.agents.models import Registry


class ModelRouter(Registry):
    """The single production-facing model router."""


__all__ = ["ModelRouter"]
