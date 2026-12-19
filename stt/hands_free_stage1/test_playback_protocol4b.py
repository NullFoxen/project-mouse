import copy
import math
import threading
import unittest
from controller import Controller, State, CancelledError
from playback_protocol4b import (PlaybackClient, PlaybackState, MockTransport,
    MockPlaybackBridge, TrackedConversationController, REQUEST, QUERY, CANCEL,
    VERSION, source_path)
from test_conversation_stage3 import Harness


class Clock:
    def __init__(self): self.now=100
    def __call__(self): return self.now


class Fixture:
    def __init__(self,validated=True,timeout=60):
        self.clock=Clock(); self.controller=Controller(); self.operation=self.controller.enable()
        self.transport=MockTransport(); self.bridge=MockPlaybackBridge('bridge-one',self.clock)
        self.client=PlaybackClient(self.transport,self.operation,'session-one','bridge-one',
             '/data/mock-reply.wav',clock=self.clock,wall_clock=self.clock,
             settling_validated=validated,timeout=timeout,settle_seconds=1)
        self.controller.register_worker(self.operation,self.client)
        self.client.start()
        topic,self.payload,qos,retain=self.transport.take()
        assert topic==REQUEST and qos==1 and retain is False

    def accept(self):
        event=self.bridge.handle(REQUEST,self.payload)
        self.client.receive(event); return event

    def advance(self,state):
        event=self.bridge.advance(self.payload,state)
        self.client.receive(event); return event

    def drain(self):
        self.accept(); self.advance('started'); return self.advance('source_drained')


