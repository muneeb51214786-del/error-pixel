# Enhance Error — Practical-RIFE 4.25 Lite GPU worker

The RIFE video container now uses the Practical-RIFE 4.25 Lite inference architecture.
It does not use the previous ECCV2022 model loader. The source implementation is
kept under `practical_rife/`; the pretrained checkpoint is mounted separately
and is never committed to Git.

## Source and checkpoint

- Upstream project: https://github.com/hzwer/Practical-RIFE
- The upstream repository includes an MIT license; preserve its notice when
  redistributing covered source files.
- The `flownet.pkl` checkpoint is a separate artifact. Verify the exact
  checkpoint's distribution and commercial-use terms before release.
- Mount a checkpoint compatible with the supplied Practical-RIFE 4.25 Lite
  `IFNet_HDv3` architecture at `/models/rife/flownet.pkl`.

## Build

From the repository root:

```bash
docker build -f gpu-backend/Dockerfile.rife -t enhance-error-rife:0.3 ./gpu-backend
```

The image uses PyTorch 2.4.1 with CUDA 12.1 runtime libraries and headless
OpenCV. The host still needs a compatible NVIDIA driver and NVIDIA Container
Toolkit.

## Run on an NVIDIA GPU host

```bash
docker run --rm --gpus all \
  -p 127.0.0.1:8081:8081 \
  -e RIFE_MODEL_DIR=/models/rife \
  -e SUPABASE_URL=https://YOUR_PROJECT_REF.supabase.co \
  -e SUPABASE_ANON_KEY=YOUR_SUPABASE_ANON_OR_PUBLISHABLE_KEY \
  -v /absolute/path/to/practical-rife-weights:/models/rife:ro \
  enhance-error-rife:0.3
```

Keep the raw worker bound to localhost. Put a trusted HTTPS reverse proxy in
front of it before allowing mobile clients to connect. Never put a service-role
key or private server token in the APK.

## API

- `GET /health` reports CUDA availability, checkpoint presence, and supported
  multipliers.
- `POST /v1/video/rife/2x`
- `POST /v1/video/rife/4x`
- `POST /v1/video/rife/8x`
- `POST /v1/video/rife/32x`

Each POST accepts multipart field `file` and requires:
- `apikey: <SUPABASE_ANON_KEY>`
- `Authorization: Bearer <SUPABASE_USER_ACCESS_TOKEN>`

The worker validates the access token against Supabase Auth
`/auth/v1/user`. It does not trust a client-supplied user ID. Only one GPU job
runs at a time; concurrent requests receive HTTP 409.

## Initial processing limits

- MP4, MOV, MKV, AVI, and WEBM inputs.
- Maximum upload: 250 MB.
- Maximum duration: 60 seconds.
- Maximum source frame count: 1,800.
- Maximum longest side: 1,920 pixels.
- Constant-frame-rate sources only; source FPS must be 1–60.
- Multipliers: 2x, 4x, 8x, and 32x.
- Maximum estimated output frames: 20,000, so higher multipliers accept shorter
  clips. The API reports the actual output FPS in response headers.
- Output: H.264 MP4 with source audio re-encoded to AAC when present.

This is a bounded synchronous integration path. It is not a permanent GPU
service and it does not yet provide queued jobs, progress polling, cancellation,
durable storage, per-user quotas, or autoscaling. Long jobs may exceed client,
proxy, or hosting timeouts.

## Android integration status

The Android native module and app routing still need to pass the selected
multiplier through to these endpoints. Do not advertise 4x/8x/32x as working in
the APK until the Kotlin module, JavaScript flow, authenticated upload, audio
sync, Gallery save, and a physical Android + NVIDIA GPU end-to-end test pass.

## Deployment verification checklist

1. Confirm `GET /health` reports `ready`, CUDA available, and checkpoint present.
2. Test each multiplier on a short CFR sample and inspect output with ffprobe.
3. Verify output frame count/FPS, H.264 decode, audio presence and A/V sync.
4. Test authenticated upload, expired-session rejection, and concurrent-job rejection.
5. Test the HTTPS proxy and Android Gallery save on a physical device.
6. Only then prepare a release APK.

Do not expose a public endpoint or claim a production deployment until these
checks are completed.


## Colab validation (short local test)

The repository includes `validate_rife_425.py` for testing the exact worker/model
code on a temporary Colab GPU without Supabase credentials or a public API.
Clone the `enhance-error` branch, point the script at the compatible
`flownet.pkl` checkpoint and a local sample video, and run a short test:

```bash
python gpu-backend/validate_rife_425.py \
  --input /content/VID_20261121205400987.mp4 \
  --checkpoint /content/Practical-RIFE/train_log/flownet.pkl \
  --seconds 1 --multipliers 2,4,8,32
```

This validates checkpoint loading, CUDA inference, H.264 output, frame count,
output FPS, and audio presence for the requested short clips. It does not
replace authenticated API, Docker-host, or physical Android end-to-end tests.
