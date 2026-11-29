# Optional frame-interpolation adapter contract

The Android upload/download flow routes to RIFE, Google FILM, DAIN, CAIN, and FLAVR. RIFE retains 2x/4x/8x/32x endpoints. FILM, DAIN, CAIN, and FLAVR use the initial 2x adapter contract.

## Expo preview environment variables

Configure these as Expo environment variables for the preview build:

- `EXPO_PUBLIC_RIFE_WORKER_URL`
- `EXPO_PUBLIC_FILM_WORKER_URL`
- `EXPO_PUBLIC_DAIN_WORKER_URL`
- `EXPO_PUBLIC_CAIN_WORKER_URL`
- `EXPO_PUBLIC_FLAVR_WORKER_URL`
- `EXPO_PUBLIC_SUPABASE_URL`
- `EXPO_PUBLIC_SUPABASE_ANON_KEY`

Each worker URL is an HTTPS base URL without the endpoint path. The app appends:

- RIFE: `/v1/video/rife/{2|4|8|32}x`
- FILM: `/v1/video/film/2x`
- DAIN: `/v1/video/dain/2x`
- CAIN: `/v1/video/cain/2x`
- FLAVR: `/v1/video/flavr/2x`

## Required worker contract

Each adapter accepts multipart upload field `file`, plus `apikey` and `Authorization: Bearer <Supabase user access token>` headers. It must validate the user token against Supabase Auth, run the named model using its verified compatible checkpoint, preserve source audio, and return a real H.264 MP4 with measured output FPS in the response-header contract used by the native Android module. It must reject requests with a clear 503 when its model/runtime is absent; never return a renamed source file or fake interpolated result.

## Deployment status

- RIFE: worker source exists; NVIDIA GPU host and compatible Practical-RIFE 4.25 Lite checkpoint remain required.
- Google FILM: worker source exists; NVIDIA GPU host and official SavedModel remain required.
- DAIN, CAIN, FLAVR: Android routing is prepared, but separate authenticated full-video workers, compatible runtimes/checkpoints, and GPU deployment remain required. No model is bundled or claimed active.
- Combined AI: intentionally unavailable until a real orchestration/quality-selection worker exists. The app rejects this mode instead of silently substituting an engine.

Do not advertise an adapter as operational until its worker health check and physical Android end-to-end output/audio-sync test pass.
