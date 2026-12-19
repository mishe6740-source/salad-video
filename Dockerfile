# SaladCloud Wan 2.2 TI2V-5B video worker image.
# Base: official comfyui-api image (devel tag for video workloads).
# Models are NOT baked in; manifest.yaml downloads them at startup.
FROM ghcr.io/saladtechnologies/comfyui-api:comfy0.7.0-api1.16.1-torch2.8.0-cuda12.8-devel

# Salad Job Queue worker binary (x86_64 Linux only).
# The GitHub Actions workflow downloads the latest official release asset
# into the build context before building; do not pin a guessed version here.
COPY salad-http-job-queue-worker /usr/local/bin/salad-http-job-queue-worker
RUN chmod +x /usr/local/bin/salad-http-job-queue-worker

COPY manifest.yaml /manifest.yaml
ENV MANIFEST=/manifest.yaml
# Keep queue-worker logs at warn: info/debug would log full job inputs
# (which contain the source image as base64).
ENV SALAD_LOG_LEVEL=warn

COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
