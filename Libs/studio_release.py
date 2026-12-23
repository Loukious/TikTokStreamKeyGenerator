"""Discover LIVE Studio releases through TikTok's API without an installation."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

import requests

from .app_paths import logs_dir


MIN_LIVE_STUDIO_VERSION = '1.42.4'  # the release whose security SDK the signing API reproduces
STUDIO_SETTINGS_URL = 'https://webcast.tiktokv.com/service/settings/v3/'
CHECK_INTERVAL = 15 * 60
RETRY_INTERVAL = 60


def studio_webcast_sdk_version(version):
    return version.replace('.', '')


def _version_key(version):
    if not isinstance(version, str) or not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,8}){2,3}', version):
        return ()
    return tuple(map(int, version.split('.')))


def _published_version(client, current):
    configured = os.environ.get('TIKTOK_TRON_UPDATE_ENDPOINT')
    if configured:
        params = {'pid': '7393277106664249610', 'uid': '0',
                  'branch': 'studio/release/stable', 'buildId': '0'}
    else:
        params = {'app': '1', 'aid': '8311', 'from_aid': '8311',
                  'device_platform': 'win', 'from_version': current, 'version_code': current}
    response = client.get(configured or STUDIO_SETTINGS_URL, params=params, timeout=5)
    response.raise_for_status()
    data = response.json()['data']
    if configured:
        version = data['manifest']['win32']['version']
    else:
        offer = data['settings'].get('live_studio_upgrade_windows')
        if offer is None or offer['enable'] is False:
            return ''
        if offer['enable'] is not True:
            raise ValueError('Invalid Windows release offer')
        version = offer['version']
    if not _version_key(version):
        raise ValueError('Invalid Windows release version')
    return version


def _cached_release(cache_path, version=''):
    # This separate cache contains API observations only, never installed-app
    # metadata. Independent rows prevent a stale writer from downgrading it.
    try:
        path = cache_path or Path(logs_dir()) / 'studio-api-releases.sqlite3'
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS api_releases (version TEXT PRIMARY KEY)')
            if version:
                db.execute('INSERT OR IGNORE INTO api_releases VALUES (?)', (version,))
            versions = (row[0] for row in db.execute('SELECT version FROM api_releases'))
            return max((v for v in versions if _version_key(v)), key=_version_key, default='')
    except (OSError, sqlite3.Error):
        return ''


class StudioReleaseDiscovery:
    """Share API checks across workers; retain the last API result offline."""

    def __init__(self, cache_path=None):
        self._cache_path = cache_path
        self._lock = threading.Lock()
        self._version = MIN_LIVE_STUDIO_VERSION
        self._next_check = 0

    def latest(self, session=None):
        with self._lock:
            if time.monotonic() < self._next_check:
                return self._version
            cached = _cached_release(self._cache_path)
            self._version = max(self._version, cached, key=_version_key)
            retry_after = RETRY_INTERVAL
            try:
                if session is None:
                    # Anonymous session: discovery needs no account cookies,
                    # signer API key, registry entries, or installed files.
                    with requests.Session() as client:
                        published = _published_version(client, self._version)
                else:
                    published = _published_version(session, self._version)
                if published:
                    persisted = _cached_release(self._cache_path, published)
                    self._version = max(self._version, published, persisted, key=_version_key)
                retry_after = CHECK_INTERVAL
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
                pass
            self._next_check = time.monotonic() + retry_after
            return self._version


_discovery = StudioReleaseDiscovery()


def fetch_live_studio_latest_version(session=None):
    return _discovery.latest(session)
