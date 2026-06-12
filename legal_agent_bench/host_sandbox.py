"""Host-mode drop-in for LAB's podman ``Sandbox`` (``--no-sandbox``).

LAB's ``ToolExecutor`` routes ``read``/``write``/``edit``/``glob``/``grep``
through ``Sandbox`` methods that already operate on the host bind-mount paths
(``read_file``/``write_file``/``exists``/``_to_host``). Only ``bash`` and the
``parse-doc`` document parser go through ``Sandbox.exec`` (podman). So a faithful
no-podman mode only needs to override the container lifecycle and ``exec``.

``exec`` here runs the command in a host ``bash`` subprocess with:
  - canonical sandbox paths (``/workspace[/documents|/output]``) rewritten to
    the real host directories,
  - ``parse-doc`` rewritten to invoke the vendored parser with our interpreter,
  - ``DOCUMENTS_DIR``/``OUTPUT_DIR``/``WORKSPACE_DIR`` env set to host paths,
  - the active venv's ``bin`` prepended to ``PATH`` (so skill scripts that call
    ``python`` get our dependencies).

This trades away network/filesystem isolation; it is intended for local dev and
runs over synthetic benchmark data. Use the real ``Sandbox`` for isolation.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from sandbox.sandbox import (
    DOCUMENTS_PATH,
    OUTPUT_PATH,
    WORKSPACE_PATH,
    ExecResult,
    Sandbox,
)

_PARSE_DOC = _vendor.VENDOR_ROOT / "sandbox" / "parsers" / "parse_doc.py"


class HostSandbox(Sandbox):
    """Runs commands directly on the host instead of inside a podman container."""

    def __init__(
        self,
        documents_dir: Path | str,
        output_dir: Path | str,
        workspace_dir: Path | str,
        *,
        default_timeout: int = 60,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        super().__init__(
            documents_dir,
            output_dir,
            workspace_dir,
            default_timeout=default_timeout,
            extra_env=extra_env,
        )

    # ── Lifecycle (no container) ───────────────────────────────────────

    def start(self) -> None:
        self.documents_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.container_name = "host"
        self._started = True

    def stop(self) -> None:
        self.container_name = None
        self._started = False

    # ── Execution (host bash) ──────────────────────────────────────────

    def _translate_paths(self, text: str) -> str:
        """Rewrite canonical sandbox paths to host paths (longest first)."""
        for sb_path, host_dir in (
            (DOCUMENTS_PATH, self.documents_dir),
            (OUTPUT_PATH, self.output_dir),
            (WORKSPACE_PATH, self.workspace_dir),
        ):
            text = text.replace(sb_path, str(host_dir))
        return text

    def exec(
        self,
        command: str,
        *,
        cwd: str = WORKSPACE_PATH,
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        if not self._started:
            raise RuntimeError("host sandbox not started — call start() first")
        self.assert_sandbox_path(cwd)
        timeout = timeout if timeout is not None else self.default_timeout

        translated = self._translate_paths(command)
        # Route the in-sandbox `parse-doc <ext> <path>` to the vendored parser.
        translated = re.sub(
            r"(^|\s)parse-doc(\s)",
            rf"\g<1>{sys.executable} {_PARSE_DOC}\g<2>",
            translated,
        )

        host_cwd = Path(self._translate_paths(cwd))
        host_cwd.mkdir(parents=True, exist_ok=True)

        run_env = os.environ.copy()
        venv_bin = str(Path(sys.executable).parent)
        run_env["PATH"] = venv_bin + os.pathsep + run_env.get("PATH", "")
        run_env.update(
            {
                "DOCUMENTS_DIR": str(self.documents_dir),
                "OUTPUT_DIR": str(self.output_dir),
                "WORKSPACE_DIR": str(self.workspace_dir),
            }
        )
        run_env.update(self.extra_env)
        if env:
            run_env.update(env)

        try:
            result = subprocess.run(
                ["bash", "-lc", translated],
                cwd=str(host_cwd),
                env=run_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            return ExecResult(
                stdout=result.stdout,
                stderr=result.stderr,
                returncode=result.returncode,
                timed_out=False,
            )
        except subprocess.TimeoutExpired as e:
            return ExecResult(
                stdout=e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or ""),
                stderr=e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or ""),
                returncode=None,
                timed_out=True,
            )
