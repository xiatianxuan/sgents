"""原子工具的安全边界测试。"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sgents._atomic_tools import AtomicTools, Config


class CommandExecutionTests(unittest.IsolatedAsyncioTestCase):
    """命令执行的沙箱安全边界测试。"""

    async def test_missing_sandbox_fails_closed(self) -> None:
        """Start.exe 缺失时拒绝执行且不调用子进程。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tools = AtomicTools(
                Config(
                    workspace=root / "workspace",
                    sandbox_enabled=True,
                    sandbox_path=str(root / "missing-sandbox"),
                )
            )

            with patch("sgents._atomic_tools.subprocess.run") as run:
                result = await tools.execute_command("python --version")

            self.assertFalse(tools.command_execution_available)
            self.assertIn("未找到 Sandboxie", result)
            run.assert_not_called()

    async def test_disabled_sandbox_fails_closed(self) -> None:
        """沙箱被禁用时拒绝执行且不调用子进程。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tools = AtomicTools(
                Config(
                    workspace=root / "workspace",
                    sandbox_enabled=False,
                    sandbox_path=str(root / "sandbox"),
                )
            )

            with patch("sgents._atomic_tools.subprocess.run") as run:
                result = await tools.execute_command("python --version")

            self.assertIn("拒绝执行系统命令", result)
            run.assert_not_called()

    async def test_sandboxed_command_starts_in_workspace(self) -> None:
        """沙箱可用时命令以工作区为初始目录执行。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sandbox_dir = root / "sandbox"
            sandbox_dir.mkdir()
            (sandbox_dir / "Start.exe").touch()
            tools = AtomicTools(
                Config(
                    workspace=root / "workspace",
                    sandbox_enabled=True,
                    sandbox_path=str(sandbox_dir),
                )
            )
            completed = subprocess.CompletedProcess(
                args="command", returncode=0, stdout="ok", stderr=""
            )

            with patch(
                "sgents._atomic_tools.subprocess.run", return_value=completed
            ) as run:
                result = await tools.execute_command("python --version")

            self.assertTrue(tools.command_execution_available)
            self.assertIn("返回码：0", result)
            self.assertEqual(run.call_args.kwargs["cwd"], tools.config.workspace)


if __name__ == "__main__":
    unittest.main()
