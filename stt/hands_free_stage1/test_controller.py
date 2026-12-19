import unittest
from controller import Controller, State, MockWorker, MockComponents, CancelledError

PATH = [State.WAITING_FOR_WAKE, State.CAPTURING_TURN, State.TRANSCRIBING,
        State.GENERATING, State.PLAYBACK, State.FOLLOW_UP]


class ControllerTests(unittest.TestCase):
    def test_startup_off_and_explicit_enable(self):
        c = Controller()
        self.assertEqual(c.state, State.OFF)
        self.assertFalse(c.enabled)
        c.off()
        self.assertTrue(c.poll_cleanup())
        c.enable()
        self.assertEqual(c.state, State.WAITING_FOR_WAKE)

    def test_normal_transitions_and_follow_up(self):
        c = Controller(); op = c.enable()
        for state in PATH[1:]:
            self.assertTrue(c.transition(op, state))
        self.assertTrue(c.transition(op, State.CAPTURING_TURN))
        with self.assertRaises(ValueError): c.transition(op, State.PLAYBACK)

    def test_wake_rejection_and_follow_up_expiry(self):
        c = Controller(); op = c.enable()
        c.transition(op, State.CAPTURING_TURN)
        c.transition(op, State.TRANSCRIBING)
        c.transition(op, State.WAITING_FOR_WAKE)
        for state in PATH[1:]: c.transition(op, state)
        c.transition(op, State.WAITING_FOR_WAKE)

    def test_off_every_operating_state(self):
        for target in PATH + [State.RECONNECTING]:
            with self.subTest(state=target):
                c = Controller(); op = c.enable()
                if target is State.RECONNECTING:
                    c.transition(op, target)
                else:
                    for state in PATH[1:PATH.index(target)+1]: c.transition(op, state)
                host = MockWorker('docker-client')
                remote = MockWorker('container-ffmpeg', 2)
                c.register_worker(op, host); c.register_worker(op, remote)
                c.off()
                self.assertFalse(c.enabled)
                self.assertTrue(op.cancelled.is_set())
                self.assertTrue(host.stop_requested and remote.stop_requested)
                self.assertFalse(c.transition(op, State.WAITING_FOR_WAKE))
                self.assertIsNone(c.reconnect(op))
                self.assertFalse(c.poll_cleanup())
                self.assertTrue(host.exited)
                self.assertFalse(remote.exited)
                with self.assertRaises(RuntimeError): c.enable()
                c.off()  # idempotent while STOPPING
                self.assertTrue(c.poll_cleanup())
                self.assertEqual(c.state, State.OFF)

    def test_late_results_after_reenable(self):
        c = Controller(); old = c.enable(); c.off(); current = c.enable()
        for target in (State.PLAYBACK, State.FOLLOW_UP, State.WAITING_FOR_WAKE):
            self.assertFalse(c.transition(old, target))
        self.assertIsNone(c.reconnect(old))
        self.assertEqual(c.state, State.WAITING_FOR_WAKE)
        self.assertFalse(current.cancelled.is_set())
        worker = MockWorker('late-unstarted')
        self.assertFalse(c.register_worker(old, worker))
        self.assertTrue(worker.stop_requested)

    def test_reconnect_backoff_and_recovery(self):
        c = Controller(); op = c.enable(); c.transition(op, State.RECONNECTING)
        self.assertEqual([c.reconnect(op) for _ in range(7)], [1,2,4,8,15,15,15])
        self.assertTrue(c.transition(op, State.WAITING_FOR_WAKE))
        self.assertIsNone(c.reconnect(op))
        c.off(); self.assertIsNone(c.reconnect(op))

    def test_cleanup_failure_retains_ownership(self):
        class BrokenWorker(MockWorker):
            def reap(self): raise RuntimeError('mock failure')
        c = Controller(); op = c.enable()
        c.register_worker(op, BrokenWorker('remote'))
        c.off(); self.assertFalse(c.poll_cleanup())
        self.assertEqual(c.state, State.STOPPING)
        self.assertTrue(c.cleanup_errors)
        with self.assertRaises(RuntimeError): c.enable()

    def test_mock_components_and_cancellation(self):
        c = Controller(); op = c.enable(); mock = MockComponents()
        actions = [lambda: mock.capture(op), lambda: mock.transcribe(b'',op),
                   lambda: mock.reply([],op), lambda: mock.synthesize('x',op),
                   lambda: mock.play(b'',op), lambda: mock.completed('mock-playback',op)]
        for action in actions: self.assertTrue(action())
        c.off()
        for action in actions:
            with self.assertRaises(CancelledError): action()


if __name__ == '__main__':
    unittest.main()