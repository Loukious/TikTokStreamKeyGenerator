import argparse
import json
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# Production SEI signatures are obtained from the hosted RapidAPI signer.
# Local-only testing note: in a source checkout, temporarily change this to
# `from DevTools.XFrameSign import frame_sign`. Do not include that development
# module in a production build.
from Libs.signing_backend import frame_sign, frame_sign_ticks, is_development
from Libs.client_profiles import signing_implementation
from Libs.error_reporting import HostedSignerError, OperationError, write_proxy_error


def _read_u24_be(data):
    return int.from_bytes(data, "big")


def _write_u24_be(value):
    return int(value).to_bytes(3, "big")


def _sei_size_bytes(value):
    out = bytearray()
    while value >= 255:
        out.append(255)
        value -= 255
    out.append(value)
    return bytes(out)


def _escape_rbsp(data):
    out = bytearray()
    zeros = 0
    for byte in data:
        if zeros >= 2 and byte <= 3:
            out.append(3)
            zeros = 0
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return bytes(out)


def build_h264_sei100(payload):
    rbsp = _sei_size_bytes(100) + _sei_size_bytes(len(payload)) + payload + b"\x80"
    return b"\x06" + _escape_rbsp(rbsp)


def build_hevc_sei100(payload):
    rbsp = _sei_size_bytes(100) + _sei_size_bytes(len(payload)) + payload + b"\x80"
    return b"\x4e\x01" + _escape_rbsp(rbsp)


def inject_sei_into_tag(tag_data, sei_nals):
    if len(tag_data) < 5:
        return tag_data, False
    if isinstance(sei_nals, (bytes, bytearray)):
        sei_nals = [bytes(sei_nals)]
    packed_sei = b"".join(struct.pack(">I", len(nal)) + nal for nal in sei_nals)

    byte0 = tag_data[0]
    if byte0 & 0x80:
        packet_type = byte0 & 0x0F
        fourcc = tag_data[1:5]
        if fourcc in (b"hvc1", b"hev1") and packet_type in (1, 3):
            offset = 8 if packet_type == 1 else 5
            return tag_data[:offset] + packed_sei + tag_data[offset:], True
    else:
        codec_id = byte0 & 0x0F
        if codec_id == 7 and tag_data[1] == 1:
            return tag_data[:5] + packed_sei + tag_data[5:], True

    return tag_data, False


def video_tag_accepts_sei(tag_data):
    if len(tag_data) < 5:
        return False
    byte0 = tag_data[0]
    if byte0 & 0x80:
        packet_type = byte0 & 0x0F
        fourcc = tag_data[1:5]
        return fourcc in (b"hvc1", b"hev1") and packet_type in (1, 3)
    return (byte0 & 0x0F) == 7 and len(tag_data) >= 2 and tag_data[1] == 1


def _sign_result_summary(value):
    signinfo = str((value or {}).get("signinfo", "") or "") if isinstance(value, dict) else ""
    signvalue = str((value or {}).get("signvalue", "") or "") if isinstance(value, dict) else ""
    return (
        f"frametype={str((value or {}).get('frametype', '') if isinstance(value, dict) else '')} "
        f"lid={str((value or {}).get('lid', '') if isinstance(value, dict) else '')} "
        f"signinfo_len={len(signinfo)} signvalue_len={len(signvalue)} "
        f"blank={not bool(signinfo and signvalue)}"
    )


def create_sei_signer(*, implementation="pc", **options):
    """Desktop LIVE Studio or mobile camera LIVE signer for the relay."""
    if implementation == "pc":
        return LocalSeiSigner(**options)
    return MobileSeiSigner(**options)


