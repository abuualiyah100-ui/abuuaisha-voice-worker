---
title: ABUUAISHA Voice Worker
emoji: 🎙️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# ABUUAISHA DIGITAL STUDIO speech worker (v6)

v6 adds AI design (`/write` tasks `design` and `rewrite`) and free photo search (`/images`, `/image`) from Openverse (openly licensed photos; most need credit to the creator, which the app shows).

v5 adds the **writing assistant** (`/write`): video scripts, adverts, captions with hashtags, ideas, titles and more, in Kiswahili, English or Arabic.

v4 adds **speech to text** (for subtitles, with word timings) and **translation** for Kiswahili, English and Arabic. Text to speech works exactly as before.

Free voices on a free Hugging Face CPU Space, no account or API key:

- **Microsoft neural voices** (via the `edge-tts` package): Kiswahili Tanzania (Daudi ♂, Rehema ♀), Kiswahili Kenya (Rafiki ♂, Zuri ♀), English Tanzania/Kenya/US/UK, and many Arabic voices. The list is read live from Microsoft at startup, so only voices that really exist are offered. This is the free service behind Microsoft Edge’s “Read aloud”, not an official paid API: it could change, and you should check Microsoft’s terms before selling audio made with it.
- **Open-source Piper voices** (run on the Space’s own CPU, a backup if the Microsoft service is unavailable).

## Deploy free on Render (recommended)
1. Put these 4 files in a public GitHub repository.
2. render.com › New › Web Service › pick the repository. Render detects the Dockerfile.
3. Instance type: **Free**. Environment variables:
   - `PUBLIC_MODE` = `1`
   - `ALLOWED_ORIGINS` = your website address, e.g. `https://abuuaisha-studio.netlify.app`
   - `ENABLE_PIPER` = `0` (Microsoft voices only; best for the free 0.1 CPU)
   - `ALLOWED_ORIGINS` must also list your Digital Studio address, e.g. `https://abuuaisha-studio.netlify.app,https://digital-studio.netlify.app` (comma separated)
   - `WHISPER_MODEL` = `base` (fits the free 512 MB; `small` understands Kiswahili far better but needs a paid instance with about 1 GB)
4. Deploy. Your address will be `https://<name>.onrender.com`.

Free Render services sleep after 15 minutes without visitors and take about a minute to wake.
(Hugging Face now requires a paid plan for Docker Spaces.)

## Endpoints (all need `Authorization: Bearer <WORKER_TOKEN>`)
- `GET /health` → `{"status":"ready"}` once at least one voice loaded
- `GET /capabilities` → voices that actually loaded
- `POST /synthesize` `{text, voice_id, speed, volume, paragraph_pause, sentence_pause, stability}` → `audio/wav`
  (`stability` 0–1 maps to Piper's noise settings: lower = more expressive, higher = steadier)
  (`[pause 2s]` / `[pumzika 2s]` tags inside the text become real silence, up to 5 s)

- `POST /transcribe` (multipart form: `file`, `language` = auto/sw/en/ar) → `{language, duration, segments:[{start, end, text, words}]}`
- `POST /translate` `{texts:[...], source:"auto", target:"sw"|"en"|"ar"}` → `{texts:[...]}`
- `/capabilities` now also says `stt`, `stt_model`, `stt_max_seconds` and `translate`

New settings (all optional): `ENABLE_STT` (1), `WHISPER_MODEL` (base), `STT_MAX_SECONDS` (900), `PUBLIC_STT_MAX_SECONDS` (300), `PUBLIC_DAILY_STT_SECONDS` (1200), `ENABLE_TRANSLATE` (1), `TRANSLATE_MAX_CHARS` (20000).

## Writing assistant (v5)
Add **one** free key in Render → Environment (keep it there, never in the website):
- `GEMINI_API_KEY` — from aistudio.google.com (Get API key). Free tier, rate-limited.
- or `GROQ_API_KEY` — from console.groq.com (API Keys). Free tier, rate-limited.
Optional: `GEMINI_MODEL` / `GROQ_MODEL` to force a model; left empty, the server picks a current model itself, so retired model names don't break it.
- `POST /write` `{task, prompt, lang, tone, length, platform}` → `{text}`; tasks: script, ad, ideas, voiceover, social, hashtags, titles, improve, music, edit, poster.
- `/capabilities` now says `write: true` when a key is set.
Free tiers can change their limits; check each provider's terms before charging customers for text made with them.

## Speech to text and translation: honest notes
- Whisper runs on the server's own CPU. On Render's free 0.1 CPU it is slow: expect several minutes for one minute of audio, and about a minute extra the first time while the model downloads. A paid instance (or more CPU) makes it much faster.
- The `base` model is good for English and Arabic and only fair for Kiswahili; always read the subtitles through before publishing. `small` is clearly better for Kiswahili.
- Translation uses the free Google Translate web service through `deep-translator`. Like edge-tts it is unofficial and could change; check Google's terms before selling translations made with it.

## Free-tier facts
- A free Space sleeps after a period without traffic; the first request after that takes a minute or two while it wakes and reloads voices.
- CPU only: roughly a few seconds of processing per paragraph. Fine for normal scripts, slow for whole books.

## Voices and honest quality notes
| Voice | Language | Gender | Note |
|---|---|---|---|
| Lanfrica | Kiswahili | not stated | Only free open Kiswahili Piper voice. Congolese Kiswahili dataset. |
| Kareem | Arabic | male | Best with harakat. |
| Ryan, Joe | English (US) | male | |
| Amy | English (US) | female | |
| Lessac | English (US) | not stated | Sources disagree, so no label. |
| Alan | English (UK) | male | |
| Northern | English (Northern England) | male | |
| Alba | English (Scotland) | female | |
| Jenny | English (UK) | female | |

There is currently **no free, open male Kiswahili voice** in Piper. Voices that fail to download are left out automatically.

Voices are MIT-licensed models from `rhasspy/piper-voices`; check each voice's model card for its dataset licence before commercial use.

## Digital Studio accounts (v7)

Set `FIREBASE_PROJECT_ID` on Render (Environment) to your Firebase project id (for example `digital-studio-ab12c`).
Then visitors from `FIREBASE_ORIGINS` (default `https://digital-studio1.netlify.app`) must be signed in to Digital Studio to use the AI,
and each account gets the daily AI limit of its plan (read from Firestore `settings/plans`). Paying users and staff skip the
public character limits. Other sites in `ALLOWED_ORIGINS` (such as abuuaisha-digital.netlify.app) keep working as before.
No extra library or service-account key is needed: the worker checks each sign-in by asking Firestore with the user's own token.
