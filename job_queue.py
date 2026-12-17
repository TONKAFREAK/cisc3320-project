"""Bounded worker queue for real POSIX processes started by PyShell OS."""

import errno
import os
import shlex
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from threading import Condition, Thread
from time import monotonic


OUTPUT_LIMIT = 2048
TERMINAL_STATES = {"Done", "Cancelled"}


@dataclass
class Job:
    number: int
    argv: list[str]
    cwd: str
    priority: int
    submitted: float
    state: str = "Queued"
    started: float | None = None
    ended: float | None = None
    process: subprocess.Popen | None = None
    pid: int | None = None
    status: int | None = None
    output: str = ""
    log_error: str | None = None

    def describe(self):
        pid = "-" if self.pid is None else str(self.pid)
        description = f"[{self.number}] {self.state} pid={pid} priority={self.priority} {shlex.join(self.argv)}"
        if self.log_error:
            description += f" (log error: {self.log_error})"
        return description

    def metrics(self):
        wait = "-" if self.started is None else f"{self.started - self.submitted:.3f}s"
        turnaround = "-" if self.ended is None else f"{self.ended - self.submitted:.3f}s"
        status = "-" if self.status is None else str(self.status)
        return f"[{self.number}] wait={wait} turnaround={turnaround} status={status}"


class JobQueue:
    def __init__(self, workers, capacity, next_job, log):
        self.changed = Condition()
        self.pending = []
        self.jobs = {}
        self.capacity = capacity
        self.next_job = next_job
        self.policy = "fcfs"
        self.closing = False
        self.log = log
        self.workers = [Thread(target=self._worker, name=f"pyshell-worker-{n + 1}")
                        for n in range(workers)]
        for worker in self.workers:
            worker.start()

    def set_policy(self, policy):
        if policy not in {"fcfs", "priority"}:
            raise ValueError("scheduler must be fcfs or priority")
        with self.changed:
            self.policy = policy

    def submit(self, argv, cwd, priority=0):
        if not argv or not argv[0] or any("\0" in argument for argument in argv):
            raise ValueError("expected a command with valid arguments")
        with self.changed:
            if self.closing:
                raise ValueError("job queue is closing")
            if len(self.pending) >= self.capacity:
                raise ValueError("job queue is full")
            job = Job(self.next_job, argv, cwd, priority, monotonic())
            self.next_job += 1
            self.jobs[job.number] = job
            self.pending.append(job)
            self.changed.notify_all()
            return job

    def find(self, argument=None):
        with self.changed:
            if argument is None:
                for job in reversed(self.jobs.values()):
                    if job.state not in TERMINAL_STATES:
                        return job
                raise ValueError("no active jobs")
            try:
                return self.jobs[int(argument.removeprefix("%"))]
            except (KeyError, ValueError):
                raise ValueError(f"unknown job {argument}") from None

    def snapshot(self, metrics=False):
        with self.changed:
            return [job.metrics() if metrics else job.describe() for job in self.jobs.values()]

    def wait(self, job, allow_stopped=True):
        with self.changed:
            self.changed.wait_for(lambda: job.state in TERMINAL_STATES or
                                  (allow_stopped and job.state == "Stopped"))
            return job.state, job.output, job.log_error

    def _signal(self, job, sig):
        # Called with changed held. A worker clears process while holding the
        # same lock that protects its poll/reap, so a reaped PID is never signaled.
        if job.process is None:
            return False
        try:
            os.killpg(job.process.pid, sig)
        except ProcessLookupError:
            return False
        return True

    def stop(self, job):
        with self.changed:
            if job.state != "Running" or not self._signal(job, signal.SIGSTOP):
                raise ValueError(f"job {job.number} cannot be stopped ({job.state.lower()})")
            job.state = "Stopped"
            self.changed.notify_all()

    def resume(self, job, required=False):
        with self.changed:
            if job.state == "Stopped":
                if self._signal(job, signal.SIGCONT):
                    job.state = "Running"
                else:
                    job.state = "Finishing"
                self.changed.notify_all()
            elif required:
                raise ValueError(f"job {job.number} is {job.state.lower()}")

    def cancel(self, job):
        with self.changed:
            queued = job.state == "Queued"
            if queued:
                self.pending.remove(job)
                job.state = "Finishing"
            elif job.state in {"Running", "Stopped"}:
                self._signal(job, signal.SIGKILL)
                job.state = "Finishing"
        if queued:
            self._finish(job, "Cancelled", -signal.SIGKILL, "Cancelled before dispatch.\n", monotonic())
        self.wait(job, allow_stopped=False)

    def _finish(self, job, state, status, output, ended):
        with self.changed:
            job.ended = ended
            job.status = status
            job.output = output
            record = f"{shlex.join(job.argv)}\n{job.metrics()}\n\n{output}"
        error = None
        try:
            self.log(job.number, record)
        except (OSError, ValueError) as exc:
            error = str(exc)
        with self.changed:
            job.log_error = error
            job.state = state
            self.changed.notify_all()

    def _worker(self):
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.pending or self.closing)
                if self.closing:
                    return
                if self.policy == "priority":
                    job = min(self.pending, key=lambda queued: (queued.priority, queued.number))
                    self.pending.remove(job)
                else:
                    job = self.pending.pop(0)
                job.started = monotonic()
                try:
                    output = tempfile.TemporaryFile()
                except OSError as error:
                    launch_error = error
                else:
                    try:
                        job.process = subprocess.Popen(
                            job.argv, cwd=job.cwd, stdin=subprocess.DEVNULL,
                            stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                        )
                        job.pid = job.process.pid
                        job.state = "Running"
                        launch_error = None
                    except OSError as error:
                        output.close()
                        launch_error = error
                if launch_error is not None:
                    job.state = "Finishing"
                self.changed.notify_all()

            if launch_error is not None:
                missing = launch_error.errno == errno.ENOENT
                message = "command not found" if missing else launch_error.strerror
                self._finish(job, "Done", 127 if missing else 126,
                             f"{job.argv[0]}: {message}\n", monotonic())
                continue

            with output:
                with self.changed:
                    status = job.process.poll()
                    while status is None:
                        self.changed.wait(0.01)
                        status = job.process.poll()
                    ended = monotonic()
                    job.process = None
                    job.state = "Finishing"
                output.seek(0)
                data = output.read(OUTPUT_LIMIT + 1)
                text = data[:OUTPUT_LIMIT].decode("utf-8", errors="replace")
                if len(data) > OUTPUT_LIMIT:
                    text += f"\n[output truncated at {OUTPUT_LIMIT} bytes]\n"
            self._finish(job, "Done", status, text, ended)

    def close(self):
        with self.changed:
            self.closing = True
            for job in self.jobs.values():
                if job.state in {"Running", "Stopped"}:
                    self._signal(job, signal.SIGKILL)
                    job.state = "Finishing"
            queued = self.pending[:]
            self.pending.clear()
            for job in queued:
                job.state = "Finishing"
            self.changed.notify_all()
        for job in queued:
            self._finish(job, "Cancelled", -signal.SIGKILL, "Cancelled before dispatch.\n", monotonic())
        for worker in self.workers:
            worker.join()