class LocalSeiSigner:
    """LIVE Studio (desktop) SEI: one-second signatures from the shared batch cache."""

    def __init__(self, *, uid, device_id, room_id, aid, width, height, log=None, implementation="pc", device_profile=None):
        if implementation != "pc":
            raise ValueError("LocalSeiSigner is for desktop; use create_sei_signer for mobile")
        self.implementation = "pc"
        self.device_profile = device_profile or {}
        self.uid = str(uid or "")
        self.device_id = str(device_id or "")
        self.room_id = str(room_id or "")
        self.aid = str(aid or "8311")
        self.width = int(width)
        self.height = int(height)
        self.log = log
        self.index = -1
        self._last_sign_result = None
        self._last_signed_ms = 0
        self._next_refresh_flv_ts = None
        self._sign_lock = threading.Lock()
        self._sign_refreshing = False
        self._sign_failure_ms = 0
        self._sign_failure_exception = None

    def _log_sign_result(self, source, now_ms, result):
        if self.log is None:
            return
        self.log.write(
            f"[framesign] source={source} ts_s={now_ms // 1000} "
            f"uid_set={bool(self.uid)} did_set={bool(self.device_id)} roomid_set={bool(self.room_id)} "
            f"{_sign_result_summary(result)}\n"
        )
        self.log.flush()

    def _build_sign_input(self, now_ms):
        # LIVE Studio signs JSON.stringify({aid, uid, did, roomid, frametype,
        # timestamp}); dict insertion order keeps that key order.
        return {
            "aid": self.aid,
            "uid": self.uid,
            "did": self.device_id,
            "roomid": self.room_id,
            "frametype": "2",
            "timestamp": str(now_ms // 1000),
        }

    def startup_metadata(self, now_ms=None):
        """LIVE Studio sends no signed RTMP metadata."""
        return None

    def _log_cache(self, message):
        if self.log is not None:
            self.log.write(f"[framesign_cache] {message}\n")
            self.log.flush()

    def _set_sign_result(self, source, now_ms, result):
        with self._sign_lock:
            self._last_sign_result = result
            self._last_signed_ms = now_ms
            self._sign_refreshing = False
            self._sign_failure_ms = 0
            self._sign_failure_exception = None
        self._log_sign_result(source, now_ms, result)

    def _refresh_sign_result(self, now_ms, source, raise_on_error=False):
        with self._sign_lock:
            if self._sign_refreshing:
                return None
            self._sign_refreshing = True

        def refresh():
            try:
                sign_result = frame_sign(self._build_sign_input(now_ms), implementation=self.implementation, device_profile=self.device_profile)
                self._set_sign_result(source, now_ms, sign_result)
            except Exception as exc:
                with self._sign_lock:
                    self._sign_refreshing = False
                    self._sign_failure_ms = int(time.time() * 1000)
                    self._sign_failure_exception = exc
                self._log_cache(f"direct failed error={type(exc).__name__}: {exc}")
                if raise_on_error:
                    raise

        return refresh

    def _refresh_sign_result_background(self, now_ms):
        refresh = self._refresh_sign_result(now_ms, "signed_payload_direct")
        if refresh is not None:
            threading.Thread(target=refresh, daemon=True).start()

    def _current_sign_result(self):
        with self._sign_lock:
            return self._last_sign_result, self._last_signed_ms

    def has_sign_result(self):
        with self._sign_lock:
            return self._last_sign_result is not None

    def start_initial_prefetch(self):
        refresh = self._refresh_sign_result(
            int(time.time() * 1000),
            "startup_direct",
            raise_on_error=True,
        )
        if refresh is not None:
            refresh()

    def _next_index(self):
        self.index += 1
        return self.index

    def signed_payload(self, now_ms=None, refresh_signature=True):
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        sign_result, signed_ms = self._current_sign_result()
        with self._sign_lock:
            sign_failure_ms = self._sign_failure_ms
            sign_failure = self._sign_failure_exception
        if sign_result is not None and sign_failure_ms:
            raise OperationError("Signature refresh failed; forwarding was halted", sign_failure)
        if sign_result is None:
            sign_result = frame_sign(self._build_sign_input(now_ms), implementation=self.implementation, device_profile=self.device_profile)
            self._set_sign_result("signed_payload_initial_direct", now_ms, sign_result)
            signed_ms = now_ms
        elif refresh_signature:
            self._refresh_sign_result_background(now_ms)
        value = {
            "live_sei_game_moment": {"timestamp": now_ms},
            "live_sei_mute_mic": {"is_mute_mic": 0},
            "push_video_height": self.height,
            "push_video_width": self.width,
            "sei_index": self._next_index(),
            "signResult": sign_result,
            "ts": str(now_ms),
        }
        if self.implementation == 'pc':
            value['ttls_live_scene'] = 'live_studio'
        return b"JSON" + json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def startup_signed_payload(self, now_ms=None):
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        sign_result, _ = self._current_sign_result()
        if sign_result is None:
            sign_result = frame_sign(self._build_sign_input(now_ms), implementation=self.implementation, device_profile=self.device_profile)
            self._set_sign_result("startup", now_ms, sign_result)
        value = {
            "live_sei_mute_mic": {"is_mute_mic": 0},
            "push_video_height": self.height,
            "push_video_width": self.width,
            "sei_index": self._next_index(),
            "signResult": sign_result,
        }
        if self.implementation == 'pc':
            value['ttls_live_scene'] = 'live_studio'
        return b"JSON" + json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def begin_session(self):
        """A new local RTMP session (OBS just connected) is starting.

        The cached signature and its refresh schedule can be arbitrarily
        old after an idle wait or a reconnect. Clear any stale failure
        marker from a previous session so the new one gets a fresh signing
        attempt, force the next signed payload to refresh, and kick a
        background refresh right away so fresh signatures land within a
        second or two.
        """
        with self._sign_lock:
            self._sign_failure_ms = 0
            self._next_refresh_flv_ts = 0
        self._refresh_sign_result_background(int(time.time() * 1000))

    def reused_signed_payload(self):
        _, signed_ms = self._current_sign_result()
        now_ms = int(time.time() * 1000)
        # The payload repeats the signature but its timestamps must stay
        # current: after an idle wait the last signature time can be
        # minutes in the past, which reads as a stale SEI to TikTok.
        if not signed_ms or (now_ms - signed_ms) > 10_000:
            signed_ms = now_ms
        return self.signed_payload(now_ms=signed_ms, refresh_signature=False)

    def small_payload(self, now_ms=None):
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        value = {
            "sei_index": self._next_index(),
            "video_e2e_delay": {
                "capture_window": now_ms,
                "encode": now_ms + 110,
            },
        }
        if self.implementation == 'pc':
            value['ttls_live_scene'] = 'live_studio'
        return b"JSON" + json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def payload(self):
        return self.signed_payload(refresh_signature=True)

    def should_refresh_signature(self, flv_timestamp, interval_ms=30000):
        if self._last_sign_result is None:
            self._next_refresh_flv_ts = int(flv_timestamp) + interval_ms
            return True
        if self._next_refresh_flv_ts is None:
            self._next_refresh_flv_ts = int(flv_timestamp) + interval_ms
            return False
        if self._next_refresh_flv_ts is not None and int(flv_timestamp) >= self._next_refresh_flv_ts:
            while int(flv_timestamp) >= self._next_refresh_flv_ts:
                self._next_refresh_flv_ts += interval_ms
            return True
        return False


MOBILE_TICK_MS = 30000
# Five minutes per request and a refill under one minute, like desktop's batch cache.
MOBILE_TICKS_PER_REQUEST = 10
MOBILE_REFILL_SECONDS = 60
MOBILE_REFILL_RETRY_MS = 5000
# Android signs every 30 s; allow two missed ticks before a signature is stale.
MOBILE_SIGNATURE_MAX_AGE_SECONDS = 95
MOBILE_MAX_CADENCE_GAP_MS = 10000


def _json_str(value):
    return json.dumps(str(value), ensure_ascii=False)


def mobile_sign_plaintext(implementation, *, aid, uid, did, roomid, timestamp, index=None, frametype="2"):
    """The app's exact frameSign plaintext.

    Android FrameSignHelper fills a LinkedHashMap (aid, uid, did, roomid, then
    timestamp in ms and, for periodic ticks, index) and passes the mode
    separately. iOS signInfoWithType:index: fills an NSMutableDictionary with
    all seven keys and writes it with NSJSONSerialization options 0, i.e. in
    hash-table slot order: index, uid, did, roomid, aid, timestamp, frametype.
    """
    if implementation == "ios":
        values = (0 if index is None else index, uid, did, roomid, aid, timestamp, frametype)
        return ('{"index":%s,"uid":%s,"did":%s,"roomid":%s,"aid":%s,"timestamp":%s,"frametype":%s}'
                % tuple(_json_str(v) for v in values))
    text = ('{"aid":%s,"uid":%s,"did":%s,"roomid":%s,"timestamp":%s'
            % tuple(_json_str(v) for v in (aid, uid, did, roomid, timestamp)))
    if index is not None:
        text += ',"index":' + _json_str(index)
    return text + "}"


def flv_video_keyframe(tag_data):
    if not tag_data:
        return False
    byte0 = tag_data[0]
    return ((byte0 >> 4) & (0x07 if byte0 & 0x80 else 0x0F)) == 1


class MobileSeiSigner:
    """Android/iOS camera LIVE: pre-signed 30 s timer ticks and keyframe SEI.

    The app signs on a fixed 30 s timer whose first tick fires immediately; each
    tick has its own timestamp and an index counting from 1. Ticks are signed
    ten at a time and each one is published only once its time is reached.
    """

    def __init__(self, *, uid, device_id, room_id, aid, width, height, log=None, device_profile=None):
        self.implementation = signing_implementation("mobile", device_profile)
        self.device_profile = device_profile or {}
        self.uid = str(uid or "")
        self.device_id = str(device_id or "")
        self.room_id = str(room_id or "")
        self.aid = str(aid or "1233")
        self.width = int(width)
        self.height = int(height)
        self.log = log
        self._lock = threading.Lock()
        self._ticks = {}
        self._next_tick_ms = None
        # The signed counter is unrelated to the SEI index and survives reconnects.
        self._next_signed_index = 1
        self._refreshing = False
        self._retry_at_ms = 0
        self._failure = None
        self.index = -1
        self._startup_done = False
        self._last_stream_ms = None

    def _write_log(self, message):
        if self.log is not None:
            self.log.write(message + "\n")
            self.log.flush()

    def _mode(self, frametype):
        return int(frametype) if self.implementation == "mobile" else None

    def _signed_timestamp(self, now_ms):
        # Android uses currentTimeMillis; iOS formats Unix seconds with %.0f.
        return now_ms if self.implementation == "mobile" else round(now_ms / 1000)

    def _plaintext(self, timestamp, index=None, frametype="2"):
        return mobile_sign_plaintext(self.implementation, aid=self.aid, uid=self.uid, did=self.device_id,
                                     roomid=self.room_id, timestamp=timestamp, index=index, frametype=frametype)

    def _template(self):
        if self.implementation == "ios":
            return self._plaintext(0, 0)
        full = self._plaintext(0)
        return full[:full.index(',"timestamp"')] + "}"

    def startup_metadata(self, now_ms=None):
        """Type-1 RTMP metadata; it never consumes a periodic index."""
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        payload = self._plaintext(self._signed_timestamp(now_ms),
                                  0 if self.implementation == "ios" else None, frametype="1")
        mode = self._mode("1")
        result = frame_sign(payload, implementation="mobile", device_profile=self.device_profile,
                            **({} if mode is None else {"mode": mode}))
        if (not isinstance(result, dict) or str(result.get("frametype")) != "1"
                or not result.get("signinfo") or not result.get("signvalue")):
            raise OperationError("Mobile startup metadata signing failed", ValueError("Invalid type-1 result"))
        self._write_log(f"[framesign] source=rtmp_startup_metadata ts_s={now_ms // 1000} {_sign_result_summary(result)}")
        return json.dumps(result, separators=(",", ":"), ensure_ascii=False)

    def _fill(self, now_ms):
        """Sign the next window of ticks; indices are committed only on success."""
        with self._lock:
            if self._next_tick_ms is None:
                self._next_tick_ms = now_ms
            # Ticks missed during an outage keep their indices, as the app's timer would.
            while self._next_tick_ms + MOBILE_TICK_MS <= now_ms:
                self._next_tick_ms += MOBILE_TICK_MS
                self._next_signed_index += 1
            first_ms, first_index = self._next_tick_ms, self._next_signed_index
        items = frame_sign_ticks(self._template(), device_profile=self.device_profile, mode=self._mode("2"),
                                 start_timestamp_ms=first_ms, step_ms=MOBILE_TICK_MS,
                                 count=MOBILE_TICKS_PER_REQUEST, start_index=first_index)
        if not items or any(str(item["signResult"].get("frametype")) != "2" for item in items):
            raise HostedSignerError("The signer returned invalid mobile tick signatures.")
        with self._lock:
            for item in items:
                self._ticks[int(item["timestamp"])] = item["signResult"]
            self._next_tick_ms = first_ms + len(items) * MOBILE_TICK_MS
            self._next_signed_index = first_index + len(items)
            oldest = now_ms // 1000 - 2 * MOBILE_SIGNATURE_MAX_AGE_SECONDS
            self._ticks = {ts: r for ts, r in self._ticks.items() if ts >= oldest}
            self._failure = None
            last = max(self._ticks)
        self._write_log(f"[framesign_cache] ticks ok first_index={first_index} count={len(items)} until={last}")

    def start_initial_prefetch(self):
        self._fill(int(time.time() * 1000))

    def has_sign_result(self):
        with self._lock:
            return bool(self._ticks)

    def _maybe_refill(self, now_ms):
        with self._lock:
            last = max(self._ticks) if self._ticks else 0
            if self._refreshing or last > now_ms // 1000 + MOBILE_REFILL_SECONDS or now_ms < self._retry_at_ms:
                return
            self._refreshing = True

        def refill():
            try:
                self._fill(int(time.time() * 1000))
            except Exception as exc:
                with self._lock:
                    self._failure = exc
                    self._retry_at_ms = int(time.time() * 1000) + MOBILE_REFILL_RETRY_MS
                self._write_log(f"[framesign_cache] ticks failed error={type(exc).__name__}: {exc}")
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=refill, daemon=True).start()

    def latest_signature(self, now_ms):
        """Newest tick already due, if it is not stale."""
        now_s = now_ms // 1000
        with self._lock:
            due = [ts for ts in self._ticks if ts <= now_s]
            if not due:
                return None
            newest = max(due)
            if now_s - newest > MOBILE_SIGNATURE_MAX_AGE_SECONDS:
                return None
            return self._ticks[newest]

    def begin_session(self):
        self._reset_stream()
        self._maybe_refill(int(time.time() * 1000))

    def _reset_stream(self):
        self.index = -1
        self._startup_done = False
        self._last_stream_ms = None

    def keyframe_payload(self, flv_timestamp, keyframe, now_ms=None):
        """SEI for the first video packet and every keyframe, else None."""
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        if self._last_stream_ms is not None and (
                flv_timestamp < self._last_stream_ms
                or flv_timestamp - self._last_stream_ms > MOBILE_MAX_CADENCE_GAP_MS):
            self._reset_stream()
        self._last_stream_ms = flv_timestamp
        if self._startup_done and not keyframe:
            return None
        self._maybe_refill(now_ms)
        # The newest periodic result replaces the repeating keyframe SEI value as
        # soon as it is produced, so every signed index is published in order.
        sign_result = self.latest_signature(now_ms)
        if sign_result is None:
            with self._lock:
                failure = self._failure
            raise OperationError("No current frame signature is available; forwarding was halted",
                                 failure or RuntimeError("frame-signature cache expired"))
        first = not self._startup_done
        self._startup_done = True
        self.index += 1
        signed = json.dumps(sign_result, separators=(",", ":"), ensure_ascii=False)
        if self.implementation != "ios":
            # Lyrax video_sei_sender_v2: jsoncpp (sorted keys), "ts" always a uint.
            text = ('{"push_video_height":%d,"push_video_width":%d,"sei_index":%d,"signResult":%s,'
                    '"source":"TTLiveSDK_Android","ts":%d}'
                    % (self.height, self.width, self.index, signed, now_ms))
        else:
            # MusicallyCore builds the JSON by hand and appends ,"sei_index":%lld}; the
            # first SEI has no ts.
            text = ('{"push_video_height":%d,"push_video_width":%d,"signResult":%s,"source":"TTLiveSDK_IOS"'
                    % (self.height, self.width, signed))
            if not first:
                text += ',"ts":%d' % now_ms
            text += ',"sei_index":%d}' % self.index
        return b"JSON" + text.encode("utf-8")


