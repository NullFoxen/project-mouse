"""Stage 2 capture. Import/construction never launches capture.

Live start is explicit through CaptureSession.start(), after controller.enable().
Linux/WSL only for the Docker stream adapter. No MQTT or model generation.
"""
import os
import select
import subprocess
import time
import uuid
from pathlib import Path
from threading import Event, Lock
from controller import State, CancelledError

RATE = 16000
BYTES_PER_SECOND = RATE * 2
VAD_SETTINGS = dict(min_speech_duration_ms=200,
                    min_silence_duration_ms=700, speech_pad_ms=150)


class CaptureError(Exception):
    pass


class SileroDetector:
    """Lazy imports; loading a model requires an explicit call, never import."""
    def __init__(self):
        self._function = None

    def segments(self, pcm):
        if self._function is None:
            from faster_whisper.vad import get_speech_timestamps, VadOptions
            import numpy as np
            self._function = get_speech_timestamps
            self._options = VadOptions(**VAD_SETTINGS)
            self._np = np
        audio = self._np.frombuffer(pcm, dtype='<i2').astype(self._np.float32) / 32768.0
        return self._function(audio, vad_options=self._options, sampling_rate=RATE)


class VadBuffer:
    """Bounded rolling batch Silero evaluation, at most once per 0.5 seconds.

    Emits ('start', None), then ('end', pcm) or ('long', None).
    A long utterance is discarded, not submitted as a clipped wake phrase.
    After long speech, discard until a confirmed silent interval before rearming.
    """
    def __init__(self, detector, max_speech=20, pre_roll=0.8):
        if not 1 <= max_speech <= 60 or not 0 <= pre_roll <= 2:
            raise ValueError('Invalid VAD buffer limits')
        self.detector = detector
        self.max_speech = int(max_speech * RATE)
        self.pre_roll = int(pre_roll * RATE)
        self.limit = self.max_speech + self.pre_roll + 2 * RATE
        self.reset()

    def reset(self):
        self.pcm = bytearray()
        self.offset = 0
        self.total = 0
        self.last_check = 0
        self.start_sample = None
        self.discarding = False

    def feed(self, chunk):
        if len(chunk) % 2 or len(chunk) > BYTES_PER_SECOND:
            raise CaptureError('Malformed or oversized PCM chunk')
        self.pcm.extend(chunk)
        self.total += len(chunk) // 2
        if len(self.pcm) > self.limit * 2:
            trim = len(self.pcm) // 2 - self.limit
            del self.pcm[:trim * 2]
            self.offset += trim
        if self.total - self.last_check < RATE // 2:
            return []
        self.last_check = self.total
        segments = self.detector.segments(bytes(self.pcm))
        if self.discarding:
            # Inspect recent audio only; historical speech must not hold the gate.
            recent = self.detector.segments(bytes(self.pcm[-2 * RATE:]))
            if not recent:
                self.reset()
            return []
        events = []
        if self.start_sample is None and segments:
            self.start_sample = self.offset + segments[0]['start']
            events.append(('start', None))
        if self.start_sample is not None:
            relevant = [s for s in segments
                        if self.offset + s['end'] > self.start_sample]
            if relevant:
                end = self.offset + relevant[0]['end']
                # The existing helper finalizes open speech at buffer end;
                # require 0.7s trailing PCM before treating that endpoint as final.
                if end - self.start_sample < self.max_speech and self.total - end >= int(0.7 * RATE):
                    begin = max(self.offset, self.start_sample - self.pre_roll)
                    finish = min(self.total, end + int(0.4 * RATE))
                    audio = bytes(self.pcm[(begin-self.offset)*2:(finish-self.offset)*2])
                    events.append(('end', audio))
                    self.reset()
                    return events
            if self.total - self.start_sample >= self.max_speech:
                self.start_sample = None
                self.discarding = True
                events.append(('long', None))
        if self.start_sample is None and not self.discarding:
            # Retain enough for pending sub-200ms speech plus the pre-roll.
            keep = self.pre_roll + 2 * RATE
            if len(self.pcm) > keep * 2:
                trim = len(self.pcm)//2 - keep
                del self.pcm[:trim*2]
                self.offset += trim
        return events


