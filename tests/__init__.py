"""Offline regression tests; no live accounts or signing credentials required."""
import os
import tempfile

from Libs import client_versions

# Versions a developer's GUI saved from the API must not change test results.
_VERSIONS_DIR = tempfile.mkdtemp(prefix='client-versions-test-')
client_versions._path = lambda: os.path.join(_VERSIONS_DIR, 'client_versions.json')
client_versions._reset_for_tests()

# The passport token and ticket-guard key a test creates stay out of the developer's folder, and no test
# sends the token beat or the device-guard sign-up (tests.test_passport_token switches them on against fakes).
from Libs import passport_token
_PASSPORT_DIR = tempfile.mkdtemp(prefix='passport-token-test-')
passport_token._path = lambda: os.path.join(_PASSPORT_DIR, 'passport_tokens.json')
passport_token.beats_enabled = False
passport_token.signups_enabled = False
