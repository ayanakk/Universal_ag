# Setup

How to get this project running on a fresh machine.

Video Translator takes a Malayalam video (from a local file upload or a video URL like YouTube, Instagram, Facebook, etc.), dubs it into English with each speaker's own voice preserved, and gives you back the video with the new audio.

All of the transcription, translation, and voice cloning happens in one ElevenLabs `dubbing_v2` job. Python with `yt-dlp` handles downloading from URLs, and `ffmpeg` handles trimming and the final merge.

**Quick version** — for someone who just wants the commands:

```bash
# Install Python 3.12, Node.js, and ffmpeg first (see Section 1)
git clone <repo-url> && cd video-translator

# 1. Install frontend dependencies
npm install

# 2. Set up Python virtual environment & backend dependencies
python3.12 -m venv venv     # name the version — bare `python3` is 3.9 on macOS
source venv/bin/activate    # On Windows: venv\Scripts\activate
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env        # Then put your ElevenLabs API key in .env

# 4. Start both server (FastAPI on :3001) and frontend (Vite on :5173)
npm run dev                 # Open http://localhost:5173
```

---

## 1. Prerequisites

You need the following installed on your system:

| Software | Minimum Version | Why it is needed |
| --- | --- | --- |
| **Python** | 3.12 (3.10+ works) | Runs the FastAPI backend, `yt-dlp`, and pipeline orchestrator. |
| **Node.js** | 18+ (tested on 20+) | Runs the React/Vite frontend dev server and bundler. |
| **npm** | 9+ (ships with Node) | Installs frontend dependencies. |
| **ffmpeg** (with **ffprobe**) | Recent build | Trims selected sections, muxes dubbed audio, and probes media metadata. |

### Python 3.12

Check your version:
```bash
python3.12 --version
```

macOS ships a system Python 3.9 as `python3`, and `yt-dlp` has already dropped
support for it. Build the venv with the versioned binary (`python3.12 -m venv`)
so it does not silently land on 3.9 — then `venv/bin/python -V` to confirm.

### Node.js & npm

Download from <https://nodejs.org> or use your OS package manager / `nvm`:
```bash
node -v
npm -v
```

### ffmpeg & ffprobe

| Platform | Installation Command |
| --- | --- |
| macOS | `brew install ffmpeg` |
| Debian / Ubuntu | `sudo apt update && sudo apt install ffmpeg` |
| Fedora | `sudo dnf install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |

Verify both binaries are on your system `PATH`:
```bash
ffmpeg -version
ffprobe -version
```

### ElevenLabs API Key

1. **Plan requirements**: Must support Dubbing (Creator tier or higher).
2. **Key permissions**: In the ElevenLabs dashboard, open your API key settings and enable **Dubbing** permissions (read and write).

---

## 2. Installation & Setup

### Step 1: Install Frontend Dependencies

```bash
npm install
```

This installs React, Vite, TypeScript, and related build tools into `node_modules/`.

### Step 2: Set Up Python Virtual Environment

```bash
python3.12 -m venv venv
source venv/bin/activate    # On Windows: venv\Scripts\activate
pip install -r requirements.txt
venv/bin/python -V          # expect: Python 3.12.x
```

#### Python Dependencies (`requirements.txt`)
- `fastapi` — Async web framework for backend endpoints
- `uvicorn[standard]` — ASGI web server
- `python-multipart` — Handling multipart file uploads
- `httpx` — Async HTTP client for ElevenLabs API calls
- `python-dotenv` — Loads `.env` file into environment
- `yt-dlp` — Downloads video/audio from YouTube, Instagram, Facebook, X, etc.
- `pydantic` — Data validation and models

### Step 3: Configure `.env`

Copy `.env.example` to `.env`:
```bash
cp .env.example .env
```

Edit `.env`:
```env
ELEVENLABS_API_KEY=sk_your_real_key_here
PORT=3001
```

*Note: `PORT=3001` is used by FastAPI and matched by Vite's development proxy in `client/vite.config.ts`.*

---

## 3. Running the Application

### Development Mode

Run both the Python FastAPI server and Vite frontend concurrently:

```bash
npm run dev
```

- **Backend (FastAPI)**: Running on `http://localhost:3001`
- **Frontend (React/Vite)**: Running on `http://localhost:5173` ← Open this URL in your browser

