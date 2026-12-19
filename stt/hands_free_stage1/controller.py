"""Stage 1: no hardware adapters, services, network calls, or subprocess launches."""
from dataclasses import dataclass, field
from enum import Enum, auto
from threading import Event, RLock, Lock
from typing import Protocol


class State(Enum):
    OFF = auto()
    WAITING_FOR_WAKE = auto()
    CAPTURING_TURN = auto()
    TRANSCRIBING = auto()
    GENERATING = auto()
    PLAYBACK = auto()
    FOLLOW_UP = auto()
    RECONNECTING = auto()
    STOPPING = auto()


@dataclass(eq=False)
class Operation:
    generation: int
    cancelled: Event = field(default_factory=Event)

    def check(self):
        if self.cancelled.is_set():
            raise CancelledError()


class CancelledError(Exception):
    pass


class OwnedWorker(Protocol):
    """One explicitly owned endpoint, including a separate remote FFmpeg handle.

    request_stop must be nonblocking and idempotent. reap must be bounded,
    escalate as needed, and return True only on verified process exit.
    Never infer container exit from the host docker client's exit.
    """
    def request_stop(self) -> None: ...
    def reap(self) -> bool: ...


class Microphone(Protocol):
    def capture(self, operation: Operation) -> bytes: ...


class Whisper(Protocol):
    def transcribe(self, audio: bytes, operation: Operation) -> str: ...


class Ollama(Protocol):
    def reply(self, messages: list[dict], operation: Operation) -> str: ...


class Piper(Protocol):
    def synthesize(self, text: str, operation: Operation) -> bytes: ...


class RobotPlayback(Protocol):
    def play(self, audio: bytes, operation: Operation) -> str: ...
    def completed(self, playback_id: str, operation: Operation) -> bool: ...


ALLOWED = {
    State.WAITING_FOR_WAKE: {State.CAPTURING_TURN, State.RECONNECTING},
    State.CAPTURING_TURN: {State.TRANSCRIBING, State.RECONNECTING},
    State.TRANSCRIBING: {State.GENERATING, State.WAITING_FOR_WAKE},
    State.GENERATING: {State.PLAYBACK},
    State.PLAYBACK: {State.FOLLOW_UP},
    State.FOLLOW_UP: {State.CAPTURING_TURN, State.WAITING_FOR_WAKE, State.RECONNECTING},
    State.RECONNECTING: {State.WAITING_FOR_WAKE},
}


