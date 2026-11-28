"""Authenticated Practical-RIFE 4.25 Lite video interpolation worker.

Checkpoint is mounted at RIFE_MODEL_DIR/flownet.pkl. A real CUDA GPU is required.
This synchronous first integration path is bounded and intentionally not a public
production queue; deploy only behind HTTPS and per-user rate/usage controls.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from threading import Lock

import cv2
import numpy as np
import torch
import httpx
import torch.nn.functional as F
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from practical_rife.IFNet_HDv3 import PracticalRIFE425

app = FastAPI(title="Enhance Error Practical-RIFE 4.25 Worker", version="0.3.0")
MODEL_DIR = Path(os.environ.get("RIFE_MODEL_DIR", "/models/rife"))
CHECKPOINT = MODEL_DIR / "flownet.pkl"
MAX_UPLOAD = 250 * 1024 * 1024
MAX_DURATION = 60.0
MAX_SOURCE_FRAMES = 1800
MAX_OUTPUT_FRAMES = 20000
MAX_SIDE = 1920
ALLOWED_MULTIPLIERS = {2, 4, 8, 32}
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY", "")
_model = None
_model_lock = Lock()
_gpu_lock = Lock()


def authorize_supabase_user(authorization, apikey):
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        raise HTTPException(503, "Supabase authentication is not configured on this GPU worker.")
    if apikey != SUPABASE_ANON_KEY or not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "A signed-in Supabase user session is required.")
    try:
        response = httpx.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={"apikey": SUPABASE_ANON_KEY, "Authorization": authorization},
            timeout=10.0,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Supabase authentication service is unavailable.") from exc
    if response.status_code != 200:
        raise HTTPException(401, "Supabase session is invalid or expired; sign in again.")


def run(command, timeout=300):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Video validation timed out.") from exc
    if result.returncode:
        raise HTTPException(422, (result.stderr or result.stdout or "Media command failed")[-2500:])
    return result.stdout


def probe(path):
    raw = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    data = json.loads(raw)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video:
        raise HTTPException(415, "Uploaded file has no video stream.")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    def rate(value):
        try:
            a, b = value.split("/")
            return float(a) / float(b)
        except (ValueError, ZeroDivisionError, AttributeError):
            return 0.0
    fps = rate(video.get("avg_frame_rate", "0/1"))
    nominal = rate(video.get("r_frame_rate", "0/1"))
    if nominal > 0 and fps > 0 and abs(nominal - fps) > 0.1:
        raise HTTPException(422, "Variable-frame-rate video is not supported by this initial worker.")
    if duration <= 0 or duration > MAX_DURATION:
        raise HTTPException(413, "Video duration must be 1–60 seconds.")
    if fps <= 0 or fps > 60:
        raise HTTPException(422, "Source frame rate must be between 1 and 60 FPS.")
    width, height = int(video["width"]), int(video["height"])
    if max(width, height) > MAX_SIDE:
        raise HTTPException(413, f"Longest video side must be {MAX_SIDE} pixels or less.")
    return width, height, fps, duration


def load_model():
    global _model
    with _model_lock:
        if _model is not None:
            return _model
        if not torch.cuda.is_available():
            raise HTTPException(503, "CUDA GPU is unavailable; this RIFE worker requires NVIDIA CUDA.")
        if not CHECKPOINT.is_file():
            raise HTTPException(503, "Practical-RIFE 4.25 checkpoint is missing from RIFE_MODEL_DIR/flownet.pkl.")
        try:
            _model = PracticalRIFE425(CHECKPOINT)
            return _model
        except Exception as exc:
            raise HTTPException(503, f"Practical-RIFE 4.25 checkpoint/model load failed: {exc}") from exc


def frame_to_tensor(frame):
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    tensor = torch.from_numpy(np.ascontiguousarray(rgb)).permute(2, 0, 1).float().unsqueeze(0).cuda() / 255.0
    height, width = tensor.shape[-2:]
    pad_h = (128 - height % 128) % 128
    pad_w = (128 - width % 128) % 128
    if pad_h or pad_w:
        tensor = F.pad(tensor, (0, pad_w, 0, pad_h))
    return tensor, height, width


def tensor_to_frame(tensor, height, width):
    image = tensor[:, :, :height, :width][0].clamp(0, 1).mul(255).byte()
    rgb = image.permute(1, 2, 0).cpu().numpy()
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def process_video(source, output, multiplier, width, height, fps):
    model = load_model()
    capture = cv2.VideoCapture(str(source))
    if not capture.isOpened():
        raise HTTPException(415, "Video decoder could not open this file.")
    first_ok, first_frame = capture.read()
    if not first_ok:
        capture.release()
        raise HTTPException(415, "Video contains no decodable frames.")

    output_fps = fps * multiplier
    command = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}",
        "-r", f"{output_fps:.8f}", "-i", "pipe:0",
        "-i", str(source), "-map", "0:v:0", "-map", "1:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-movflags", "+faststart", str(output)
    ]
    encoder = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    processed_pairs = 0
    decoded_frames = 1
    last_frame = first_frame
    try:
        encoder.stdin.write(first_frame.tobytes())
        previous_tensor, frame_h, frame_w = frame_to_tensor(first_frame)
        while True:
            ok, next_frame = capture.read()
            if not ok:
                break
            decoded_frames += 1
            if decoded_frames > MAX_SOURCE_FRAMES:
                raise HTTPException(413, "Decoded frame count exceeds the worker limit.")
            if next_frame.shape[1] != width or next_frame.shape[0] != height:
                raise HTTPException(422, "Variable frame dimensions are not supported.")
            next_tensor, _, _ = frame_to_tensor(next_frame)
            for step in range(1, multiplier):
                midpoint = model.inference(previous_tensor, next_tensor, step / multiplier)
                generated = tensor_to_frame(midpoint, frame_h, frame_w)
                encoder.stdin.write(generated.tobytes())
            encoder.stdin.write(next_frame.tobytes())
            previous_tensor = next_tensor
            last_frame = next_frame
            processed_pairs += 1
        if processed_pairs < 1:
            raise HTTPException(422, "At least two video frames are required.")
        # The repeated final frame makes output frame count exactly N * multiplier,
        # keeping the encoded duration aligned with the source duration.
        for _ in range(multiplier - 1):
            encoder.stdin.write(last_frame.tobytes())
        encoder.stdin.close()
        capture.release()
        try:
            return_code = encoder.wait(timeout=1800)
        except subprocess.TimeoutExpired as exc:
            encoder.kill()
            raise HTTPException(504, "RIFE video encoding exceeded the time limit.") from exc
        if return_code != 0:
            error = encoder.stderr.read().decode("utf-8", "replace")[-2500:]
            raise HTTPException(422, "FFmpeg output encoding failed: " + error)
        if not output.is_file() or output.stat().st_size == 0:
            raise HTTPException(500, "RIFE did not produce an output video.")
        return processed_pairs, decoded_frames
    except Exception:
        try:
            if encoder.stdin and not encoder.stdin.closed:
                encoder.stdin.close()
        except Exception:
            pass
        if encoder.poll() is None:
            encoder.kill()
            encoder.wait()
        capture.release()
        raise


@app.get("/health")
def health():
    cuda = torch.cuda.is_available()
    return {
        "service": "enhance-error-practical-rife",
        "version": "4.25-lite",
        "status": "ready" if cuda and CHECKPOINT.is_file() and SUPABASE_URL and SUPABASE_ANON_KEY else "not_ready",
        "cuda_available": cuda,
        "gpu_name": torch.cuda.get_device_name(0) if cuda else None,
        "checkpoint_present": CHECKPOINT.is_file(),
        "model_loaded": _model is not None,
        "supported_multipliers": sorted(ALLOWED_MULTIPLIERS),
    }


@app.post("/v1/video/rife/{multiplier}x")
async def interpolate_video(
    multiplier: int,
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
    apikey: str | None = Header(default=None),
):
    authorize_supabase_user(authorization, apikey)
    if multiplier not in ALLOWED_MULTIPLIERS:
        raise HTTPException(404, "Supported RIFE multipliers are 2x, 4x, 8x and 32x.")
    if not torch.cuda.is_available():
        raise HTTPException(503, "CUDA GPU is unavailable.")
    if not _gpu_lock.acquire(blocking=False):
        raise HTTPException(409, "GPU is busy processing another video. Please retry shortly.")
    suffix = Path(file.filename or "input.mp4").suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".avi", ".webm"}:
        _gpu_lock.release()
        raise HTTPException(415, "Supported input formats: MP4, MOV, MKV, AVI and WEBM.")
    root = Path(tempfile.mkdtemp(prefix="enhance-error-practical-rife-"))
    try:
        source = root / ("source" + suffix)
        total = 0
        with source.open("wb") as target:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD:
                    raise HTTPException(413, "Maximum upload size is 250 MB.")
                target.write(chunk)
        width, height, fps, duration = probe(source)
        # Bound generated work: 32x is limited to shorter source clips.
        estimated_source_frames = int(duration * fps) + 2
        if estimated_source_frames * multiplier > MAX_OUTPUT_FRAMES:
            raise HTTPException(413, f"{multiplier}x processing is limited to about {MAX_OUTPUT_FRAMES // multiplier} source frames.")
        output = root / f"EnhanceError_RIFE_{multiplier}x.mp4"
        processed_pairs, decoded_frames = process_video(source, output, multiplier, width, height, fps)
        return FileResponse(
            str(output), media_type="video/mp4", filename=output.name,
            headers={
                "X-Source-FPS": f"{fps:.6f}",
                "X-Output-FPS": f"{fps * multiplier:.6f}",
                "X-Output-Frames": str(decoded_frames * multiplier),
                "X-RIFE-Version": "4.25-lite",
            },
            background=BackgroundTask(shutil.rmtree, str(root), ignore_errors=True),
        )
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    finally:
        _gpu_lock.release()
