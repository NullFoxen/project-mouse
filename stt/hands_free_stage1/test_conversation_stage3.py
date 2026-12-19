import sys
import types
import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch
from controller import State, CancelledError
from conversation_stage3 import (ConversationController, ContextBudget,
                                  ContextExceeded, OllamaChat, WhisperCPU, NAME_ONLY)
from capture_stage2 import CaptureSession
from test_capture_stage2 import Stream, SyntheticDetector, pcm


class Clock:
    def __init__(self): self.now=0
    def __call__(self): return self.now


class ManualExecutor:
    def __init__(self): self.queue=[]; self.closed=False
    def submit(self,work,job):
        future=Future(); self.queue.append((future,work,job)); return future
    def run(self):
        future,work,job=self.queue.pop(0)
        if future.set_running_or_notify_cancel():
            try: future.set_result(work(job))
            except BaseException as error: future.set_exception(error)
    def shutdown(self,**kwargs): self.closed=True


class Harness:
    def __init__(self,budget=None):
        self.clock=Clock(); self.executor=ManualExecutor()
        self.heard='Hey Mouse, hello'; self.models=[]; self.requests=[]
        self.reply='Hello!'; self.on_transcribe=None; self.on_reply=None
        def model_factory():
            model=Mock()
            def transcribe(audio,operation):
                operation.check()
                if self.on_transcribe: self.on_transcribe()
                return self.heard
            model.transcribe.side_effect=transcribe
            self.models.append(model); return model
        def transport(payload,operation,timeout):
            self.requests.append(payload)
            if self.on_reply: self.on_reply()
            return {'message':{'content':self.reply}}
        self.budget=budget or ContextBudget()
        self.c=ConversationController(OllamaChat(transport,self.budget),
             model_factory=model_factory,executor_factory=lambda:self.executor,
             clock=self.clock,budget=self.budget)
        self.op=self.c.enable()

    def utterance(self,heard=None,followup=None):
        if heard is not None: self.heard=heard
        c=self.c
        source=types.SimpleNamespace(operation=self.op,phase='complete')
        c.capture=source
        if c.state is State.FOLLOW_UP:
            c.transition(self.op,State.CAPTURING_TURN)
        elif c.state is State.WAITING_FOR_WAKE:
            c.transition(self.op,State.CAPTURING_TURN)
        else: raise AssertionError(c.state)
        c.note_speech_start(source)
        if followup is not None: c.speech_followup=followup
        c.transition(self.op,State.TRANSCRIBING)
        assert c.accept_utterance(source,b'\0\0')
        return c.job,source

    def reply_turn(self,heard='Hey Mouse, hello'):
        job,source=self.utterance(heard)
        self.executor.run()
        assert self.c.state is State.PLAYBACK
        ticket=self.c.playback_ticket
        assert self.c.mock_playback_completed(ticket)
        return job,ticket


