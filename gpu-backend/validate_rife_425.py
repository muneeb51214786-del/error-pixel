"""Colab validation for the Practical-RIFE 4.25 Lite worker.

Runs short, local GPU tests directly through the same worker/model code without
requiring Supabase credentials or a public server. Never uploads the sample.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def command(args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout)[-3000:])
    return result.stdout


def probe(path):
    data = json.loads(command([
        "ffprobe", "-v", "error", "-count_frames", "-show_streams",
        "-show_format", "-of", "json", str(path)
    ]))
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video:
        raise RuntimeError("No video stream in " + str(path))
    rate = video.get("avg_frame_rate", "0/1").split("/")
    fps = float(rate[0]) / float(rate[1])
    return data, video, fps


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="Local sample video path")
    parser.add_argument("--checkpoint", required=True, help="Compatible 4.25 Lite flownet.pkl")
    parser.add_argument("--seconds", type=float, default=1.0)
    parser.add_argument("--multipliers", default="2,4,8,32")
    args = parser.parse_args()

    source = Path(args.input).resolve()
    checkpoint = Path(args.checkpoint).resolve()
    if not source.is_file() or not checkpoint.is_file():
        raise SystemExit("Input video or checkpoint path does not exist.")
    if not 0.5 <= args.seconds <= 5:
        raise SystemExit("--seconds must be between 0.5 and 5 for a safe short test.")

    model_dir = Path(tempfile.mkdtemp(prefix="ee-rife425-weights-"))
    shutil.copy2(checkpoint, model_dir / "flownet.pkl")
    os.environ["RIFE_MODEL_DIR"] = str(model_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parent))

    import torch
    if not torch.cuda.is_available():
        raise SystemExit("CUDA GPU is not available in this Colab runtime.")
    print("GPU:", torch.cuda.get_device_name(0), flush=True)
    print("PyTorch:", torch.__version__, "CUDA:", torch.version.cuda, flush=True)

    import rife_425_worker as worker
    print("Loading Practical-RIFE 4.25 Lite checkpoint...", flush=True)
    worker.load_model()
    print("MODEL LOAD: SUCCESS", flush=True)

    multipliers = [int(x.strip()) for x in args.multipliers.split(",") if x.strip()]
    if not multipliers or any(x not in worker.ALLOWED_MULTIPLIERS for x in multipliers):
        raise SystemExit("Multipliers must be selected from 2,4,8,32.")

    temp_root = Path(tempfile.mkdtemp(prefix="ee-rife425-test-"))
    try:
        sample = temp_root / "sample_1s.mp4"
        command([
            "ffmpeg", "-y", "-v", "error", "-i", str(source), "-t", str(args.seconds),
            "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", str(sample)
        ])
        input_data, input_video, input_fps = probe(sample)
        width, height = int(input_video["width"]), int(input_video["height"])
        input_frames = int(input_video.get("nb_read_frames") or input_video.get("nb_frames") or 0)
        print(f"SAMPLE: {width}x{height} | {input_fps:.3f} FPS | {input_frames} frames", flush=True)
        if max(width, height) > worker.MAX_SIDE:
            raise SystemExit(f"Sample exceeds worker max side ({worker.MAX_SIDE}px).")
        if input_frames < 2:
            raise SystemExit("Trimmed sample has fewer than two decoded frames.")

        for multiplier in multipliers:
            if input_frames * multiplier > worker.MAX_OUTPUT_FRAMES:
                print(f"SKIP {multiplier}x: output frame safety limit", flush=True)
                continue
            output = temp_root / f"rife_425_{multiplier}x.mp4"
            print(f"START {multiplier}x...", flush=True)
            pairs, decoded = worker.process_video(sample, output, multiplier, width, height, input_fps)
            data, video, out_fps = probe(output)
            audio_present = any(s.get("codec_type") == "audio" for s in data.get("streams", []))
            out_frames = int(video.get("nb_read_frames") or video.get("nb_frames") or 0)
            expected_fps = input_fps * multiplier
            fps_ok = abs(out_fps - expected_fps) < 0.1
            frames_ok = out_frames == decoded * multiplier
            codec_ok = video.get("codec_name") == "h264"
            print({
                "multiplier": multiplier,
                "pairs_processed": pairs,
                "input_frames": decoded,
                "output_frames": out_frames,
                "expected_output_frames": decoded * multiplier,
                "output_fps": round(out_fps, 4),
                "expected_fps": round(expected_fps, 4),
                "resolution": f"{video['width']}x{video['height']}",
                "video_codec": video.get("codec_name"),
                "audio_present": audio_present,
                "output_mb": round(output.stat().st_size / (1024 * 1024), 2),
                "checks": {"fps": fps_ok, "frame_count": frames_ok, "h264": codec_ok},
            }, flush=True)
            if not (fps_ok and frames_ok and codec_ok):
                raise RuntimeError(f"{multiplier}x output verification failed.")
            print(f"RESULT {multiplier}x: SUCCESS", flush=True)
            del output
            torch.cuda.empty_cache()
        print("ALL REQUESTED RIFE 4.25 WORKER TESTS PASSED", flush=True)
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        shutil.rmtree(model_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
