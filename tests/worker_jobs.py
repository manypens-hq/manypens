"""Jobs for the worker processes of manypens.draw.mcp_jobs in the tests.

A worker process imports the module of its job function before it runs the job, and the time
limit of a job counts from the moment the job is handed over, the start of a new worker process
included. The jobs of the application live in manypens.draw.mcp_jobs, which imports little at its
top. These jobs live here, in a module that imports only the standard library, for the same
reason: a test module that imports the application takes seconds to import on a busy machine, and
every new worker process would spend that time of the job's limit before the job even begins.
"""

import os
import time
from pathlib import Path
from typing import Any


def hang(*_: Any) -> None:
    time.sleep(3600)


def pid_after(seconds: float, marks: str) -> int:
    """Wait, then give the process ID; every start leaves a line in the file `marks`."""
    with Path(marks).open("a", encoding="utf-8") as f:
        f.write(f"{os.getpid()}\n")
    time.sleep(seconds)
    return os.getpid()


def mark_and_hang(*_: Any) -> None:
    """Leave the process ID in the file named by MP_TEST_MARKS, then hang (a job of any arguments
    that runs out of its time)."""
    with Path(os.environ["MP_TEST_MARKS"]).open("a", encoding="utf-8") as f:
        f.write(f"{os.getpid()}\n")
    time.sleep(3600)


def mark_and_fail(*_: Any) -> None:
    """Leave the process ID in the file named by MP_TEST_MARKS, then fail with an error that is
    neither a time limit nor a lost worker."""
    with Path(os.environ["MP_TEST_MARKS"]).open("a", encoding="utf-8") as f:
        f.write(f"{os.getpid()}\n")
    raise ValueError("a drawing that fails")
