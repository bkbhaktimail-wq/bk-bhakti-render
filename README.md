# BK Bhakti render pipeline

Free GitHub Actions + FFmpeg renderer for **BK Bhakti** (`Mayura · Videos`). It turns a `job.json` manifest into a Short or a long MP4, then uploads the video and a QC report as workflow artifacts.

Every render shows `bkbhakti.com` on screen by default. End cards do not add hashtags or tags.

## Output formats

| Format | Frame | Use | Encode |
| --- | --- | --- | --- |
| `short` | `1080x1920` (9:16), 30 fps | 2 AM Rasi, 5 AM Day-Special, 8 AM Lal Kitab, 2 PM Ritual, 5 PM Product Shorts | H.264 `yuv420p`, AAC 128k, `+faststart` |
| `long` | `1920x1080` (16:9), 30 fps | 8 PM daily long videos | H.264 `yuv420p`, AAC 192k, `+faststart` |

Long jobs can list several plates. The renderer applies a subtle Ken Burns zoom/pan on each plate and crossfades scenes so the finished video matches the audio duration.

Tamil overlay text uses **Noto Sans Tamil**, with **Lohit Tamil** as fallback. Leave `overlay_text` empty to keep a plate text-free.

## Manifest schema

Place manifests in `jobs/`. Paths may be relative to the repository root or to the manifest file.

```json
{
  "id": "sample-short",
  "format": "short",
  "series": "2am-rasi",
  "title": "Sample Short — 2 AM Rasi",
  "audio": "assets/sample/tone-3s.wav",
  "website_badge": true,
  "ken_burns": true,
  "overlay_position": "center",
  "crossfade_seconds": 0.5,
  "transition": "fade",
  "scenes": [
    {
      "image": "assets/sample/plate-short.png",
      "duration": 3.0,
      "overlay_text": "இன்றைய ராசி பலன்",
      "overlay_position": "center",
      "ken_burns": { "mode": "zoom-in", "zoom_end": 1.08 }
    }
  ],
  "output": "output/sample-short.mp4"
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `format` | yes | `short` or `long` |
| `scenes` | yes | One or more plates. Each scene needs `image`. |
| `audio` | recommended | Master clock. Scene timing is scaled to this duration. |
| `duration` | no | Used when there is no audio file. Silent AAC is muxed in. |
| `website_badge` | no | Defaults to `true` and draws `bkbhakti.com`. |
| `ken_burns` | no | `true`/`false`, or a motion object. Scene values override the job. |
| `overlay_text` | no | Job-level default. Empty or omitted skips the text overlay. |
| `crossfade_seconds` | no | Default `0.6` for multi-scene long jobs, `0.4` for multi-scene Shorts. |
| `transition` | no | FFmpeg `xfade` name. Default `fade`. |
| `output` | no | Defaults to `output/<id>.mp4`. |

Ken Burns `mode` values: `zoom-in`, `zoom-out`, `pan-left`, `pan-right`, `pan-up`, `pan-down`, `off`.

A sample Short is in [`jobs/sample-short.json`](jobs/sample-short.json). A two-plate long example is in [`jobs/sample-long.json`](jobs/sample-long.json).

## Local render

```bash
sudo apt-get update
sudo apt-get install -y ffmpeg fonts-noto-core fonts-lohit-taml python3-pil

python3 scripts/render_video.py jobs/sample-short.json
python3 scripts/render_video.py --smoke-test
```

`--smoke-test` builds a temporary plate and a 3-second tone, renders both `1080x1920` and `1920x1080`, then checks resolution, `h264` + `aac`, duration, and file size with `ffprobe`. Outputs land in `output/`, which is gitignored.

Each successful render writes `output/<name>.mp4` and `output/<name>.qc.json`.

## Trigger a GitHub Actions render

The workflow [`.github/workflows/render-video.yml`](.github/workflows/render-video.yml) runs on free `ubuntu-latest` runners.

1. Open **Actions → Render video → Run workflow**.
2. Choose `mode`:
   - `smoke-test` — render and QC both formats
   - `job` — render `job_path` (default `jobs/sample-short.json`)
3. Start the run.

Pushing a file under `jobs/**/*.json` also starts a render of the changed manifests. Pull requests that touch the renderer, workflow, or job files render every manifest in `jobs/`.

The workflow installs FFmpeg, Noto fonts, and Lohit Tamil, runs `scripts/render_video.py`, prints the `ffprobe` QC summary, and uploads artifacts.

## Retrieve artifacts

1. Open the finished **Render video** run.
2. Download `bk-bhakti-render-<run_id>` from the **Artifacts** section.
3. The archive contains the `.mp4` files and matching `.qc.json` reports.

Artifacts are kept for **14 days**.

## Animated scenes and website outro

Each scene accepts an image or a video field (also videoUrl). Both can be repository paths or public HTTPS URLs. If a video cannot be downloaded or rendered, the scene image is used as a fallback. Short video clips loop to fill their scene, and clip audio is muted so the narration remains unchanged.

Every still image receives alternating zoom and pan motion. All scenes include subtle golden sparkles, warm light, and crossfade transitions. Output is limited-range yuv420p.

Every video ends with a scrolling view of the real bkbhakti.com mobile homepage inside a phone frame, using assets/bkbhakti-mobile-home.png. Set showWebsiteOutro to false only when an outro is explicitly unwanted. The outro is six seconds on normal-length videos and shorter on very short test videos.

Each render also writes output/<name>-thumb.png. Lal Kitab thumbnails contain only the Tamil problem and லால் கிதாப் பரிகாரங்கள். Set thumbnail_problem to choose the problem text. The same PNG is included as base64 in output/<name>.thumbnail.qc.json, which the existing workflow uploads as an artifact.
