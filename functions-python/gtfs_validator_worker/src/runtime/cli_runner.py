#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
import errno
import json
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from shared.helpers.runtime_metrics import MemorySampler

REPORT_JSON = "report.json"
REPORT_HTML = "report.html"
SYSTEM_ERRORS = "system_errors.json"
OUTPUT_FILES = (REPORT_JSON, REPORT_HTML, SYSTEM_ERRORS)

LOG_TAIL_BYTES = 16 * 1024
NO_SPACE = "no space left on device"
# The CLI logs these when it cannot write a report, and still exits 0.
WRITE_FAILURES = (
    "error creating json report",
    "cannot store report files",
    "error creating output directory",
)
DEFAULT_TICK_SECONDS = 60


@dataclass
class RunResult:
    version: str
    output_dir: Path
    files: dict = field(default_factory=dict)
    duration_ms: int = 0
    peak_rss_bytes: Optional[int] = None
    peak_vms_bytes: Optional[int] = None
    peak_volume_bytes: Optional[int] = None

    def metrics(self) -> dict:
        return {
            "peak_rss_bytes": self.peak_rss_bytes,
            "peak_vms_bytes": self.peak_vms_bytes,
        }


class ValidatorFailed(RuntimeError):
    """The CLI exited without producing a report, for a reason other than resources."""


class ValidatorTimeout(ValidatorFailed):
    """The run passed its deadline and the JVM was stopped."""


class _VolumeSampler:
    """Peak bytes used on the volume while the JVM runs."""

    def __init__(self, path: str, interval: float = 1.0):
        self.path = path
        self.interval = interval
        self.peak = 0
        self._stop = threading.Event()
        self._thread = None

    def _sample(self) -> None:
        try:
            self.peak = max(self.peak, shutil.disk_usage(self.path).used)
        except Exception:
            pass

    def start(self) -> "_VolumeSampler":
        self._sample()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self._sample()

    def stop(self) -> Optional[int]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval * 4)
        self._sample()
        return self.peak or None


def build_command(
    jar_path: str,
    input_path: Path,
    output_dir: Path,
    tmp_dir: Path,
    heap_bytes: Optional[int],
) -> list:
    command = ["java"]
    if heap_bytes:
        command.append(f"-Xmx{heap_bytes // (1024 ** 2)}m")
    command += [
        # Fail fast with a clear exit instead of thrashing the GC near the limit.
        "-XX:+ExitOnOutOfMemoryError",
        f"-Djava.io.tmpdir={tmp_dir}",
        "-jar",
        jar_path,
        # A local file only: a URL or remote path is loaded into the heap whole.
        "--input",
        str(input_path),
        "--output_base",
        str(output_dir),
        "--skip_validator_update",
    ]
    return command


def _tail(path: Path) -> str:
    try:
        with open(path, "rb") as log:
            log.seek(0, 2)
            size = log.tell()
            log.seek(max(0, size - LOG_TAIL_BYTES))
            return log.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _log_markers(path: Path) -> set:
    """Which of NO_SPACE and WRITE_FAILURES appear anywhere in the log."""
    found = set()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as log:
            for line in log:
                lowered = line.lower()
                found.update(m for m in (NO_SPACE, *WRITE_FAILURES) if m in lowered)
    except OSError:
        pass
    return found


def _is_valid_json(path: Path) -> bool:
    try:
        with open(path, "rb") as report:
            json.load(report)
        return True
    except (OSError, ValueError):
        return False


