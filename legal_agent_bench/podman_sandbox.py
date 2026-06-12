"""Podman sandbox that never auto-starts the machine.

LAB's ``Sandbox._ensure_daemon`` runs ``podman machine start`` whenever a
``podman info`` probe fails. Under concurrent sweeps that probe occasionally
fails transiently, and duplicate/concurrent ``podman machine start`` calls wedge
the macOS applehv VM into a stuck "Currently starting" state.

This subclass replaces the auto-start with a plain reachability check: the
caller is responsible for bringing the machine up once (see
``ensure_machine_running``) before launching parallel runs.
"""

from __future__ import annotations

import subprocess

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from sandbox.sandbox import PodmanError, Sandbox


class PrestartedSandbox(Sandbox):
    """Sandbox that verifies podman is reachable but never starts the machine."""

    def _ensure_daemon(self) -> None:
        info = subprocess.run(
            ["podman", "info"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if info.returncode != 0:
            raise PodmanError(
                "podman is not reachable. Start the machine once before running:\n"
                "  podman machine start\n"
                f"  underlying error: {info.stderr.strip() or 'no stderr'}"
            )


def ensure_machine_running(timeout_s: int = 180) -> None:
    """Bring the podman machine up once and block until ``podman info`` works.

    Safe to call before a parallel sweep. On macOS/Windows this starts the VM if
    needed; on Linux podman is daemonless so the info check just confirms it.
    """
    import sys
    import time

    if subprocess.run(["podman", "info"], capture_output=True, timeout=20).returncode == 0:
        return
    if sys.platform != "linux":
        subprocess.run(["podman", "machine", "start"], capture_output=True, text=True, timeout=timeout_s)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if subprocess.run(["podman", "info"], capture_output=True, timeout=20).returncode == 0:
            return
        time.sleep(5)
    raise PodmanError("podman machine did not become ready in time")
