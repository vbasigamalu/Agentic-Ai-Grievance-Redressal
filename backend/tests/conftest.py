"""Pytest session bootstrap: disable mandatory API auth gate for legacy Phase 2-6 tests."""

import os

os.environ.setdefault("AUTH_REQUIRED", "false")