class WakeMemoryTests(unittest.TestCase):
    def test_construction_startup_off_and_no_model_loading(self):
        factory=Mock(); ollama=Mock()
        c=ConversationController(ollama,model_factory=factory)
        self.assertEqual(c.state,State.OFF)
        c.tick(); factory.assert_not_called(); ollama.reply.assert_not_called()
        c.enable(); c.tick(); factory.assert_not_called()

    def test_prefix_variants_and_question_extraction(self):
        for phrase in ('Hey Mouse, hello','  HEY, Mouse! hello','hey mouse hello'):
            with self.subTest(phrase=phrase):
                h=Harness(); h.reply_turn(phrase)
                self.assertEqual(h.requests[0]['messages'][-1]['content'],'hello')
                self.assertEqual(h.requests[0]['model'],'mouse')
                self.assertFalse(h.requests[0]['think'])
                self.assertEqual(h.requests[0]['keep_alive'],'30m')
                self.assertEqual(h.requests[0]['options'],{'num_ctx':4096,'num_predict':512})
                self.assertFalse(any(m['role']=='system' for m in h.requests[0]['messages']))

    def test_nonprefix_speech_ignored(self):
        for phrase in ('hello Hey Mouse','mouse hello','Hey Mousey hello','HeyMouse hello',''):
            with self.subTest(phrase=phrase):
                h=Harness(); h.utterance(phrase); h.executor.run()
                self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)
                self.assertEqual(h.requests,[])

    def test_name_only_fallback(self):
        h=Harness(); h.reply_turn('Hey Mouse!')
        self.assertEqual(h.requests[0]['messages'][-1]['content'],NAME_ONLY)

    def test_one_whisper_per_session_and_memory(self):
        h=Harness(); h.reply_turn()
        h.clock.now=3; h.reply_turn('What did I say?')
        self.assertEqual(len(h.models),1)
        self.assertEqual(h.models[0].transcribe.call_count,2)
        self.assertEqual(len(h.requests[1]['messages']),3)
        self.assertEqual(len(h.c.history),4)
        h.c.off(); self.assertTrue(h.c.poll_cleanup())
        self.assertIsNone(h.c.resources.model)
        h.executor=ManualExecutor(); h.op=h.c.enable()
        h.reply_turn(); self.assertEqual(len(h.models),2)

    def test_six_exchanges_and_context_pruning(self):
        h=Harness()
        for _ in range(9): h.reply_turn('Hey Mouse, hi')
        self.assertEqual(len(h.c.history),12)
        self.assertEqual(h.c.history[0]['role'],'user')
        budget=ContextBudget(context=400,system_reserve=100,reply_reserve=100)
        history=[{'role':'user','content':'a'*30},{'role':'assistant','content':'b'*30}]*6
        retained,messages=budget.fit(history,'hi')
        self.assertEqual(len(retained)%2,0)
        self.assertLessEqual(budget.cost(messages),200)
        with self.assertRaises(ContextExceeded): budget.fit([], 'x'*200)

    def test_oversized_question_no_ollama_call(self):
        h=Harness(); h.utterance('Hey Mouse, '+'x'*3000); h.executor.run()
        self.assertEqual(h.requests,[])
        self.assertEqual(h.c.last_error,'ContextExceeded')
        self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)

    def test_followup_window_starts_only_on_matching_completion(self):
        h=Harness(); h.utterance(); h.executor.run()
        self.assertIsNone(h.c.followup_until)
        self.assertEqual(h.c.history,[])
        self.assertFalse(h.c.mock_playback_completed('wrong-ticket'))
        h.clock.now=10
        self.assertTrue(h.c.mock_playback_completed(h.c.playback_ticket))
        self.assertEqual(h.c.followup_until,30)
        self.assertEqual(len(h.c.history),2)
        h.clock.now=29.999; h.c.tick(); self.assertEqual(h.c.state,State.FOLLOW_UP)
        h.clock.now=30; h.c.tick(); self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)
        self.assertEqual(h.c.history,[])
        h.utterance('no wake phrase'); h.executor.run(); self.assertEqual(len(h.requests),1)

    def test_followup_eligibility_uses_speech_start(self):
        h=Harness(); h.reply_turn()
        h.clock.now=19.9; h.utterance('a followup')
        h.clock.now=21; h.executor.run()
        self.assertEqual(h.c.state,State.PLAYBACK)
        self.assertEqual(h.requests[-1]['messages'][-1]['content'],'a followup')

    def test_duplicate_speech_start_cannot_change_eligibility(self):
        h=Harness(); h.reply_turn()
        source=types.SimpleNamespace(operation=h.op,phase='listening')
        h.c.capture=source
        h.clock.now=19
        h.c.transition(h.op,State.CAPTURING_TURN)
        self.assertTrue(h.c.note_speech_start(source))
        h.clock.now=21
        self.assertFalse(h.c.note_speech_start(source))
        self.assertTrue(h.c.speech_followup)

    def test_empty_followup_preserves_memory_until_expiry(self):
        h=Harness(); h.reply_turn(); h.clock.now=1
        h.utterance(''); h.executor.run()
        self.assertEqual(h.c.state,State.FOLLOW_UP)
        self.assertEqual(len(h.c.history),2)
        self.assertEqual(h.c.followup_until,20)
        h.clock.now=20; h.c.tick()
        self.assertEqual(h.c.history,[])

    def test_duplicate_events_and_completion(self):
        h=Harness(); job,source=h.utterance()
        self.assertFalse(h.c.accept_utterance(source,b'\0\0'))
        h.executor.run()
        self.assertFalse(h.c.ai_ready(job,'duplicate'))
        ticket=h.c.playback_ticket
        self.assertTrue(h.c.mock_playback_completed(ticket))
        self.assertFalse(h.c.mock_playback_completed(ticket))
        self.assertEqual(len(h.requests),1); self.assertEqual(len(h.c.history),2)


