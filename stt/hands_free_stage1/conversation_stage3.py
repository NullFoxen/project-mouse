"""Stage 3: wake recognition, in-memory history, mock completion coordination.

No network transport or playback implementation. Import and construction are inert.
Real capture is impossible unless callers explicitly inject a capture factory.
"""
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Event, Lock
from controller import Controller, State, CancelledError

WAKE = re.compile(r'^\s*hey[\s,!?]+mouse\b[\s,!?]*', re.IGNORECASE)
NAME_ONLY = "I've just called your name. Acknowledge me briefly."


class ContextExceeded(ValueError):
    pass


class ContextBudget:
    """Conservative UTF-8-byte token upper bound plus per-message overhead.

    Assumes existing system/template fits system_reserve tokens. This is NOT an
    exact tokenizer. Inject an audited counter/reserve if Mouse's template changes.
    No system message is replaced or invented; full exchanges are evicted first.
    """
    def __init__(self, context=4096, system_reserve=1536, reply_reserve=512,
                 counter=None):
        self.context = context
        self.system_reserve = system_reserve
        self.reply_reserve = reply_reserve
        self.counter = counter or (lambda text: len(text.encode('utf-8')))
        if min(context,system_reserve,reply_reserve) <= 0 or system_reserve+reply_reserve>=context:
            raise ValueError('Invalid context budget')

    def cost(self, messages):
        return sum(self.counter(m['content'])+64 for m in messages)

    def fit(self, history, question):
        current = {'role':'user','content':question}
        retained = [dict(m) for m in history[-12:]]
        limit = self.context-self.system_reserve-self.reply_reserve
        while retained and self.cost(retained+[current]) > limit:
            retained = retained[2:]
        if self.cost(retained+[current]) > limit:
            raise ContextExceeded('Question exceeds reserved context budget')
        return retained, retained+[current]


class WhisperCPU:
    """One model per resource owner; raw Stage 2 PCM stays in memory."""
    def __init__(self, model_factory=None):
        if model_factory is None:
            from faster_whisper import WhisperModel
            model_factory = WhisperModel
        self.model = model_factory('base.en',device='cpu',compute_type='int8')

    def transcribe(self, pcm, operation):
        operation.check()
        if len(pcm)%2:
            raise ValueError('PCM must contain whole int16 samples')
        import numpy as np
        audio=np.frombuffer(pcm,dtype='<i2').astype(np.float32)/32768.0
        segments,_=self.model.transcribe(audio,language='en',beam_size=5)
        result=[]
        for segment in segments:
            operation.check()
            result.append(segment.text.strip())
        operation.check()
        return ' '.join(result).strip()


class OllamaChat:
    """Injected transport only: no built-in HTTP requests in Stage 3."""
    def __init__(self, transport, budget=None):
        self.transport=transport
        self.budget=budget or ContextBudget()

    def reply(self,messages,operation):
        operation.check()
        payload={'model':'mouse','messages':[dict(m) for m in messages],
                 'stream':False,'think':False,'keep_alive':'30m',
                 'options':{'num_ctx':self.budget.context,
                            'num_predict':self.budget.reply_reserve}}
        result=self.transport(payload,operation,timeout=120)
        operation.check()
        reply=' '.join(result['message']['content'].replace('*','').split())
        if not reply: raise ValueError('Empty reply')
        return reply


@dataclass(eq=False)
class Job:
    operation: object
    source: object
    deadline: float
    allow_followup: bool
    identifier: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancelled: Event = field(default_factory=Event)
    question: str = ''
    retained: list = field(default_factory=list)
    reply: str = ''
    phase: str = 'transcribing'
    future: object = None

    def check(self):
        self.operation.check()
        if self.cancelled.is_set(): raise CancelledError()


class SessionResources:
    """OFF cancels logically; reaping waits for cooperative inference to finish.

    Native Whisper work cannot be forcibly interrupted in a Python thread.
    Never claim it stopped, or permit a new ON, until futures actually finish.
    """
    def __init__(self,model_factory,executor_factory):
        self.model_factory=model_factory
        self.executor_factory=executor_factory
        self.model=None
        self.executor=None
        self.jobs=[]
        self.stop=Event()

    def submit(self,job,work):
        if self.stop.is_set(): raise CancelledError()
        # Old completed jobs must not retain question/reply strings indefinitely.
        self.jobs=[j for j in self.jobs if j.future is None or not j.future.done()]
        self.jobs.append(job)
        if self.executor is None: self.executor=self.executor_factory()
        job.future=self.executor.submit(work,job)
        if self.stop.is_set():
            job.cancelled.set(); job.future.cancel()

    def busy(self):
        return any(j.future is None or not j.future.done() for j in self.jobs)

    def request_stop(self):
        self.stop.set()
        for job in tuple(self.jobs):
            job.cancelled.set()
            if job.future: job.future.cancel()

    def reap(self):
        self.request_stop()
        if self.busy(): return False
        if self.executor: self.executor.shutdown(wait=False,cancel_futures=True)
        self.jobs.clear()
        self.model=None
        return True


