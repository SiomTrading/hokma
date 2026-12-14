"""Task 3779: the probe child runs with `-I` (no PYTHONPATH, no user site) and found no `hokma` when Hokma is not installed in the interpreter: 48 lines of
"No module named 'hokma'" in the engine log of the owner. The child now gets the folder of the package by argument."""
import subprocess
import sys
from pathlib import Path

from hokma.core import nativeprobe


def test_the_child_command_carries_the_folder_of_the_package():
    argv = nativeprobe.child_argv("sqlite_vec")
    assert argv[:3] == [sys.executable, "-I", "-c"] and argv[-1] == "sqlite_vec"
    assert (Path(argv[-2]) / "hokma" / "core" / "nativeprobe.py").is_file()


def test_the_child_finds_hokma_with_no_pythonpath_and_from_another_folder(tmp_path):
    done = subprocess.run(nativeprobe.child_argv("no-such-part"), cwd=tmp_path, env={}, capture_output=True, text=True, timeout=60)
    assert "No module named" not in done.stderr and "ValueError: no-such-part" in done.stderr and done.returncode == 1