class StudioSeiPacer:
    """
    Cadence used by the standalone mirror: startup signed + small, followed by
    signed and small messages distributed through a repeating two-second cycle.
    """

    OFFSETS_MS = (0, 0, 16, 700, 1000)
    KINDS = ("signed_reuse", "small", "signed_new", "signed_reuse", "signed_new")

    def __init__(self):
        self.base_timestamp = None
        self.next_slot = 0
        self.startup_done = False

    def due(self, flv_timestamp):
        if self.base_timestamp is None:
            self.base_timestamp = flv_timestamp
        elapsed = max(0, int(flv_timestamp) - self.base_timestamp)
        due = []
        while True:
            cycle = self.next_slot // len(self.OFFSETS_MS)
            offset = self.OFFSETS_MS[self.next_slot % len(self.OFFSETS_MS)]
            target = cycle * 2000 + offset
            if elapsed < target:
                break
            kind = self.KINDS[self.next_slot % len(self.KINDS)]
            if kind.startswith("signed") and not self.startup_done:
                kind = "startup"
                self.startup_done = True
            due.append(kind)
            self.next_slot += 1
        return due


def bind_listen_url(url):
    return str(url)


def ffmpeg_listen_cmd(ffmpeg, listen_url, timeout):
    listen_timeout = max(1, int(timeout))
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "info",
        "-stats_period",
        "5",
        "-listen",
        "1",
        "-timeout",
        str(listen_timeout),
        "-i",
        bind_listen_url(listen_url),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c",
        "copy",
        "-bsf:v",
        "filter_units=remove_types=6",
        "-map_metadata",
        "-1",
        "-f",
        "flv",
        "pipe:1",
    ]


