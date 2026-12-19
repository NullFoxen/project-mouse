import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from controller import Controller, State, MockWorker
from control_stage4a import ControlServer, request
from test_conversation_stage3 import Harness
from capture_stage2 import CaptureSession
from test_capture_stage2 import Stream, SyntheticDetector, pcm


class BlockingWorker:
    def __init__(self):
        self.entered=threading.Event()
        self.release=threading.Event()
        self.stopped=threading.Event()
        self.calls=0
        self.success=True
    def request_stop(self): self.stopped.set()
    def reap(self):
        self.calls+=1
        self.entered.set()
        if not self.release.wait(3): return False
        return self.success


def wait_for(predicate,timeout=2):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if predicate(): return True
        time.sleep(.01)
    return False


class CleanupTests(unittest.TestCase):
    def test_blocking_reap_does_not_hold_controller_lock(self):
        c=Controller(); op=c.enable(); worker=BlockingWorker()
        c.register_worker(op,worker); c.off()
        thread=threading.Thread(target=c.poll_cleanup)
        thread.start()
        try:
            self.assertTrue(worker.entered.wait(1))
            acquired=c._lock.acquire(timeout=.2)
            self.assertTrue(acquired)
            if acquired: c._lock.release()
            self.assertEqual(c.control('OFF')['enabled'],False)
            self.assertFalse(c.control('ON')['ok'])
            self.assertTrue(c.status()['cleanup_in_progress'])
            self.assertFalse(c.poll_cleanup())
            self.assertEqual(worker.calls,1)
        finally:
            worker.release.set(); thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(c.status()['shutdown'],'SHUTDOWN_VERIFIED')
        self.assertTrue(c.control('ON')['ok'])
        self.assertTrue(c.enabled)
        self.assertFalse(c.transition(op,State.PLAYBACK))
        self.assertTrue(c.enabled)  # Old cleanup/callback cannot overwrite new ON.

    def test_on_racing_cleanup_commit_never_gets_overwritten(self):
        for _ in range(10):
            c=Controller(); op=c.enable(); worker=BlockingWorker()
            c.register_worker(op,worker); c.off()
            cleanup=threading.Thread(target=c.poll_cleanup); cleanup.start()
            self.assertTrue(worker.entered.wait(1))
            results=[]
            on=threading.Thread(target=lambda:results.append(c.control('ON')))
            worker.release.set(); on.start()
            on.join(1); cleanup.join(1)
            self.assertFalse(on.is_alive() or cleanup.is_alive())
            self.assertEqual(c.enabled,results[0]['ok'])
            self.assertEqual(c.state,State.WAITING_FOR_WAKE if results[0]['ok'] else State.OFF)
            self.assertFalse(c.transition(op,State.PLAYBACK))
            c.off()

    def test_reaper_can_acquire_main_lock_from_another_thread(self):
        c=Controller(); op=c.enable(); seen=[]
        class Worker:
            def request_stop(self): pass
            def reap(self):
                def probe():
                    acquired=c._lock.acquire(timeout=.2)
                    seen.append(acquired)
                    if acquired: c._lock.release()
                thread=threading.Thread(target=probe)
                thread.start(); thread.join(1)
                return True
        c.register_worker(op,Worker()); c.off()
        self.assertTrue(c.poll_cleanup()); self.assertEqual(seen,[True])

    def test_failed_and_partial_cleanup_keep_exact_ownership(self):
        c=Controller(); op=c.enable()
        good=MockWorker('host')
        bad=MockWorker('remote'); bad.reap=Mock(side_effect=TimeoutError('private diagnostic'))
        c.register_worker(op,good); c.register_worker(op,bad); c.off()
        self.assertEqual(c.status()['shutdown'],'OFF_REQUESTED')
        self.assertFalse(c.poll_cleanup())
        status=c.status()
        self.assertEqual(status['shutdown'],'SHUTDOWN_UNCERTAIN')
        self.assertEqual(status['workers_pending'],1)
        self.assertEqual(status['cleanup_errors'],['TimeoutError'])
        self.assertIs(c._workers[0],bad)
        c.off(); self.assertFalse(c.control('ON')['ok'])
        bad.reap=Mock(return_value=True)
        self.assertTrue(c.poll_cleanup())
        self.assertTrue(c.status()['shutdown_verified'])
        self.assertFalse(c.enabled)

    def test_uncertain_without_exception_and_error_list_bounded(self):
        c=Controller(); op=c.enable(); worker=MockWorker('still running',100)
        c.register_worker(op,worker); c.off()
        self.assertFalse(c.poll_cleanup())
        self.assertEqual(c.status()['shutdown'],'SHUTDOWN_UNCERTAIN')
        worker.reap=Mock(side_effect=OSError)
        for _ in range(30): c.poll_cleanup()
        self.assertEqual(len(c.status()['cleanup_errors']),20)
        self.assertFalse(c.status()['shutdown_verified'])

    def test_parallel_on_is_linearized(self):
        c=Controller(); barrier=threading.Barrier(3); results=[]
        def on(): barrier.wait(); results.append(c.control('ON'))
        threads=[threading.Thread(target=on) for _ in range(2)]
        for thread in threads: thread.start()
        barrier.wait()
        for thread in threads: thread.join(1)
        self.assertEqual(sum(r['ok'] for r in results),1)
        self.assertEqual(c.status()['generation'],1)
        self.assertTrue(c.control('OFF')['shutdown_verified'])

    def test_off_and_on_overlap_has_atomic_responses(self):
        for _ in range(20):
            c=Controller(); barrier=threading.Barrier(3); results={}
            def command(name): barrier.wait(); results[name]=c.control(name)
            threads=[threading.Thread(target=command,args=(name,)) for name in ('ON','OFF')]
            for thread in threads: thread.start()
            barrier.wait()
            for thread in threads: thread.join(1)
            self.assertTrue(results['ON']['ok'])
            self.assertFalse(results['OFF']['enabled'])
            self.assertEqual(c.enabled,results['OFF']['generation']==0)
            c.off()

    def test_every_operating_state_off_and_stale_retry(self):
        paths=[[],[State.CAPTURING_TURN],
               [State.CAPTURING_TURN,State.TRANSCRIBING],
               [State.CAPTURING_TURN,State.TRANSCRIBING,State.GENERATING],
               [State.CAPTURING_TURN,State.TRANSCRIBING,State.GENERATING,State.PLAYBACK],
               [State.CAPTURING_TURN,State.TRANSCRIBING,State.GENERATING,State.PLAYBACK,State.FOLLOW_UP],
               [State.RECONNECTING]]
        for path in paths:
            c=Controller(); op=c.enable()
            for state in path: c.transition(op,state)
            worker=MockWorker('mock worker',2); c.register_worker(op,worker)
            status=c.control('OFF')
            self.assertFalse(status['enabled']); self.assertTrue(op.cancelled.is_set())
            self.assertIsNone(c.reconnect(op))
            self.assertFalse(c.transition(op,State.WAITING_FOR_WAKE))
            self.assertFalse(c.poll_cleanup()); self.assertTrue(c.poll_cleanup())
            self.assertTrue(c.status()['shutdown_verified'])