class ProtocolTests(unittest.TestCase):
    def test_unique_ids_and_all_correlations(self):
        f=Fixture(); accepted=f.bridge.handle(REQUEST,f.payload)
        other=PlaybackClient(f.transport,f.operation,'session-two','bridge-one','/data/b.wav')
        self.assertNotEqual(f.client.identity.request_id,other.identity.request_id)
        for field,value in [('request_id','foreign'),('session_id','foreign')]:
            event=dict(accepted); event[field]=value
            self.assertFalse(f.client.receive(event))
            self.assertEqual(f.client.state,PlaybackState.UNKNOWN)
        self.assertTrue(f.client.receive(accepted))
        self.assertEqual(f.client.state,PlaybackState.ACCEPTED)

    def test_lifecycle_settling_and_physical_completion_distinction(self):
        f=Fixture(); f.drain()
        self.assertEqual(f.client.state,PlaybackState.SOURCE_DRAINED)
        self.assertFalse(f.client.can_resume())
        self.assertFalse(f.client.snapshot()['physical_speaker_completion_verified'])
        f.clock.now=100.999; self.assertFalse(f.client.can_resume())
        f.clock.now=101; self.assertTrue(f.client.can_resume())

    def test_default_unvalidated_settling_never_allows_resume(self):
        f=Fixture(validated=False); f.drain(); f.clock.now=110
        self.assertFalse(f.client.can_resume())
        self.assertTrue(f.client.remote_verified)

    def test_duplicate_status_and_request_do_not_replay(self):
        f=Fixture(); accepted=f.accept()
        self.assertFalse(f.client.receive(copy.deepcopy(accepted)))
        f.advance('started'); drained=f.advance('source_drained')
        until=f.client.settle_until
        f.clock.now=100.5
        self.assertFalse(f.client.receive(dict(drained)))
        duplicate=f.bridge.handle(REQUEST,dict(f.payload))
        self.assertEqual(duplicate['state'],'source_drained')
        self.assertEqual(f.bridge.starts,1)
        self.assertEqual(f.client.settle_until,until)
        self.assertFalse(f.client.receive(accepted))

    def test_new_sequence_terminal_repeat_does_not_extend_settling(self):
        f=Fixture(); event=f.drain(); until=f.client.settle_until
        f.clock.now=100.8; event=dict(event); event['sequence']+=1
        f.client.receive(event)
        self.assertEqual(f.client.settle_until,until)

    def test_lost_events_recovered_by_correlated_query(self):
        f=Fixture()
        f.bridge.handle(REQUEST,f.payload)
        f.bridge.advance(f.payload,'started')
        f.bridge.advance(f.payload,'source_drained')
        f.client.query()
        item=f.transport.take(); self.assertEqual(item[0],QUERY)
        event=f.bridge.handle(item[0],item[1])
        wrong=dict(event); wrong['reply_to']='old-query'
        self.assertFalse(f.client.receive(wrong))
        self.assertTrue(f.client.receive(event))
        self.assertEqual(f.client.state,PlaybackState.SOURCE_DRAINED)
        self.assertFalse(f.client.can_resume())
        f.clock.now+=1; self.assertTrue(f.client.can_resume())

    def test_unverified_transmission_and_termination_fail_closed(self):
        for field in ('transmission_verified','decoder_reaped','execution_verified'):
            f=Fixture(); f.accept(); f.advance('started')
            event=f.bridge.advance(f.payload,'source_drained'); event[field]=False
            self.assertFalse(f.client.receive(event))
            self.assertEqual(f.client.state,PlaybackState.UNKNOWN)
            self.assertIsNotNone(f.client.fault)
            self.assertFalse(f.client.can_resume())

    def test_failed_cancelled_and_unknown_never_resume(self):
        for state in ('failed','cancelled'):
            f=Fixture(); f.accept(); f.advance(state); f.clock.now+=2
            self.assertFalse(f.client.can_resume())
            self.assertTrue(f.client.remote_verified)
        f=Fixture(); f.client.query(); f.transport.deliver(f.bridge,f.client)
        self.assertEqual(f.client.fault,'BridgeUnverified')
        self.assertFalse(f.client.remote_verified)

    def test_bridge_restart_unknown_and_new_instance_cannot_complete_old_request(self):
        f=Fixture(); f.drain()
        self.assertFalse(f.client.observe_bridge('bridge-two'))
        self.assertFalse(f.client.can_resume())
        f.client.poll()
        restarted=MockPlaybackBridge('bridge-two',f.clock)
        f.transport.deliver(restarted,f.client)
        self.assertFalse(f.client.remote_verified)
        self.assertEqual(restarted.starts,0)
        self.assertFalse(f.client.reap())

    def test_deadline_and_delayed_success_cannot_resume(self):
        f=Fixture(timeout=2); f.accept(); f.advance('started')
        event=f.bridge.advance(f.payload,'source_drained')
        f.clock.now=102
        f.client.receive(event)
        self.assertEqual(f.client.fault,'PlaybackTimeout')
        self.assertFalse(f.client.can_resume())
        self.assertTrue(f.client.remote_verified)  # Exit proof is not listening permission.

    def test_timeout_then_query_can_verify_exit_without_resuming(self):
        f=Fixture(timeout=2); f.drain()
        f.clock.now=103; f.client.poll()
        self.assertFalse(f.client.can_resume())
        f.transport.deliver(f.bridge,f.client)
        self.assertTrue(f.client.reap())
        self.assertFalse(f.client.can_resume())

    def test_off_late_success_never_enables_and_cleanup_needs_evidence(self):
        f=Fixture(); f.accept(); f.advance('started')
        f.controller.off()
        self.assertFalse(f.controller.poll_cleanup())
        self.assertEqual(f.controller.status()['shutdown'],'SHUTDOWN_UNCERTAIN')
        f.transport.deliver(f.bridge,f.client)
        self.assertTrue(f.controller.poll_cleanup())
        self.assertFalse(f.controller.enabled)
        self.assertFalse(f.client.can_resume())
        self.assertTrue(f.controller.enable())
        self.assertFalse(f.client.can_resume())

    def test_cancel_before_request_tombstone_blocks_delayed_play(self):
        f=Fixture(); f.client.request_stop(); f.client.poll()
        messages=[]
        while True:
            message=f.transport.take()
            if message is None: break
            messages.append(message)
        cancel=next(m for m in messages if m[0]==CANCEL)
        event=f.bridge.handle(cancel[0],cancel[1]); f.client.receive(event)
        delayed=f.bridge.handle(REQUEST,f.payload)
        self.assertEqual(delayed['state'],'cancelled')
        self.assertEqual(f.bridge.starts,0)
        self.assertTrue(f.client.reap())
        self.assertFalse(f.client.can_resume())

    def test_cancel_query_disconnected_never_wake_or_defer(self):
        f=Fixture(); f.bridge.connected=False
        event=f.bridge.handle(REQUEST,f.payload)
        self.assertEqual(event['state'],'failed')
        f.client.request_stop(); f.client.poll()
        f.transport.deliver(f.bridge,f.client)
        self.assertEqual(f.bridge.wake_calls,0)
        self.assertEqual(f.bridge.deferred,[])
        self.assertEqual(f.bridge.starts,0)

    def test_cancel_retry_is_idempotent_and_query_challenge_stable(self):
        f=Fixture(); f.accept(); f.client.request_stop(); f.client.poll()
        first=[]
        while (item:=f.transport.take()) is not None: first.append(item)
        f.clock.now+=1; f.client.poll()
        second=[]
        while (item:=f.transport.take()) is not None: second.append(item)
        for topic in (CANCEL,QUERY):
            a=next(x[1] for x in first if x[0]==topic)
            b=next(x[1] for x in second if x[0]==topic)
            self.assertEqual(a['command_id'],b['command_id'])
        a=f.bridge.handle(first[0][0],first[0][1])
        b=f.bridge.handle(second[0][0],second[0][1])
        self.assertEqual(a['sequence'],b['sequence'])

    def test_conflicting_status_cannot_restore_resume(self):
        f=Fixture(); accepted=f.accept()
        conflict=dict(accepted); conflict['state']='started'
        self.assertFalse(f.client.receive(conflict))
        self.assertEqual(f.client.fault,'ConflictingStatus')
        f.advance('started'); f.advance('source_drained')
        f.clock.now+=2; self.assertFalse(f.client.can_resume())

    def test_expired_request_refused_without_execution(self):
        f=Fixture(timeout=1); f.clock.now+=2
        event=f.bridge.handle(REQUEST,f.payload)
        self.assertEqual(event['state'],'failed')
        self.assertEqual(f.bridge.starts,0)

    def test_bounded_outbox_and_tombstones_fail_closed(self):
        transport=MockTransport(capacity=1)
        self.assertTrue(transport.send(QUERY,{})); self.assertFalse(transport.send(QUERY,{}))
        f=Fixture(); f.bridge.capacity=1
        f.client.request_stop(); f.client.poll(); f.transport.deliver(f.bridge,f.client)
        another=dict(f.payload); another['request_id']='another'
        event=f.bridge.handle(REQUEST,another)
        self.assertEqual(event['state'],'unknown/unverified')
        self.assertEqual(len(f.bridge.records),1)
        delayed=f.bridge.handle(REQUEST,f.payload)
        self.assertEqual(delayed['state'],'cancelled')

    def test_lost_cancel_ack_recovers_from_cached_query(self):
        f=Fixture(); f.accept(); f.advance('started')
        f.controller.off(); f.client.poll()
        messages=[]
        while (item:=f.transport.take()) is not None: messages.append(item)
        cancel=next(item for item in messages if item[0]==CANCEL)
        f.bridge.handle(cancel[0],cancel[1])  # Deliberately drop the cancellation event.
        query=next(item for item in messages if item[0]==QUERY)
        event=f.bridge.handle(query[0],query[1]); f.client.receive(event)
        self.assertTrue(f.controller.poll_cleanup())
        self.assertFalse(f.controller.enabled)
        self.assertFalse(f.client.can_resume())

    def test_malformed_status_and_boolean_evidence_rejected(self):
        f=Fixture(); event=f.bridge.handle(REQUEST,f.payload)
        for change in ({'version':True},{'version':99},{'sequence':True},
                       {'sequence':-1},{'sequence':1000000001},{'state':'finished'}):
            bad=dict(event); bad.update(change)
            self.assertFalse(f.client.receive(bad))
        self.assertEqual(f.client.sequence,0)
        f.accept(); f.advance('started')
        bad=f.bridge.advance(f.payload,'source_drained')
        bad['transmission_verified']=1  # Integer truthiness is not verified evidence.
        self.assertFalse(f.client.receive(bad))
        self.assertFalse(f.client.can_resume())

    def test_duplicate_id_different_source_fails_closed_without_new_start(self):
        f=Fixture(); f.accept()
        different=dict(f.payload); different['source']='/data/different.wav'
        f.client.receive(f.bridge.handle(REQUEST,different))
        self.assertIsNotNone(f.client.fault)
        self.assertFalse(f.client.can_resume())
        self.assertEqual(f.bridge.starts,0)
        self.assertEqual(len(f.bridge.records),1)

    def test_outbox_overflow_is_unknown_never_permission_to_listen(self):
        f=Fixture(); f.transport.capacity=1
        f.transport.send(QUERY,{'pending':'mock'})
        f.client.query()
        self.assertEqual(f.client.fault,'OutboxFull')
        self.assertFalse(f.client.can_resume())
        self.assertLessEqual(len(f.transport.outbox),1)

    def test_invalid_sources_ids_intervals_and_real_transport_rejected(self):
        for source in ('/etc/passwd','/data/../bad.wav','rtsp://host/audio','/data/x.txt','/data/x\0.wav'):
            with self.assertRaises(ValueError): source_path(source)
        f=Fixture()
        for value in (0,-1,math.nan,math.inf,True):
            with self.assertRaises(ValueError):
                PlaybackClient(f.transport,f.operation,'session','bridge','/data/a.wav',timeout=value)
        with self.assertRaises(TypeError): PlaybackClient(object(),f.operation,'session','bridge','/data/a.wav')
        with self.assertRaises(ValueError): PlaybackClient(f.transport,f.operation,'bad session','bridge','/data/a.wav')

    def test_nonblocking_stop_does_not_need_protocol_lock(self):
        f=Fixture(); entered=threading.Event(); release=threading.Event()
        def holder():
            with f.client.lock:
                entered.set(); release.wait(2)
        thread=threading.Thread(target=holder); thread.start()
        try:
            self.assertTrue(entered.wait(1))
            done=threading.Event()
            stop=threading.Thread(target=lambda:(f.client.request_stop(),done.set()))
            stop.start(); self.assertTrue(done.wait(.2)); stop.join(1)
            self.assertTrue(f.client.stop.is_set())
        finally:
            release.set(); thread.join(2)