class ConversationController(Controller):
    """Stage 1 subclass; Stage 1/2 source is unchanged.

    tick drives timers and an injected Stage 2 CaptureSession factory. Inference
    runs off the control thread. No default capture or network/playback adapter.
    Capture start/read/VAD may block: software OFF must be dispatched separately.
    """
    def __init__(self,ollama,model_factory=WhisperCPU,capture_factory=None,
                 executor_factory=None,clock=time.monotonic,budget=None):
        super().__init__()
        self.clock=clock
        self.budget=budget or ContextBudget()
        self.ollama=ollama
        self.model_factory=model_factory
        self.capture_factory=capture_factory
        self.executor_factory=executor_factory or (lambda: ThreadPoolExecutor(max_workers=1))
        self.resources=None
        self.capture=None
        self.job=None
        self.history=[]
        self.followup_until=None
        self.speech_followup=False
        self.last_error=None
        self.playback_ticket=None
        self._capture_starting=False
        self._pump_lock=Lock()
        self._speech_source=None

    def enable(self):
        with self._lock:
            op=super().enable()
            self.resources=SessionResources(self.model_factory,self.executor_factory)
            self.register_worker(op,self.resources)
            self.history=[]
            self.followup_until=None
            self.capture=None
            self.job=None
            self.playback_ticket=None
            self.speech_followup=False
            self._speech_source=None
            self.last_error=None
            return op

    def off(self):
        with self._lock:
            super().off()
            self.history.clear()
            self.followup_until=None
            self.playback_ticket=None
            if self.job: self.job.cancelled.set()
            self.job=None

    def _wake_only(self):
        # Stage 1 lacks failure edges from GENERATING/PLAYBACK. This subclass
        # adds only guarded recovery to WAITING_FOR_WAKE, never enables itself.
        if self._enabled and not self._operation.cancelled.is_set():
            self._state=State.WAITING_FOR_WAKE
        self.history.clear()
        self.followup_until=None
        self.speech_followup=False
        self.playback_ticket=None

    def _valid(self,job,state=None):
        return (self._current(job.operation) and self.job is job
                and not job.cancelled.is_set()
                and (state is None or self._state is state))

    def note_speech_start(self,source):
        with self._lock:
            if not self._enabled or source is not self.capture:
                return False
            if self._state is not State.CAPTURING_TURN or source is self._speech_source:
                return False
            self._speech_source=source
            self.speech_followup=(self.followup_until is not None
                                  and self.clock()<self.followup_until)
            return True

    def accept_utterance(self,source,pcm):
        """Consume only the current Stage 2 attempt's verified-complete output."""
        with self._lock:
            if (not self._enabled or source is not self.capture
                    or source.operation is not self._operation
                    or source.phase!='complete' or self._state is not State.TRANSCRIBING
                    or self.job is not None or self.resources.busy()):
                return False
            job=Job(self._operation,source,self.clock()+30,self.speech_followup)
            # Stage 2 proves remote and host exit before phase='complete'.
            # Release this finished worker to avoid ownership accumulating per turn.
            if source in self._workers: self._workers.remove(source)
            self.capture=None
            self.job=job
            self.speech_followup=False
            self._speech_source=None
            self.resources.submit(job,lambda item:self._recognize(item,pcm))
            return True

    def _recognize(self,job,pcm):
        try:
            job.check()
            resources=self.resources
            if resources.model is None:
                resources.model=self.model_factory()
            job.check()
            heard=resources.model.transcribe(pcm,job).strip()
            job.check()
            self.transcription_ready(job,heard)
        except CancelledError: pass
        except Exception as error: self.failed(job,error)

    def transcription_ready(self,job,heard):
        with self._lock:
            if not self._valid(job,State.TRANSCRIBING): return False
            if self.clock()>=job.deadline:
                self._abort(job,'TranscriptionTimeout'); return False
            match=WAKE.match(heard)
            if match:
                question=heard[match.end():].strip() or NAME_ONLY
            elif job.allow_followup and heard:
                question=heard
            else:
                job.cancelled.set()
                self.job=None
                if self.followup_until is not None and self.clock()<self.followup_until:
                    self._state=State.FOLLOW_UP
                else:
                    self._wake_only()
                return False
            try:
                retained,messages=self.budget.fit(self.history,question)
            except ContextExceeded:
                self._abort(job,'ContextExceeded'); return False
            job.question=question; job.retained=retained
            job.phase='generating'; job.deadline=self.clock()+120
            self.transition(job.operation,State.GENERATING)
        # Network/model work is always outside the controller lock.
        try:
            reply=self.ollama.reply(messages,job)
            job.check()
            return self.ai_ready(job,reply)
        except CancelledError: return False
        except Exception as error:
            self.failed(job,error); return False

    def ai_ready(self,job,reply):
        with self._lock:
            if not self._valid(job,State.GENERATING): return False
            if self.clock()>=job.deadline:
                self._abort(job,'GenerationTimeout'); return False
            reply=' '.join(reply.replace('*','').split())
            if not reply:
                self._abort(job,'EmptyReply'); return False
            # Conservative output-size cap also bounds stored history memory.
            if len(reply.encode('utf-8'))>8192:
                self._abort(job,'ReplyTooLarge'); return False
            job.reply=reply; job.phase='playback'; job.deadline=self.clock()+60
            self.transition(job.operation,State.PLAYBACK)
            self.playback_ticket=job.identifier
            return True

    def mock_playback_completed(self,ticket):
        """A correlated mock event only; no MQTT, Piper, or speaker calls."""
        with self._lock:
            job=self.job
            if (job is None or ticket!=self.playback_ticket
                    or not self._valid(job,State.PLAYBACK)):
                return False
            if self.clock()>=job.deadline:
                self._abort(job,'PlaybackTimeout'); return False
            self.history=(job.retained+[{'role':'user','content':job.question},
                                       {'role':'assistant','content':job.reply}])[-12:]
            self.transition(job.operation,State.FOLLOW_UP)
            self.followup_until=self.clock()+20
            self.playback_ticket=None
            self.job=None
            return True

    def _abort(self,job,reason):
        job.cancelled.set()
        if job.future: job.future.cancel()
        self.job=None
        self.last_error=reason  # Status only; no transcript logging.
        self._wake_only()

    def failed(self,job,error):
        with self._lock:
            if self._valid(job): self._abort(job,type(error).__name__)

    def tick(self):
        # Serialize capture pumps, but never require this lock for software OFF.
        if not self._pump_lock.acquire(blocking=False): return
        try: self._tick()
        finally: self._pump_lock.release()

    def _tick(self):
        with self._lock:
            if not self._enabled: return
            if self.job and self.clock()>=self.job.deadline:
                self._abort(self.job,self.job.phase.capitalize()+'Timeout')
            if (self._state in (State.FOLLOW_UP,State.WAITING_FOR_WAKE)
                    and self.followup_until is not None
                    and self.clock()>=self.followup_until):
                self._wake_only()
            if self.resources.busy() or self.job is not None: return
            capture=self.capture
            should_start=(capture is None and self.capture_factory is not None
                          and self._state in (State.WAITING_FOR_WAKE,State.FOLLOW_UP)
                          and not self._capture_starting)
            if should_start:
                self._capture_starting=True
                op=self._operation
        if should_start:
            try:
                # Factory/start may block. Never hold the OFF latch lock here.
                capture=self.capture_factory(self)
                with self._lock:
                    if not self._current(op):
                        capture.request_stop()
                        return
                    self.capture=capture
                    self._speech_source=None
                capture.start(op)
            except CancelledError: return
            except Exception as error:
                with self._lock:
                    if self._current(op):
                        self.last_error=type(error).__name__
                        self.off()  # Fail closed if capture startup is ambiguous.
                return
            finally:
                with self._lock: self._capture_starting=False
        if capture is None: return
        events=capture.tick()
        for event,value in events:
            with self._lock:
                if not self._enabled or capture is not self.capture: return
                if event=='connection_error':
                    self.history.clear(); self.followup_until=None
                    self.speech_followup=False
            if event=='start': self.note_speech_start(capture)
            elif event=='utterance': self.accept_utterance(capture,value)