def ffmpeg_push_cmd(ffmpeg, output_url, *, startup_metadata=None):
    metadata_options = ["-metadata", "signResult=" + startup_metadata] if startup_metadata is not None else []
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "info",
        "-stats_period",
        "5",
        "-f",
        "flv",
        "-i",
        "pipe:0",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c",
        "copy",
        *metadata_options,
        "-f",
        "flv",
        output_url,
    ]


def pump_stderr(name, proc, log):
    for raw in proc.stderr:
        line = raw.decode("utf-8", errors="replace")
        log.write(f"[{name}] {line}")
        log.flush()


class TeeOutput:
    def __init__(self, primary, dump_file, log):
        self.primary = primary
        self.dump_file = dump_file
        self.log = log

    def write(self, data):
        self.primary.write(data)
        if self.dump_file is None:
            return
        try:
            self.dump_file.write(data)
        except OSError as exc:
            self.log.write(f"[dump] disabled after write failure: {exc}\n")
            self.log.flush()
            try:
                self.dump_file.close()
            except Exception:
                pass
            self.dump_file = None

    def flush(self):
        self.primary.flush()
        if self.dump_file is not None:
            try:
                self.dump_file.flush()
            except OSError as exc:
                self.log.write(f"[dump] disabled after flush failure: {exc}\n")
                self.log.flush()
                try:
                    self.dump_file.close()
                except Exception:
                    pass
                self.dump_file = None


