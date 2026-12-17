"""Run the PyShell slides' two sessions against a temporary disk image."""

import subprocess
import sys
import tempfile
from pathlib import Path


FIRST_SESSION = """\
scheduler priority
alias greet printf '%s\\n' 'hello from disk'
run --priority -100 -- sleep 0.4 &
run --priority 9 -- printf '%s\\n' LOW &
run --priority 1 -- printf '%s\\n' HIGH &
jobs
fg %3
fg %2
fg %1
metrics
greet &
fg %4
ls /logs
alloc A 200
alloc B 150
free A
stats
free B
stats
map
memstat
fsstat
exit
"""

SECOND_SESSION = """\
alias
history
cat /logs/4.log
greet
ls /logs
fsstat
check
exit
"""


def main():
    shell = Path(__file__).with_name("pyshell.py")
    with tempfile.TemporaryDirectory() as directory:
        command = [sys.executable, str(shell), "--workers", "1", "--image", str(Path(directory) / "demo.img")]
        for title, session in (("FIRST RUN", FIRST_SESSION), ("AFTER RESTART", SECOND_SESSION)):
            print(f"\n{title}", flush=True)
            result = subprocess.run(command, input=session, text=True, capture_output=True,
                                    check=True, timeout=15)
            print(result.stdout, end="")
            if result.stderr:
                raise SystemExit(result.stderr)


if __name__ == "__main__":
    main()
