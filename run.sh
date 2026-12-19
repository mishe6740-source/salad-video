#!/bin/sh
# Start comfyui-api (port 3000) and the Salad Job Queue worker.
# The container group's readiness probe (GET /ready on port 3000) makes
# the queue worker wait until comfyui-api (incl. manifest model download)
# is ready before it takes jobs. Without that probe, jobs taken early
# fail with connection refused and burn all 4 attempts in seconds.
set -e
./comfyui-api &
API_PID=$!
/usr/local/bin/salad-http-job-queue-worker &
WORKER_PID=$!
# Exit if either process dies so Salad restarts the instance.
wait -n $API_PID $WORKER_PID 2>/dev/null || wait $API_PID
exit 1
