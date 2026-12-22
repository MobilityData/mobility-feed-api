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
"""The runtime layer, with a Python script standing in for the JVM.

A real-jar run is in `test_real_jar`, skipped unless VALIDATOR_JAR points at one.
"""

import errno
import os
import shutil
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from runtime import cli_runner
from runtime.budget import MIB, compute_heap_budget
from runtime.cli_runner import (
    ValidatorFailed,
    ValidatorTimeout,
    build_command,
    run_validator,
)
from runtime.version import read_jar_version
from shared.helpers.sizing import classify_failure

GIB = 1024**3

FAKE_VALIDATOR = """
import pathlib, sys
args = sys.argv[1:]
out = pathlib.Path(args[args.index("--output_base") + 1])
mode = "{mode}"
if mode == "oom":
    print("Terminating due to java.lang.OutOfMemoryError: Java heap space")
    sys.exit(3)
if mode == "disk":
    print("java.io.IOException: No space left on device")
    sys.exit(1)
if mode == "crash":
    print("something else broke")
    sys.exit(1)
if mode == "unreadable":
    for name in ("report.json", "report.html", "system_errors.json"):
        (out / name).write_text("{{}}")
    sys.exit(255)
if mode == "truncated":
    (out / "report.json").write_text('{{"notices": [')
    (out / "report.html").write_text("<html>")
    (out / "system_errors.json").write_text('{{"notices": [')
    sys.exit(0)
if mode == "write_error":
    for name in ("report.json", "report.html", "system_errors.json"):
        (out / name).write_text("{{}}")
    print("SEVERE: Cannot store report files")
    sys.exit(0)
if mode == "write_enospc":
    (out / "report.json").write_text("{{}}")
    print("SEVERE: Error creating JSON report")
    print("java.io.IOException: No space left on device")
    sys.exit(0)
if mode == "partial":
    (out / "report.json").write_text("{{}}")
    print("could not write the HTML report")
    sys.exit(1)
for name in ("report.json", "report.html", "system_errors.json"):
    (out / name).write_text("{{}}")
"""


def _fake_command(tmp_path: Path, mode: str):
    script = tmp_path / f"fake_{mode}.py"
    script.write_text(FAKE_VALIDATOR.format(mode=mode))

    def command(jar_path, input_path, output_dir, tmp_dir, heap_bytes):
        return [sys.executable, str(script), "--output_base", str(output_dir)]

    return command


def _run(tmp_path: Path, mode: str, on_tick=None):
    with patch.object(cli_runner, "build_command", _fake_command(tmp_path, mode)):
        return run_validator(
            jar_path="unused.jar",
            version="9.0.1",
            input_path=tmp_path / "feed.zip",
            work_dir=tmp_path / "work",
            volume_path=str(tmp_path),
            heap_bytes=None,
            on_tick=on_tick,
        )


def test_read_jar_version(tmp_path):
    jar = tmp_path / "cli.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr(
            "META-INF/MANIFEST.MF",
            "Manifest-Version: 1.0\nImplementation-Version: 9.0.1\n",
        )
    assert read_jar_version(str(jar)) == "9.0.1"


def test_read_jar_version_refuses_snapshot(tmp_path):
    jar = tmp_path / "cli.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr(
            "META-INF/MANIFEST.MF",
            "Manifest-Version: 1.0\nImplementation-Version: 9.0.1-SNAPSHOT\n",
        )
    with pytest.raises(ValueError, match="unreleased"):
        read_jar_version(str(jar))


def test_read_jar_version_without_version(tmp_path):
    jar = tmp_path / "cli.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
    with pytest.raises(ValueError):
        read_jar_version(str(jar))


def test_heap_budget_subtracts_volume_and_reserve(tmp_path):
    with patch(
        "runtime.budget.get_memory_limit_cgroup_bytes", return_value=16 * GIB
    ), patch("runtime.budget.get_tmpfs_size_bytes", return_value=2 * GIB):
        budget = compute_heap_budget(str(tmp_path))
    assert budget.heap_bytes == 16 * GIB - 2 * GIB - 768 * MIB


def test_heap_budget_off_cloud_run(tmp_path):
    with patch("runtime.budget.get_memory_limit_cgroup_bytes", return_value=None):
        assert compute_heap_budget(str(tmp_path)).heap_bytes is None


def test_command_caps_heap_and_uses_local_input(tmp_path):
    command = build_command(
        "cli.jar", tmp_path / "feed.zip", tmp_path / "out", tmp_path / "tmp", 1024 * MIB
    )
    assert "-Xmx1024m" in command
    assert "-XX:+ExitOnOutOfMemoryError" in command
    assert command[command.index("--input") + 1] == str(tmp_path / "feed.zip")
    assert "--url" not in command


def test_success_returns_reports(tmp_path):
    result = _run(tmp_path, "ok")
    assert set(result.files) == {"report.json", "report.html", "system_errors.json"}
    assert result.version == "9.0.1"


def test_oom_is_a_memory_error(tmp_path):
    with pytest.raises(MemoryError) as raised:
        _run(tmp_path, "oom")
    assert raised.value.run_result.version == "9.0.1"