UNIX_AVAILABLE=(sys.platform.startswith('linux') and hasattr(socket,'SO_PEERCRED'))


@unittest.skipUnless(UNIX_AVAILABLE,'Real socket/UID permissions require Linux/WSL')
class SocketTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mouse-4a-')
        self.path=Path(self.temp.name)/'control.sock'
        self.c=Controller()
        self.server=ControlServer(self.c,self.path).start()
    def tearDown(self):
        self.server.close()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.server.control_thread.is_alive())
        self.assertFalse(self.server.cleanup_thread.is_alive())
        self.temp.cleanup()

    def test_permissions_startup_and_exact_commands(self):
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode),0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode),0o700)
        status=request('STATUS',self.path)
        self.assertEqual(status['state'],'OFF'); self.assertFalse(status['enabled'])
        self.assertTrue(status['shutdown_verified'])
        self.assertTrue(request('ON',self.path)['enabled'])
        self.assertFalse(request('ON',self.path)['ok'])
        self.assertTrue(request('OFF',self.path)['off_requested'])
        self.assertFalse(request('STATUS',self.path)['enabled'])

    def test_off_and_status_respond_while_cleanup_blocked(self):
        request('ON',self.path)
        worker=BlockingWorker(); self.c.register_worker(self.c._operation,worker)
        try:
            first=request('OFF',self.path)
            self.assertTrue(first['off_requested'])
            self.assertTrue(worker.entered.wait(1))
            started=time.monotonic()
            status=request('STATUS',self.path,timeout=.5)
            off=request('OFF',self.path,timeout=.5)
            self.assertLess(time.monotonic()-started,.8)
            self.assertTrue(status['cleanup_in_progress'])
            self.assertFalse(off['enabled'])
            self.assertFalse(request('ON',self.path)['ok'])
        finally: worker.release.set()
        self.assertTrue(wait_for(lambda: self.c.status()['shutdown_verified']))
        self.assertFalse(self.c.enabled)

    def test_idle_peer_cannot_block_off(self):
        request('ON',self.path)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as idle:
            idle.connect(str(self.path)); idle.sendall(b'O')
            self.assertFalse(request('OFF',self.path,timeout=.5)['enabled'])

    def test_overlapping_socket_commands(self):
        errors=[]
        def client(index):
            try:
                reply=request(('STATUS','ON','OFF')[index%3],self.path)
                if 'ok' not in reply: errors.append('missing reply')
            except Exception as error: errors.append(type(error).__name__)
        threads=[threading.Thread(target=client,args=(i,)) for i in range(12)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(2)
        self.assertEqual(errors,[])
        self.assertFalse(request('OFF',self.path)['enabled'])

    def test_invalid_and_oversized_commands(self):
        for data in (b'on\n',b'OFF\nON\n',b'x'*129+b'\n',b'\xff\n'):
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
                client.settimeout(1); client.connect(str(self.path)); client.sendall(data)
                result=json.loads(client.recv(4096))
                self.assertFalse(result['ok'])
        self.assertFalse(self.c.enabled)

    def test_socket_shutdown_does_not_claim_worker_exit(self):
        request('ON',self.path)
        worker=MockWorker('unverified',1000)
        self.c.register_worker(self.c._operation,worker)
        request('OFF',self.path)
        self.assertTrue(wait_for(lambda:self.c.status()['shutdown']=='SHUTDOWN_UNCERTAIN'))
        self.server.close()
        self.assertFalse(self.c.status()['shutdown_verified'])
        self.assertFalse(self.path.exists())

    def test_cleanup_exception_visible_over_socket_and_recoverable(self):
        request('ON',self.path)
        worker=MockWorker('remote'); worker.reap=Mock(side_effect=OSError)
        self.c.register_worker(self.c._operation,worker)
        request('OFF',self.path)
        self.assertTrue(wait_for(lambda:self.c.status()['shutdown']=='SHUTDOWN_UNCERTAIN'))
        status=request('STATUS',self.path)
        self.assertIn('OSError',status['cleanup_errors'])
        self.assertFalse(request('ON',self.path)['ok'])
        worker.reap=Mock(return_value=True)
        self.assertTrue(wait_for(lambda:self.c.status()['shutdown_verified']))
        self.assertFalse(self.c.enabled)

    def test_listener_exit_latches_off(self):
        request('ON',self.path)
        self.server.stop_event.set()
        self.server.control_thread.join(1)
        self.assertFalse(self.c.enabled)
        self.assertTrue(self.c.status()['off_requested'])

    def test_close_during_blocked_cleanup_returns_without_claiming_shutdown(self):
        request('ON',self.path)
        worker=BlockingWorker(); self.c.register_worker(self.c._operation,worker)
        try:
            request('OFF',self.path)
            self.assertTrue(worker.entered.wait(1))
            started=time.monotonic(); self.server.close()
            self.assertLess(time.monotonic()-started,1)
            self.assertFalse(self.path.exists())
            self.assertFalse(self.c.status()['shutdown_verified'])
        finally:
            worker.release.set()
            self.server.cleanup_thread.join(2)
        self.assertFalse(self.server.cleanup_thread.is_alive())

    def test_same_uid_peer_check(self):
        import struct
        connection=Mock()
        connection.getsockopt.return_value=struct.pack('3i',123,os.getuid()+1,0)
        self.assertFalse(self.server._same_user(connection))
        connection.getsockopt.return_value=struct.pack('3i',123,os.getuid(),0)
        self.assertTrue(self.server._same_user(connection))


@unittest.skipUnless(UNIX_AVAILABLE,'Real socket/UID permissions require Linux/WSL')
class PathTests(unittest.TestCase):
    def test_refuse_insecure_parent_and_symlink(self):
        with tempfile.TemporaryDirectory(prefix='mouse-path-') as directory:
            root=Path(directory); insecure=root/'insecure'; insecure.mkdir(mode=0o755)
            server=ControlServer(Controller(),insecure/'control.sock')
            with self.assertRaises(PermissionError): server.start()
            self.assertFalse((insecure/'control.sock').exists())
            secure=root/'secure'; secure.mkdir(mode=0o700)
            link=root/'linked'; link.symlink_to(secure,target_is_directory=True)
            with self.assertRaises(PermissionError): ControlServer(Controller(),link/'control.sock').start()

    def test_never_replace_existing_path(self):
        with tempfile.TemporaryDirectory(prefix='mouse-path-') as directory:
            path=Path(directory)/'control.sock'; path.write_text('keep')
            with self.assertRaises(FileExistsError): ControlServer(Controller(),path).start()
            self.assertEqual(path.read_text(),'keep')

    def test_created_directory_and_socket_are_cleaned(self):
        with tempfile.TemporaryDirectory(prefix='mouse-path-') as directory:
            parent=Path(directory)/'private'; path=parent/'control.sock'
            c=Controller(); c.enable()
            with ControlServer(c,path):
                self.assertFalse(c.enabled)
                self.assertEqual(stat.S_IMODE(parent.stat().st_mode),0o700)
            self.assertFalse(parent.exists())

    def test_foreign_replacement_not_unlinked(self):
        with tempfile.TemporaryDirectory(prefix='mouse-path-') as directory:
            path=Path(directory)/'control.sock'
            server=ControlServer(Controller(),path).start()
            path.unlink(); path.write_text('replacement')
            server.close(); self.assertEqual(path.read_text(),'replacement')


@unittest.skipUnless(UNIX_AVAILABLE,'Real socket/UID permissions require Linux/WSL')
class MockStageTests(unittest.TestCase):
    def run_with_server(self,h,work):
        with tempfile.TemporaryDirectory(prefix='mouse-stage-') as directory:
            path=Path(directory)/'control.sock'
            with ControlServer(h.c,path):
                self.assertTrue(wait_for(lambda:h.c.status()['shutdown_verified']))
                self.assertTrue(request('ON',path)['ok'])
                h.op=h.c._operation
                work(path)

    def test_off_during_whisper_and_ollama_rejects_late_results(self):
        for phase in ('whisper','ollama'):
            h=Harness()
            def work(path):
                def off(): self.assertFalse(request('OFF',path)['enabled'])
                if phase=='whisper': h.on_transcribe=off
                else: h.on_reply=off
                job,_=h.utterance(); h.executor.run()
                self.assertFalse(h.c.ai_ready(job,'late'))
                self.assertFalse(h.c.mock_playback_completed(job.identifier))
                self.assertIsNone(h.c.playback_ticket)
                self.assertEqual(h.c.history,[])
                self.assertTrue(wait_for(lambda:h.c.status()['shutdown_verified']))
            self.run_with_server(h,work)

    def test_native_inference_uncertain_until_actual_completion(self):
        h=Harness(); entered=threading.Event(); release=threading.Event()
        def work(path):
            def inference():
                entered.set()
                if not release.wait(3): raise RuntimeError('test release missing')
            h.on_transcribe=inference; h.utterance()
            thread=threading.Thread(target=h.executor.run); thread.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertFalse(request('OFF',path,timeout=.5)['enabled'])
                self.assertTrue(wait_for(lambda:h.c.status()['shutdown']=='SHUTDOWN_UNCERTAIN'))
                self.assertFalse(request('ON',path)['ok'])
            finally:
                release.set(); thread.join(2)
            self.assertTrue(wait_for(lambda:h.c.status()['shutdown_verified']))
            self.assertEqual(h.requests,[])
        self.run_with_server(h,work)

    def test_mock_piper_and_playback_pending_until_verified(self):
        for phase in ('piper','playback'):
            h=Harness()
            def work(path):
                h.utterance(); h.executor.run(); ticket=h.c.playback_ticket
                worker=MockWorker(phase); worker.reap=Mock(return_value=False)
                h.c.register_worker(h.op,worker)
                self.assertFalse(request('OFF',path)['enabled'])
                self.assertTrue(worker.stop_requested)
                self.assertFalse(h.c.mock_playback_completed(ticket))
                self.assertTrue(wait_for(lambda:h.c.status()['shutdown']=='SHUTDOWN_UNCERTAIN'))
                self.assertFalse(request('ON',path)['ok'])
                worker.reap.return_value=True
                self.assertTrue(wait_for(lambda:h.c.status()['shutdown_verified']))
            self.run_with_server(h,work)

    def test_capture_and_reconnection_off_no_restart(self):
        for reconnect in (False,True):
            h=Harness(); streams=[]
            def work(path):
                def factory(controller):
                    def stream_factory():
                        stream=Stream()
                        stream.items=[OSError('mock disconnect')] if reconnect else [pcm(.5,True)]
                        streams.append(stream); return stream
                    return CaptureSession(controller,SyntheticDetector(),stream_factory,h.clock)
                h.c.capture_factory=factory
                h.c.tick()
                if reconnect:
                    h.c.tick(); self.assertEqual(h.c.state,State.RECONNECTING)
                self.assertFalse(request('OFF',path)['enabled'])
                h.clock.now=1000
                for _ in range(3): h.c.tick()
                self.assertEqual(len(streams),1)
                self.assertTrue(streams[0].stopped)
                self.assertTrue(wait_for(lambda:h.c.status()['shutdown_verified']))
            self.run_with_server(h,work)


if __name__=='__main__': unittest.main()