# Executed only by an explicitly started DockerStream, never at import time.
# Token directory is uniquely allocated before launch; no shared filenames.
REMOTE_SUPERVISOR = r'''
import os,sys,time,signal,subprocess
from pathlib import Path
root=Path(sys.argv[1])
proc=None
try:
    if not (root/'stop').exists():
        proc=subprocess.Popen(['ffmpeg','-nostdin','-hide_banner','-loglevel','error',
          '-rtsp_transport','tcp','-i','rtsp://127.0.0.1:8554/ebo',
          '-map','0:a:0','-vn','-ac','1','-ar','16000',
          '-t','25','-f','s16le','pipe:1'], start_new_session=True,
          stderr=subprocess.DEVNULL)
        deadline=time.monotonic()+30
        while proc.poll() is None and not (root/'stop').exists() and time.monotonic()<deadline:
            time.sleep(0.05)
finally:
    if proc is not None:
        if proc.poll() is None:
            os.killpg(proc.pid,signal.SIGTERM)
            try: proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid,signal.SIGKILL)
                proc.wait()
        else: proc.wait()
    # This marker proves this supervisor reaped its specific child.
    (root/'exited').touch()
'''


class DockerStream:
    """Owns host launcher and token-scoped remote supervisor/FFmpeg.

    request_stop only sets an Event, so OFF never waits on Docker.
    reap sends a scoped stop and checks the remote exit marker before host exit.
    Losing Docker connectivity leaves ownership unresolved (fail closed).
    A 30s remote lifetime bounds an orphan's normal lifetime even if host dies.
    """
    def __init__(self, bridge=None, run=None, popen=None, clock=time.monotonic):
        self.bridge = Path(bridge) if bridge else Path.home() / 'mouse-bridge'
        self._run = run or subprocess.run
        self._popen = popen or subprocess.Popen
        self.clock = clock
        self.token = '/tmp/mouse-capture-' + uuid.uuid4().hex
        self.stop = Event()
        self.lock = Lock()
        self.host = None
        self.started = False
        self.allocated = False
        self.remote_may_run = False
        self.remote_verified = False
        self.host_verified = False
        self._host_kill_at = None

    def _command(self, script):
        return ['docker','compose','exec','-T','ebo-engine','python','-c',script,self.token]

    def _control(self, script):
        return self._run(self._command(script), cwd=self.bridge,
                         capture_output=True, timeout=2, check=True)

    def start(self, operation):
        with self.lock:
            operation.check()
            if self.stop.is_set() or self.started:
                raise CancelledError()
            self.started = True
            self._control("from pathlib import Path; import sys; Path(sys.argv[1]).mkdir(mode=0o700)")
            self.allocated = True
            operation.check()
            if self.stop.is_set():
                raise CancelledError()
            self.remote_may_run = True
            self.host = self._popen(self._command(REMOTE_SUPERVISOR), cwd=self.bridge,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL, start_new_session=True)

    def read(self, timeout=0.1):
        if self.stop.is_set():
            raise CancelledError()
        if self.host is None:
            raise CaptureError('Capture not started')
        ready, _, _ = select.select([self.host.stdout], [], [], timeout)
        if not ready:
            return None
        data = os.read(self.host.stdout.fileno(), 8192)
        if data == b'':
            raise CaptureError('RTSP capture ended or disconnected')
        return data

    def request_stop(self):
        self.stop.set()

    def reap(self):
        self.request_stop()
        # Never wait for start() under this lock: a startup in flight is pending.
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if not self.remote_may_run:
                self.remote_verified = True
            elif not self.remote_verified:
                result = self._control("from pathlib import Path; import sys; p=Path(sys.argv[1]); (p/'stop').touch(); print(int((p/'exited').exists()))")
                self.remote_verified = result.stdout.strip() == b'1'
            if self.host is None:
                self.host_verified = not self.remote_may_run
            elif self.host.poll() is not None:
                self.host.wait()
                self.host_verified = True
                self.host.stdout.close()
            elif self.remote_verified:
                if self._host_kill_at is None:
                    self.host.terminate()
                    self._host_kill_at = self.clock() + 1
                elif self.clock() >= self._host_kill_at:
                    self.host.kill()
            return self.remote_verified and self.host_verified
        finally:
            self.lock.release()