class Controller:
    """Event-driven skeleton. No scheduler, real capture, or automatic startup.

    Each asynchronous completion carries its original Operation. Adapters must
    check cancellation before side effects and register workers before launch.
    OFF cancels first; cleanup is explicit so a slow worker cannot delay latching.
    """
    def __init__(self):
        self._lock = RLock()
        self._state = State.OFF
        self._enabled = False
        self._generation = 0
        self._operation = None
        self._workers = []
        self.cleanup_errors = []
        self.retry_count = 0
        self._cleanup_gate = Lock()
        self._cleanup_inflight = False
        self._shutdown_uncertain = False
        self._off_requested = False

    @property
    def state(self):
        with self._lock:
            return self._state

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def _current(self, operation):
        return (self._enabled and operation is self._operation
                and not operation.cancelled.is_set())

    def enable(self):
        """Explicit local ON only; denied until prior cleanup is verified."""
        with self._lock:
            if self._state is not State.OFF or self._workers or self._cleanup_inflight:
                raise RuntimeError('Controller is not cleanly OFF')
            self._generation += 1
            self._operation = Operation(self._generation)
            self._enabled = True
            self._off_requested = False
            self._shutdown_uncertain = False
            self.retry_count = 0
            self._state = State.WAITING_FOR_WAKE
            return self._operation

    def transition(self, operation, target):
        with self._lock:
            if not self._current(operation):
                return False
            if target not in ALLOWED.get(self._state, set()):
                raise ValueError(f'Invalid transition: {self._state.name} -> {target.name}')
            self._state = target
            return True

    def register_worker(self, operation, worker):
        """Register unstarted handles, host and container separately.

        A future adapter must synchronize launch with cancellation, so stopping
        an unstarted handle permanently prevents it from subsequently launching.
        """
        with self._lock:
            if not self._current(operation):
                worker.request_stop()
                return False
            self._workers.append(worker)
            return True

    def off(self):
        """Immediate disable/cancellation; no wait for process exit here."""
        with self._lock:
            self._enabled = False
            self._off_requested = True
            if self._operation:
                self._operation.cancelled.set()
            self._state = State.STOPPING if self._workers else State.OFF
            for worker in self._workers:
                try:
                    worker.request_stop()
                except Exception as error:
                    self.cleanup_errors.append(type(error).__name__)

    def poll_cleanup(self):
        """Serialize passes, reap outside the state lock, then reconcile by identity.

        ON stays forbidden until all workers and this pass are verified complete.
        Repeated OFF never invalidates successful exit evidence for the same worker.
        Worker request_stop must remain nonblocking; reap may block here, never
        in the control request thread. Unknown/failed termination retains ownership.
        """
        if not self._cleanup_gate.acquire(blocking=False):
            return False
        marked = False
        try:
            with self._lock:
                if self._enabled:
                    raise RuntimeError('Disable before shutdown cleanup')
                generation = self._generation
                operation = self._operation
                workers = tuple(self._workers)
                self._cleanup_inflight = True
                marked = True
            verified = set()
            errors = []
            for worker in workers:
                try:
                    worker.request_stop()
                    if worker.reap():
                        verified.add(id(worker))
                except Exception as error:
                    errors.append(type(error).__name__)
            with self._lock:
                if (self._enabled or self._generation != generation
                        or self._operation is not operation):
                    # Defensive guard: never overwrite a newer session's state.
                    return False
                self._workers = [w for w in self._workers if id(w) not in verified]
                self.cleanup_errors.extend(errors)
                self.cleanup_errors = self.cleanup_errors[-20:]
                self._shutdown_uncertain = bool(self._workers)
                self._state = State.STOPPING if self._workers else State.OFF
                self._cleanup_inflight = False
                marked = False
                return not self._workers
        finally:
            if marked:
                with self._lock:
                    self._cleanup_inflight = False
                    if not self._enabled:
                        self._shutdown_uncertain = bool(self._workers)
            self._cleanup_gate.release()

    def status(self):
        """Atomic software status; never a claim about physical microphone mute."""
        with self._lock:
            verified = (not self._enabled and not self._workers
                        and not self._cleanup_inflight)
            if self._enabled:
                shutdown = 'ACTIVE'
            elif verified:
                shutdown = 'SHUTDOWN_VERIFIED'
            elif self._shutdown_uncertain:
                shutdown = 'SHUTDOWN_UNCERTAIN'
            else:
                shutdown = 'OFF_REQUESTED'
            return {'state': self._state.name, 'enabled': self._enabled,
                    'off_requested': self._off_requested,
                    'shutdown': shutdown, 'shutdown_verified': verified,
                    'workers_pending': len(self._workers),
                    'cleanup_in_progress': self._cleanup_inflight,
                    'generation': self._generation,
                    'cleanup_errors': list(self.cleanup_errors)}

    def control(self, command):
        """Linearized ON/OFF/STATUS and matching response snapshot.

        Concurrent commands take effect in lock-acquisition order. Only a new,
        explicit ON after verified shutdown may enable a fresh session.
        """
        with self._lock:
            ok = True
            error = None
            if command == 'ON':
                try:
                    self.enable()
                except RuntimeError:
                    ok = False
                    error = 'ON_REJECTED'
            elif command == 'OFF':
                self.off()
            elif command != 'STATUS':
                ok = False
                error = 'INVALID_COMMAND'
            result = self.status()
            result.update(ok=ok)
            if error:
                result['error'] = error
            return result

    def reconnect(self, operation):
        """A scheduler may retry only with the original live operation."""
        with self._lock:
            if not self._current(operation) or self._state is not State.RECONNECTING:
                return None
            self.retry_count += 1
            return min(2 ** min(self.retry_count - 1, 4), 15)


class MockWorker:
    def __init__(self, name, polls_until_exit=1):
        self.name = name
        self.polls_until_exit = polls_until_exit
        self.stop_requested = False
        self.exited = False

    def request_stop(self):
        self.stop_requested = True

    def reap(self):
        assert self.stop_requested
        self.polls_until_exit -= 1
        self.exited = self.polls_until_exit <= 0
        return self.exited


class MockComponents:
    """Implements all five interfaces using constants; never reads audio files."""
    def capture(self, operation):
        operation.check()
        return b'mock audio'

    def transcribe(self, audio, operation):
        operation.check()
        return 'Hey Mouse, hello'

    def reply(self, messages, operation):
        operation.check()
        return 'Hello!'

    def synthesize(self, text, operation):
        operation.check()
        return b'mock speech'

    def play(self, audio, operation):
        operation.check()
        return 'mock-playback'

    def completed(self, playback_id, operation):
        operation.check()
        return playback_id == 'mock-playback'