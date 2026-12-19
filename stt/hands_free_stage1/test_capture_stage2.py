import array
import sys
import types
import unittest
from unittest.mock import Mock, patch
from controller import Controller, State, CancelledError
from capture_stage2 import (CaptureSession, DockerStream, VadBuffer, SileroDetector,
                            CaptureError, RATE, VAD_SETTINGS, REMOTE_SUPERVISOR)


def pcm(seconds, speech=False):
    return (b'\x10\x00' if speech else b'\x00\x00') * round(seconds * RATE)


class SyntheticDetector:
    """Deterministic speech oracle on synthetic samples; not a Silero substitute."""
    def segments(self, data):
        samples = array.array('h', data)
        result = []; start = None
        for i, value in enumerate(samples):
            if value and start is None: start = i
            if not value and start is not None:
                if i-start >= RATE//5: result.append({'start': start, 'end': i})
                start = None
        if start is not None and len(samples)-start >= RATE//5:
            result.append({'start':start,'end':len(samples)})
        return result


class Clock:
    def __init__(self): self.now = 0
    def __call__(self): return self.now


class Stream:
    def __init__(self):
        self.items = []; self.stopped = False; self.verified = True
        self.started = False; self.on_read = None; self.on_start = None
    def start(self, operation):
        operation.check(); self.started = True
        if self.on_start: self.on_start()
    def read(self, timeout):
        if self.on_read: self.on_read()
        item = self.items.pop(0) if self.items else None
        if isinstance(item, Exception): raise item
        return item
    def request_stop(self): self.stopped = True
    def reap(self): return self.verified


class VadTests(unittest.TestCase):
    def test_preroll_and_end(self):
        v = VadBuffer(SyntheticDetector())
        self.assertEqual(v.feed(pcm(1)), [])
        self.assertEqual(v.feed(pcm(.5, True)), [('start',None)])
        self.assertEqual(v.feed(pcm(.5)), [])
        result = v.feed(pcm(.5))
        self.assertEqual(result[0][0], 'end')
        self.assertEqual(result[0][1], pcm(.8)+pcm(.5,True)+pcm(.4))
        self.assertEqual(len(v.pcm), 0)

    def test_silence_bounded(self):
        v = VadBuffer(SyntheticDetector())
        for _ in range(200):
            self.assertEqual(v.feed(pcm(.5)), [])
            self.assertLessEqual(len(v.pcm), int(2.8*RATE)*2)

    def test_long_speech_discard_and_rearm(self):
        v = VadBuffer(SyntheticDetector(), max_speech=2)
        result=[]
        for _ in range(10):
            result += v.feed(pcm(.5, True))
            self.assertLessEqual(len(v.pcm),v.limit*2)
        self.assertEqual([x[0] for x in result], ['start','long'])
        v.feed(pcm(1)); v.feed(pcm(1))
        self.assertFalse(v.discarding)
        self.assertEqual(v.feed(pcm(.5,True)), [('start',None)])

    def test_ended_but_overlong_speech_is_discarded(self):
        v=VadBuffer(SyntheticDetector(),max_speech=1)
        events=v.feed(pcm(1,True))
        self.assertEqual([event for event,_ in events],['start','long'])
        self.assertFalse(any(event=='end' for event,_ in v.feed(pcm(1))))

    def test_short_noise_and_malformed(self):
        v=VadBuffer(SyntheticDetector())
        self.assertEqual(v.feed(pcm(.1,True)+pcm(.9)), [])
        for invalid in (b'x', b'x'*32002):
            with self.assertRaises(CaptureError): v.feed(invalid)
        with self.assertRaises(ValueError): VadBuffer(SyntheticDetector(), max_speech=0)

    def test_chunk_boundaries(self):
        v=VadBuffer(SyntheticDetector())
        events=[]
        audio=pcm(1)+pcm(1,True)+pcm(1)
        for i in range(0,len(audio),320): events += v.feed(audio[i:i+320])
        self.assertEqual([e[0] for e in events], ['start','end'])

    def test_silero_adapter_settings_and_normalization(self):
        calls=[]
        vad=types.ModuleType('faster_whisper.vad')
        vad.VadOptions=lambda **kw: kw
        vad.get_speech_timestamps=lambda audio,**kw: calls.append((audio,kw)) or []
        class Values:
            def astype(self, dtype): return self
            def __truediv__(self, denominator):
                self.denominator=denominator; return self
        np=types.ModuleType('numpy'); np.float32='float32'
        np.frombuffer=Mock(return_value=Values())
        with patch.dict(sys.modules,{'faster_whisper':types.ModuleType('faster_whisper'),
                                     'faster_whisper.vad':vad,'numpy':np}):
            d=SileroDetector(); d.segments(pcm(.5))
        self.assertEqual(calls[0][1],{'vad_options':VAD_SETTINGS,'sampling_rate':16000})
        self.assertEqual(calls[0][0].denominator,32768)
        self.assertEqual(np.frombuffer.call_args.kwargs['dtype'],'<i2')