def inject_stream(src, output_factory, signer, fps, log, *, on_video=None):
    pacer = StudioSeiPacer()
    video_tags = 0
    injected = 0
    signed = 0
    small = 0
    dst = None

    header = src.read(9)
    if len(header) == 0:
        # No client ever connected (listen timed out) or the client sent
        # nothing. Not an error: the relay loop just reopens the listener.
        log.write("[proxy] no FLV input (no client or listen timed out); reopening listener\n")
        log.flush()
        return
    if len(header) < 9:
        raise RuntimeError("Truncated FLV header from local RTMP input.")
    # New OBS session: reset the signer's session state before forwarding.
    signer.begin_session()
    dst = output_factory()
    try:
        dst.write(header)
    except (BrokenPipeError, OSError) as exc:
        log.write(f"[sei] output closed while writing FLV header: {exc}\n")
        log.flush()
        return
    previous_size = src.read(4)
    if len(previous_size) == 4:
        try:
            dst.write(previous_size)
        except (BrokenPipeError, OSError) as exc:
            log.write(f"[sei] output closed while writing FLV previous tag size: {exc}\n")
            log.flush()
            return

    while True:
        tag_header = src.read(11)
        if len(tag_header) < 11:
            break
        data_size = _read_u24_be(tag_header[1:4])
        tag_data = src.read(data_size)
        src.read(4)
        if len(tag_data) < data_size:
            break

        out_data = tag_data
        media_video = tag_header[0] == 9 and video_tag_accepts_sei(tag_data)
        if tag_header[0] == 9 and isinstance(signer, MobileSeiSigner):
            # Mobile: one SEI on the first video packet and on every keyframe.
            video_tags += 1
            timestamp = int.from_bytes(tag_header[7:8] + tag_header[4:7], "big")
            payload = signer.keyframe_payload(timestamp, flv_video_keyframe(tag_data)) if media_video else None
            if payload is not None:
                hevc = bool(tag_data and (tag_data[0] & 0x80))
                out_data, ok = inject_sei_into_tag(tag_data, [build_hevc_sei100(payload) if hevc else build_h264_sei100(payload)])
                if ok:
                    injected += 1
                    signed += 1
                    if injected <= 8 or injected % 60 == 0:
                        log.write(f"[sei] injected total={injected} video_tag={video_tags} flv_ts={timestamp} kinds=mobile_keyframe\n")
                        log.flush()
        elif tag_header[0] == 9:
            video_tags += 1
            timestamp = int.from_bytes(tag_header[7:8] + tag_header[4:7], "big")
            due = pacer.due(timestamp) if media_video else []
            if due:
                hevc = bool(tag_data and (tag_data[0] & 0x80))
                nals = []
                for kind in due:
                    now_ms = int(time.time() * 1000)
                    if kind == "startup":
                        payload = signer.startup_signed_payload(now_ms=now_ms)
                        signed += 1
                    elif kind == "small":
                        payload = signer.small_payload(now_ms=now_ms)
                        small += 1
                    elif kind == "signed_reuse":
                        payload = signer.reused_signed_payload()
                        signed += 1
                    else:
                        refresh = signer.should_refresh_signature(timestamp)
                        payload = signer.signed_payload(
                            now_ms=now_ms,
                            refresh_signature=refresh,
                        )
                        signed += 1
                    nals.append(build_hevc_sei100(payload) if hevc else build_h264_sei100(payload))

                out_data, ok = inject_sei_into_tag(tag_data, nals)
                if ok:
                    injected += len(nals)
                    if injected <= 8 or injected % 60 == 0:
                        log.write(
                            f"[sei] injected total={injected} signed={signed} small={small} "
                            f"video_tag={video_tags} flv_ts={timestamp} kinds={','.join(due)}\n"
                        )
                        log.flush()

        try:
            dst.write(tag_header[:1] + _write_u24_be(len(out_data)) + tag_header[4:])
            dst.write(out_data)
            dst.write(struct.pack(">I", len(out_data) + 11))
            dst.flush()
            if media_video and on_video is not None:
                on_video()
        except (BrokenPipeError, OSError) as exc:
            log.write(f"[sei] output closed while writing FLV tag: {exc}\n")
            log.flush()
            break

    log.write(f"[sei] finished video_tags={video_tags} injected={injected} signed={signed} small={small}\n")
    log.flush()


