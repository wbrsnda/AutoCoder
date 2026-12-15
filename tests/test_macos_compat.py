"""macOS 兼容性回归测试：启动器（符号链接 / 路径含空格 / .command）与沙箱环境。"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autocoder.core.sandbox import SandboxExecutor


ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"


@unittest.skipUnless(sys.platform != "win32", "POSIX launcher tests")
class TestPosixLaunchers(unittest.TestCase):
    def test_launcher_resolves_symlink_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="ac link ") as tmp:
            link = Path(tmp) / "autocoder"
            link.symlink_to(BIN / "autocoder")
            proc = subprocess.run(
                [str(link), "--version"], cwd="/tmp",
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("AutoCoder", proc.stdout)
            self.assertIn("darwin" if sys.platform == "darwin" else "linux", proc.stdout)

    def test_finder_command_launcher(self):
        proc = subprocess.run(
            [str(BIN / "autocoder.command"), "--version"], cwd="/tmp",
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("AutoCoder", proc.stdout)


class TestSandboxEnv(unittest.TestCase):
    def test_macos_env_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            sb = SandboxExecutor(ws, mode="workspace", timeout_s=5)
            with patch.dict(os.environ, {"TMPDIR": "/tmp/ac-test-tmp", "USER": "tester"}):
                res = asyncio.run(sb.run("printf '%s|%s' \"$TMPDIR\" \"$USER\""))
            self.assertTrue(res.success, res.content)
            self.assertEqual(res.content, "/tmp/ac-test-tmp|tester")


if __name__ == "__main__":
    unittest.main()