Alternatively, you can run either server or client independently:

```bash
# Server only (FastAPI via uvicorn)
npm run dev:server

# Client only (Vite dev server)
npm run dev:client
```

---

## 4. Verification & Testing

### Test Server Health

Check if the FastAPI backend is running:
```bash
curl http://localhost:3001/api/status/none
# Returns: {"error":"Job not found"}
```

### Check ElevenLabs Subscription Balance

You can run this quick Python one-liner to verify your key and check remaining quota:
```bash
python3 -c "import os, dotenv, httpx; dotenv.load_dotenv(); r=httpx.get('https://api.elevenlabs.io/v1/user/subscription', headers={'xi-api-key': os.getenv('ELEVENLABS_API_KEY')}).json(); print(r.get('tier'), f\"{r.get('character_count')}/{r.get('character_limit')}\")"
```

---

## 5. API Reference

| Endpoint | Method | Format | Description |
| --- | --- | --- | --- |
| `/api/convert` | `POST` | `multipart/form-data` | Upload video file. Form fields: `video`, `startTime`, `endTime`, `sourceLang`, `targetLang`. |
| `/api/convert-url` | `POST` | `application/json` | Download & dub from URL. JSON body: `{ "url": "...", "start_time": 0, "end_time": 60, "source_lang": "ml", "target_lang": "en" }`. |
| `/api/status/{job_id}` | `GET` | — | Poll status and progress of a job. |
| `/api/download/{job_id}` | `GET` | — | Download the dubbed video (`translated_video.mp4`). |

---

## 6. Output File Structure

Per-job outputs land in `output/<job_id>/`:

| File | Description |
| --- | --- |
| `translated_video.mp4` | Final dubbed video |
| `dubbed_audio.wav` | Lossless dubbed audio track from ElevenLabs |
| `transcript.srt` | English subtitle file |
| `transcript.json` | Subtitle segments with timestamps & speaker IDs |
| `trimmed_source.mp4` | Trimmed segment (if section selection was specified) |
| `url_source.mp4` | Downloaded source video (if URL mode was used) |

---

## Troubleshooting

- **`ffmpeg` command not found**: Ensure ffmpeg is installed and added to system `PATH`.
- **`401 missing permission dubbing_read`**: Ensure your ElevenLabs API key has **Dubbing** permissions enabled in key settings.
- **Port 3001 in use**: Stop any background process using port 3001 (`lsof -nP -iTCP:3001 -sTCP:LISTEN` on macOS/Linux).

## Projects

The app is project-oriented. A project has a name, description, default
settings (source/target languages, subtitles, output type, optional time range)
and **one video**. Everything is saved and survives restarts.

- Metadata and job state: SQLite at `data/app.db`.
- Video: `projects/<project_id>/source.<ext>`.
- Dubbing results: `projects/<project_id>/output/<job_id>/<lang>/…`.
- `data/` and `projects/` are gitignored; back them up to keep your work.
- Jobs still running when the server stops are marked failed on next start.

| Route | Purpose |
| --- | --- |
| `POST /api/projects` | Create a project. |
| `GET /api/projects`, `GET /api/projects/{id}` | List / read. |
| `PATCH /api/projects/{id}` | Edit details and settings. |
| `DELETE /api/projects/{id}` | Delete the project, its video and outputs. |
| `POST /api/projects/{id}/video` | Attach (or replace) the video. |
| `GET /api/projects/{id}/video` | Stream the saved video. |
| `POST /api/projects/{id}/convert` | Dub the saved video with the project's settings. |

Job routes (`/api/status`, `/api/download`, `/api/subtitles`, `/api/transcript`,
`/api/download-all`) are unchanged. The old `/api/convert` and
`/api/convert-url` still work and create a project automatically.

Run the tests with `venv/bin/python -m pytest tests`.

## Transcribe and language timeline

Under the video, **Transcribe** runs speech-to-text **locally** (faster-whisper,
no ElevenLabs credits). The speech is cut at pauses, each chunk's language is
detected, and the result is shown as a colour-coded timeline plus a scrollable
transcript (click a line or block to seek the video). Wrong language labels can
be changed per range. The result is saved with the project.

