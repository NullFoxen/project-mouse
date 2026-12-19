"""Stage 4B Part 1: protocol and controller guards; mock transport ONLY.

No MQTT, sockets, subprocesses, audio files, or physical playback implementation.
source_drained is transmission evidence, never physical speaker completion.
"""
from collections import deque
from dataclasses import dataclass
from enum import Enum
import math
from pathlib import PurePosixPath
import re
from threading import Event, RLock
import time
import uuid
from controller import State, CancelledError
from conversation_stage3 import ConversationController

REQUEST = 'ebo/talk/request'
QUERY = 'ebo/talk/query'
CANCEL = 'ebo/talk/cancel'
STATUS = 'ebo/talk/status'
VERSION = 1
IDENTIFIER = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


class PlaybackState(str, Enum):
    ACCEPTED = 'accepted'
    STARTED = 'started'
    SOURCE_DRAINED = 'source_drained'
    FAILED = 'failed'
    CANCELLED = 'cancelled'
    UNKNOWN = 'unknown/unverified'


TERMINAL = {PlaybackState.SOURCE_DRAINED, PlaybackState.FAILED, PlaybackState.CANCELLED}
RANK = {PlaybackState.UNKNOWN:0, PlaybackState.ACCEPTED:1,
        PlaybackState.STARTED:2, PlaybackState.SOURCE_DRAINED:3,
        PlaybackState.FAILED:3, PlaybackState.CANCELLED:3}


def identity(value):
    if not isinstance(value,str) or not IDENTIFIER.fullmatch(value):
        raise ValueError('Invalid protocol identifier')
    return value


def source_path(value):
    if (not isinstance(value,str) or len(value)>512 or '\x00' in value
            or '\\' in value or '..' in PurePosixPath(value).parts
            or not value.startswith('/data/') or not value.endswith('.wav')):
        raise ValueError('Source must be a scoped /data/*.wav path')
    return value