def _terminate_process(proc):
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass


def _subprocess_creationflags():
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _unique_dump_path(path):
    dump_path = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    nonce = f"{os.getpid()}-{time.time_ns() % 1000000:06d}"
    return dump_path.with_name(f"{dump_path.stem}.{stamp}.{nonce}{dump_path.suffix or '.flv'}")


def _relay_once(args, signer, log):
    listen_proc = None
    dump_file = None
    input_stream = sys.stdin.buffer
    if args.input_flv == "listen":
        listen_proc = subprocess.Popen(
            ffmpeg_listen_cmd(args.ffmpeg, args.listen_url, args.timeout),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_subprocess_creationflags(),
        )
        input_stream = listen_proc.stdout

    # The TikTok push process is created lazily, on first actual FLV data
    # from OBS: during the idle wait (OBS not connected or reconnecting)
    # an eager push would sit connected to TikTok with no data, get torn
    # down server-side, and leave the first real video writing into a
    # dead pipe.
    push_proc = None
    activity_file = getattr(args, 'activity_file', '')
    next_marker_update = 0

    def mark_activity():
        nonlocal next_marker_update
        now = time.monotonic()
        if now >= next_marker_update:
            next_marker_update = now + 1
            try:
                Path(activity_file).touch()
            except OSError:
                pass

    def output_factory():
        nonlocal push_proc, dump_file
        push_proc = subprocess.Popen(
            ffmpeg_push_cmd(args.ffmpeg, args.output_url, startup_metadata=signer.startup_metadata()),
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_subprocess_creationflags(),
        )
        threading.Thread(target=pump_stderr, args=("push", push_proc, log), daemon=True).start()
        output_stream = push_proc.stdin
        if args.dump_output_flv:
            dump_path = _unique_dump_path(args.dump_output_flv)
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            dump_file = dump_path.open("wb")
            log.write(f"[dump] writing post-SEI outbound FLV to {dump_path}\n")
            log.flush()
            output_stream = TeeOutput(output_stream, dump_file, log)
        return output_stream

    if listen_proc is not None:
        threading.Thread(target=pump_stderr, args=("listen", listen_proc, log), daemon=True).start()

    try:
        inject_stream(input_stream, output_factory, signer, args.fps, log,
                      on_video=mark_activity if activity_file else None)
    finally:
        if activity_file:
            try:
                Path(activity_file).unlink(missing_ok=True)
            except OSError:
                pass
        if dump_file is not None:
            try:
                dump_file.close()
            except Exception:
                pass
        _terminate_process(listen_proc)
        _terminate_process(push_proc)

    listen_code = listen_proc.wait() if listen_proc is not None else 0
    push_code = push_proc.wait() if push_proc is not None else 0
    return push_code or listen_code or 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--input-flv", choices=("listen", "pipe"), default="listen")
    parser.add_argument("--listen-url", default="")
    parser.add_argument("--output-url", required=True)
    parser.add_argument("--uid", default="")
    parser.add_argument("--device-id", default="")
    parser.add_argument("--room-id", default="")
    parser.add_argument("--aid", default="8311")
    parser.add_argument("--device-type", choices=('pc', 'mobile'), default='pc')
    parser.add_argument("--config-path", default='')
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--resolution", default="1920x1080")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--log", default="")
    parser.add_argument("--error-report", default="")
    parser.add_argument("--activity-file", default="")
    parser.add_argument("--dump-output-flv", default="")
    args = parser.parse_args()

    if args.input_flv == "listen" and not args.listen_url:
        parser.error("--listen-url is required when --input-flv=listen")

    try:
        return _run_proxy(args)
    except Exception as exc:
        write_proxy_error(args.error_report, exc)
        raise