- `pip install -r requirements.txt` (adds `faster-whisper`). The first run
  downloads the model; set `WHISPER_MODEL` (`tiny`, `base`, `small` (default),
  `medium`). `small` needs about 2 GB RAM on CPU.
- **Engine** (above the transcript): **Whisper** runs here for free; pick a size
  `tiny` / `base` / `small` / `medium` (about 1 / 1 / 2 / 5 GB RAM; bigger is slower and
  better, and a size downloads the first time it is used). **ElevenLabs Scribe** sends the
  audio to ElevenLabs (`/v1/speech-to-text`, billed per hour of audio; the API key needs
  Speech-to-Text permission; model via `ELEVENLABS_STT_MODEL`, default `scribe_v1`). Scribe
  writes each language in its own script, so its segments are labelled from the script of
  their words and split where it changes (Arabic quotes inside Malayalam become their own
  ranges). Your choice is remembered in the browser and recorded with the transcript.
- **Confidence:** each transcribed line carries a 0 to 1 trust score (Whisper's token
  probability, capped low for repetitive output or text in a script the language is not
  written in; Scribe's word probabilities when sent). Lines under 0.5 are greyed and
  italic with an "unsure" tag, and the panel says how many.
- **Spoken in this video** (above the transcript): add the languages you expect
  (e.g. Malayalam + Arabic). Whisper then chooses only among those for each chunk,
  which stops it guessing Hindi or Sinhala. Leave it empty for any language.
  Saved with the project (`spoken_langs`).
- Each segment's label is Whisper's language report for its chunk. The text's
  writing system is not used to relabel it (a weak model prints the wrong script
  for languages it can't write); it only breaks a near tie between Whisper's top
  two languages, or labels imported transcripts that have no report. A chunk that
  switches language mid-way gets one label. Small models transcribe Malayalam
  poorly even when the language is right; use `medium`/`large-v3` for readable text.

| Route | Purpose |
| --- | --- |
| `POST /api/projects/{id}/transcribe` | Start transcription (background). |
| `GET /api/projects/{id}/analysis` | Status, segments and language ranges. |
| `PUT /api/projects/{id}/analysis/ranges` | Relabel a range. |
| `POST /api/projects/{id}/analysis/import` | Build the timeline from a dubbing `transcript.json`. |

Player shortcuts (when no text field is focused): `Space`/`K` play-pause, `←`/`→`
5 s, `J`/`L` 10 s, `<`/`>` speed, `M` mute, `F` fullscreen. On the language
timeline: click or drag to scrub, mouse wheel to step 2 s (1 s with Shift).

### Editing the timeline

If the detected language changes are slightly off, fix them by hand (saved with the
project, and what gets dubbed follows the edited ranges):

- **Drag** the white handle between two parts on the bar to move where the language changes
  (the player follows the handle).
- **Type** a new start time (`1:30` or `90`) in a part's time box; the part before it ends
  there. The first part always starts at 0.
- **Split** cuts the part under the video's current time in two (then change one half's
  language); **Merge** joins a part into its neighbour. Parts can't be shorter than 0.5 s.
- `PUT /api/projects/{id}/analysis/layout` takes the whole list `[{start, end, lang, selected}]`.

### Skipping silence, cost per part, and undo

- **Skip long silences** (on by default, remembered in the browser): inside the ticked parts,
  pauses longer than 1.5 s are not sent for dubbing, and 0.4 s is kept around the speech. The
  checkbox shows how much it saves. Speech is known from the transcript segments, so it works
  with or without text. Gaps are cut out of the uploaded clip and the dubbed pieces go back at
  their original times. Turn it off to send each part whole.
  `GET /api/projects/{id}/dub-plan?skip_silence=true` returns the pieces and seconds;
  `POST .../convert` takes `{"skip_silence": true}` (default false for API callers).
- **Cost per part:** every part and language shows its credits and dollars for the chosen
  dubbing model across all target languages (hover for how many).
- **Undo / Redo** (buttons, Ctrl+Z, Ctrl+Shift+Z): moves, splits, merges and language changes
  to the timeline, up to 50 steps. Ticking and the history reset when you transcribe again.

## Dubbing only some languages

After Transcribe, tick which languages (or individual ranges) to dub under the
timeline. Unticked parts keep their original audio and are **never sent to
ElevenLabs**, so they cost nothing. With everything ticked the whole video is
dubbed as before.

How it works: the ticked ranges are cut out and joined into one short clip,
which is dubbed; the dubbed audio is then placed back at each range's original
timestamps over the original audio (80 ms fades at the joins), and subtitle
times are mapped back to the original timeline. Range edges sit in the middle
of the pauses between segments, so cuts land in silence. If a time range
("Dub part of video") is also set, the ticked ranges are clipped to it.

## Adding, trimming and replacing the video

A project has one video. **Upload** a file or paste a **Link** (yt-dlp: YouTube
and most video sites, up to 500 MB). A link is looked up first: it shows the
title, total length and the resolutions on offer (with approximate sizes) so you can
pick one. Tick "Save only part of the video" and drag the two handles along the bar
(arrow keys nudge them; the total length is shown) to keep just that part; for an
upload the preview player follows the handle and "Start here" / "End here" take its
current time. After saving, **Trim video** (above the player) does the same on the
saved video, and **Replace video** swaps
it. Trimming deletes the cut parts from the project and clears the transcript and
the "Dub part of video" range, since both refer to the old timeline. These are
blocked while a dubbing job is running. "Dub part of video" is separate: it picks
a section of the saved video to dub without changing the saved file.

**Cancel** next to a running Transcribe stops it (the chunk being decoded
finishes first) and brings back the previous transcript, if there was one.

| Route | Purpose |
| --- | --- |
| `POST /api/projects/{id}/video` | Upload; optional form fields `start`, `end` (seconds). |
| `POST /api/projects/{id}/video/url` | `{url, start?, end?, height?}` download and save (`height` caps the resolution). |
| `POST /api/projects/{id}/video/url/info` | `{url}` title, duration and available `qualities`. |
| `POST /api/projects/{id}/video/trim` | `{start?, end?}` trim the saved video. |
| `POST /api/projects/{id}/transcribe/cancel` | Stop a running transcription. |


## Dubbing credit estimate

The spend preview and the approval dialog use the same rate: 13,500 credits per minute
per language (225 per second), the figure ElevenLabs lists for Dubbing v2, the model this
app uses. One observed run cost slightly less (about 202 per second), so the preview errs
high. Through the API ElevenLabs bills dollars per minute instead (v2 about $2.20), and
creating a dubbing project charges the first language up front. Constants:
`_CREDITS_PER_SEC_PER_LANG` in `server/services/pipeline.py` and `CREDITS_PER_MIN_PER_LANG`
in `client/src/ProjectWorkspace.tsx`; change both together.

## Project list

Each project card shows three steps: Video (added or not), Transcript (languages found
and engine, or running/failed) and Dub (done with its languages, running, waiting for
approval, failed or not started). The list refreshes when you come back to it.


## Dubbing model: v2 or v1 (and the test dub)

Pick the **Dubbing model** in a project's settings.

| | Model | API price per minute per language | Notes |
| --- | --- | --- | --- |
| v2 | `dubbing_v2` (default) | $2.20 (13,500 credits/min) | project API, voice cloning, one shared transcript for all languages |
| v1 | legacy `POST /v1/dubbing` | $0.50, or $0.33 with a watermark (3,000 / 2,000 credits/min) | one upload and charge **per language**, mono output |

The approval dialog and the spend preview use the chosen model's price. **v1 has not been
run against the real service from this repo.** Please check, on first use: that the
`/v1/dubbing` request is accepted (`target_lang`, `source_lang`, `watermark`, `num_speakers`),
the status values (`dubbing` / `dubbed` / `failed`), the download path
`GET /v1/dubbing/{id}/audio/{lang}` (an MP4 for a video upload; its audio is placed back on
the timeline), and the subtitle path `GET /v1/dubbing/{id}/transcript/{lang}?format_type=srt`
(best effort; a failure there only means no subtitles). A comment in `dubbing.py` records
that the legacy endpoint's transcription did not support Malayalam as a source; ElevenLabs'
current language table lists it, so it is unconfirmed either way.

**Test dub** (button under "Dub to ..."): dubs only the first 30 seconds of what would be
dubbed (the ticked ranges, or the video), into the first target language only, with the
chosen model. About $0.25 on v1 without a watermark, $1.10 on v2. Use it to hear a result
before paying for everything. `POST /api/projects/{id}/convert` with `{"sample_s": 30}`.

Suggested first check on the other machine: choose v1, no watermark, press Test dub on a
Malayalam clip, and compare against the same test dub on v2.

## Dubbing model: Translate + voice clone (the cheapest)

A third **Dubbing model**. Instead of sending the video to ElevenLabs Dubbing (billed per video minute),
the app does the steps itself and only pays for the words spoken:

1. Takes the transcript lines inside the ticked parts (the transcript must have **text**: use "Write the
   words" with ElevenLabs Scribe or Whisper medium; Whisper small is not good enough for Malayalam).
2. Translates each line with **Google Cloud Translation** (set `GOOGLE_TRANSLATE_API_KEY` in `.env`; about
   $20 per million characters, the first 500,000 a month are free).
3. Shows the approval box with the real character count and dollars.
4. Clones the speaker's voice once (ElevenLabs instant voice cloning, from up to ~2 minutes of the clearest
   speech anywhere in the video) and speaks every translated line with text-to-speech (`eleven_v3` for
   Malayalam, `eleven_multilingual_v2` otherwise, or Flash at half price where it supports the language).
5. Places each line at its original start time. A line longer than its slot is sped up (up to 1.35x),
   then allowed to run into the following pause; it is never cut. The original audio is silenced only
   inside the ticked parts (no background sound there, one voice for every speaker); unticked parts keep it.
6. Subtitles come free from the transcript and the translation. The cloned voice is deleted at the end
   (also when the job fails or is cancelled).

Cost: about $0.08 per 1,000 spoken characters ($0.04 on Flash), roughly $0.07 per minute of speech
(900 characters a minute) against $0.33-$0.50 (v1) or $2.20 (v2). The estimate before translating is a
guess; the approval box has the real number. A consent tick ("I have the right to clone this voice") is required.

**Not yet verified against the real services (needs keys and credits):**
- the cloning (`POST /v1/voices/add`) and speech (`POST /v1/text-to-speech/{voice}`) calls follow the docs but
  have only been run against mocks; check which ElevenLabs plan allows instant cloning, its sample limits,
  and that voices are deleted;
- Malayalam speech from `eleven_v3`, and how close the cross-language voice sounds to the speaker;
- timing: how natural the placement sounds with the 1.35x speed-up limit; Malayalam to English text is
  often longer, so check long lines overlapping the next one;
- Google Translate quality for Malayalam.

First check: **Test dub** (first 30 s, into the first language), compare with v1/v2 on the same 30 s.

## Steps and Export (every dubbing model)

Dubbing is saved on the project in steps, so you can go back without starting over:

1. **Translate** (voice clone method only, press "Translate to ..."): the ticked transcript lines are translated and
   shown on the **Dub timeline** under the player. Edit any line's text. Costs only the Google fraction of a cent.
   If the transcript or ticked parts change later, the timeline says so and "Translate" again re-translates only
   the changed lines (your edited texts are kept).
2. **Dub** (the "Dub N lines" button, or "Dub to ..." for v1/v2): asks for approval, then speaks the lines
   (voice clone method) or runs the ElevenLabs dub (v1/v2). Nothing is put into the video yet. A line you edit
   afterwards can be **regenerated alone**, paying only for its characters. The cloned voice is deleted after every run.
3. **Preview** the dub on the video above, then **Export** (video .mp4 or audio .mp3, with optional .srt/.vtt).
   Export spends no credits; it checks the file (audio present, same length as the video) before offering it.

A line that is still longer than its gap at the 1.35x speed limit is marked "too long": shorten its text and regenerate.
Old finished jobs can still be downloaded through the previous `/api/download/...` endpoints.
Not verified against the real services: same list as above (cloning, Malayalam v3 speech, timing).
