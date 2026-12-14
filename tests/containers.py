"""Small stdlib-only helpers for opt-in container integration tests."""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import Mapping, Sequence
from http.client import HTTPConnection


class RuntimeUnavailable(RuntimeError):
    pass


def _info_succeeds(runtime: str) -> bool:
    try:
        result = subprocess.run(
            [runtime, "info"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def select_runtime() -> str:
    configured = os.environ.get("MASKE_CONTAINER_RUNTIME")
    if configured:
        if _info_succeeds(configured):
            return configured
        raise RuntimeUnavailable(
            f"MASKE_CONTAINER_RUNTIME={configured!r} is unavailable or its info command failed"
        )

    for candidate in ("docker", "podman"):
        if shutil.which(candidate) and _info_succeeds(candidate):
            return candidate
    raise RuntimeUnavailable("neither 'docker info' nor 'podman info' succeeded")


def run(
    image: str,
    args: Sequence[str] = (),
    mounts: Sequence[tuple[str, str]] = (),
    env: Mapping[str, str] | None = None,
) -> str:
    """Start a named host-network container and return its generated name.

    No --rm: a container that exits during startup keeps its logs until stop() removes it.
    """
    runtime = select_runtime()
    name = f"maske-e2e-{secrets.token_hex(6)}"
    command = [
        runtime,
        "run",
        "-d",
        "--network",
        "host",
        "--name",
        name,
    ]
    for source, target in mounts:
        command.extend(["--mount", f"type=bind,src={os.path.abspath(source)},dst={target},readonly"])
    for key, value in (env or {}).items():
        command.extend(["-e", f"{key}={value}"])
    command.append(image)
    command.extend(args)
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"container start failed ({result.returncode}): {result.stderr.strip()}")
    return name


def wait_ready(host: str, port: int, path: str | None = None, timeout: float = 90) -> None:
    """Wait for a TCP listener and, optionally, an HTTP endpoint."""
    deadline = time.monotonic() + min(timeout, 90)
    last_error = "no connection attempted"
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                if path is None:
                    return
            connection = HTTPConnection(host, port, timeout=1)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                response.read()
                if response.status < 500:
                    return
                last_error = f"HTTP readiness check returned {response.status}"
            finally:
                connection.close()
        except (OSError, TimeoutError) as exc:
            last_error = str(exc)
        time.sleep(0.25)
    raise TimeoutError(f"container did not become ready at {host}:{port}: {last_error}")


def stop(name: str) -> None:
    runtime = select_runtime()
    result = subprocess.run(
        [runtime, "rm", "-f", name],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if result.returncode and not any(
        message in result.stderr.lower()
        for message in ("no such container", "no container with name", "not found")
    ):
        raise RuntimeError(f"container removal failed ({result.returncode}): {result.stderr.strip()}")


def logs(name: str) -> str:
    runtime = select_runtime()
    result = subprocess.run(
        [runtime, "logs", name],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    output = result.stdout + result.stderr
    if result.returncode:
        output += f"\n(container logs exited {result.returncode})"
    return output


def free_port() -> int:
    """Return a currently unused loopback TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]