class CancellationTests(unittest.TestCase):
    def test_off_before_inference_and_old_callbacks_after_enable(self):
        h=Harness(); job,source=h.utterance()
        h.c.off(); self.assertFalse(h.c.enabled)
        self.assertTrue(job.cancelled.is_set())
        h.executor.run(); self.assertEqual(h.models,[])
        self.assertTrue(h.c.poll_cleanup()); h.op=h.c.enable()
        self.assertFalse(h.c.transcription_ready(job,'Hey Mouse, late'))
        self.assertFalse(h.c.ai_ready(job,'late'))
        self.assertFalse(h.c.mock_playback_completed(job.identifier))
        self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)

    def test_off_during_whisper_and_ollama(self):
        for where in ('whisper','ollama'):
            with self.subTest(where=where):
                h=Harness()
                if where=='whisper': h.on_transcribe=h.c.off
                else: h.on_reply=h.c.off
                h.utterance(); h.executor.run()
                self.assertFalse(h.c.enabled)
                self.assertIsNone(h.c.playback_ticket)
                self.assertEqual(h.c.history,[])
                if where=='whisper': self.assertEqual(h.requests,[])
                self.assertTrue(h.c.poll_cleanup())

    def test_timeouts_cancel_queued_work_and_late_responses(self):
        h=Harness(); job,_=h.utterance(); h.clock.now=30; h.c.tick()
        self.assertTrue(job.cancelled.is_set())
        h.executor.run(); self.assertEqual(h.models,[])
        self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)
        h=Harness(); job,_=h.utterance()
        h.on_reply=lambda: setattr(h.clock,'now',120)
        h.executor.run()
        self.assertEqual(h.c.last_error,'GenerationTimeout')
        self.assertFalse(h.c.ai_ready(job,'late'))
        h=Harness(); job,_=h.utterance(); h.executor.run()
        ticket=h.c.playback_ticket; h.clock.now=60; h.c.tick()
        self.assertFalse(h.c.mock_playback_completed(ticket))
        self.assertIsNone(h.c.followup_until)

    def test_empty_reply_and_failures_do_not_commit(self):
        h=Harness(); h.reply=''; h.utterance(); h.executor.run()
        self.assertEqual(h.c.state,State.WAITING_FOR_WAKE)
        self.assertEqual(h.c.history,[])
        h=Harness(); h.on_reply=Mock(side_effect=TimeoutError)
        h.utterance(); h.executor.run()
        self.assertEqual(h.c.last_error,'TimeoutError')
        self.assertEqual(h.c.history,[])

    def test_running_inference_blocks_reenable_until_finished(self):
        h=Harness(); h.utterance()
        observations=[]
        def stop():
            h.c.off()
            observations.append(h.c.poll_cleanup())
            with self.assertRaises(RuntimeError): h.c.enable()
        h.on_transcribe=stop; h.executor.run()
        self.assertEqual(observations,[False])
        self.assertTrue(h.c.poll_cleanup())


