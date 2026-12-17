import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pyshell import Storage
from job_queue import JobQueue
from toyfs import ToyFS


class PyShellTests(unittest.TestCase):
    def wait_state(self, queue, job, state):
        with queue.changed:
            ready = queue.changed.wait_for(lambda: job.state == state, timeout=3)
            self.assertTrue(ready, f"job {job.number}: expected {state}, observed {job.state}")

    def test_concurrent_workers_and_reaping_20_times(self):
        for attempt in range(20):
            with self.subTest(attempt=attempt), tempfile.TemporaryDirectory() as directory:
                image = Path(directory) / "stress.img"
                storage = Storage(image)
                queue = JobQueue(2, 4, storage.next_job, storage.write_log)
                try:
                    first = queue.submit(["sleep", "30"], directory)
                    second = queue.submit(["sleep", "30"], directory)
                    self.wait_state(queue, first, "Running")
                    self.wait_state(queue, second, "Running")
                    self.assertNotEqual(first.pid, second.pid)
                    queue.stop(first)
                    self.wait_state(queue, first, "Stopped")
                    queue.resume(first, required=True)
                    self.wait_state(queue, first, "Running")
                    pending = queue.submit(["printf", "%s", f"result-{attempt}"], directory)
                    queue.cancel(second)
                    self.wait_state(queue, pending, "Done")
                    self.assertEqual(pending.output, f"result-{attempt}")
                    self.assertIsNone(pending.log_error)
                    self.assertGreaterEqual(pending.started, pending.submitted)
                    self.assertGreaterEqual(pending.ended, pending.started)
                    queue.cancel(first)
                    for job in (first, second, pending):
                        with self.assertRaises(ChildProcessError):
                            os.waitpid(job.pid, os.WNOHANG)
                finally:
                    queue.close()
                persisted = ToyFS.load(image)
                self.assertEqual(persisted.ls("/logs"), ["1.log", "2.log", "3.log"])
                self.assertTrue(persisted.cat("/logs/3.log").endswith(pending.output.encode()))

    def test_queue_capacity_and_dispatch_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            for policy in ("fcfs", "priority"):
                with self.subTest(policy=policy):
                    queue = JobQueue(1, 2, 1, lambda number, record: None)
                    try:
                        queue.set_policy(policy)
                        busy = queue.submit(["sleep", "30"], directory)
                        self.wait_state(queue, busy, "Running")
                        earlier = queue.submit(["true"], directory, priority=9)
                        later = queue.submit(["true"], directory, priority=1)
                        with self.assertRaisesRegex(ValueError, "queue is full"):
                            queue.submit(["true"], directory)
                        queue.cancel(busy)
                        self.wait_state(queue, earlier, "Done")
                        self.wait_state(queue, later, "Done")
                        first, second = (earlier, later) if policy == "fcfs" else (later, earlier)
                        self.assertLessEqual(first.ended, second.started)
                    finally:
                        queue.close()

    def test_cli_persistence_and_effective_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "restart.img"
            command = [sys.executable, "pyshell.py", "--image", str(image), "--workers", "1"]
            first = subprocess.run(command, input=(
                "alias greet printf '%s' 'hello again'\n"
                "greet &\nfg %1\nls /logs\nalloc A 150\nfree A\nstats\nexit\n"
            ), text=True, capture_output=True, check=True, timeout=5)
            second = subprocess.run(command, input=(
                "alias\nhistory\ncat /logs/1.log\ngreet\nls /logs\nfsstat\ncheck\nexit\n"
            ), text=True, capture_output=True, check=True, timeout=5)
            self.assertEqual(first.stderr + second.stderr, "")
            self.assertIn("[1] queued\nhello again\n1.log", first.stdout)
            self.assertIn("greet = printf %s 'hello again'", second.stdout)
            self.assertIn("greet &", second.stdout)
            self.assertIn("hello again\nhello again\n1.log\n2.log", second.stdout)
            self.assertIn("OK:", second.stdout)


if __name__ == "__main__":
    unittest.main()
