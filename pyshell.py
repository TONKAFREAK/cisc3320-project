"""Run the PyShell OS command prompt."""

import argparse
import json
import os
import shlex
import sys
from pathlib import Path
from threading import Lock

import allocator
import toyfs
from job_queue import JobQueue
from job_shell import parse_command


HISTORY_LIMIT = 8192
MANAGED_PATHS = {"aliases", "history", "logs"}
BUILTINS = toyfs.FS_COMMANDS | {
    "alias", "alloc", "bg", "cd", "exit", "fg", "free", "help", "history", "jobs",
    "kill", "map", "memstat", "metrics", "policy", "pwd", "run", "save", "scheduler",
    "stats", "stop", "unalias",
}


class Storage:
    def __init__(self, image):
        self.image = image
        self.lock = Lock()
        self.fs = toyfs.ToyFS.load(image) if image.exists() else toyfs.ToyFS(blocks=512)
        if "logs" not in self.fs.ls("/"):
            self.fs.mkdir("/logs")
        logs = self.fs.ls("/logs")
        self.next_job = max((int(name[:-4]) for name in logs
                             if name.endswith(".log") and name[:-4].isdigit()), default=0) + 1

    def _read_optional(self, path, default=b""):
        try:
            return self.fs.cat(path)
        except toyfs.MissingPath:
            return default

    def _write(self, path, data):
        self.fs.write(path, data)
        self.fs.save(self.image)

    def add_history(self, line):
        entry = line.encode("utf-8", errors="replace")
        if len(entry) >= HISTORY_LIMIT:
            entry = entry[:HISTORY_LIMIT - 5].decode("utf-8", errors="ignore").encode() + b"..."
        with self.lock:
            history = self._read_optional("/history").split(b"\n")
            history = [record for record in history if record] + [entry]
            size = sum(len(record) + 1 for record in history)
            first = 0
            while size > HISTORY_LIMIT:
                size -= len(history[first]) + 1
                first += 1
            self._write("/history", b"\n".join(history[first:]) + b"\n")

    def history(self):
        with self.lock:
            return self._read_optional("/history").decode("utf-8").splitlines()

    def aliases(self):
        with self.lock:
            return json.loads(self._read_optional("/aliases", b"{}"))

    def write_aliases(self, aliases):
        with self.lock:
            self._write("/aliases", json.dumps(aliases, sort_keys=True).encode("utf-8"))

    def write_log(self, number, text):
        with self.lock:
            self._write(f"/logs/{number}.log", text.encode("utf-8"))

    def command(self, args):
        with self.lock:
            changes = args[0] in {"mkdir", "rm", "write"}
            if changes and len(args) > 1:
                parts = self.fs._parts(args[1])
                if parts and parts[0] in MANAGED_PATHS:
                    raise ValueError(f"/{parts[0]} is managed by PyShell")
            output = toyfs.execute(self.fs, args)
            if changes:
                self.fs.save(self.image)
            return output

    def save(self):
        with self.lock:
            self.fs.save(self.image)


def memstat():
    system_keys = {"MemTotal", "MemFree", "MemAvailable"}
    process_keys = {"VmSize", "VmRSS"}
    rows = []
    try:
        for path, keys in (("/proc/meminfo", system_keys), ("/proc/self/status", process_keys)):
            with open(path, encoding="utf-8") as source:
                rows.extend(line.strip() for line in source if line.partition(":")[0] in keys)
    except FileNotFoundError:
        return "Linux /proc memory statistics are unavailable on this host."
    return "\n".join(rows)


