# PyShell OS integration proposal

PyShell OS will use one Python command loop to demonstrate how a shell,
scheduler, worker queue, simulated heap, and persistent filesystem interact.
The command loop will run built-ins itself. External commands will enter a bounded
queue with their argument list, working directory, priority, and submission time.
A trailing `&` will return the prompt after submission. Foreground commands and
`fg` will wait for a job's result. The shell will support `jobs`, `stop`, `bg`,
and `kill`, with signals directed at a job's POSIX process group.

The scheduler will dispatch jobs in first-come-first-served or priority order.
Priority ties will use submission order. The OS will still schedule the actual
child processes. A condition variable will protect the pending queue, job states,
and process handles. Workers will consume queued jobs and reap their own children.
Timestamps from a monotonic clock will measure submission to start and submission
to observed exit. Workers will publish a completion only after attempting to save
the log. A separate filesystem lock will serialize disk reads and writes across the
prompt and workers, with log writes occurring outside the job queue lock.

The heap allocator will reuse HW5's address-ordered blocks, splitting, coalescing,
and placement policies. `memstat` will read Linux procfs alongside allocator
commands that exercise the simulated heap. HW6's image will store shell history,
aliases, and per-job output under `/logs`. The image will load on startup, and saves
will use a temporary host file followed by replacement. The bytearray filesystem
will preserve its superblock, allocation maps, inodes, and data in the image.

Verification will start with a reproducible two-session demo. The first session
will dispatch jobs with distinct priorities, report timings, and create an alias and
job logs. A fresh process will reopen the same image, list the stored history and
logs, and invoke the alias. Automated checks will cover queue capacity, priority
ordering, reaping, and concurrent workers over repeated runs. Filesystem tests will
exercise direct-to-indirect block boundaries, full-disk rollback, first-fit reuse,
and image validation.
