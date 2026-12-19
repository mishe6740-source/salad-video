# -*- coding: utf-8 -*-
"""PC-side worker: SALAD_動画生成 ledger -> SaladCloud Job Queue -> mp4.

Flow per row (承認 + 未処理 + SaladジョブID empty only):
  read ledger -> embed source image (base64 data URI) into Wan I2V
  workflow -> POST job to Salad Job Queue -> write job id to column Z
  immediately (double-submit guard) -> poll -> save mp4 to output
  folder -> mark 完了 (or 要確認 on any failure; never auto-resend).

The worker never inspects image/video content; filenames and sizes only.

Env:
  SALAD_API_KEY   SaladCloud API key (required unless --dry-run)
  SALAD_ORG       default create-ai6740
  SALAD_PROJECT   default default
  SALAD_QUEUE     default wan-video
  SHEETS_CREDENTIALS  path to service_account.json (preferred) or
                      OAuth token.json for Google Sheets access

Usage:
  python salad_worker.py --dry-run     # list target rows, no writes
  python salad_worker.py               # submit + poll + save
  python salad_worker.py --poll-only   # resume polling rows with job ids
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SPREADSHEET_ID = "1M9J1qa_Qv_XkfyLwf43c-493rpVbdr3r6Y8O_PNKONc"
TAB = "動画生成"
INPUT_DIR = Path(r"C:\ComfyUI_windows_portable_nvidia_cu126\ComfyUI_windows_portable\ComfyUI\output\動画生成イラスト")
OUTPUT_DIR = INPUT_DIR / "出力動画"
TEMPLATE = Path(__file__).parent / "workflows" / "wan_i2v_template.json"
API_BASE = "https://api.salad.com/api/public"
MAX_SOURCE_BYTES = 10 * 1024 * 1024
POLL_INTERVAL_SEC = 30
JOB_TIMEOUT_SEC = 3600

# Column indices (0-based) in A..AB
COL = {"id": 0, "combined": 13, "negative": 14, "source": 15, "width": 16,
       "height": 17, "seconds": 18, "fps": 19, "seed": 20, "status": 21,
       "approval": 22, "output": 23, "error": 24, "job_id": 25}


def log(msg):
    print(time.strftime("[%H:%M:%S]"), msg, flush=True)


# ---------- Google Sheets ----------
def sheets_service():
    from google.oauth2 import service_account
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    cred_path = os.environ.get("SHEETS_CREDENTIALS", "")
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    if cred_path and "service_account" in Path(cred_path).name:
        creds = service_account.Credentials.from_service_account_file(
            cred_path, scopes=scopes)
    elif cred_path:
        creds = Credentials.from_authorized_user_file(cred_path, scopes)
    else:
        raise RuntimeError("SHEETS_CREDENTIALS env var is not set")
    return build("sheets", "v4", credentials=creds)


def read_rows(svc):
    resp = svc.spreadsheets().values().get(
        spreadsheetId=SPREADSHEET_ID, range=f"{TAB}!A3:AB1000",
        valueRenderOption="UNFORMATTED_VALUE").execute()
    rows = []
    for i, vals in enumerate(resp.get("values", [])):
        vals = list(vals) + [""] * (28 - len(vals))
        if not str(vals[COL["id"]]).strip():
            continue
        rows.append({"row": i + 3, "vals": vals})
    return rows


def update_cells(svc, row, updates: dict):
    """updates: {column_letter: value}"""
    data = [{"range": f"{TAB}!{col}{row}", "values": [[v]]}
            for col, v in updates.items()]
    svc.spreadsheets().values().batchUpdate(
        spreadsheetId=SPREADSHEET_ID,
        body={"valueInputOption": "RAW", "data": data}).execute()


# ---------- Salad API ----------
def salad_request(method, path, body=None):
    key = os.environ.get("SALAD_API_KEY", "")
    if not key:
        raise RuntimeError("SALAD_API_KEY env var is not set")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{API_BASE}/{path}", data=data,
                                 method=method)
    req.add_header("Salad-Api-Key", key)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"Salad API {method} {path} -> HTTP {e.code}: "
            f"{e.read().decode(errors='replace')[:500]}")


def queue_path(suffix=""):
    org = os.environ.get("SALAD_ORG", "create-ai6740")
    proj = os.environ.get("SALAD_PROJECT", "default")
    queue = os.environ.get("SALAD_QUEUE", "wan-video")
    return f"organizations/{org}/projects/{proj}/queues/{queue}{suffix}"


# ---------- Workflow ----------
def frame_count(seconds, fps):
    return 4 * math.ceil(seconds * fps / 4) + 1


def build_workflow(vals):
    width, height = int(vals[COL["width"]]), int(vals[COL["height"]])
    seconds, fps = float(vals[COL["seconds"]]), float(vals[COL["fps"]])
    src = INPUT_DIR / str(vals[COL["source"]])
    if not src.is_file():
        raise RuntimeError(f"source image not found: {src.name}")
    data = src.read_bytes()
    if not data or len(data) > MAX_SOURCE_BYTES:
        raise RuntimeError(f"source image size invalid: {len(data)} bytes")
    mime = mimetypes.guess_type(src.name)[0] or "image/png"
    data_uri = f"data:{mime};base64," + base64.b64encode(data).decode()
    text = TEMPLATE.read_text(encoding="utf-8")
    repl = {
        "{{PROMPT}}": json.dumps(str(vals[COL["combined"]]),
                                 ensure_ascii=False)[1:-1],
        "{{NEGATIVE}}": json.dumps(str(vals[COL["negative"]]),
                                   ensure_ascii=False)[1:-1],
        "{{WIDTH}}": str(width), "{{HEIGHT}}": str(height),
        "{{FRAMES}}": str(frame_count(seconds, fps)),
        "{{FPS}}": str(fps), "{{SEED}}": str(int(vals[COL["seed"]])),
        "{{VIDEO_ID}}": str(vals[COL["id"]]),
        "{{SOURCE_IMAGE_DATA_URI}}": data_uri,
    }
    for k, v in repl.items():
        text = text.replace(f'"{k}"', v) if k in (
            "{{WIDTH}}", "{{HEIGHT}}", "{{FRAMES}}", "{{FPS}}",
            "{{SEED}}") else text.replace(k, v)
    workflow = json.loads(text)
    workflow.pop("_comment", None)
    return workflow


def extract_video(job_output):
    """Return mp4 bytes from comfyui-api output (base64 or URL)."""
    images = (job_output or {}).get("images") or []
    for item in images:
        if not isinstance(item, str):
            continue
        if item.startswith("http://") or item.startswith("https://"):
            with urllib.request.urlopen(item, timeout=300) as r:
                return r.read()
        b64 = item.split(",", 1)[1] if item.startswith("data:") else item
        try:
            data = base64.b64decode(b64, validate=True)
        except Exception:
            continue
        if len(data) > 1024:
            return data
    raise RuntimeError("no video payload in job output "
                       f"(keys={list((job_output or {}).keys())})")


# ---------- Main ----------
def is_target(vals):
    return (str(vals[COL["approval"]]).strip() == "承認"
            and str(vals[COL["status"]]).strip() == "未処理"
            and not str(vals[COL["job_id"]]).strip())


def poll_job(svc, row, vals, job_id):
    video_id = str(vals[COL["id"]])
    deadline = time.time() + JOB_TIMEOUT_SEC
    while time.time() < deadline:
        job = salad_request("GET", queue_path(f"/jobs/{job_id}"))
        status = job.get("status")
        log(f"{video_id} job {job_id}: {status}")
        if status == "succeeded":
            data = extract_video(job.get("output"))
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            out_name = f"{video_id}.mp4"
            out_path = OUTPUT_DIR / out_name
            if out_path.exists():
                raise RuntimeError(f"output already exists: {out_name}")
            out_path.write_bytes(data)
            update_cells(svc, row, {"V": "完了", "X": out_name, "Y": ""})
            log(f"{video_id} done: {out_name} ({len(data)} bytes)")
            return True
        if status in ("failed", "cancelled"):
            update_cells(svc, row, {"V": "要確認",
                                    "Y": f"Salad job {status}"})
            return False
        time.sleep(POLL_INTERVAL_SEC)
    update_cells(svc, row, {"V": "要確認", "Y": "poll timeout"})
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--poll-only", action="store_true")
    args = ap.parse_args()

    svc = sheets_service()
    rows = read_rows(svc)
    targets = [r for r in rows if is_target(r["vals"])]
    log(f"rows={len(rows)} targets={len(targets)}")
    for r in targets:
        v = r["vals"]
        log(f"  row{r['row']} {v[COL['id']]} src={v[COL['source']]} "
            f"{v[COL['width']]}x{v[COL['height']]} {v[COL['seconds']]}s "
            f"@{v[COL['fps']]}fps seed={v[COL['seed']]}")
    if args.dry_run:
        log("dry-run: no writes, no Salad calls")
        return

    if not args.poll_only:
        for r in targets:
            v = r["vals"]
            try:
                workflow = build_workflow(v)
            except Exception as exc:
                update_cells(svc, r["row"],
                             {"V": "要確認", "Y": str(exc)[:300]})
                log(f"{v[COL['id']]} build failed: {exc}")
                continue
            job = salad_request("POST", queue_path("/jobs"), {
                "input": {"prompt": workflow},
                "metadata": {"video_id": str(v[COL["id"]])},
            })
            job_id = job["id"]
            # Record job id BEFORE polling: this is the double-submit guard.
            update_cells(svc, r["row"], {"Z": job_id, "V": "処理中"})
            r["vals"][COL["job_id"]] = job_id
            log(f"{v[COL['id']]} submitted: {job_id}")

    # Poll everything that has a job id and is not finished.
    for r in read_rows(svc):
        v = r["vals"]
        if str(v[COL["job_id"]]).strip() and \
                str(v[COL["status"]]).strip() in ("処理中", "未処理"):
            try:
                poll_job(svc, r["row"], v, str(v[COL["job_id"]]).strip())
            except Exception as exc:
                update_cells(svc, r["row"],
                             {"V": "要確認", "Y": str(exc)[:300]})
                log(f"{v[COL['id']]} poll failed: {exc}")


if __name__ == "__main__":
    sys.exit(main())
