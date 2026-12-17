# PyShell OS

CISC 3320 term project

- [Slide deck](PyShell-OS.pptx)
- [Integration proposal](integration-proposal.md)

```sh
python3 pyshell.py --image pyshell.img --workers 2
python3 demo.py
python3 -m unittest -v
python3 producer_consumer.py --stress
```

Use Python 3.10 or newer on Linux or macOS. The shell uses the Python standard
library. Live `memstat` output requires Linux with `/proc` mounted.
`demo.py` runs both sessions shown in the slides on a disposable image. The
restart uses a new Python process with the first session's image. PIDs, elapsed
times, job states observed during `jobs`, and host memory values vary by run.

| Inside PyShell | Effect |
|---|---|
| `sleep 5 &`, `jobs`, `fg %1`, `stop %1`, `bg %1`, `kill %1` | Enqueue, list, wait, pause, resume or kill a job |
| `scheduler fcfs`, `scheduler priority` | Choose the dispatch order for waiting jobs |
| `run --priority 1 -- printf '%s\n' hello &`, `metrics` | Submit with priority and show measured wait, turnaround and exit code |
| `memstat`, `alloc A 200`, `free A`, `stats`, `map`, `policy best` | Inspect procfs and exercise the simulated heap |
| `alias greet printf '%s\n' 'hello from disk'`, `greet`, `unalias greet` | Save, expand or remove an alias |
| `history`, `ls /logs`, `cat /logs/1.log`, `fsstat`, `check` | Inspect persistent shell and filesystem state |

An ampersand returns the prompt after enqueuing. A foreground command waits and
prints the captured output. `stop` sends SIGSTOP and `bg` sends SIGCONT. `kill`
sends SIGKILL to a running job's process group and waits for it to be reaped, or
cancels a queued job. The standalone HW2 shell also hands interactive jobs the
terminal. The integrated shell gives worker jobs an empty stdin and captures
combined stdout and stderr. Use one PyShell process per disk image at a time.

The command loop produces jobs and workers consume them. One condition protects
the queue, state, and process handles. Each worker owns its child's exit wait.
The worker releases that condition before taking the filesystem lock to save the
log. The free worker count limits running jobs, and capacity bounds pending jobs.
The default is 32 pending and 2 workers. Dispatch is non-preemptive and lower
priority numbers run first. Once dispatched, the host kernel schedules the process.
Wait is dispatch minus submission, and turnaround is observed exit minus submission,
using a monotonic clock. The reap poll can add about one 10 ms interval plus host
scheduling delay to the observation.

Completed logs keep the first 2,048 output bytes and record truncation. History
retains recent complete entries up to 8,192 bytes. Long individual entries are
shortened to fit. Alias, history, or log saves report disk or inode exhaustion.
The toy image is saved via a synced temporary file and atomic host-file replacement.
The image has no journal or multi-writer coordination. Worker jobs are suitable for
commands that terminate their own descendants. `exit` cancels queued jobs and
terminates and reaps active jobs before the shell exits.
