"""Host concurrency: lost-write recovery and the MCP worker pool, without a bridge."""
import queue
import threading
import time
import unittest

from vectorworks_mcp import bridge as B
from vectorworks_mcp.mcp_core import MCPServer


def _instance() -> B.Instance:
    return B.Instance(port=9877, pid=1, status={"capability_revision": 6, "protocol": 2,
                                                "implemented_actions": ["apply_operations", "transaction_status"]})


class LostWriteRecovery(unittest.TestCase):
    def _client(self, inst, seen):
        client = B.BridgeClient.__new__(B.BridgeClient)
        client.budgets = B.BridgeClient().budgets

        def raw(_inst, action, params, timeout_s, *, which, timeout_ms=None, fresh_after_s=None):
            if action == "apply_operations":
                raise B.TransportError("connection lost", sent=True)
            seen.append({"which": which, "control_locked": inst.control_lock.locked(), "timeout_ms": timeout_ms,
                         "timeout_s": timeout_s})
            return {"success": True, "result": {"state": "committed", "recorded_result": {"applied": 1}}}

        client._raw = raw
        return client

    def test_transaction_status_holds_the_control_lock_and_bounds_native_wait(self):
        inst, seen = _instance(), []
        client = self._client(inst, seen)
        with inst.lock:
            reply = client._send_with_retry(inst, "apply_operations", {}, 30.0, "write", which="main",
                                            idempotency_key="k1")
        self.assertTrue(reply.get("recovered"), reply)
        self.assertEqual(seen[0]["which"], "control")
        self.assertTrue(seen[0]["control_locked"], "control socket used without control_lock")
        self.assertIsNotNone(seen[0]["timeout_ms"], "main-thread transaction_status sent without timeout_ms")
        self.assertLess(seen[0]["timeout_ms"] / 1000, seen[0]["timeout_s"])
        self.assertFalse(inst.control_lock.locked(), "control_lock leaked")

    def test_recovery_from_a_control_action_does_not_deadlock(self):
        inst, seen = _instance(), []
        client = self._client(inst, seen)
        done = threading.Event()

        def run():
            with inst.control_lock:
                try:
                    client._send_with_retry(inst, "apply_operations", {}, 30.0, "write", which="control",
                                            idempotency_key="k2")
                finally:
                    done.set()

        threading.Thread(target=run, daemon=True).start()
        self.assertTrue(done.wait(5), "recovery deadlocked on control_lock")


class _SlowHandoffQueue(queue.Queue):
    """A worker that has dequeued a job but not yet marked itself busy (the window a parallel call can hit)."""

    def get(self, *args, **kwargs):
        item = super().get(*args, **kwargs)
        time.sleep(0.3)
        return item


class WorkerPool(unittest.TestCase):
    def test_parallel_call_is_not_queued_behind_a_long_one(self):
        server = MCPServer("t", "0")
        server._jobs = _SlowHandoffQueue()
        release, quick = threading.Event(), threading.Event()
        threading.Thread(target=server._worker_loop, daemon=True).start()
        server._workers = 1
        deadline = time.monotonic() + 2
        while server._idle_workers != 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        server._submit(lambda: release.wait(10))
        server._submit(quick.set)
        try:
            self.assertTrue(quick.wait(3), "second call waited for the first to finish")
        finally:
            release.set()


class StaleDiscovery(unittest.TestCase):
    def test_reused_pid_file_is_not_a_second_instance(self):
        client = B.BridgeClient.__new__(B.BridgeClient)
        client._pinned_key = client._last_used_key = None
        live = B.Instance(port=9877, pid=5678, source="discovery")
        stale = B.Instance(port=9877, pid=1234, source="discovery")
        client.discover = lambda force=False: [stale, live]
        dropped = []
        client._drop_stale_discovery = lambda inst: dropped.append(inst.pid)

        def ping(inst, max_age=0.0):
            inst.status = {"pid": 5678, "port": 9877}
            return inst.status

        client.ping = ping
        self.assertIs(client.select(), live)
        self.assertEqual(dropped, [1234])


class JobPolling(unittest.TestCase):
    def _client(self, replies):
        client = B.BridgeClient.__new__(B.BridgeClient)
        client.budgets = B.BridgeClient().budgets
        client._unreachable_until = {}

        def job_status(inst, job_id):
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        client.job_status = job_status
        return client

    def test_one_lost_poll_does_not_abandon_the_job(self):
        client = self._client([B.VWError("bridge_unreachable", "job_status failed"), {"state": "done", "result": {"ok": 1}}])
        self.assertEqual(client.wait_job(_instance(), "j1"), {"ok": 1})

    def test_repeated_lost_polls_keep_the_job_id(self):
        err = lambda: B.VWError("bridge_unreachable", "job_status failed")
        client = self._client([err(), err(), err()])
        with self.assertRaises(B.VWError) as ctx:
            client.wait_job(_instance(), "j2", action="import_ifc")
        self.assertEqual(ctx.exception.code, "still_running")
        self.assertEqual((ctx.exception.details or {}).get("job_id"), "j2")

    def test_refused_bridge_is_reported_as_unreachable(self):
        client = self._client([B.VWError("bridge_unreachable", "refused")])
        client._unreachable_until = {9877: time.monotonic() + 2}
        with self.assertRaises(B.VWError) as ctx:
            client.wait_job(_instance(), "j3")
        self.assertEqual(ctx.exception.code, "bridge_unreachable")

    def test_progress_is_reported_at_most_once_a_second(self):
        polls = [{"state": "running"}] * 12 + [{"state": "done", "result": 1}]
        client = self._client(list(polls))
        seen = []
        client.wait_job(_instance(), "j4", progress=lambda e, t, m: seen.append(e))
        self.assertTrue(seen)
        self.assertTrue(all(b - a >= 1.0 for a, b in zip(seen, seen[1:])), seen)


class Framing(unittest.TestCase):
    def test_deeply_nested_request_gets_a_parse_error_reply(self):
        server = MCPServer("t", "0")
        sent = []
        server.send = sent.append
        server._handle_line(b"[" * 200000)
        self.assertTrue(sent and sent[0].get("error", {}).get("code") == -32700, sent)


if __name__ == "__main__":
    unittest.main()
