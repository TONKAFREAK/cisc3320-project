"""HW2: a small POSIX shell with process-group job control."""

import errno
import os
import shlex
import signal
import sys
from dataclasses import dataclass


def parse_command(line):
    """Split arguments and recognize a final unquoted, unescaped ampersand."""
    line = line.rstrip()
    quote = None
    escaped = False
    background = False
    for index, character in enumerate(line):
        if escaped:
            escaped = False
        elif character == "\\" and quote != "'":
            escaped = True
        elif quote:
            if character == quote:
                quote = None
        elif character in "'\"":
            quote = character
        elif character == "&" and index == len(line) - 1:
            background = True
    return shlex.split(line[:-1] if background else line), background


@dataclass
class Job:
    number: int
    pid: int
    command: str
    state: str = "Running"
    status: int | None = None


class Shell:
    def __init__(self, tty=None):
        self.tty = tty
        self.shell_group = os.getpgrp()
        self.jobs = {}
        self.next_job = 1

    def _record(self, job, status):
        if os.WIFSTOPPED(status):
            job.state = "Stopped"
        elif os.WIFCONTINUED(status):
            job.state = "Running"
        else:
            job.state = "Done"
            job.status = os.waitstatus_to_exitcode(status)

    def reap(self):
        flags = os.WNOHANG | os.WUNTRACED | os.WCONTINUED
        for job in self.jobs.values():
            if job.state == "Done":
                continue
            while True:
                pid, status = os.waitpid(job.pid, flags)
                if pid == 0:
                    break
                self._record(job, status)
                if job.state == "Done":
                    break

    def _foreground(self, job, release_gate=None):
        try:
            if self.tty is not None:
                os.tcsetpgrp(self.tty, job.pid)
            if release_gate is not None:
                os.close(release_gate)
                release_gate = None
            if job.state == "Stopped":
                try:
                    os.killpg(job.pid, signal.SIGCONT)
                except ProcessLookupError:
                    pass
                job.state = "Running"
            _, status = os.waitpid(job.pid, os.WUNTRACED)
            self._record(job, status)
        finally:
            if release_gate is not None:
                os.close(release_gate)
            if self.tty is not None:
                os.tcsetpgrp(self.tty, self.shell_group)
        if job.state == "Stopped":
            self.jobs[job.number] = job
            print(f"[{job.number}] Stopped {job.command}")

    def launch(self, args, background):
        # Hold the child until the parent has created its group and, for a
        # foreground job, handed it the terminal. This prevents early TTY reads.
        gate_in, gate_out = os.pipe()
        try:
            pid = os.fork()
        except OSError:
            os.close(gate_in)
            os.close(gate_out)
            raise
        if pid == 0:
            code = 126
            try:
                os.close(gate_out)
                for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP,
                            signal.SIGTTIN, signal.SIGTTOU, signal.SIGPIPE):
                    signal.signal(sig, signal.SIG_DFL)
                os.read(gate_in, 1)
                os.close(gate_in)
                os.execvp(args[0], args)
            except OSError as error:
                if error.errno == errno.ENOENT:
                    code = 127
                    message = "command not found"
                else:
                    message = error.strerror
                os.write(2, f"{args[0]}: {message}\n".encode(errors="replace"))
            finally:
                os._exit(code)

        os.close(gate_in)
        try:
            os.setpgid(pid, pid)
        except OSError:
            os.close(gate_out)
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
            raise
        job = Job(self.next_job, pid, shlex.join(args))
        self.next_job += 1
        if background:
            self.jobs[job.number] = job
            os.close(gate_out)
            print(f"[{job.number}] {job.pid}")
        else:
            try:
                self._foreground(job, gate_out)
            except (KeyboardInterrupt, OSError):
                self.jobs[job.number] = job
                raise

    def _job(self, args):
        if len(args) > 1:
            raise ValueError("expected at most one job number")
        if not args:
            for job in reversed(self.jobs.values()):
                if job.state != "Done":
                    return job
            raise ValueError("no active jobs")
        try:
            return self.jobs[int(args[0].removeprefix("%"))]
        except (ValueError, KeyError):
            raise ValueError(f"unknown job {args[0]}") from None

    def _kill(self, job):
        if job.state == "Done":
            return
        try:
            os.killpg(job.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _, status = os.waitpid(job.pid, 0)
        self._record(job, status)

    def execute(self, args, background):
        command, *values = args
        builtins = {"cd", "jobs", "fg", "bg", "kill", "exit"}
        if background and command in builtins:
            raise ValueError(f"{command} must run in the shell")
        if command == "cd":
            if len(values) > 1:
                raise ValueError("usage: cd [directory]")
            os.chdir(os.path.expanduser(values[0] if values else "~"))
        elif command == "jobs":
            if values:
                raise ValueError("usage: jobs")
            for job in self.jobs.values():
                print(f"[{job.number}] {job.state} {job.pid} {job.command}")
        elif command == "fg":
            job = self._job(values)
            if job.state == "Done":
                print(f"[{job.number}] Done ({job.status})")
            else:
                self._foreground(job)
        elif command == "bg":
            job = self._job(values)
            if job.state != "Stopped":
                raise ValueError(f"job {job.number} is {job.state.lower()}")
            os.killpg(job.pid, signal.SIGCONT)
            job.state = "Running"
        elif command == "kill":
            self._kill(self._job(values))
        elif command == "exit":
            if values:
                raise ValueError("usage: exit")
            return False
        else:
            self.launch(args, background)
        return True

    def close(self):
        for job in self.jobs.values():
            self._kill(job)


def main():
    sys.stdout.reconfigure(line_buffering=True)
    tty = sys.stdin.fileno() if sys.stdin.isatty() else None
    if tty is not None and os.tcgetpgrp(tty) != os.getpgrp():
        raise SystemExit("Run this shell in the foreground of its terminal.")
    if tty is not None:
        for sig in (signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
            signal.signal(sig, signal.SIG_IGN)
    shell = Shell(tty)
    try:
        while True:
            try:
                shell.reap()
                line = input("hw2$ " if tty is not None else "")
                shell.reap()
                args, background = parse_command(line)
                if args and not shell.execute(args, background):
                    break
            except EOFError:
                break
            except KeyboardInterrupt:
                print()
            except (OSError, ValueError) as error:
                print(error, file=sys.stderr)
    finally:
        shell.close()


if __name__ == "__main__":
    main()
