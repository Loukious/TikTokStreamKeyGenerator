"""Offline regression tests; no live accounts or signing credentials required."""
import os
import tempfile

from Libs import client_versions

# Versions a developer's GUI saved from the API must not change test results.
_VERSIONS_DIR = tempfile.mkdtemp(prefix='client-versions-test-')
client_versions._path = lambda: os.path.join(_VERSIONS_DIR, 'client_versions.json')
client_versions._reset_for_tests()