def _raise_for_failure(
    exit_code: int,
    log_tail: str,
    output_dir: Path,
    markers: frozenset = frozenset(),
    invalid: tuple = (),
) -> None:
    lowered = log_tail.lower()
    if "outofmemoryerror" in lowered:
        # A MemoryError, so `sizing.classify_failure` reads it as a resource failure.
        raise MemoryError(f"JVM heap exhausted (exit {exit_code})")
    if exit_code == -signal.SIGKILL:
        # Not killed by us (the deadline raises before this), so by the kernel: the
        # container hit its memory limit outside the heap.
        raise MemoryError("JVM killed by the kernel, likely out of container memory")
    if NO_SPACE in lowered or NO_SPACE in markers:
        raise OSError(errno.ENOSPC, "Volume full while validating")
    if exit_code == 0:
        problems = sorted(markers & set(WRITE_FAILURES)) + [
            f"{name} is not valid JSON" for name in invalid
        ]
        if not (output_dir / REPORT_JSON).exists():
            problems.append(f"no {REPORT_JSON}")
        raise ValidatorFailed(
            f"Validator could not write its reports: {'; '.join(problems)}"
        )
    # A report written before a non-zero exit may be partial, so it is never published.
    missing = "" if (output_dir / REPORT_JSON).exists() else f" and no {REPORT_JSON}"
    raise ValidatorFailed(
        f"Validator exited with {exit_code}{missing}: {log_tail[-2000:]}"
    )


def run_validator(
    jar_path: str,
    version: str,
    input_path: Path,
    work_dir: Path,
    volume_path: str,
    heap_bytes: Optional[int],
    on_tick: Optional[Callable[[], None]] = None,
    tick_seconds: float = DEFAULT_TICK_SECONDS,
    deadline_seconds: Optional[float] = None,
) -> RunResult:
    """Run the CLI on a local zip and return where its reports are.

    `on_tick` is called every `tick_seconds` while the JVM runs, from this thread, so a
    caller can renew a database lease without sharing a session across threads.

    `deadline_seconds` kills the JVM and raises `ValidatorTimeout`. It must end the run
    before the request does: a JVM left running after Cloud Run times the request out
    would share the instance with the next one.
    """
    output_dir = work_dir / "output"
    tmp_dir = work_dir / "tmp"
    output_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    log_path = work_dir / "validator.log"

    command = build_command(jar_path, input_path, output_dir, tmp_dir, heap_bytes)
    started = time.monotonic()
    volume = _VolumeSampler(volume_path).start()
    with open(log_path, "wb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
        memory = MemorySampler(pid=process.pid).start()
        try:
            while True:
                wait = tick_seconds
                if deadline_seconds is not None:
                    remaining = deadline_seconds - (time.monotonic() - started)
                    wait = max(0.0, min(tick_seconds, remaining))
                try:
                    exit_code = process.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    elapsed = time.monotonic() - started
                    if deadline_seconds is not None and elapsed >= deadline_seconds:
                        raise ValidatorTimeout(
                            f"Validation stopped after {elapsed:.0f}s"
                        )
                    if on_tick is not None:
                        on_tick()
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            peaks = memory.stop()
            peak_volume = volume.stop()

    result = RunResult(
        version=version,
        output_dir=output_dir,
        duration_ms=int((time.monotonic() - started) * 1000),
        peak_rss_bytes=peaks.get("peak_rss_bytes"),
        peak_vms_bytes=peaks.get("peak_vms_bytes"),
        peak_volume_bytes=peak_volume,
    )
    result.files = {
        name: output_dir / name for name in OUTPUT_FILES if (output_dir / name).exists()
    }
    # Truncated JSON is dropped, so a failed run never publishes it.
    invalid = tuple(
        name
        for name in (REPORT_JSON, SYSTEM_ERRORS)
        if name in result.files and not _is_valid_json(result.files[name])
    )
    for name in invalid:
        del result.files[name]
    markers = frozenset(_log_markers(log_path))
    if (
        exit_code != 0
        or REPORT_JSON not in result.files
        or invalid
        or markers & set(WRITE_FAILURES)
    ):
        try:
            _raise_for_failure(exit_code, _tail(log_path), output_dir, markers, invalid)
        except Exception as error:
            # The peaks matter most for a failed run: they show how far it got.
            error.run_result = result
            raise
    return result