def test_full_volume_is_enospc(tmp_path):
    with pytest.raises(OSError) as raised:
        _run(tmp_path, "disk")
    assert raised.value.errno == errno.ENOSPC


def _script_command(tmp_path: Path, body: str):
    script = tmp_path / "script.py"
    script.write_text(body)

    def command(jar_path, input_path, output_dir, tmp_dir, heap_bytes):
        return [sys.executable, str(script)]

    return command


def test_a_kernel_kill_is_a_memory_error(tmp_path):
    body = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"
    with patch.object(cli_runner, "build_command", _script_command(tmp_path, body)):
        with pytest.raises(MemoryError):
            run_validator(
                "unused.jar",
                "9.0.1",
                tmp_path / "f.zip",
                tmp_path / "w",
                str(tmp_path),
                None,
            )


def test_the_deadline_stops_the_jvm(tmp_path):
    body = "import time\ntime.sleep(30)\n"
    started = __import__("time").monotonic()
    with patch.object(cli_runner, "build_command", _script_command(tmp_path, body)):
        with pytest.raises(ValidatorTimeout) as raised:
            run_validator(
                "unused.jar",
                "9.0.1",
                tmp_path / "f.zip",
                tmp_path / "w",
                str(tmp_path),
                None,
                tick_seconds=0.1,
                deadline_seconds=0.3,
            )
    assert __import__("time").monotonic() - started < 10
    assert classify_failure(raised.value).value == "other"


def test_the_deadline_does_not_wait_for_the_next_tick(tmp_path):
    body = "import time\ntime.sleep(30)\n"
    started = __import__("time").monotonic()
    with patch.object(cli_runner, "build_command", _script_command(tmp_path, body)):
        with pytest.raises(ValidatorTimeout):
            run_validator(
                "unused.jar",
                "9.0.1",
                tmp_path / "f.zip",
                tmp_path / "w",
                str(tmp_path),
                None,
                tick_seconds=20,
                deadline_seconds=0.5,
            )
    assert __import__("time").monotonic() - started < 10


def test_other_failure(tmp_path):
    with pytest.raises(ValidatorFailed):
        _run(tmp_path, "crash")


def test_non_zero_exit_with_a_report_is_a_failure(tmp_path):
    with pytest.raises(ValidatorFailed, match="exited with 1:"):
        _run(tmp_path, "partial")


def test_truncated_json_with_exit_zero_is_a_failure(tmp_path):
    with pytest.raises(
        ValidatorFailed, match="report.json is not valid JSON"
    ) as raised:
        _run(tmp_path, "truncated")
    # Never published: the failure path only uploads system_errors, and it is dropped too.
    assert set(raised.value.run_result.files) == {"report.html"}


def test_a_logged_write_error_with_exit_zero_is_a_failure(tmp_path):
    with pytest.raises(ValidatorFailed, match="cannot store report files"):
        _run(tmp_path, "write_error")


def test_a_full_volume_while_writing_reports_is_enospc(tmp_path):
    with pytest.raises(OSError) as raised:
        _run(tmp_path, "write_enospc")
    assert raised.value.errno == errno.ENOSPC


def test_a_failure_carries_the_files_it_wrote(tmp_path):
    with pytest.raises(ValidatorFailed) as raised:
        _run(tmp_path, "unreadable")
    assert "system_errors.json" in raised.value.run_result.files


def test_ticks_while_running(tmp_path):
    script = tmp_path / "slow.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "time.sleep(0.5)\n"
        "(out / 'report.json').write_text('{}')\n"
    )
    ticks = []

    def command(jar_path, input_path, output_dir, tmp_dir, heap_bytes):
        return [sys.executable, str(script), str(output_dir)]

    with patch.object(cli_runner, "build_command", command):
        run_validator(
            jar_path="unused.jar",
            version="9.0.1",
            input_path=tmp_path / "feed.zip",
            work_dir=tmp_path / "work",
            volume_path=str(tmp_path),
            heap_bytes=None,
            on_tick=lambda: ticks.append(1),
            tick_seconds=0.1,
        )
    assert ticks


@pytest.mark.skipif(
    not os.getenv("VALIDATOR_JAR") or not shutil.which("java"),
    reason="needs VALIDATOR_JAR and a JRE",
)
def test_real_jar(tmp_path):
    feed = tmp_path / "feed.zip"
    with zipfile.ZipFile(feed, "w") as archive:
        archive.writestr(
            "agency.txt",
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "1,T,https://e.org,UTC\n",
        )
        archive.writestr("stops.txt", "stop_id,stop_name,stop_lat,stop_lon\nS1,A,1,1\n")
    jar = os.environ["VALIDATOR_JAR"]
    result = run_validator(
        jar_path=jar,
        version=read_jar_version(jar),
        input_path=feed,
        work_dir=tmp_path / "work",
        volume_path=str(tmp_path),
        heap_bytes=512 * MIB,
    )
    assert "report.json" in result.files
    assert result.peak_rss_bytes
