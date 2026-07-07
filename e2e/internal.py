"""Trigger bookings-ms's internal-only check-in endpoints (dispatch/purge).

These are the same endpoints the k8s CronJobs and the compose `checkin-cron`
sidecar call — intentionally never exposed through Traefik (see the BTR-15
design doc, "Endpoint protection"). The suite reaches them the same way those
real callers do: directly on the bookings-ms container, on the compose
network, never through `config.BASE_URL`.
"""

from __future__ import annotations

import os
import subprocess

_COMPOSE_FILE = "../brighter-compose/docker-compose.yml"

# Matches brighter-compose's `INTERNAL_CRON_SECRET:-dev-internal-cron-secret-change-me`
# default — read from the environment so a Makefile override still works.
_INTERNAL_CRON_SECRET = os.environ.get(
    "INTERNAL_CRON_SECRET", "dev-internal-cron-secret-change-me"
)


def trigger_checkin_job(job: str) -> subprocess.CompletedProcess[str]:
    """Run `POST /internal/checkin/{job}` inside the bookings-ms container."""
    return subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            _COMPOSE_FILE,
            "exec",
            "-T",
            "bookings-ms",
            "curl",
            "-fsS",
            "-X",
            "POST",
            f"http://localhost:8002/internal/checkin/{job}",
            "-H",
            f"Authorization: Bearer {_INTERNAL_CRON_SECRET}",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
