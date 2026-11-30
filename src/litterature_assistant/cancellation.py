"""Cooperative cancellation shared by the Mac worker and Docker review app."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import signal
import subprocess
import time

from .core import PipelineError


class AnalysisCancelled(PipelineError):
    pass


_active_data = ContextVar("analysis_data", default=None)


@contextmanager
def cancellable_analysis(cfg):
    token = _active_data.set(cfg["data_dir"])
    try:
        check_cancelled()
        yield
        check_cancelled()
    finally:
        _active_data.reset(token)


def check_cancelled():
    from .coordination import check_ownership
    check_ownership()
    data = _active_data.get()
    if data is not None and any((data / "discard-requests").glob("*.json")):
        raise AnalysisCancelled("Analysis stopped for a discard request.")


def run_codex(command, *, input, timeout):
    """Stop and reap the entire CLI process group before allowing asset deletion."""
    check_cancelled()
    if _active_data.get() is None:
        return subprocess.run(command, input=input, capture_output=True, text=True, timeout=timeout)
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, start_new_session=True)
    deadline = time.monotonic() + timeout
    try:
        first = True
        while True:
            check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                stdout, stderr = process.communicate(input=input if first else None, timeout=min(.2, remaining))
                check_cancelled()
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                first = False
    finally:
        # Even if the CLI exited, it may have left a child holding its pipes open.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()


@contextmanager
def analysis_lock(data_dir):
    """A filesystem lock: flock alone is not shared by Docker Desktop and macOS.

    Publish a nonempty directory atomically. Unique owner files let crash recovery
    remove a dead owner without ever deleting a replacement owner's lock.
    """
    import errno
    import json
    import socket
    from uuid import uuid4

    data_dir.mkdir(parents=True, exist_ok=True)
    lock = data_dir / "analysis-lease"
    candidate = data_dir / (".analysis-lease-" + uuid4().hex)
    candidate.mkdir()
    owner_name = uuid4().hex + ".json"
    owner = candidate / owner_name
    host = socket.gethostname()
    owner.write_text(json.dumps({"host": host, "pid": os.getpid()}))
    acquired = False

    def recover_dead_owner():
        for existing in lock.glob("*.json"):
            try:
                metadata = json.loads(existing.read_text())
                if metadata.get("host") == host:
                    try:
                        os.kill(metadata["pid"], 0)
                        continue
                    except ProcessLookupError:
                        pass
                else:
                    # A remote timeout or sleeping Mac is not proof Codex stopped.
                    # Let a restarted worker in that namespace reclaim its dead owner.
                    continue
                existing.unlink(missing_ok=True)
            except (OSError, ValueError, KeyError):
                continue
        try:
            lock.rmdir()  # Fails safely if a replacement owner has appeared.
        except OSError:
            pass

    try:
        for attempt in range(2):
            try:
                candidate.rename(lock)
                acquired = True
                break
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
                if attempt == 0:
                    recover_dead_owner()
        if not acquired:
            raise PipelineError("Another pipeline run is already active.")
        yield
    finally:
        directory = lock if acquired else candidate
        (directory / owner_name).unlink(missing_ok=True)
        try:
            directory.rmdir()
        except OSError:
            pass  # Never remove a replacement lease or another owner's files.
