from __future__ import annotations

import subprocess


class DockerProvider:
    """Interface to the local Docker daemon."""

    def is_running(self) -> bool:
        """Return True if Docker is responding."""
        result = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return result.returncode == 0

    def container_exists(self, name: str) -> bool:
        """Return True if a container exists."""
        result = subprocess.run(
            [
                "docker",
                "inspect",
                name,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return result.returncode == 0

    def exec(self, container: str, *command: str) -> str:
        """Execute a command inside a container."""
        result = subprocess.run(
            [
                "docker",
                "exec",
                container,
                *command,
            ],
            capture_output=True,
            text=True,
            check=True,
        )

        return result.stdout
