#!/usr/bin/env python3
"""Regression tests for dispatch-loop.py Round-4 mechanical hardening."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest


def _resolve_dispatch_loop_path() -> pathlib.Path:
    env_path = os.environ.get("DISPATCH_LOOP_PATH", "").strip()
    if env_path:
        return pathlib.Path(env_path).expanduser().resolve()
    here = pathlib.Path(__file__).resolve()
    for parent in here.parents:
        for rel in (
            "skills/chief-of-staff/scripts/dispatch-loop.py",
        ):
            cand = parent / rel
            if cand.is_file():
                return cand
    raise FileNotFoundError("Could not locate dispatch-loop.py")


DISPATCH_LOOP_PATH = _resolve_dispatch_loop_path()
SPEC = importlib.util.spec_from_file_location("dispatch_loop", DISPATCH_LOOP_PATH)
assert SPEC and SPEC.loader
DL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DL)


def _seed_board(board_path: pathlib.Path, rows: list[str]) -> None:
    lines = list(DL.DEFAULT_BOARD_HEADER) + rows
    board_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class DispatchLoopHardeningTests(unittest.TestCase):
    def test_str_path_coercion_in_update_board_and_wait(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            board_str = str(root / "sub" / "BOARD.md")
            html_str = str(root / "sub" / "board.html")

            DL.update_board(
                board_str,
                "W_UP",
                "DONE",
                "upstream finished",
                task_desc="Upstream job",
                model="test-model",
                target="repo",
                html_path=html_str,
            )
            self.assertTrue(pathlib.Path(board_str).is_file())
            self.assertTrue(pathlib.Path(html_str).is_file())

            calls: list[tuple[str, str, bool]] = []

            def sync_cb(status: str, note: str, init_meta: bool = False) -> None:
                calls.append((status, note, init_meta))
                DL.update_board(
                    board_str,
                    "W_WAIT",
                    status,
                    note,
                    task_desc="Waiter" if init_meta else "",
                    model="-" if init_meta else "",
                    target="-" if init_meta else "",
                    html_path=html_str,
                )

            ok, err = DL.wait_for_upstream_done(
                board_path=board_str,
                wait_ids=["W_UP"],
                poll_timeout=5,
                fail_on_upstream_blocked=True,
                board_sync=sync_cb,
                job_id="W_WAIT",
            )
            self.assertTrue(ok, msg=err)
            self.assertEqual(err, "")
            self.assertEqual(calls[0][0], "QUEUED")

    def test_wait_only_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            board_path = root / "BOARD.md"
            html_path = root / "board.html"
            _seed_board(
                board_path,
                ["| W1 | Upstream | m | t | RUNNING (12:00) | working |"],
            )

            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(DISPATCH_LOOP_PATH),
                    "--wait-only",
                    "--job-id",
                    "W_GATE",
                    "--task-desc",
                    "Wait barrier",
                    "--board",
                    str(board_path),
                    "--html",
                    str(html_path),
                    "--wait-for-done",
                    "W1",
                    "--wait-poll-timeout",
                    "10",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 5.0
                saw_queued = False
                while time.monotonic() < deadline:
                    if DL.read_board_statuses(board_path).get("W_GATE", "").startswith("QUEUED") and html_path.is_file():
                        saw_queued = True
                        break
                    time.sleep(0.05)
                self.assertTrue(saw_queued, "W_GATE should appear as QUEUED on BOARD.md and render board.html")

                DL.update_board(board_path, "W1", "DONE", "all good", html_path=str(html_path))
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, msg=f"stdout={out}\nstderr={err}")
                statuses = DL.read_board_statuses(board_path)
                self.assertTrue(statuses.get("W_GATE", "").startswith("DONE"), msg=str(statuses))
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_supersede_key_and_html_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            board_path = root / "BOARD.md"
            html_path = root / "board.html"
            _seed_board(
                board_path,
                [
                    "| UP1 | Up 1 | m | t | RUNNING (12:00) | working |",
                    "| UP2 | Up 2 | m | t | RUNNING (12:00) | working |",
                ],
            )

            proc_a = subprocess.Popen(
                [
                    sys.executable,
                    str(DISPATCH_LOOP_PATH),
                    "--wait-only",
                    "--job-id",
                    "OTA_A",
                    "--task-desc",
                    "OTA A",
                    "--board",
                    str(board_path),
                    "--html",
                    str(html_path),
                    "--wait-for-done",
                    "UP1",
                    "--wait-poll-timeout",
                    "15",
                    "--supersede-key",
                    "ota:sample",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            proc_b = None
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if DL.read_board_statuses(board_path).get("OTA_A", "").startswith("QUEUED"):
                        break
                    time.sleep(0.05)
                self.assertTrue(DL.read_board_statuses(board_path).get("OTA_A", "").startswith("QUEUED"))

                proc_b = subprocess.Popen(
                    [
                        sys.executable,
                        str(DISPATCH_LOOP_PATH),
                        "--wait-only",
                        "--job-id",
                        "OTA_B",
                        "--task-desc",
                        "OTA B",
                        "--board",
                        str(board_path),
                        "--html",
                        str(html_path),
                        "--wait-for-done",
                        "UP2",
                        "--wait-poll-timeout",
                        "15",
                        "--supersede-key",
                        "ota:sample",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )

                out_a, err_a = proc_a.communicate(timeout=10)
                self.assertEqual(proc_a.returncode, 0, msg=f"OTA_A failed: {out_a}\n{err_a}")
                deadline = time.monotonic() + 5.0
                statuses = {}
                while time.monotonic() < deadline:
                    statuses = DL.read_board_statuses(board_path)
                    if (
                        statuses.get("OTA_A", "").startswith("SUPERSEDED")
                        and statuses.get("OTA_B", "").startswith("QUEUED")
                        and html_path.is_file()
                    ):
                        break
                    time.sleep(0.05)
                self.assertTrue(statuses.get("OTA_A", "").startswith("SUPERSEDED"), msg=str(statuses))
                self.assertTrue(statuses.get("OTA_B", "").startswith("QUEUED"), msg=str(statuses))

                archive_path = root / "board_archived.json"
                self.assertTrue(archive_path.is_file())
                archived = json.loads(archive_path.read_text(encoding="utf-8")).get("archived", [])
                self.assertIn("OTA_A", archived)

                # OTA_B merged wait UP2 + UP1: finishing UP2 alone must NOT unblock OTA_B yet.
                DL.update_board(board_path, "UP2", "DONE", "up2 done", html_path=str(html_path))
                time.sleep(0.4)
                self.assertIsNone(proc_b.poll(), "OTA_B should still wait on inherited UP1")

                DL.update_board(board_path, "UP1", "DONE", "up1 done", html_path=str(html_path))
                out_b, err_b = proc_b.communicate(timeout=10)
                self.assertEqual(proc_b.returncode, 0, msg=f"OTA_B failed: {out_b}\n{err_b}")
                self.assertTrue(DL.read_board_statuses(board_path).get("OTA_B", "").startswith("DONE"))
                self.assertTrue(html_path.is_file())
            finally:
                for p in (proc_a, proc_b):
                    if p is not None and p.poll() is None:
                        p.kill()
                        p.communicate()

    def test_detect_verify_harness_error_patterns(self) -> None:
        self.assertIsNotNone(
            DL.detect_verify_harness_error(
                "error: plugin for module 'TestingMacros' not found",
                "swift-fast-typecheck.sh --repo /r",
            )
        )
        self.assertIsNotNone(
            DL.detect_verify_harness_error(
                "usage: tool.py [-h]\ntool.py: error: unrecognized arguments: --bad",
                "python3 tool.py --bad",
            )
        )
        self.assertIsNotNone(
            DL.detect_verify_harness_error(
                "bash: /missing/verify.sh: No such file or directory",
                "/missing/verify.sh --repo /r",
            )
        )
        self.assertIsNotNone(
            DL.detect_verify_harness_error(
                'Traceback (most recent call last):\n  File "/path/chief-of-staff/scripts/helper.py", line 10, in <module>\nKeyError: "x"',
                "python3 /path/chief-of-staff/scripts/helper.py",
            )
        )
        # Normal user Swift/Python compilation/test errors MUST NOT trigger harness fast-fail.
        self.assertIsNone(
            DL.detect_verify_harness_error(
                "/repo/App/Foo.swift:12:5: error: missing return in a function expected to return 'String'",
                "swift-fast-typecheck.sh --repo /repo",
            )
        )
        self.assertIsNone(
            DL.detect_verify_harness_error(
                'Traceback (most recent call last):\n  File "/repo/tests/test_app.py", line 4, in test_x\nAssertionError',
                "pytest tests/test_app.py",
            )
        )

    def test_verify_harness_error_fast_fail_zero_llm_rescue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls_log = root / "agy_calls.log"
            fake_agy = bin_dir / "agy"
            fake_agy.write_text(
                f"#!/usr/bin/env python3\n"
                f"import json, pathlib, sys\n"
                f"pathlib.Path({str(calls_log)!r}).open('a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                f"print(json.dumps({{'status': 'OK', 'conversation_id': 'sid123456', 'response': 'done'}}))\n",
                encoding="utf-8",
            )
            fake_agy.chmod(0o755)

            verify_script = root / "mock_verify.sh"
            verify_script.write_text(
                "#!/usr/bin/env bash\n"
                "echo \"error: external macro implementation type 'TestingMacros.SuiteDeclarationMacro' could not be found; plugin for module 'TestingMacros' not found\" >&2\n"
                "exit 1\n",
                encoding="utf-8",
            )
            verify_script.chmod(0o755)

            brief = root / "brief.md"
            brief.write_text("Do work\n", encoding="utf-8")
            board_path = root / "BOARD.md"
            out_dir = root / "out"
            workdir = root / "repo"
            workdir.mkdir()

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(DISPATCH_LOOP_PATH),
                    "--job-id",
                    "W_HARNESS",
                    "--task-desc",
                    "Harness fast fail",
                    "--board",
                    str(board_path),
                    "--cwd",
                    str(workdir),
                    "--engine",
                    "agy",
                    "--model",
                    "gpt-5.4",
                    "--brief",
                    str(brief),
                    "--out-dir",
                    str(out_dir),
                    "--verify-cmd",
                    str(verify_script),
                    "--max-verify-fixes",
                    "2",
                    "--no-fallback",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=20,
            )
            self.assertNotEqual(proc.returncode, 0)

            # Exactly 1 agy call (primary worker); 0 FIXING_BUILD / RESCUE / ESCALATE calls!
            agy_lines = calls_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(agy_lines), 1, msg=f"Expected 1 agy invocation, got {len(agy_lines)}: {agy_lines}")

            board_text = board_path.read_text(encoding="utf-8")
            self.assertIn("BLOCKED_NEEDS_HUMAN", board_text)
            self.assertIn("VERIFY_HARNESS_ERROR", board_text)
            self.assertIn("TestingMacros", board_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