def _run_proxy(args):
    width, height = args.resolution.lower().replace("*", "x").split("x", 1)
    args.width = int(width)
    args.height = int(height)
    log_path = Path(args.log) if args.log else None
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = log_path.open("w", encoding="utf-8", errors="replace")
    else:
        log = sys.stderr
    try:
        return _run_proxy_with_log(args, log)
    finally:
        if log is not sys.stderr:
            log.close()


def _run_proxy_with_log(args, log):
    profile = {}
    if args.device_type == 'mobile':
        from Libs.client_profiles import device_records, mobile_record_defaults, ClientImplementation
        if not args.config_path:
            raise ValueError('--config-path is required for mobile')
        config = json.loads(Path(args.config_path).read_text(encoding='utf-8'))
        profile = mobile_record_defaults(device_records(config).get('mobile', {}))
        if str(profile.get('device_id')) != args.device_id or str(profile.get('aid')) != args.aid:
            raise ValueError('Proxy identity differs from the saved Android profile')
        ClientImplementation('mobile', profile).validate()
    signer = create_sei_signer(
        implementation=args.device_type,
        device_profile=profile,
        uid=args.uid,
        device_id=args.device_id,
        room_id=args.room_id,
        aid=args.aid,
        width=args.width,
        height=args.height,
        log=log,
    )
    log.write(f"[framesign] implementation={args.device_type} backend={'dev' if is_development() else 'api'}\n")
    log.flush()
    signer.start_initial_prefetch()

    if args.input_flv == "pipe":
        return _relay_once(args, signer, log)

    attempt = 0
    while True:
        attempt += 1
        log.write(f"[proxy] waiting for OBS/local RTMP connection attempt={attempt}\n")
        log.flush()
        try:
            code = _relay_once(args, signer, log)
            log.write(f"[proxy] local RTMP session ended code={code}; reopening listener\n")
            log.flush()
        except Exception as exc:
            # A dead session (OBS disconnected mid-stream, TikTok reset
            # the push, a signer call failing after a long idle) must
            # crash neither the proxy child nor the stream: log it and
            # reopen the listener so OBS can reconnect.
            log.write(f"[proxy] session error: {type(exc).__name__}: {exc}; reopening listener\n")
            log.flush()
        time.sleep(1)


if __name__ == "__main__":
    raise SystemExit(main())
