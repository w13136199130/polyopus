"""Test isolation: never use the developer's real model config.

Real env vars beat the .env file in pydantic-settings, so pinning them empty
here forces FakeModel in every test regardless of the local .env.
"""

from __future__ import annotations

import os

# O-11: unset POLY_ENV is production; tests explicitly opt into test mode.
os.environ["POLY_ENV"] = "test"
os.environ["POLY_MODEL_BASE_URL"] = ""
os.environ["POLY_MODEL_API_KEY"] = ""
os.environ["POLY_MODEL_NAME"] = ""
# P2-01: FakeModel is opt-in for dev/test; tests pin the explicit switch.
os.environ["POLY_ALLOW_FAKE_MODEL"] = "1"