class SessionTests(unittest.TestCase):
    def setup_session(self):
        c=Controller(); clock=Clock(); streams=[]
        def factory():
            s=Stream(); streams.append(s); return s
        session=CaptureSession(c,SyntheticDetector(),factory,clock)
        return c,clock,streams,session

    def test_startup_off_no_launch(self):
        c,clock,streams,s=self.setup_session()
        self.assertEqual(c.state,State.OFF); self.assertEqual(streams,[])
        self.assertIsNone(s.operation)

    def test_utterance_only_after_verified_stop(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        stream=streams[0]
        stream.items=[pcm(1),pcm(.5,True),pcm(.5),pcm(.5)]
        self.assertEqual(s.tick(),[])
        self.assertEqual(s.tick(),[('start',None)])
        self.assertEqual(c.state,State.CAPTURING_TURN)
        s.tick(); s.tick()
        stream.verified=False
        self.assertEqual(s.tick(),[])
        self.assertNotEqual(c.state,State.TRANSCRIBING)
        stream.verified=True
        result=s.tick()
        self.assertEqual(result[0][0],'utterance')
        self.assertEqual(c.state,State.TRANSCRIBING)
        self.assertTrue(stream.stopped)
        c.off(); self.assertTrue(c.poll_cleanup())

    def test_off_during_read_discards_result(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        streams[0].items=[pcm(.5,True)]; streams[0].on_read=c.off
        self.assertEqual(s.tick(),[])
        self.assertTrue(streams[0].stopped)
        self.assertEqual(c.state,State.STOPPING)
        self.assertTrue(c.poll_cleanup()); self.assertEqual(c.state,State.OFF)

    def test_off_during_start(self):
        c,t,streams,s=self.setup_session(); op=c.enable()
        def factory():
            stream=Stream(); stream.on_start=c.off; streams.append(stream); return stream
        s.factory=factory
        with self.assertRaises(CancelledError): s.start(op)
        self.assertTrue(streams[0].stopped); self.assertTrue(c.poll_cleanup())

    def test_disconnect_no_overlap_retry_and_off(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        streams[0].items=[CaptureError('404')]; streams[0].verified=False
        s.tick(); self.assertEqual(s.phase,'draining')
        t.now=100; s.tick(); self.assertEqual(len(streams),1)
        streams[0].verified=True; s.tick()
        self.assertEqual(c.state,State.RECONNECTING)
        t.now=100.5; s.tick(); self.assertEqual(len(streams),1)
        t.now=101; s.tick(); self.assertEqual(len(streams),2)
        streams[1].items=[CaptureError('EOF')]; s.tick(); s.tick()
        self.assertEqual(s.next_retry,103)
        c.off(); t.now=1000; s.tick()
        self.assertEqual(len(streams),2)
        self.assertTrue(c.poll_cleanup())
        c.enable(); s.tick(); self.assertEqual(len(streams),2)

    def test_timeout_variants(self):
        for kind in ('stall','silence','attempt'):
            with self.subTest(kind=kind):
                c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
                if kind=='stall': t.now=4
                elif kind=='silence':
                    t.now=21; streams[0].items=[pcm(.5)]
                else: t.now=26
                s.tick(); self.assertEqual(s.phase,'draining')
                s.tick()
                self.assertEqual(c.state,State.WAITING_FOR_WAKE if kind=='silence' else State.RECONNECTING)
                self.assertEqual(len(streams),2 if kind=='silence' else 1)
                c.off(); self.assertTrue(c.poll_cleanup())

    def test_off_cancels_silence_rollover(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        t.now=21; streams[0].items=[pcm(.5)]
        s.tick(); self.assertTrue(s.pending_idle)
        c.off(); self.assertEqual(s.tick(),[])
        self.assertEqual(len(streams),1)
        self.assertTrue(c.poll_cleanup())

    def test_odd_byte_chunks(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        streams[0].items=[b'\x10', b'\x00'+pcm(.5,True)]
        s.tick(); self.assertEqual(s.remainder,b'\x10')
        self.assertEqual(s.tick(),[('start',None)])
        c.off(); c.poll_cleanup(); self.assertEqual(s.remainder,b'')

    def test_off_during_vad_never_returns_audio(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        class Detector:
            def segments(self,data):
                c.off()
                return [{'start':0,'end':len(data)//2}]
        s.vad=VadBuffer(Detector())
        streams[0].items=[pcm(.5,True)]
        self.assertEqual(s.tick(),[])
        self.assertFalse(c.enabled)
        self.assertTrue(c.poll_cleanup())
        self.assertEqual(len(s.vad.pcm),0)

    def test_start_failure_is_owned_and_retried_only_after_reap(self):
        c,t,streams,s=self.setup_session(); op=c.enable()
        def factory():
            stream=Stream()
            stream.start=Mock(side_effect=OSError('mock connection failure'))
            stream.verified=False
            streams.append(stream)
            return stream
        s.factory=factory; s.start(op)
        self.assertEqual(s.phase,'draining')
        t.now=100; s.tick(); self.assertEqual(len(streams),1)
        streams[0].verified=True; s.tick()
        self.assertEqual(c.state,State.RECONNECTING)
        c.off(); self.assertTrue(c.poll_cleanup())

    def test_cleanup_error_blocks_retry(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        streams[0].items=[CaptureError('bad')]
        streams[0].reap=Mock(side_effect=TimeoutError)
        s.tick(); s.tick(); t.now=100; s.tick()
        self.assertEqual(len(streams),1)
        c.off(); self.assertFalse(c.poll_cleanup())
        with self.assertRaises(RuntimeError): c.enable()

    def test_long_speech_does_not_emit_partial(self):
        c,t,streams,s=self.setup_session(); op=c.enable(); s.start(op)
        s.vad=VadBuffer(SyntheticDetector(),max_speech=1)
        streams[0].items=[pcm(.5,True),pcm(.5,True)]
        s.tick(); result=s.tick()
        self.assertEqual(result,[]); self.assertEqual(s.phase,'draining')
        self.assertIsNone(s.pending_audio)


class DockerOwnershipTests(unittest.TestCase):
    def test_no_launch_on_construction_and_cancel_before_start(self):
        run=Mock(); popen=Mock(); d=DockerStream(run=run,popen=popen)
        run.assert_not_called(); popen.assert_not_called()
        c=Controller(); op=c.enable(); c.off()
        with self.assertRaises(CancelledError): d.start(op)
        run.assert_not_called(); popen.assert_not_called()
        self.assertTrue(d.reap())

    def test_remote_and_host_verified_separately(self):
        run=Mock(return_value=types.SimpleNamespace(stdout=b'0'))
        host=Mock(); host.poll.return_value=None
        clock=Clock(); d=DockerStream(run=run,popen=Mock(return_value=host),clock=clock)
        c=Controller(); op=c.enable(); d.start(op); d.request_stop()
        self.assertFalse(d.reap()); host.terminate.assert_not_called()
        run.return_value.stdout=b'1'
        self.assertFalse(d.reap()); host.terminate.assert_called_once()
        clock.now=2; self.assertFalse(d.reap()); host.kill.assert_called_once()
        host.poll.return_value=0
        self.assertTrue(d.reap()); self.assertTrue(d.host_verified and d.remote_verified)
        command=d._popen.call_args.args[0]
        self.assertEqual(command[-1],d.token)
        self.assertIn('16000',command[-2])
        self.assertNotIn('pkill',command[-2])

    def test_stop_is_nonblocking_and_unavailable_docker_is_unverified(self):
        run=Mock(return_value=types.SimpleNamespace(stdout=b'0'))
        host=Mock(); host.poll.return_value=None
        d=DockerStream(run=run,popen=Mock(return_value=host))
        c=Controller(); d.start(c.enable())
        run.reset_mock(); d.request_stop(); run.assert_not_called()
        run.side_effect=TimeoutError
        with self.assertRaises(TimeoutError): d.reap()
        self.assertFalse(d.remote_verified)

    def test_inflight_start_cannot_be_declared_reaped(self):
        from threading import Event, Thread
        entered=Event(); release=Event(); finished=[]
        def allocate(*a,**kw):
            entered.set()
            if not release.wait(2): raise RuntimeError('test synchronization timeout')
        run=Mock(side_effect=allocate); popen=Mock()
        d=DockerStream(run=run,popen=popen)
        c=Controller(); op=c.enable()
        def start():
            try: d.start(op)
            except CancelledError: finished.append('cancelled')
        thread=Thread(target=start)
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            c.off(); d.request_stop()
            self.assertFalse(d.reap())
        finally:
            release.set(); thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(finished,['cancelled'])
        popen.assert_not_called()
        self.assertTrue(d.reap())

    def test_cancel_during_allocation_prevents_ffmpeg_launch(self):
        c=Controller(); op=c.enable()
        run=Mock(side_effect=lambda *a,**kw: c.off())
        popen=Mock(); d=DockerStream(run=run,popen=popen)
        with self.assertRaises(CancelledError): d.start(op)
        popen.assert_not_called(); self.assertTrue(d.reap())

    def test_supervisor_reaps_exact_child_before_exit_marker(self):
        events=[]; markers=set()
        class File:
            def __init__(self,name): self.name=name
            def exists(self): return self.name=='stop'
            def touch(self): markers.add(self.name); events.append('marker')
        class Root:
            def __truediv__(self,name): return File(name)
        # No child starts if the token already carries a stop request.
        with patch('pathlib.Path',return_value=Root()), patch.object(sys,'argv',['helper','token']), patch('subprocess.Popen') as popen:
            exec(compile(REMOTE_SUPERVISOR,'<remote-supervisor>','exec'),{})
        popen.assert_not_called(); self.assertEqual(markers,{'exited'})

    def test_failed_child_verification_never_writes_exit_marker(self):
        events=[]
        class File:
            def exists(self): return False
            def touch(self): events.append('marker')
        class Root:
            def __truediv__(self,name): return File()
        child=Mock(); child.pid=123; child.poll.return_value=None
        child.wait.side_effect=RuntimeError('cannot reap')
        clock=iter([0,31])
        with patch('pathlib.Path',return_value=Root()), patch.object(sys,'argv',['helper','token']), patch('subprocess.Popen',return_value=child), patch('time.monotonic',side_effect=lambda: next(clock)), patch('os.killpg',create=True):
            with self.assertRaises(RuntimeError):
                exec(compile(REMOTE_SUPERVISOR,'<remote-supervisor>','exec'),{})
        self.assertEqual(events,[])

    def test_pcm_read_eof_timeout_and_cancellation(self):
        d=DockerStream(run=Mock(),popen=Mock())
        d.host=Mock()
        with patch('capture_stage2.select.select',return_value=([],[],[])):
            self.assertIsNone(d.read())
        with patch('capture_stage2.select.select',return_value=([d.host.stdout],[],[])), patch('capture_stage2.os.read',return_value=b''):
            with self.assertRaises(CaptureError): d.read()
        d.request_stop()
        with self.assertRaises(CancelledError): d.read()

    def test_supervisor_timeout_escalates_and_verifies(self):
        events=[]
        class File:
            def __init__(self,name): self.name=name
            def exists(self): return False
            def touch(self): events.append('marker')
        class Root:
            def __truediv__(self,name): return File(name)
        child=Mock(); child.pid=123; child.poll.return_value=None
        import subprocess
        child.wait.side_effect=[subprocess.TimeoutExpired('mock',1),lambda: None]
        # A bounded remote lifetime stops the specific process group, not a name match.
        clock=iter([0,31])
        with patch('pathlib.Path',return_value=Root()), patch.object(sys,'argv',['helper','token']), patch('subprocess.Popen',return_value=child), patch('time.monotonic',side_effect=lambda: next(clock)), patch('os.killpg',side_effect=lambda pid,sig: events.append((pid,sig)),create=True), patch('signal.SIGKILL',9,create=True):
            exec(compile(REMOTE_SUPERVISOR,'<remote-supervisor>','exec'),{})
        self.assertEqual(child.wait.call_count,2)
        self.assertEqual(events[-1],'marker')
        self.assertEqual([e[0] for e in events[:-1]],[123,123])


if __name__=='__main__': unittest.main()