"""The worker that fetches off the UI thread: one run at a time, stale results dropped."""

import threading
import unittest

from wifi_analyzer import controller_client as cc
from wifi_analyzer import controller_runner as cr


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def wait_for(runner, count=1, safety=30.0):
    import time

    out = []
    end = time.monotonic() + safety
    while len(out) < count and time.monotonic() < end:
        out += runner.poll()
        time.sleep(0.001)
    return out


class Gate:
    """A source that blocks until released, so a run can be held in progress."""

    def __init__(self, value=None):
        self.release = threading.Event()
        self.entered = threading.Event()
        self.value = value or cc.RawFetch({"x": None})

    def __call__(self):
        self.entered.set()
        assert self.release.wait(30)
        return self.value


class RunnerTests(unittest.TestCase):
    def test_a_run_returns_its_result_with_its_token(self):
        r = cr.ControllerRunner(Clock())
        gen = r.start(lambda: cc.RawFetch({"a": 1}), ("tok",))
        (res,) = wait_for(r)
        self.assertEqual(
            (res.gen, res.token, res.fetch.docs, res.error), (gen, ("tok",), {"a": 1}, None)
        )

    def test_a_controller_error_comes_back_as_words(self):
        def boom():
            raise cc.ControllerError("auth", "The controller rejected the login.")

        r = cr.ControllerRunner(Clock())
        r.start(boom, ())
        (res,) = wait_for(r)
        self.assertEqual(res.error, ("auth", "The controller rejected the login."))
        self.assertIsNone(res.fetch)

    def test_any_other_error_shows_only_its_type(self):
        def boom():
            raise RuntimeError("secret-looking detail p4ss")

        r = cr.ControllerRunner(Clock())
        r.start(boom, ())
        (res,) = wait_for(r)
        self.assertEqual(res.error[0], "internal")
        self.assertIn("RuntimeError", res.error[1])
        self.assertNotIn("p4ss", res.error[1])

    def test_only_one_run_at_a_time(self):
        gate = Gate()
        clock = Clock()
        r = cr.ControllerRunner(clock)
        self.assertIsNotNone(r.start(gate, ()))
        self.assertTrue(gate.entered.wait(30))
        self.assertTrue(r.busy())
        clock.t += 100  # long enough that only the run in progress can be the reason
        self.assertIsNone(r.start(lambda: cc.RawFetch({}), ()))  # refused, not queued
        self.assertIsNone(r.start(lambda: cc.RawFetch({}), (), auto=True))
        gate.release.set()
        self.assertEqual(len(wait_for(r)), 1)
        self.assertEqual(r.poll(), [])

    def test_a_finished_result_cannot_be_missed(self):
        """While a result waits in the queue the run still counts as in progress, so a poller
        that sees "not busy" has already been given the result."""
        import time

        gate = Gate()
        r = cr.ControllerRunner(Clock())
        r.start(gate, ("t",))
        self.assertTrue(gate.entered.wait(30))
        gate.release.set()
        end = time.monotonic() + 30
        while r._results.empty() and time.monotonic() < end:
            time.sleep(0.001)
        self.assertFalse(r._results.empty())
        self.assertTrue(r.busy())  # queued but not yet taken
        (res,) = r.poll()
        self.assertEqual(res.token, ("t",))
        self.assertFalse(r.busy())  # taken: now the next run may start

    def test_a_cancelled_runs_result_still_ends_the_run(self):
        gate = Gate()
        r = cr.ControllerRunner(Clock())
        r.start(gate, ())
        self.assertTrue(gate.entered.wait(30))
        r.cancel()
        gate.release.set()
        wait_for(r)
        self.assertFalse(r.busy())

    def test_automatic_runs_wait_30_seconds_but_a_manual_one_is_allowed_sooner(self):
        clock = Clock()
        r = cr.ControllerRunner(clock)
        r.start(lambda: cc.RawFetch({}), ())
        wait_for(r)
        clock.t += 29
        self.assertIsNone(r.start(lambda: cc.RawFetch({}), (), auto=True))
        clock.t += 1
        self.assertIsNotNone(r.start(lambda: cc.RawFetch({}), (), auto=True))
        wait_for(r)
        clock.t += 3
        self.assertIsNotNone(r.start(lambda: cc.RawFetch({}), ()))  # manual
        wait_for(r)
        clock.t += 0.5
        self.assertIsNone(r.start(lambda: cc.RawFetch({}), ()))  # not a hammer either

    def test_a_cancelled_run_is_stale(self):
        gate = Gate()
        r = cr.ControllerRunner(Clock())
        gen = r.start(gate, ("old",))
        self.assertTrue(gate.entered.wait(30))
        r.cancel()
        gate.release.set()
        (res,) = wait_for(r)
        self.assertNotEqual(res.gen, r.generation)  # the caller drops it
        self.assertEqual(res.gen, gen)
        self.assertFalse(r.is_current(res))

    def test_a_new_run_makes_the_old_result_stale(self):
        gate = Gate()
        clock = Clock()
        r = cr.ControllerRunner(clock)
        r.start(gate, ("old",))
        self.assertTrue(gate.entered.wait(30))
        r.cancel()
        gate.release.set()
        wait_for(r)
        clock.t += 5
        r.start(lambda: cc.RawFetch({"b": 2}), ("new",))
        (res,) = wait_for(r)
        self.assertTrue(r.is_current(res))
        self.assertEqual(res.token, ("new",))

    def test_the_result_holds_no_password(self):
        secret = cc.Secret("p4ss-w0rd")
        r = cr.ControllerRunner(Clock())
        r.start(lambda: (secret, cc.RawFetch({}))[1], ())
        (res,) = wait_for(r)
        self.assertNotIn("p4ss", repr(res))


if __name__ == "__main__":
    unittest.main()