class CaptureSession:
    """One bounded capture attempt, integrated with the Stage 1 state machine.

    tick() is called by a future software event loop; no background thread starts
    on construction. A verified old stream is required before any retry.
    Controller owns this session, which in turn owns both stream endpoints.
    """
    def __init__(self, controller, detector, stream_factory= DockerStream,
                 clock=time.monotonic, idle_timeout=20, stall_timeout=3,
                 attempt_timeout=25):
        self.controller = controller
        self.detector = detector
        self.factory = stream_factory
        self.clock = clock
        self.idle_timeout = idle_timeout
        self.stall_timeout = stall_timeout
        self.attempt_timeout = attempt_timeout
        self.operation = None
        self.stream = None
        self.stop = Event()
        self.vad = VadBuffer(detector)
        self.phase = 'new'
        self.pending_audio = None
        self.pending_error = None
        self.pending_idle = False
        self.next_retry = None
        self.last_error = None
        self.remainder = b''
        self.cleanup_lock = Lock()

    def start(self, operation):
        if self.phase != 'new':
            raise RuntimeError('Session already registered')
        self.operation = operation
        if not self.controller.register_worker(operation, self):
            raise CancelledError()
        self._open()

    def _check(self):
        self.operation.check()
        if self.stop.is_set():
            raise CancelledError()

    def _open(self):
        self._check()
        if self.controller.state not in (State.WAITING_FOR_WAKE, State.FOLLOW_UP):
            raise RuntimeError('Capture allowed only in listening states')
        self.vad.reset()
        self.remainder = b''
        self.stream = self.factory()
        self.started_at = self.last_data = self.clock()
        self.phase = 'listening'
        try:
            self._check()
            self.stream.start(self.operation)
            self._check()
        except CancelledError:
            self.request_stop()
            raise
        except Exception as error:
            self._fail(error)

    def request_stop(self):
        self.stop.set()
        if self.stream:
            self.stream.request_stop()

    def reap(self):
        self.request_stop()
        if not self.cleanup_lock.acquire(blocking=False):
            return False
        try:
            if self.stream and not self.stream.reap():
                return False
            self.vad.reset()
            self.remainder = b''
            self.pending_audio = None
            self.phase = 'stopped'
            return True
        finally:
            self.cleanup_lock.release()

    def _fail(self, error):
        self.last_error = type(error).__name__  # No transcript/audio in diagnostics.
        self.pending_audio = None
        self.pending_error = True
        self.pending_idle = False
        if self.stream:
            self.stream.request_stop()
        self.phase = 'draining'

    def _drain(self):
        if not self.cleanup_lock.acquire(blocking=False):
            return []
        try:
            try:
                if self.stream and not self.stream.reap():
                    return []
            except Exception as error:
                self.last_error = type(error).__name__
                return []  # No replacement until termination is proven.
        finally:
            self.cleanup_lock.release()
        self._check()
        if self.pending_idle:
            self.pending_idle = False
            self._open()
            return [('silence', None)]
        if self.pending_error:
            self.vad.reset()
            self.remainder = b''
            if self.controller.transition(self.operation, State.RECONNECTING):
                delay = self.controller.reconnect(self.operation)
                self.next_retry = self.clock() + delay
                self.phase = 'retry'
                return [('connection_error', self.last_error)]
        else:
            audio = self.pending_audio
            self.pending_audio = None
            if self.controller.transition(self.operation, State.TRANSCRIBING):
                self.phase = 'complete'
                return [('utterance', audio)]
        return []

    def tick(self):
        try:
            self._check()
            if self.phase == 'retry':
                if self.clock() >= self.next_retry:
                    if self.controller.transition(self.operation, State.WAITING_FOR_WAKE):
                        self.pending_error = None
                        self._open()
                return []
            if self.phase == 'draining':
                return self._drain()
            if self.phase != 'listening':
                return []
            now = self.clock()
            if now - self.started_at >= self.attempt_timeout:
                raise CaptureError('Capture attempt deadline exceeded')
            data = self.stream.read(0.1)
            self._check()
            if data is None:
                if now - self.last_data >= self.stall_timeout:
                    raise CaptureError('No PCM received')
                return []
            if len(data) > BYTES_PER_SECOND:
                raise CaptureError('Oversized PCM read')
            self.last_data = self.clock()
            data = self.remainder + data
            self.remainder = data[len(data)//2*2:]
            events = self.vad.feed(data[:len(data)//2*2])
            self._check()
            for event, audio in events:
                if event == 'start':
                    self.controller.transition(self.operation, State.CAPTURING_TURN)
                elif event == 'end':
                    self.pending_audio = audio
                    self.pending_error = None
                    self.stream.request_stop()
                    self.phase = 'draining'
                elif event == 'long':
                    raise CaptureError('Utterance too long')
            if self.vad.start_sample is None and self.clock()-self.started_at >= self.idle_timeout:
                self.pending_idle = True
                self.pending_error = None
                self.stream.request_stop()
                self.phase = 'draining'
            return [(event, None) for event, _ in events if event == 'start']
        except CancelledError:
            self.request_stop()
            return []
        except Exception as error:
            self._fail(error)
            return []