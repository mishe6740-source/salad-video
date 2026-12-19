# -*- coding: utf-8 -*-
"""Create Salad Job Queue + Container Group (run once, manually).

NOT run during offline preparation: creating the container group with
autostart starts billing once an instance runs. Review the payload with
--dry-run first.

Env: SALAD_API_KEY, SALAD_ORG (create-ai6740), SALAD_PROJECT (default),
     SALAD_QUEUE (wan-video), SALAD_IMAGE (ghcr.io/<user>/salad-wan-video:latest),
     SALAD_GPU_CLASS_ID (RTX 4090 class id; look up via
       GET organizations/{org}/gpu-classes)
"""
import argparse
import json
import os
import sys

from salad_worker import salad_request

ORG = os.environ.get("SALAD_ORG", "create-ai6740")
PROJ = os.environ.get("SALAD_PROJECT", "default")
QUEUE = os.environ.get("SALAD_QUEUE", "wan-video")
BASE = f"organizations/{ORG}/projects/{PROJ}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--priority", default="lowest",
                    choices=["lowest", "low", "medium", "high"])
    ap.add_argument("--replicas", type=int, default=1)
    args = ap.parse_args()

    queue_body = {"name": QUEUE, "display_name": "Wan Video",
                  "description": "Wan 2.2 TI2V-5B I2V jobs"}
    group_body = {
        "name": "wan-video",
        "display_name": "Wan Video",
        "container": {
            "image": os.environ.get(
                "SALAD_IMAGE", "ghcr.io/OWNER/salad-wan-video:latest"),
            "resources": {
                "cpu": 4,
                "memory": 30 * 1024,  # MB
                "gpu_classes": [os.environ.get("SALAD_GPU_CLASS_ID",
                                               "<RTX4090_CLASS_ID>")],
                "storage_amount": 40 * 1024 ** 3,  # models 18GB + cache
            },
            "environment_variables": {"SALAD_LOG_LEVEL": "warn"},
        },
        "replicas": args.replicas,
        "priority": args.priority,
        "restart_policy": "always",
        "autostart_policy": True,
        # Queue connection can only be set at creation time.
        # Path /prompt = comfyui-api workflow endpoint (no custom TS).
        "queue_connection": {"queue_name": QUEUE, "path": "/prompt",
                             "port": 3000},
        # Worker waits for this probe before taking jobs; /ready turns
        # 200 only after manifest model download + warmup complete.
        "readiness_probe": {
            "http": {"path": "/ready", "port": 3000, "scheme": "http"},
            "initial_delay_seconds": 30,
            "period_seconds": 10,
            "timeout_seconds": 5,
            "success_threshold": 1,
            "failure_threshold": 30,
        },
        "startup_probe": {
            "http": {"path": "/health", "port": 3000, "scheme": "http"},
            "initial_delay_seconds": 10,
            "period_seconds": 10,
            "timeout_seconds": 5,
            "success_threshold": 1,
            "failure_threshold": 60,
        },
    }
    if args.dry_run:
        print("POST", f"{BASE}/queues")
        print(json.dumps(queue_body, indent=2))
        print("POST", f"{BASE}/containers")
        print(json.dumps(group_body, indent=2))
        return
    print(salad_request("POST", f"{BASE}/queues", queue_body))
    print(salad_request("POST", f"{BASE}/containers", group_body))


if __name__ == "__main__":
    sys.exit(main())