class ControllerIntegrationTests(unittest.TestCase):
    def make(self,validated=True):
        h=Harness(); old=h.c; old.off(); old.poll_cleanup()
        h.c=TrackedConversationController(old.ollama,model_factory=old.model_factory,
             executor_factory=lambda:h.executor,clock=h.clock,wall_clock=h.clock,
             bridge_id='bridge-one',settling_validated=validated,settle_seconds=1)
        h.op=h.c.enable()
        bridge=MockPlaybackBridge('bridge-one',h.clock)
        return h,bridge

    def prepare(self,validated=True):
        h,bridge=self.make(validated)
        job,_=h.utterance(); h.executor.run()
        self.assertEqual(h.c.state,State.PLAYBACK)
        client=h.c.track_playback('/data/mock-reply.wav')
        payload=h.c.transport.take()[1]
        client.receive(bridge.handle(REQUEST,payload))
        return h,bridge,client,payload,job

    def drain(self,bridge,client,payload):
        client.receive(bridge.advance(payload,'started'))
        client.receive(bridge.advance(payload,'source_drained'))

    def test_construction_and_off_tick_are_inert(self):
        from unittest.mock import Mock
        model=Mock(); ollama=Mock()
        controller=TrackedConversationController(ollama,model_factory=model)
        self.assertEqual(controller.state,State.OFF)
        controller.tick()
        self.assertEqual(len(controller.transport.outbox),0)
        model.assert_not_called(); ollama.reply.assert_not_called()
        self.assertIsNone(controller.tracker)

    def test_success_requires_settling_and_original_shortcut_blocked(self):
        h,b,c,p,j=self.prepare()
        self.assertFalse(h.c.mock_playback_completed(j.identifier))
        self.drain(b,c,p); h.c.tick()
        self.assertEqual(h.c.state,State.PLAYBACK)
        self.assertEqual(h.c.history,[])
        h.clock.now=.999; h.c.tick(); self.assertEqual(h.c.state,State.PLAYBACK)
        h.clock.now=1; h.c.tick()
        self.assertEqual(h.c.state,State.FOLLOW_UP)
        self.assertEqual(h.c.followup_until,21)
        self.assertEqual(len(h.c.history),2)
        self.assertIsNone(h.c.tracker)
        self.assertNotIn(c,h.c._workers)

    def test_unvalidated_settling_keeps_capture_paused(self):
        h,b,c,p,j=self.prepare(validated=False)
        self.drain(b,c,p); h.clock.now=10
        h.c.capture_factory=lambda _:self.fail('Capture must remain paused')
        h.c.tick(); self.assertEqual(h.c.state,State.PLAYBACK)
        self.assertIsNone(h.c.followup_until)

    def test_failed_cancelled_unknown_and_timeout_disable_no_capture(self):
        for scenario in ('failed','cancelled','unknown','timeout','restart'):
            with self.subTest(scenario=scenario):
                h,b,c,p,j=self.prepare()
                h.c.capture_factory=lambda _:self.fail('Unsafe capture restart')
                if scenario in ('failed','cancelled'): c.receive(b.advance(p,scenario))
                elif scenario=='unknown':
                    event=b._event(p,{'state':'unknown/unverified','sequence':2,'verified':False})
                    c.receive(event)
                elif scenario=='timeout': h.clock.now=60
                else: c.observe_bridge('bridge-two')
                h.c.tick(); self.assertFalse(h.c.enabled)
                self.assertIsNone(h.c.followup_until)
                self.assertEqual(h.c.history,[])
                h.c.tick()

    def test_off_during_settling_late_status_never_reactivates(self):
        h,b,c,p,j=self.prepare(); self.drain(b,c,p)
        h.c.control('OFF')
        h.clock.now=5; h.c.tick()
        c.receive(b._event(p,b.records[(p['session_id'],p['request_id'])]))
        self.assertFalse(h.c.enabled)
        self.assertFalse(c.can_resume())
        self.assertTrue(h.c.poll_cleanup())
        self.assertTrue(h.c.control('ON')['ok'])
        new_session=h.c.session_id
        self.assertNotEqual(new_session,c.identity.session_id)
        c.receive(b._event(p,b.records[(p['session_id'],p['request_id'])]))
        self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)
        self.assertIsNone(h.c.followup_until)

    def test_uncertain_shutdown_rejects_on_until_cancel_acknowledged(self):
        h,b,c,p,j=self.prepare()
        h.c.control('OFF'); self.assertFalse(h.c.poll_cleanup())
        self.assertFalse(h.c.control('ON')['ok'])
        h.c.transport.deliver(b,c)
        self.assertTrue(h.c.poll_cleanup())
        self.assertFalse(h.c.enabled)
        self.assertTrue(h.c.control('ON')['ok'])

    def test_no_tracking_timeout_does_not_use_stage3_wake_only_fallback(self):
        h,b=self.make(); h.utterance(); h.executor.run()
        h.clock.now=60; h.c.tick()
        self.assertFalse(h.c.enabled)
        self.assertIsNone(h.c.followup_until)

    def test_invalid_association_and_duplicate_tracking_rejected(self):
        h,b=self.make()
        with self.assertRaises(RuntimeError): h.c.track_playback('/data/a.wav')
        h.utterance(); h.executor.run(); h.c.track_playback('/data/a.wav')
        with self.assertRaises(RuntimeError): h.c.track_playback('/data/a.wav')

    def test_status_exposes_protocol_without_physical_completion_claim(self):
        h,b,c,p,j=self.prepare(); status=h.c.control('STATUS')
        self.assertEqual(status['playback']['request_id'],j.identifier)
        self.assertFalse(status['playback']['physical_speaker_completion_verified'])
        self.assertFalse(status['playback']['resume_allowed'])


if __name__=='__main__': unittest.main()