class PyShell:
    def __init__(self, storage, workers, capacity, heap_size):
        self.storage = storage
        self.heap = allocator.Allocator(heap_size)
        self.cwd = Path.cwd()
        self.aliases = storage.aliases()
        self.queue = JobQueue(workers, capacity, storage.next_job, storage.write_log)

    def _foreground(self, job):
        self.queue.resume(job)
        try:
            state, output, log_error = self.queue.wait(job)
        except KeyboardInterrupt:
            self.queue.cancel(job)
            return
        if state == "Stopped":
            print(f"[{job.number}] Stopped")
        elif output:
            print(output, end="" if output.endswith("\n") else "\n")
        if log_error:
            print(f"[{job.number}] Log error: {log_error}", file=sys.stderr)

    def _expand_alias(self, args):
        seen = set()
        while args[0] in self.aliases:
            name = args[0]
            if name in seen:
                raise ValueError(f"alias cycle at {name}")
            seen.add(name)
            args = self.aliases[name] + args[1:]
        return args

    def _set_alias(self, name, expansion):
        if not name or name in BUILTINS or any(not (char.isalnum() or char in "-_") for char in name):
            raise ValueError("alias name must use letters, digits, '-' or '_' and be distinct from built-ins")
        updated = self.aliases.copy()
        updated[name] = expansion
        self.storage.write_aliases(updated)
        self.aliases = updated

    def _job(self, args):
        if len(args) > 1:
            raise ValueError("expected at most one job number")
        return self.queue.find(args[0] if args else None)

    def _start(self, argv, background, priority=0):
        job = self.queue.submit(argv, str(self.cwd), priority)
        if background:
            print(f"[{job.number}] queued")
        else:
            self._foreground(job)

    def execute(self, line):
        args, background = parse_command(line)
        if not args:
            return True
        try:
            self.storage.add_history(line)
        except (OSError, toyfs.DiskError) as error:
            print(f"History error: {error}", file=sys.stderr)
        args = self._expand_alias(args)
        command, *values = args
        if background and command in BUILTINS and command != "run":
            raise ValueError(f"{command} must run in the shell")
        if command in toyfs.FS_COMMANDS:
            output = self.storage.command(args)
            if output:
                print(output)
        elif command in {"alloc", "free", "map", "policy", "stats"}:
            print(allocator.execute(self.heap, args))
        elif command in {"jobs", "metrics"} and not values:
            for description in self.queue.snapshot(metrics=command == "metrics"):
                print(description)
        elif command == "fg":
            self._foreground(self._job(values))
        elif command == "bg":
            self.queue.resume(self._job(values), required=True)
        elif command == "stop":
            self.queue.stop(self._job(values))
        elif command == "kill":
            self.queue.cancel(self._job(values))
        elif command == "scheduler" and len(values) == 1:
            policy = values[0]
            self.queue.set_policy(policy)
            print(f"Scheduler: {policy}")
        elif command == "run":
            if len(values) < 4 or values[0] != "--priority" or values[2] != "--":
                raise ValueError("invalid arguments for run")
            self._start(values[3:], background, int(values[1]))
        elif command == "alias":
            if len(values) >= 2:
                self._set_alias(values[0], values[1:])
            elif not values:
                for name, expansion in sorted(self.aliases.items()):
                    print(f"{name} = {shlex.join(expansion)}")
            else:
                raise ValueError("invalid arguments for alias")
        elif command == "unalias" and len(values) == 1:
            name = values[0]
            if name not in self.aliases:
                raise ValueError(f"unknown alias {name}")
            updated = self.aliases.copy()
            del updated[name]
            self.storage.write_aliases(updated)
            self.aliases = updated
        elif command == "history" and not values:
            for number, entry in enumerate(self.storage.history(), 1):
                print(f"{number:>3}  {entry}")
        elif command == "memstat" and not values:
            print(memstat())
        elif command == "pwd" and not values:
            print(self.cwd)
        elif command == "cd" and len(values) <= 1:
            path = Path(values[0] if values else "~").expanduser()
            destination = (self.cwd / path).resolve()
            if not destination.is_dir():
                raise ValueError(f"not a directory: {destination}")
            self.cwd = destination
        elif command == "save" and not values:
            self.storage.save()
        elif command == "help" and not values:
            print("Built-ins: " + ", ".join(sorted(BUILTINS)))
            print("Use COMMAND & to queue a background job, or run --priority N -- COMMAND &.")
        elif command == "exit" and not values:
            return False
        elif command in BUILTINS:
            raise ValueError(f"invalid arguments for {command}")
        else:
            self._start(args, background)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=Path("pyshell.img"))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--capacity", type=int, default=32, help="maximum queued jobs")
    parser.add_argument("--heap-size", type=int, default=1000)
    args = parser.parse_args()
    if min(args.workers, args.capacity, args.heap_size) < 1:
        parser.error("workers, capacity and heap size must be positive")
    try:
        shell = PyShell(Storage(args.image), args.workers, args.capacity, args.heap_size)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    sys.stdout.reconfigure(line_buffering=True)
    prompt = "pyshell$ " if sys.stdin.isatty() else ""
    try:
        while True:
            try:
                if not shell.execute(input(prompt)):
                    break
            except EOFError:
                break
            except KeyboardInterrupt:
                print()
            except (OSError, ValueError) as error:
                print(f"Error: {error}", file=sys.stderr)
    finally:
        shell.queue.close()


if __name__ == "__main__":
    main()