class IntegrationTests(unittest.TestCase):
    def test_real_stage2_state_flow_with_mock_stream_and_recognition(self):
        h=Harness(); streams=[]
        def factory(controller):
            def stream_factory():
                stream=Stream(); stream.items=[pcm(.5,True),pcm(.5),pcm(.5)]
                streams.append(stream); return stream
            return CaptureSession(controller,SyntheticDetector(),stream_factory,h.clock)
        h.c.capture_factory=factory
        h.c.tick(); self.assertEqual(h.c.state,State.CAPTURING_TURN)
        h.c.tick(); h.c.tick(); h.c.tick()
        self.assertEqual(h.c.state,State.TRANSCRIBING)
        h.executor.run(); self.assertEqual(h.c.state,State.PLAYBACK)
        for _ in range(4): h.c.tick()
        self.assertEqual(len(streams),1)  # No capture during mock playback.
        h.c.mock_playback_completed(h.c.playback_ticket)
        h.c.tick(); self.assertEqual(len(streams),2)
        h.c.off(); self.assertTrue(h.c.poll_cleanup())

    def test_off_during_capture_factory_never_starts(self):
        h=Harness(); capture=Mock()
        def factory(controller):
            controller.off()
            return capture
        h.c.capture_factory=factory; h.c.tick()
        capture.start.assert_not_called()
        capture.request_stop.assert_called_once()
        self.assertFalse(h.c.enabled)
        self.assertTrue(h.c.poll_cleanup())

    def test_overlapping_ticks_do_not_duplicate_capture(self):
        h=Harness(); capture=Mock(); capture.tick.return_value=[]
        def factory(controller):
            controller.tick()  # Simulates another concurrent pump attempt.
            return capture
        h.c.capture_factory=Mock(side_effect=factory)
        h.c.tick()
        h.c.capture_factory.assert_called_once()
        capture.start.assert_called_once()
        capture.tick.assert_called_once()

    def test_failed_capture_factory_fails_closed(self):
        h=Harness(); h.c.capture_factory=Mock(side_effect=OSError)
        h.c.tick()
        self.assertFalse(h.c.enabled)
        self.assertTrue(h.c.poll_cleanup())
        self.assertEqual(h.c.last_error,'OSError')

    def test_reconnection_clears_followup_and_old_source_rejected(self):
        h=Harness(); h.reply_turn(); streams=[]
        def factory(controller):
            def stream_factory():
                stream=Stream(); stream.items=[OSError('synthetic disconnect')]
                streams.append(stream); return stream
            return CaptureSession(controller,SyntheticDetector(),stream_factory,h.clock)
        h.c.capture_factory=factory
        h.c.tick(); old=h.c.capture; h.c.tick()
        self.assertEqual(h.c.state,State.RECONNECTING)
        self.assertEqual(h.c.history,[]); self.assertIsNone(h.c.followup_until)
        h.c.off(); self.assertTrue(h.c.poll_cleanup())
        h.op=h.c.enable()
        self.assertFalse(h.c.accept_utterance(old,b'\0\0'))
        h.c.tick(); self.assertEqual(len(streams),2)
        h.c.off(); h.c.poll_cleanup()


class WhisperAdapterTests(unittest.TestCase):
    def test_model_configuration_and_in_memory_pcm(self):
        model=Mock()
        model.transcribe.return_value=(iter([types.SimpleNamespace(text=' Hey Mouse ')]),None)
        factory=Mock(return_value=model)
        adapter=WhisperCPU(factory)
        factory.assert_called_once_with('base.en',device='cpu',compute_type='int8')
        class Values:
            def astype(self,dtype): return self
            def __truediv__(self,value): return self
        np=types.ModuleType('numpy'); np.float32='float32'
        np.frombuffer=Mock(return_value=Values())
        operation=Mock()
        with patch.dict(sys.modules,{'numpy':np}):
            self.assertEqual(adapter.transcribe(b'\0\0',operation),'Hey Mouse')
        self.assertEqual(model.transcribe.call_args.kwargs,{'language':'en','beam_size':5})
        np.frombuffer.assert_called_once_with(b'\0\0',dtype='<i2')


if __name__=='__main__': unittest.main()