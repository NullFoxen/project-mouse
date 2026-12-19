"""Correlated file playback; no work starts at import/construction.

MQTT dispatch/cache and decoder supervision are separate. Only the existing
bridge audio thread calls run(). Physical speaker completion is never asserted.
"""
from dataclasses import dataclass, field
import json
import os
from pathlib import PurePosixPath
import re
import select
import stat
import subprocess
import threading
import time
import uuid


ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
TERMINAL = {"source_drained", "failed", "cancelled"}


class PlaybackFailure(Exception):
    """Internal, constant diagnostic codes only; never emit SDK exception text."""


@dataclass(eq=False)
class PlaybackRecord:
    session_id: str
    request_id: str
    expires_ms: int
    source: str = None
    state: str = "accepted"
    sequence: int = 1
    verified: bool = False
    transmitted: bool = False
    reason: str = None
    cancel: threading.Event = field(default_factory=threading.Event)
    control_pending: bool = False
    control_required: bool = False
    control_ok: bool = False
    control_done: threading.Event = field(default_factory=threading.Event)
    rtc_generation: int = 0
    publication_pending: bool = False
    running: bool = False
    proc: object = None

    @property
    def key(self):
        return self.session_id, self.request_id


class PlaybackProtocol:
    def __init__(self, publish, ready, data_root="/data", capacity=256,
                 clock=time.monotonic, wall_clock=time.time, popen=None,
                 read=None, wait_readable=None, sleep=time.sleep):
        self.bridge_id = uuid.uuid4().hex
        self.publish = publish
        self.ready = ready
        self.data_root = os.fspath(data_root)
        self.capacity = capacity
        self.clock, self.wall_clock = clock, wall_clock
        self.popen = popen or subprocess.Popen
        self.read = read or os.read
        self.wait_readable = wait_readable or self._readable
        self.sleep = sleep
        self.records = {}
        self.lock = threading.RLock()

    @staticmethod
    def _readable(pipe, timeout):
        return bool(select.select([pipe], [], [], timeout)[0])

    @staticmethod
    def parse(raw, command):
        if not isinstance(raw, (bytes, str)) or len(raw) > 8192:
            raise ValueError("Payload size/type")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON field")
                result[key] = value
            return result
        value = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1:
            raise ValueError("Protocol version")
        allowed = {"version", "request_id", "session_id", "bridge_id", "expires_unix_ms"}
        allowed.add("source" if command == "request" else "command_id")
        if set(value) - allowed:
            raise ValueError("Unexpected field")
        for key in ("request_id", "session_id", "bridge_id"):
            if not isinstance(value.get(key), str) or not ID.fullmatch(value[key]):
                raise ValueError("Identifier")
        if type(value.get("expires_unix_ms")) is not int or not 0 < value["expires_unix_ms"] < 2**63:
            raise ValueError("Expiry")
        if command in ("query", "cancel"):
            if not isinstance(value.get("command_id"), str) or not ID.fullmatch(value["command_id"]):
                raise ValueError("Command identifier")
        elif command == "request":
            source = value.get("source")
            if (not isinstance(source, str) or len(source) > 512 or "\x00" in source
                    or "\\" in source or not source.startswith("/data/")
                    or ".." in PurePosixPath(source).parts or not source.endswith(".wav")):
                raise ValueError("Source path")
        else:
            raise ValueError("Command")
        return value

    def _open_source(self, source):
        """Open below /data without following symlinks, including parents.

        FFmpeg inherits this descriptor, pinning the checked inode across rename.
        No shell or URL/protocol input is accepted by structured playback.
        """
        parts = PurePosixPath(source).parts[2:]
        if not parts:
            raise ValueError("Empty source")
        directory = os.open(self.data_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 64 * 1024 * 1024:
                    raise ValueError("Source must be a bounded nonempty regular file")
                header = os.pread(fd, 12, 0)
                if header[:4] not in (b"RIFF", b"RIFX", b"RF64") or header[8:12] != b"WAVE":
                    raise ValueError("Source must contain a WAV header")
            except Exception:
                os.close(fd)
                raise
            return fd
        finally:
            os.close(directory)

    def _event(self, record, reply_to=None):
        result = {"version": 1, "bridge_id": self.bridge_id,
                  "session_id": record.session_id, "request_id": record.request_id,
                  "state": record.state, "sequence": record.sequence,
                  "execution_verified": record.verified, "decoder_reaped": record.verified,
                  "transmission_verified": record.transmitted,
                  "physical_speaker_completion_verified": False,
                  "cancel_requested": record.cancel.is_set()}
        if reply_to is not None:
            result["reply_to"] = reply_to
        if record.reason:
            result["reason"] = record.reason
        return result

    def _emit(self, record, reply_to=None):
        event = self._event(record, reply_to)
        try:
            self.publish(event)  # Nonblocking MQTT enqueue; cache remains authoritative on loss.
        except Exception:
            pass
        return event

    def _change(self, record, state, verified=False, transmitted=False, reason=None):
        record.state = state
        record.verified, record.transmitted, record.reason = verified, transmitted, reason
        record.sequence += 1

    @staticmethod
    def sdk_success(result):
        # Pinned Agora 2.4.9 ctypes C-int APIs return Python int; zero is success.
        return type(result) is int and result == 0

    def cancel_record(self, record, reason=None):
        with self.lock:
            if self.records.get(record.key) is record:
                self._cancel(record)
                if reason:
                    record.reason = reason
                self._emit(record)

    def _retire_if_quiescent(self):
        # Retire the entire identity namespace, never forget IDs within it.
        # Queued references cannot execute: begin_control/run check record identity.
        if not all(r.verified and r.state in TERMINAL and not r.running
                   and not r.publication_pending and not r.control_pending
                   and r.proc is None for r in self.records.values()):
            return False
        self.bridge_id = uuid.uuid4().hex
        self.records.clear()
        return True

    def _refresh_exit(self, record):
        """Only inspect/reap an already-stopped decoder; no waiting or reconnecting."""
        if not record.running and record.proc is not None:
            try:
                if record.proc.poll() is None:
                    return
            except Exception:
                return
            try:
                record.proc.wait(timeout=0)
                record.proc.stdout.close()
            except Exception:
                return
            record.proc = None
            self._change(record, "cancelled" if record.cancel.is_set() else "failed", True,
                         reason="DecoderExitConfirmed")

    def handle(self, command, raw):
        """Return (new queue record, cancellation scope); never start a decoder.

        Queries/cancellations are local-only even while disconnected. Records
        and tombstones are retained within an identity namespace. At capacity,
        a fully verified quiescent namespace can retire; old IDs never retarget.
        """
        try:
            value = self.parse(raw, command)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return None, None
        key = value["session_id"], value["request_id"]
        reply_to = value.get("command_id")
        with self.lock:
            unknown = PlaybackRecord(*key, value["expires_unix_ms"], state="unknown/unverified")
            if value["bridge_id"] != self.bridge_id:
                unknown.reason = "BridgeInstanceMismatch"
                self._emit(unknown, reply_to)
                return None, None
            record = self.records.get(key)
            if command == "query":
                if record:
                    self._refresh_exit(record)
                self._emit(record or unknown, reply_to)
                return None, None
            if command == "cancel":
                if record is None:
                    if len(self.records) >= self.capacity:
                        unknown.reason = "CacheFull"
                        self._emit(unknown, reply_to)
                        return None, key
                    record = PlaybackRecord(*key, value["expires_unix_ms"], state="cancelled", verified=True)
                    record.cancel.set()
                    self.records[key] = record
                else:
                    self._cancel(record)
                    self._refresh_exit(record)
                self._emit(record, reply_to)
                return None, key
            if record is not None:
                if record.source is not None and record.source != value["source"]:
                    # Do not emit a synthetic sequence that the cache cannot reproduce.
                    # Cancel ambiguous nonterminal work; immutable terminal evidence stays valid.
                    self._cancel(record)
                    if record.state not in TERMINAL or record.cancel.is_set():
                        record.reason = "RequestIdentityConflict"
                    self._emit(record)
                else:
                    self._emit(record)
                return None, None
            if len(self.records) >= self.capacity:
                unknown.reason = "GenerationRetired" if self._retire_if_quiescent() else "CacheFull"
                self._emit(unknown)
                return None, None
            record = PlaybackRecord(*key, value["expires_unix_ms"], source=value["source"])
            self.records[key] = record
            reason = None
            now = int(self.wall_clock() * 1000)
            if not now < record.expires_ms <= now + 120000:
                reason = "ExpiredOrExcessiveLifetime"
            elif not self.ready():
                reason = "DisconnectedOrUnavailable"
            else:
                try:
                    fd = self._open_source(record.source)
                    os.close(fd)
                except (OSError, ValueError):
                    reason = "UnsafeOrUnavailableSource"
            if reason:
                record.state, record.verified, record.reason = "failed", True, reason
            self._emit(record)
            return (record if record.state == "accepted" else None), None

    def _cancel(self, record):
        if record.state in TERMINAL and record.verified:
            return
        record.cancel.set()
        if record.control_pending or record.publication_pending or record.running or record.proc is not None:
            if record.state != "unknown/unverified":
                self._change(record, "unknown/unverified", reason="CancellationPending")
        else:
            self._change(record, "cancelled", True)

    def begin_control(self, record):
        with self.lock:
            if (self.records.get(record.key) is not record or record.cancel.is_set()
                    or record.state != "accepted" or record.control_pending
                    or record.control_done.is_set()):
                return False
            record.control_pending = True
            return True

    def finish_control(self, record, success):
        with self.lock:
            record.control_pending = False
            record.control_ok = success
            record.control_done.set()
            if record.cancel.is_set():
                self._cancel(record)
            elif not success:
                self._cancel(record)
                record.reason = "SpeakerOpenUnverified"
            self._emit(record)

    def begin_publication(self, records):
        """Reserve request ownership before an asynchronous SDK publication."""
        with self.lock:
            owned = [r for r in records if r.state == "accepted" and not r.cancel.is_set()]
            for record in owned:
                record.publication_pending = True
            return owned

    def finish_publication(self, records):
        """Called only after the SDK call returns, or startup never executes."""
        with self.lock:
            for record in records:
                record.publication_pending = False
                if record.cancel.is_set() and not record.control_pending and not record.running and record.proc is None:
                    self._change(record, "cancelled", True)
                    self._emit(record)

    def cancel_all(self):
        with self.lock:
            for record in self.records.values():
                if record.state not in TERMINAL or not record.verified:
                    self._cancel(record)
                    self._emit(record)

    def reject(self, record, reason):
        with self.lock:
            if (record.state == "accepted" and not record.running and not record.publication_pending
                    and not record.control_pending and not record.cancel.is_set()):
                self._change(record, "failed", True, reason=reason)
                self._emit(record)

    @staticmethod
    def _reap(proc):
        if proc is None:
            return True
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1)
            else:
                proc.wait(timeout=0)
            proc.stdout.close()
            return True
        except Exception:
            return False

    def run(self, record, send_frame, alive, rate=8000):
        """Run only on the bridge's existing TX thread. Sender success must be int 0."""
        with self.lock:
            if self.records.get(record.key) is not record or record.state != "accepted" or record.cancel.is_set() or record.running or record.publication_pending or record.control_pending:
                return
            record.running = True  # Includes startup race; cancellation cannot prematurely verify it.
        proc, fd = None, None
        eof = False
        sent = 0
        error = None
        frame_bytes = (rate // 50) * 2
        pending = bytearray()
        deadline = self.clock() + min(120, max(0, record.expires_ms / 1000 - self.wall_clock()))
        last_data = self.clock()
        try:
            if self.wall_clock() * 1000 >= record.expires_ms:
                raise PlaybackFailure("PlaybackDeadline")
            if not self.ready() or not alive() or record.cancel.is_set():
                raise PlaybackFailure("PlaybackUnavailable")
            fd = self._open_source(record.source)
            if record.cancel.is_set():
                raise PlaybackFailure("CancelledBeforeSpawn")
            proc = self.popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                              "-protocol_whitelist", "file,pipe", "-f", "wav",
                              "-i", "/proc/self/fd/%d" % fd, "-vn", "-f", "s16le",
                              "-ac", "1", "-ar", str(rate), "pipe:1"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, pass_fds=(fd,))
            os.close(fd)
            fd = None
            with self.lock:
                record.proc = proc
                if not record.cancel.is_set():
                    self._change(record, "started")
                    self._emit(record)
            while not record.cancel.is_set() and alive() and self.ready():
                now = self.clock()
                if now >= deadline or self.wall_clock() * 1000 >= record.expires_ms:
                    raise PlaybackFailure("PlaybackDeadline")
                if not self.wait_readable(proc.stdout, 0.1):
                    if self.clock() - last_data >= 3:
                        raise PlaybackFailure("DecoderStalled")
                    continue
                chunk = self.read(proc.stdout.fileno(), frame_bytes - len(pending))
                if not chunk:
                    eof = True
                    if len(pending) % 2:
                        raise PlaybackFailure("IncompletePcmSample")
                else:
                    last_data = self.clock()
                    pending.extend(chunk)
                if len(pending) == frame_bytes or (eof and pending):
                    if record.cancel.is_set() or not alive() or not self.ready():
                        break
                    result = send_frame(bytes(pending).ljust(frame_bytes, b"\x00"))
                    if not self.sdk_success(result):
                        raise PlaybackFailure("SenderRejectedFrame")
                    sent += 1
                    pending.clear()
                    self.sleep(0.02)
                if eof:
                    code = proc.wait(timeout=1)
                    if code != 0 or sent == 0:
                        raise PlaybackFailure("DecoderFailedOrEmpty")
                    break
            if not eof:
                error = "Interrupted"
        except Exception as exc:
            error = str(exc) if isinstance(exc, PlaybackFailure) else type(exc).__name__
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    error = error or "SourceCloseFailed"
            verified = self._reap(proc)
            with self.lock:
                record.running = False
                record.proc = None if verified else proc
                if not verified:
                    self._change(record, "unknown/unverified", reason="DecoderExitUnverified")
                elif record.cancel.is_set():
                    self._change(record, "cancelled", True)
                elif error or not eof or not alive() or not self.ready():
                    self._change(record, "failed", True, reason=error or "ConnectionLost")
                else:
                    self._change(record, "source_drained", True, True)
                self._emit(record)