def finite_positive(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:
        raise ValueError('Expected a finite positive interval')
    return value


class MockTransport:
    """Bounded in-memory outbox. send only enqueues; it never invokes callbacks.

    QoS/retain fields specify the proposed wire contract, not actual MQTT traffic.
    """
    def __init__(self,capacity=256):
        if capacity<1: raise ValueError('Invalid outbox capacity')
        self.outbox=deque()
        self.capacity=capacity
        self.lock=RLock()

    def send(self,topic,payload):
        with self.lock:
            if len(self.outbox)>=self.capacity: return False
            self.outbox.append((topic,dict(payload),1,False))
            return True

    def take(self):
        with self.lock:
            return self.outbox.popleft() if self.outbox else None

    def deliver(self,bridge,client):
        """Explicit offline pump; a mock bridge never sends audio or wakes anything."""
        while True:
            item=self.take()
            if item is None: return
            topic,payload,_,_=item
            event=bridge.handle(topic,payload)
            if event: client.receive(event)


@dataclass(frozen=True)
class PlaybackIdentity:
    request_id: str
    session_id: str
    bridge_id: str

    def __post_init__(self):
        for item in (self.request_id,self.session_id,self.bridge_id): identity(item)

    def fields(self):
        return {'request_id':self.request_id,'session_id':self.session_id,
                'bridge_id':self.bridge_id,'version':VERSION}


class PlaybackClient:
    """Owned protocol worker. No controller callbacks; reaping never enables ON.

    Local stop is a nonblocking Event. Cancellation/status sends occur during
    poll/reap via the mock outbox. Unknown termination retains ownership.
    """
    def __init__(self,transport,operation,session_id,bridge_id,source,
                 request_id=None,clock=time.monotonic,wall_clock=time.time,
                 timeout=60,settle_seconds=1,settling_validated=False):
        if type(transport) is not MockTransport:
            raise TypeError('Stage 4B Part 1 requires MockTransport exactly')
        self.transport=transport
        self.operation=operation
        self.identity=PlaybackIdentity(request_id or uuid.uuid4().hex,session_id,bridge_id)
        self.source=source_path(source)
        self.clock=clock
        self.deadline=clock()+finite_positive(timeout)
        self.expires_unix_ms=int((wall_clock()+timeout)*1000)
        self.settle_seconds=finite_positive(settle_seconds)
        self.settling_validated=settling_validated
        self.stop=Event()
        self.lock=RLock()
        self.state=PlaybackState.UNKNOWN
        self.sequence=0
        self.signature=None
        self.fault=None
        self.remote_verified=False
        self.settle_until=None
        self.started=False
        self.cancel_id=uuid.uuid4().hex
        self.query_id=None
        self.query_at=None
        self.cancel_at=None
        self.cancel_sent=False

    def _message(self):
        return {**self.identity.fields(),'expires_unix_ms':self.expires_unix_ms}

    def start(self):
        with self.lock:
            self.operation.check()
            if self.stop.is_set() or self.started: raise CancelledError()
            self.started=True
            payload={**self._message(),'source':self.source}
            if not self.transport.send(REQUEST,payload): self._unknown('OutboxFull')

    def request_stop(self):
        self.stop.set()  # Never acquire a lock or invoke a transport in OFF.

    def _unknown(self,reason):
        self.fault=reason
        self.state=PlaybackState.UNKNOWN
        self.remote_verified=False
        self.settle_until=None

    def query(self):
        with self.lock:
            if self.query_id is None: self.query_id=uuid.uuid4().hex
            payload={**self._message(),'command_id':self.query_id}
            self.query_at=self.clock()
            if not self.transport.send(QUERY,payload): self._unknown('OutboxFull')

    def poll(self):
        with self.lock:
            now=self.clock()
            stopped=self.stop.is_set() or self.operation.cancelled.is_set()
            if now>=self.deadline and not stopped:
                self._unknown('PlaybackTimeout')
                self.request_stop()
                stopped=True
            if stopped:
                if not self.started:
                    self.remote_verified=True  # No request could have left this client.
                    return
                if not self.remote_verified and (self.cancel_at is None or now-self.cancel_at>=1):
                    payload={**self._message(),'command_id':self.cancel_id}
                    self.cancel_at=now
                    self.cancel_sent=self.transport.send(CANCEL,payload)
                    if not self.cancel_sent: self._unknown('OutboxFull')
                if not self.remote_verified and (self.query_at is None or now-self.query_at>=1):
                    self.query()
            elif self.state not in TERMINAL and (self.query_at is None or now-self.query_at>=1):
                self.query()

    def observe_bridge(self,bridge_id):
        identity(bridge_id)
        with self.lock:
            if bridge_id!=self.identity.bridge_id:
                self._unknown('BridgeRestart')
                self.request_stop()
                return False
            return True

    def receive(self,event):
        """Validate correlation, query challenge, sequence and terminal evidence."""
        with self.lock:
            if not isinstance(event,dict) or type(event.get('version')) is not int or event.get('version')!=VERSION: return False
            if (event.get('request_id')!=self.identity.request_id
                    or event.get('session_id')!=self.identity.session_id): return False
            if event.get('bridge_id')!=self.identity.bridge_id:
                self._unknown('BridgeRestart'); self.request_stop(); return False
            reply_to=event.get('reply_to')
            if reply_to is not None and reply_to not in (self.query_id,self.cancel_id): return False
            try: state=PlaybackState(event['state'])
            except (KeyError,ValueError): return False
            seq=event.get('sequence')
            if type(seq) is not int or not 1<=seq<=1000000000: return False
            if seq<self.sequence: return False
            execution=event.get('execution_verified') is True
            decoder=event.get('decoder_reaped') is True
            transmitted=event.get('transmission_verified') is True
            signature=(state,execution,decoder,transmitted)
            if seq==self.sequence:
                if signature!=self.signature:
                    self._unknown('ConflictingStatus')
                elif (reply_to is not None and state in TERMINAL and execution and decoder
                      and (state is not PlaybackState.SOURCE_DRAINED or transmitted)
                      and (self.stop.is_set() or self.operation.cancelled.is_set())):
                    # Fresh query/cancel replies may recover cleanup evidence, never eligibility.
                    self.remote_verified=True
                return False
            if self.state in TERMINAL and state!=self.state:
                # A later cancellation may confirm remote termination after OFF.
                if not ((self.stop.is_set() or self.operation.cancelled.is_set())
                        and state is PlaybackState.CANCELLED):
                    self._unknown('ConflictingTerminal'); return False
            if state is not PlaybackState.UNKNOWN and RANK[state]<RANK[self.state]: return False
            self.sequence=seq
            self.signature=signature
            local_stopped=self.stop.is_set() or self.operation.cancelled.is_set()
            if state is PlaybackState.UNKNOWN:
                self._unknown('BridgeUnverified'); return True
            if state in TERMINAL and not (execution and decoder):
                self._unknown('TerminationUnverified'); return False
            if state is PlaybackState.SOURCE_DRAINED and not transmitted:
                self._unknown('TransmissionUnverified'); return False
            if self.clock()>=self.deadline and not local_stopped:
                self._unknown('PlaybackTimeout'); self.request_stop(); local_stopped=True
            if state in TERMINAL:
                self.remote_verified=True
            # Never restore resume eligibility after any failure, local OFF or timeout.
            if self.fault is not None or local_stopped:
                if state is PlaybackState.CANCELLED: self.state=state
                return True
            self.state=state
            if state is PlaybackState.SOURCE_DRAINED:
                if self.settle_until is None:
                    self.settle_until=self.clock()+self.settle_seconds
            elif state in (PlaybackState.FAILED,PlaybackState.CANCELLED):
                self.fault=state.value
                self.settle_until=None
            return True

    def can_resume(self):
        with self.lock:
            return (self.started and not self.stop.is_set()
                    and not self.operation.cancelled.is_set() and self.fault is None
                    and self.state is PlaybackState.SOURCE_DRAINED
                    and self.remote_verified and self.settling_validated
                    and self.settle_until is not None
                    and self.settle_until<=self.clock()<self.deadline)

    def reap(self):
        self.request_stop()
        self.poll()
        with self.lock: return self.remote_verified

    def snapshot(self):
        with self.lock:
            return {**self.identity.fields(),'state':self.state.value,
                    'fault':self.fault,'cancel_requested':self.stop.is_set(),
                    'execution_verified':self.remote_verified,
                    'physical_speaker_completion_verified':False,
                    'settling_validated':self.settling_validated,
                    'resume_allowed':self.can_resume()}


class MockPlaybackBridge:
    """Bounded reference contract, NOT a bridge patch or audio implementation.

    Request/query/cancel never connect, wake, or enter a deferred queue. Cancel
    creates a tombstone even before request delivery. Records are never evicted;
    capacity exhaustion fails closed instead of forgetting cancellation evidence.
    """
    def __init__(self,bridge_id=None,wall_clock=time.time,capacity=256):
        self.bridge_id=identity(bridge_id or uuid.uuid4().hex)
        self.wall_clock=wall_clock
        self.capacity=capacity
        self.records={}
        self.connected=True
        self.wake_calls=0
        self.deferred=[]
        self.starts=0

    def _event(self,payload,record,reply_to=None):
        event={k:payload[k] for k in ('version','request_id','session_id')}
        event.update(bridge_id=self.bridge_id,state=record['state'],
                     sequence=record['sequence'],execution_verified=record.get('verified',False),
                     decoder_reaped=record.get('verified',False),
                     transmission_verified=record['state']==PlaybackState.SOURCE_DRAINED.value
                                           and record.get('verified',False))
        if reply_to is not None: event['reply_to']=reply_to
        return event

    def handle(self,topic,payload):
        if (not isinstance(payload,dict) or topic not in (REQUEST,QUERY,CANCEL)
                or type(payload.get('version')) is not int or payload.get('version')!=VERSION): return None
        try:
            key=(identity(payload['session_id']),identity(payload['request_id']))
            identity(payload['bridge_id'])
            if topic in (QUERY,CANCEL): identity(payload['command_id'])
            if topic==REQUEST: source_path(payload['source'])
        except (KeyError,ValueError): return None
        command=payload.get('command_id')
        unknown={'state':PlaybackState.UNKNOWN.value,'sequence':1,'verified':False}
        # Never execute a command targeted to a previous bridge boot.
        if payload['bridge_id']!=self.bridge_id:
            return self._event(payload,unknown,command)
        record=self.records.get(key)
        if topic==QUERY:
            return self._event(payload,record or unknown,command)
        if topic==CANCEL:
            if record is None:
                if len(self.records)>=self.capacity: return self._event(payload,unknown,command)
                record={'state':PlaybackState.CANCELLED.value,'sequence':1,'verified':True}
                self.records[key]=record
            elif record['state'] not in (PlaybackState.SOURCE_DRAINED.value,
                                         PlaybackState.CANCELLED.value,PlaybackState.FAILED.value):
                record.update(state=PlaybackState.CANCELLED.value,
                              sequence=record['sequence']+1,verified=True)
            return self._event(payload,record,command)
        if record is not None:
            if record.get('source') not in (None,payload['source']):
                return self._event(payload,unknown)
            return self._event(payload,record)
        if len(self.records)>=self.capacity: return self._event(payload,unknown)
        expires=payload.get('expires_unix_ms')
        if type(expires) is not int: return self._event(payload,unknown)
        rejected=not self.connected or self.wall_clock()*1000>=expires
        record={'state':PlaybackState.FAILED.value if rejected else PlaybackState.ACCEPTED.value,
                'sequence':1,'verified':rejected,'source':payload['source']}
        self.records[key]=record
        return self._event(payload,record)

    def advance(self,payload,state):
        state=PlaybackState(state)
        record=self.records[(payload['session_id'],payload['request_id'])]
        current=PlaybackState(record['state'])
        if current in TERMINAL: return self._event(payload,record)
        if state is PlaybackState.STARTED:
            if current is not PlaybackState.ACCEPTED: raise ValueError('Invalid mock transition')
            self.starts+=1
        elif state is PlaybackState.SOURCE_DRAINED:
            if current is not PlaybackState.STARTED: raise ValueError('Invalid mock transition')
        elif state not in (PlaybackState.FAILED,PlaybackState.CANCELLED):
            raise ValueError('Invalid mock terminal state')
        record.update(state=state.value,sequence=record['sequence']+1,
                      verified=state in TERMINAL)
        return self._event(payload,record)


class TrackedConversationController(ConversationController):
    """Opt-in mock integration; original Stage 1-4A files remain unchanged."""
    def __init__(self,*args,transport=None,bridge_id=None,settle_seconds=1,
                 settling_validated=False,wall_clock=time.time,**kwargs):
        super().__init__(*args,**kwargs)
        self.transport=transport if transport is not None else MockTransport()
        if type(self.transport) is not MockTransport: raise TypeError('Mock transport required')
        self.bridge_id=identity(bridge_id or uuid.uuid4().hex)
        self.settle_seconds=finite_positive(settle_seconds)
        self.settling_validated=settling_validated
        self.wall_clock=wall_clock
        self.session_id=None
        self.tracker=None

    def enable(self):
        with self._lock:
            operation=super().enable()
            self.session_id=uuid.uuid4().hex
            self.tracker=None
            return operation

    def track_playback(self,source):
        """Explicit mock source association; no file is opened or synthesized."""
        with self._lock:
            job=self.job
            if (job is None or self.tracker is not None
                    or not self._valid(job,State.PLAYBACK)): raise RuntimeError('No current playback job')
            remaining=job.deadline-self.clock()
            client=PlaybackClient(self.transport,job.operation,self.session_id,self.bridge_id,
                                  source,request_id=job.identifier,clock=self.clock,
                                  wall_clock=self.wall_clock,timeout=remaining,
                                  settle_seconds=self.settle_seconds,
                                  settling_validated=self.settling_validated)
            if not self.register_worker(job.operation,client): raise CancelledError()
            self.tracker=client
            client.start()
            return client

    def mock_playback_completed(self,ticket):
        return False  # Old Stage 3 shortcut must not bypass transmission/settling guards.

    def _abort(self,job,reason):
        if job.phase=='playback':
            self.last_error=reason
            self.off()
        else:
            super()._abort(job,reason)

    def tick(self):
        with self._lock:
            if not self._enabled: return
            client=self.tracker
            if self._state is State.PLAYBACK:
                if client is None:
                    if self.job and self.clock()>=self.job.deadline: self.off()
                    return
                with client.lock:
                    client.poll()
                    snapshot=client.snapshot()
                    if snapshot['fault'] is not None or snapshot['state'] in (
                            PlaybackState.FAILED.value,PlaybackState.CANCELLED.value):
                        self.off()
                    elif client.can_resume():
                        ticket=self.playback_ticket
                        if ConversationController.mock_playback_completed(self,ticket):
                            # Only release ownership once source transmission/decoder exit is verified.
                            self._workers=[w for w in self._workers if w is not client]
                            self.tracker=None
                        else: self.off()
                return
            if client is not None:
                self.off()  # Uncertain playback must never fall through to capture.
                return
        super().tick()

    def status(self):
        with self._lock:
            result=super().status()
            result['playback']=self.tracker.snapshot() if self.tracker else None
            return result