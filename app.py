"""
ABUUAISHA DIGITAL STUDIO speech worker (v6).
New in v6: AI design ("design" and "rewrite" writing tasks) and free photo search (/images, /image) through Openverse.
New in v5: /write (scripts, captions, hashtags, ideas) through a free Gemini or Groq API key kept on this server.
New in v4: /transcribe (speech to text with timestamps, for subtitles) and /translate.
Two free engines, both returning WAV audio:
  * Microsoft neural voices through the `edge-tts` package (no account or key; needs internet).
    Includes Kiswahili (Tanzania: Daudi, Rehema; Kenya: Rafiki, Zuri), many Arabic and English voices.
    This uses the service behind Microsoft Edge's "Read aloud"; it isn't an official paid API and
    could change. Check Microsoft's terms before commercial use.
  * Open-source Piper voices (runs on this CPU; works even if the Microsoft service is unavailable).
Deploy as a Hugging Face Docker Space (free CPU tier). See README.md.

Two ways to call it:
  * Server mode (production): the Next.js app sends `Authorization: Bearer <WORKER_TOKEN>`.
  * Public test mode (PUBLIC_MODE=1): browsers on ALLOWED_ORIGINS may call it without a token,
    with a per-visitor daily character limit. Meant for testing; turn it off in production.
"""
import array
import json
import urllib.error
import urllib.request
import asyncio
import io
import subprocess
import logging
import os
import re
import secrets
import threading
import time
import wave
from collections import defaultdict
from typing import Optional

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from huggingface_hub import hf_hub_download

try:
    from huggingface_hub import file_exists
except ImportError:  # very old huggingface_hub: assume the files exist and let the first use decide
    def file_exists(repo, path):
        return True
from piper import PiperVoice, SynthesisConfig

try:
    import edge_tts
except ImportError:  # the worker still runs with Piper only
    edge_tts = None
from pydantic import BaseModel, Field

try:
    from faster_whisper import WhisperModel
except ImportError:  # the worker still runs without speech to text
    WhisperModel = None
try:
    from deep_translator import GoogleTranslator
except ImportError:
    GoogleTranslator = None

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("worker")

TOKEN = os.environ.get("WORKER_TOKEN", "")
MAX_CHARS = int(os.environ.get("MAX_CHARS", "5000"))
PUBLIC_MODE = os.environ.get("PUBLIC_MODE", "0") == "1"
PUBLIC_DAILY_CHARS = int(os.environ.get("PUBLIC_DAILY_CHARS", "8000"))
PUBLIC_MAX_CHARS = int(os.environ.get("PUBLIC_MAX_CHARS", "2000"))
FIREBASE_PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
OWNER_EMAIL = os.environ.get("OWNER_EMAIL", "salumabdulla100@gmail.com").strip().lower()
# Sites whose visitors must be signed in to Digital Studio (Firebase) to use the AI. Default: Digital Studio only.
FIREBASE_ORIGINS = [o.strip() for o in os.environ.get("FIREBASE_ORIGINS", "https://digital-studio1.netlify.app").split(",") if o.strip()]
ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
REPO = "rhasspy/piper-voices"
# Piper voices: "1" = offer them (checked at startup, downloaded the first time someone uses one),
# "0" = Microsoft voices only (best on very small free servers such as Render's 512 MB / 0.1 CPU).
ENABLE_PIPER = os.environ.get("ENABLE_PIPER", "1") == "1"
# Speech to text (subtitles). faster-whisper runs on this CPU; "base" fits Render's free 512 MB.
# "small" understands Kiswahili much better but needs about 1 GB of memory (a paid instance).
ENABLE_STT = os.environ.get("ENABLE_STT", "1") == "1"
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base")
STT_MAX_SECONDS = int(os.environ.get("STT_MAX_SECONDS", "900"))            # per file, trusted server
PUBLIC_STT_MAX_SECONDS = int(os.environ.get("PUBLIC_STT_MAX_SECONDS", "300"))  # per file, public test mode
PUBLIC_DAILY_STT_SECONDS = int(os.environ.get("PUBLIC_DAILY_STT_SECONDS", "1200"))
# Translation uses the free Google Translate web service through deep-translator (no key, unofficial).
ENABLE_TRANSLATE = os.environ.get("ENABLE_TRANSLATE", "1") == "1"
TRANSLATE_MAX_CHARS = int(os.environ.get("TRANSLATE_MAX_CHARS", "20000"))
# Writing assistant: set ONE of these keys in the server's environment (never in the website).
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "")        # empty = pick a current "flash" model automatically
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "")            # empty = llama-3.3-70b-versatile, or the best one listed
PIPER_KEEP = int(os.environ.get("PIPER_KEEP", "2"))   # how many Piper voices stay loaded in memory

# Gender is only filled in where public voice listings agree; otherwise it is None
# and the app shows "Not stated" rather than guessing.
CATALOG = {
    "piper:sw_CD-lanfrica-medium": {"path": "sw/sw_CD/lanfrica/medium/sw_CD-lanfrica-medium",
        "language": "sw", "locale": "sw-CD", "name": "Lanfrica", "accent": "Kiswahili (Congo)", "gender": None},
    "piper:ar_JO-kareem-medium": {"path": "ar/ar_JO/kareem/medium/ar_JO-kareem-medium",
        "language": "ar", "locale": "ar-JO", "name": "Kareem", "accent": "Arabic (Jordan)", "gender": "male"},
    "piper:en_US-ryan-medium": {"path": "en/en_US/ryan/medium/en_US-ryan-medium",
        "language": "en", "locale": "en-US", "name": "Ryan", "accent": "American English", "gender": "male"},
    "piper:en_US-joe-medium": {"path": "en/en_US/joe/medium/en_US-joe-medium",
        "language": "en", "locale": "en-US", "name": "Joe", "accent": "American English", "gender": "male"},
    "piper:en_US-amy-medium": {"path": "en/en_US/amy/medium/en_US-amy-medium",
        "language": "en", "locale": "en-US", "name": "Amy", "accent": "American English", "gender": "female"},
    "piper:en_US-lessac-medium": {"path": "en/en_US/lessac/medium/en_US-lessac-medium",
        "language": "en", "locale": "en-US", "name": "Lessac", "accent": "American English", "gender": None},
    "piper:en_GB-alan-medium": {"path": "en/en_GB/alan/medium/en_GB-alan-medium",
        "language": "en", "locale": "en-GB", "name": "Alan", "accent": "British English", "gender": "male"},
    "piper:en_GB-northern_english_male-medium": {"path": "en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium",
        "language": "en", "locale": "en-GB", "name": "Northern", "accent": "Northern English", "gender": "male"},
    "piper:en_GB-alba-medium": {"path": "en/en_GB/alba/medium/en_GB-alba-medium",
        "language": "en", "locale": "en-GB", "name": "Alba", "accent": "Scottish English", "gender": "female"},
    "piper:en_GB-jenny_dioco-medium": {"path": "en/en_GB/jenny_dioco/medium/en_GB-jenny_dioco-medium",
        "language": "en", "locale": "en-GB", "name": "Jenny", "accent": "British English", "gender": "female"},
}

voices: dict = {}
load_errors: dict = {}
loading_done = threading.Event()

# ---- Microsoft neural voices (edge-tts) -----------------------------------
EDGE_LOCALES = {
    "sw-TZ": "Kiswahili (Tanzania)", "sw-KE": "Kiswahili (Kenya)",
    "en-TZ": "English (Tanzania)", "en-KE": "English (Kenya)", "en-US": "American English", "en-GB": "British English",
    "ar-SA": "Arabic (Saudi Arabia)", "ar-EG": "Arabic (Egypt)", "ar-AE": "Arabic (UAE)", "ar-JO": "Arabic (Jordan)",
    "ar-OM": "Arabic (Oman)", "ar-MA": "Arabic (Morocco)", "ar-QA": "Arabic (Qatar)", "ar-KW": "Arabic (Kuwait)",
}
edge_voices: dict = {}   # id -> public info (with "short" = Microsoft voice name)


def edge_name(short: str) -> str:
    part = short.split("-", 2)[-1].replace("Neural", "")
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", part).strip()


def load_edge_voices() -> None:
    if edge_tts is None:
        load_errors["edge"] = "edge-tts not installed"
        return
    try:
        listed = asyncio.run(edge_tts.list_voices())
    except Exception as exc:
        load_errors["edge"] = str(exc)[:300]
        log.exception("could not list Microsoft voices")
        return
    for v in listed:
        loc = v.get("Locale", "")
        if loc not in EDGE_LOCALES:
            continue
        short = v["ShortName"]
        gender = str(v.get("Gender", "")).lower()
        edge_voices["edge:" + short] = {
            "name": edge_name(short), "language": loc[:2], "locale": loc, "accent": EDGE_LOCALES[loc],
            "gender": gender if gender in ("male", "female") else None, "engine": "edge", "short": short,
        }
    log.info("Microsoft voices available: %d", len(edge_voices))


piper_available: set = set()      # voices whose files exist upstream
_piper_lock = threading.Lock()


def check_piper_voices() -> None:
    for vid, meta in CATALOG.items():
        try:
            if file_exists(REPO, meta["path"] + ".onnx") and file_exists(REPO, meta["path"] + ".onnx.json"):
                piper_available.add(vid)
            else:
                load_errors[vid] = "model files not found"
        except Exception as exc:
            load_errors[vid] = str(exc)[:300]
            log.exception("could not check %s", vid)


def piper_voice(vid: str):
    """Downloads and loads a Piper voice on first use; keeps only the most recent few in memory."""
    with _piper_lock:
        if vid in voices:
            voices[vid] = voices.pop(vid)          # mark as most recently used
            return voices[vid]
        meta = CATALOG[vid]
        onnx = hf_hub_download(REPO, meta["path"] + ".onnx")
        cfg = hf_hub_download(REPO, meta["path"] + ".onnx.json")
        voices[vid] = PiperVoice.load(onnx, config_path=cfg)
        while len(voices) > PIPER_KEEP:
            voices.pop(next(iter(voices)))         # drop the least recently used
        log.info("loaded %s", vid)
        return voices[vid]


def load_voices() -> None:
    load_edge_voices()
    if ENABLE_PIPER:
        check_piper_voices()
    loading_done.set()


threading.Thread(target=load_voices, daemon=True).start()
app = FastAPI(title="Voice AI Studio worker", docs_url=None, redoc_url=None)
if ALLOWED_ORIGINS:
    app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["GET", "POST"],
                       allow_headers=["Authorization", "Content-Type", "X-Firebase-Auth"], expose_headers=["X-Duration", "X-Remaining"])

# ---- access control -------------------------------------------------------
_usage: dict = defaultdict(lambda: [0, ""])   # visitor -> [chars used, day]
_usage_lock = threading.Lock()


def has_token(authorization) -> bool:
    given = (authorization or "").removeprefix("Bearer ")
    return bool(TOKEN) and secrets.compare_digest(given, TOKEN)


def visitor(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown")


# ---- Digital Studio accounts (Firebase) -------------------------------------
# The browser sends its Firebase ID token in X-Firebase-Auth. The worker reads the user's own
# record from Firestore WITH that token: Firestore only answers if the token is genuine, so no
# extra library or service account is needed. Plan limits come from settings/plans (public).
DEFAULT_LIMITS = {"free": 20, "premium": 200, "pro": 1000, "business": 5000}
_fb_cache: dict = {}            # token -> (expires, user dict)
_fb_plans = {"t": 0.0, "limits": dict(DEFAULT_LIMITS)}
_fb_count: dict = defaultdict(lambda: [0, ""])   # uid -> [uses, day]
_fb_lock = threading.Lock()


def _jwt_claims(token: str) -> dict:
    import base64
    try:
        part = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        if data.get("aud") != FIREBASE_PROJECT_ID or data.get("exp", 0) < time.time():
            return {}
        return data
    except Exception:
        return {}


def _fs_value(v):
    if not isinstance(v, dict):
        return v
    for k in ("stringValue", "booleanValue"):
        if k in v:
            return v[k]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "mapValue" in v:
        return {k: _fs_value(x) for k, x in v["mapValue"].get("fields", {}).items()}
    if "arrayValue" in v:
        return [_fs_value(x) for x in v["arrayValue"].get("values", [])]
    return None


def _fs_get(path: str, token: str = ""):
    url = f"https://firestore.googleapis.com/v1/projects/{FIREBASE_PROJECT_ID}/databases/(default)/documents/{path}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return {k: _fs_value(v) for k, v in json.loads(r.read()).get("fields", {}).items()}


def _plan_limits() -> dict:
    if time.time() - _fb_plans["t"] > 600:
        _fb_plans["t"] = time.time()
        try:
            lst = _fs_get("settings/plans").get("list") or []
            lim = {p["id"]: int(p.get("limits", {}).get("aiPerDay", 20)) for p in lst if p.get("id")}
            if lim:
                _fb_plans["limits"] = lim
        except Exception as e:
            log.info("plans not loaded: %s", e)
    return _fb_plans["limits"]


def firebase_user(request: Request):
    token = request.headers.get("x-firebase-auth", "").strip()
    if not token or not FIREBASE_PROJECT_ID:
        return None
    hit = _fb_cache.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    claims = _jwt_claims(token)
    uid = str(claims.get("user_id") or claims.get("sub") or "")
    if not uid:
        return None
    try:
        doc = _fs_get(f"users/{uid}", token)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return None
        if e.code != 404:
            raise HTTPException(503, "account check failed, try again")
        doc = {}
    except Exception:
        raise HTTPException(503, "account check failed, try again")
    # The owner's account is free and unlimited as soon as it signs in. The token was checked by Firestore above.
    owner = str(claims.get("email", "")).lower() == OWNER_EMAIL
    user = {"uid": uid, "role": "owner" if owner else doc.get("role", "user"), "status": doc.get("status", "active"),
            "plan": doc.get("plan", "free"), "until": int(doc.get("planUntil") or 0)}
    if len(_fb_cache) > 5000:
        _fb_cache.clear()
    _fb_cache[token] = (time.time() + 300, user)
    return user


def charge_account(user: dict) -> bool:
    """Counts one AI use for a signed-in Digital Studio user. Returns True for paying users and staff."""
    if user["status"] == "suspended":
        raise HTTPException(403, "account suspended")
    staff = user["role"] in ("owner", "admin", "support")
    paid = user["plan"] != "free" and user["until"] > time.time() * 1000
    limits = _plan_limits()
    limit = limits.get(user["plan"] if paid else "free", DEFAULT_LIMITS["free"])
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _fb_lock:
        used, d = _fb_count[user["uid"]]
        if d != day:
            used = 0
        if not staff and used >= limit:
            raise HTTPException(429, f"daily AI limit reached for your plan ({limit})")
        _fb_count[user["uid"]] = [used + 1, day]
    return paid or staff


def require_access(request: Request, authorization, kind: str = "") -> bool:
    """Returns True for the trusted server, False for a public visitor; raises otherwise."""
    if has_token(authorization):
        return True
    origin = request.headers.get("origin", "")
    if FIREBASE_PROJECT_ID and origin in FIREBASE_ORIGINS and kind:
        user = firebase_user(request)
        if not user:
            raise HTTPException(401, "please sign in to Digital Studio again")
        if origin not in ALLOWED_ORIGINS:
            raise HTTPException(401, "not allowed")
        return charge_account(user)
    if PUBLIC_MODE and request.headers.get("origin", "") in ALLOWED_ORIGINS:
        return False
    if not TOKEN and not PUBLIC_MODE:
        raise HTTPException(503, "worker not configured: set WORKER_TOKEN or PUBLIC_MODE")
    raise HTTPException(401, "not allowed")


def charge_public(who: str, chars: int) -> int:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _usage_lock:
        used, d = _usage[who]
        if d != day:
            used = 0
        if used + chars > PUBLIC_DAILY_CHARS:
            raise HTTPException(429, f"daily test limit reached ({PUBLIC_DAILY_CHARS} characters)")
        _usage[who] = [used + chars, day]
        return PUBLIC_DAILY_CHARS - used - chars


def refund_public(who: str, chars: int) -> None:
    with _usage_lock:
        _usage[who][0] = max(0, _usage[who][0] - chars)


# ---- endpoints ------------------------------------------------------------
@app.get("/health")
def health(request: Request, authorization=Header(default=None)):
    require_access(request, authorization)
    if not loading_done.is_set():
        return JSONResponse({"status": "loading", "ready_voices": len(voices)}, status_code=503)
    if not piper_available and not edge_voices:
        return JSONResponse({"status": "error"}, status_code=503)
    return {"status": "ready", "ready_voices": len(piper_available) + len(edge_voices)}


@app.get("/capabilities")
def capabilities(request: Request, authorization=Header(default=None)):
    trusted = require_access(request, authorization)
    return {
        "max_chars": MAX_CHARS if trusted else min(MAX_CHARS, PUBLIC_MAX_CHARS),
        "daily_chars": None if trusted else PUBLIC_DAILY_CHARS,
        "formats": ["wav"],
        "supports": ["speed", "volume", "paragraph_pause", "sentence_pause", "pause_tags"],
        "voices": [{"id": vid, **{k: v for k, v in info.items() if k != "short"}} for vid, info in edge_voices.items()]
                  + [{"id": vid, "engine": "piper", **{k: v for k, v in CATALOG[vid].items() if k != "path"}}
                     for vid in CATALOG if vid in piper_available],
        "loading": not loading_done.is_set(),
        "stt": ENABLE_STT and WhisperModel is not None,
        "stt_model": WHISPER_MODEL,
        "stt_max_seconds": STT_MAX_SECONDS if trusted else min(STT_MAX_SECONDS, PUBLIC_STT_MAX_SECONDS),
        "translate": ENABLE_TRANSLATE and GoogleTranslator is not None,
        "languages": ["sw", "en", "ar"],
        "write": bool(GEMINI_API_KEY or GROQ_API_KEY),
        "photos": True,
    }


class SynthesisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_CHARS)
    voice_id: str
    speed: float = Field(1.0, ge=0.5, le=2.0)
    volume: float = Field(1.0, ge=0.1, le=1.0)
    paragraph_pause: float = Field(0.6, ge=0.0, le=3.0)
    sentence_pause: float = Field(0.0, ge=0.0, le=2.0)
    # 0 = more variable/expressive, 1 = steadier. Mapped to Piper's noise settings; None keeps the voice default.
    stability: Optional[float] = Field(None, ge=0.0, le=1.0)
    pitch: float = Field(1.0, ge=0.5, le=2.0)   # Microsoft voices only


PAUSE_TAG = re.compile(r"\[(?:pause|pumzika)\s*(\d+(?:\.\d+)?)?\s*s?\]", re.I)
SENTENCE = re.compile(r"[^.!?؟۔\n]+[.!?؟۔]*[\"'”’)]*\s*")


def plan(text: str, sentence_pause: float, paragraph_pause: float):
    """Splits text into ('say', str) and ('pause', seconds) steps."""
    text = re.sub(r"[ \t\u00a0]+", " ", text.replace("\r\n", "\n")).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    steps = []
    for pi, para in enumerate(paragraphs):
        parts = PAUSE_TAG.split(para)
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                steps.append(("pause", min(5.0, float(part) if part else 1.0)))
                continue
            chunk = re.sub(r"\s+", " ", part).strip()
            if not chunk:
                continue
            if sentence_pause > 0:
                sents = [s.strip() for s in SENTENCE.findall(chunk) if s.strip()] or [chunk]
                for si, s in enumerate(sents):
                    steps.append(("say", s))
                    if si < len(sents) - 1:
                        steps.append(("pause", sentence_pause))
            else:
                steps.append(("say", chunk))
        if pi < len(paragraphs) - 1 and paragraph_pause > 0:
            steps.append(("pause", paragraph_pause))
    return steps


def scale_volume(frames: bytes, sampwidth: int, volume: float) -> bytes:
    if volume >= 0.999 or sampwidth != 2:
        return frames
    a = array.array("h")
    a.frombytes(frames)
    for i in range(len(a)):
        a[i] = int(a[i] * volume)
    return a.tobytes()


def make_config(speed: float, stability):
    """Speed -> length_scale; stability -> noise_scale / noise_w_scale (lower noise = steadier delivery)."""
    if stability is None:
        return SynthesisConfig(length_scale=1.0 / speed)
    try:
        return SynthesisConfig(length_scale=1.0 / speed,
                               noise_scale=round(1.0 - 0.8 * stability, 3),
                               noise_w_scale=round(1.0 - 0.6 * stability, 3))
    except TypeError:  # older piper-tts without these fields: keep speed only
        return SynthesisConfig(length_scale=1.0 / speed)


def mp3_to_wav(mp3: bytes) -> bytes:
    """Converts Microsoft's MP3 to 16-bit mono WAV so pauses, joining and volume work the same for every voice."""
    # Raw PCM out, then our own WAV header: a WAV written to a pipe can't have its length filled in.
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                          "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", "24000", "pipe:1"],
                         input=mp3, capture_output=True, timeout=60)
    if out.returncode != 0 or len(out.stdout) < 100:
        raise RuntimeError("audio conversion failed")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(out.stdout)
    return buf.getvalue()


async def edge_mp3(text: str, short: str, speed: float, pitch: float) -> bytes:
    rate = max(-50, min(100, round((speed - 1) * 100)))
    hz = max(-50, min(50, round((pitch - 1) * 50)))
    com = edge_tts.Communicate(text, short, rate=f"{rate:+d}%", pitch=f"{hz:+d}Hz")
    data = bytearray()
    async for chunk in com.stream():
        if chunk.get("type") == "audio":
            data += chunk["data"]
    if not data:
        raise RuntimeError("Microsoft returned no audio")
    return bytes(data)


def speak_step(req, text: str) -> bytes:
    """Returns WAV bytes for one piece of text with the requested voice."""
    if req.voice_id in edge_voices:
        return mp3_to_wav(asyncio.run(edge_mp3(text, edge_voices[req.voice_id]["short"], req.speed, req.pitch)))
    voice = piper_voice(req.voice_id)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w_out:
        voice.synthesize_wav(text, w_out, syn_config=make_config(req.speed, req.stability))
    return buf.getvalue()


@app.post("/synthesize")
def synthesize(req: SynthesisRequest, request: Request, authorization=Header(default=None)):
    trusted = require_access(request, authorization, "synthesize")
    if req.voice_id not in piper_available and req.voice_id not in edge_voices:
        raise HTTPException(404, "voice not available")
    if not trusted and len(req.text) > PUBLIC_MAX_CHARS:
        raise HTTPException(413, f"test mode allows up to {PUBLIC_MAX_CHARS} characters per request")

    steps = plan(req.text, req.sentence_pause, req.paragraph_pause)
    spoken = sum(len(s) for kind, s in steps if kind == "say")
    if not spoken:
        raise HTTPException(422, "no speakable text")
    who = visitor(request)
    remaining = None if trusted else charge_public(who, spoken)

    try:
        frames = bytearray()
        params = None
        pending_silence = 0.0
        for kind, value in steps:
            if kind == "pause":
                pending_silence += value
                continue
            with wave.open(io.BytesIO(speak_step(req, value)), "rb") as w_in:
                if params is None:
                    params = w_in.getparams()
                if pending_silence and frames:
                    frames += b"\x00" * (int(params.framerate * pending_silence) * params.sampwidth * params.nchannels)
                pending_silence = 0.0
                frames += w_in.readframes(w_in.getnframes())
        if params is None or not frames:
            raise RuntimeError("no audio produced")

        data = scale_volume(bytes(frames), params.sampwidth, req.volume)
        out = io.BytesIO()
        with wave.open(out, "wb") as w_final:
            w_final.setnchannels(params.nchannels)
            w_final.setsampwidth(params.sampwidth)
            w_final.setframerate(params.framerate)
            w_final.writeframes(data)
    except HTTPException:
        raise
    except Exception:
        if not trusted:
            refund_public(who, spoken)
        log.exception("synthesis failed")
        if req.voice_id in edge_voices:
            raise HTTPException(502, "the Microsoft voice service didn't answer; try again or use another voice")
        raise HTTPException(500, "synthesis failed")

    duration = len(data) / (params.framerate * params.sampwidth * params.nchannels)
    headers = {"X-Duration": f"{duration:.2f}"}
    if remaining is not None:
        headers["X-Remaining"] = str(remaining)
    return Response(out.getvalue(), media_type="audio/wav", headers=headers)


# ---- speech to text (v4) ----------------------------------------------------
_stt_model = None
_stt_lock = threading.Lock()
_stt_usage: dict = defaultdict(lambda: [0.0, ""])


def stt_model():
    """Loads Whisper on first use (a minute on a small server), then keeps it."""
    global _stt_model
    with _stt_lock:
        if _stt_model is None:
            threads = int(os.environ.get("STT_THREADS", "0")) or max(1, os.cpu_count() or 1)
            _stt_model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=threads)
            log.info("whisper %s loaded", WHISPER_MODEL)
        return _stt_model


def to_pcm16k(data: bytes) -> bytes:
    """Any audio or video file -> raw 16 kHz mono 16-bit samples (what Whisper wants)."""
    out = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-vn",
                          "-ac", "1", "-ar", "16000", "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"],
                         input=data, capture_output=True, timeout=300)
    if out.returncode != 0 or len(out.stdout) < 1000:
        raise HTTPException(422, "could not read the audio in this file")
    return out.stdout


def wav_seconds(pcm: bytes) -> float:
    return len(pcm) / 32000.0


def charge_stt(who: str, seconds: float) -> None:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _usage_lock:
        used, d = _stt_usage[who]
        if d != day:
            used = 0.0
        if used + seconds > PUBLIC_DAILY_STT_SECONDS:
            raise HTTPException(429, f"daily test limit reached ({PUBLIC_DAILY_STT_SECONDS // 60} minutes of audio)")
        _stt_usage[who] = [used + seconds, day]


@app.post("/transcribe")
def transcribe(request: Request, file: UploadFile = File(...), language: str = Form("auto"),
               task: str = Form("transcribe"), authorization=Header(default=None)):
    trusted = require_access(request, authorization, "transcribe")
    if not ENABLE_STT or WhisperModel is None:
        raise HTTPException(503, "speech to text is turned off on this server")
    raw = file.file.read(200 * 1024 * 1024 + 1)
    if len(raw) > 200 * 1024 * 1024:
        raise HTTPException(413, "file too large (200 MB max)")
    pcm = to_pcm16k(raw)
    seconds = wav_seconds(pcm)
    limit = STT_MAX_SECONDS if trusted else min(STT_MAX_SECONDS, PUBLIC_STT_MAX_SECONDS)
    if seconds > limit:
        raise HTTPException(413, f"audio is longer than {limit // 60} minutes; trim it first")
    if not trusted:
        charge_stt(visitor(request), seconds)
    lang = language if language in ("sw", "en", "ar") else None
    try:
        import numpy as np
        audio = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        segs, info = stt_model().transcribe(audio, language=lang, task="translate" if task == "translate" else "transcribe",
                                            vad_filter=True, word_timestamps=True, beam_size=1)
        out = []
        for sg in segs:
            words = [{"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word} for w in (sg.words or [])]
            out.append({"start": round(sg.start, 2), "end": round(sg.end, 2), "text": sg.text.strip(), "words": words})
    except HTTPException:
        raise
    except Exception:
        log.exception("transcription failed")
        raise HTTPException(500, "transcription failed")
    return {"language": info.language, "duration": round(seconds, 2), "segments": out}


# ---- translation (v4) -------------------------------------------------------
class TranslateRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=2000)
    source: str = "auto"
    target: str


@app.post("/translate")
def translate(req: TranslateRequest, request: Request, authorization=Header(default=None)):
    trusted = require_access(request, authorization, "translate")
    if not ENABLE_TRANSLATE or GoogleTranslator is None:
        raise HTTPException(503, "translation is turned off on this server")
    if req.target not in ("sw", "en", "ar") or req.source not in ("auto", "sw", "en", "ar"):
        raise HTTPException(422, "languages: sw, en, ar")
    chars = sum(len(t) for t in req.texts)
    if chars > TRANSLATE_MAX_CHARS:
        raise HTTPException(413, f"up to {TRANSLATE_MAX_CHARS} characters per request")
    if not trusted:
        charge_public(visitor(request), chars)
    tr = GoogleTranslator(source=req.source, target=req.target)
    # send lines in batches of about 4000 characters; a numbered marker keeps the lines apart
    out, batch, size = [], [], 0

    def flush(items):
        if not items:
            return
        joined = "\n".join(f"[{i}] {t}" for i, t in enumerate(items))
        res = tr.translate(joined) or ""
        parts = {}
        for line in res.split("\n"):
            m = re.match(r"\s*\[(\d+)\]\s*(.*)", line)
            if m:
                parts[int(m.group(1))] = m.group(2).strip()
        for i, t in enumerate(items):  # anything that lost its marker is translated on its own
            out.append(parts.get(i) or (tr.translate(t) if t.strip() else t) or t)

    try:
        for t in req.texts:
            if size + len(t) > 4000:
                flush(batch)
                batch, size = [], 0
            batch.append(t)
            size += len(t) + 8
        flush(batch)
    except Exception:
        log.exception("translation failed")
        raise HTTPException(502, "the translation service didn't answer; try again")
    return {"texts": out, "target": req.target}


# ---- writing assistant (v5) ---------------------------------------------------
LANG_NAME = {"sw": "Kiswahili (Tanzanian)", "en": "English", "ar": "Arabic (Modern Standard)"}
TASKS = {
    "script": "Write a short video script with a strong hook in the first line, clear sections and a call to action at the end. Mark spoken lines plainly; put any on-screen text or shot notes in [square brackets].",
    "ad": "Write an advert / promotional text: a catchy headline, 2-4 short persuasive lines about the benefit, and a clear call to action.",
    "ideas": "Give 8 fresh, specific video ideas. For each: a one-line title and one sentence on how to film it.",
    "voiceover": "Write a voice-over script meant to be read aloud: short sentences, natural rhythm, no stage directions, no emojis.",
    "social": "Write a social media caption (2-4 short lines, may use a few emojis), then a blank line, then 10-15 relevant hashtags on one line.",
    "hashtags": "Give 20 relevant hashtags on one line, mixing popular and specific ones. Output only the hashtags.",
    "titles": "Give 10 catchy titles (for YouTube/TikTok/blog), one per line, no numbering.",
    "improve": "Improve the text the user gives: fix spelling and grammar, make it clearer and more engaging, keep the meaning and the language. Output only the improved text.",
    "music": "Suggest background music for this video: 6 suggestions of mood, genre and tempo (BPM), each with one line on where in the video it fits. Do not name copyrighted songs.",
    "edit": "Give practical editing suggestions for this video: cuts, pacing, transitions, captions, colour and sound, as a short checklist.",
    "poster": "Give 5 poster design ideas: headline text, layout, colours and imagery for each, as short bullet points.",
    "rewrite": "Rewrite the user's text following the instruction given before it. Keep the same language unless the instruction says otherwise. Output only the new text, no quotes or explanations.",
    "design": ("Plan one graphic design (poster, flyer or social post) from the user's request. Reply with ONLY a JSON object with these keys: "
               '"headline" (max 6 words, catchy), "sub" (max 12 words), "body" (max 25 words, may be empty), "cta" (max 4 words, may be empty), '
               '"contact" (phone/place/date the user gave, else empty), "colors" (array of 3 hex colours: main background, accent, dark), '
               '"font" (one of: Poppins, Montserrat, Bebas Neue, Anton, Oswald, Playfair Display, Lobster, Pacifico, Dancing Script, Tajawal, Cairo, Amiri), '
               '"emoji" (one fitting emoji), "photo" (2-4 English words to search a background photo, or empty). Use only facts the user gave.'),
}
TONES = {"friendly": "warm and friendly", "formal": "formal and respectful", "funny": "light and funny", "inspiring": "inspiring and positive", "expert": "expert and educational, accurate and careful"}
LENGTHS = {"short": "Keep it short.", "medium": "Medium length.", "long": "It can be long and detailed."}
_model_cache = {}


def http_json(url, body=None, headers=None, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **(headers or {})}, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def gemini_models():
    if "gemini" not in _model_cache:
        data = http_json("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", headers={"x-goog-api-key": GEMINI_API_KEY})
        names = [m["name"].split("/", 1)[1] for m in data.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
        flash = [n for n in names if "flash" in n and "lite" not in n and "image" not in n and "tts" not in n and "exp" not in n]
        def ver(n):
            m = re.search(r"(\d+(?:\.\d+)?)", n)
            return float(m.group(1)) if m else 0
        flash.sort(key=lambda n: (ver(n), "latest" in n), reverse=True)
        _model_cache["gemini"] = flash or names
    return _model_cache["gemini"]


def call_gemini(system, user, as_json=False):
    models = [GEMINI_MODEL] if GEMINI_MODEL else gemini_models()[:3]
    last = None
    for model in models:
        try:
            data = http_json(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                             {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": user}]}],
                              "generationConfig": {"temperature": 0.85, "maxOutputTokens": 1500, **({"responseMimeType": "application/json"} if as_json else {})}},
                             headers={"x-goog-api-key": GEMINI_API_KEY})
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts).strip()
        except Exception as exc:  # try the next model (e.g. an old name that was retired)
            last = exc
    raise RuntimeError(f"gemini failed: {last}")


def call_groq(system, user, as_json=False):
    models = [GROQ_MODEL] if GROQ_MODEL else ["llama-3.3-70b-versatile"]
    if not GROQ_MODEL:
        try:
            listed = [m["id"] for m in http_json("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {GROQ_API_KEY}"}).get("data", [])]
            pref = [m for m in listed if "70b" in m or "gpt-oss-120b" in m or "scout" in m]
            models = list(dict.fromkeys(models + pref + listed))[:4]
        except Exception:
            pass
    last = None
    for model in models:
        try:
            data = http_json("https://api.groq.com/openai/v1/chat/completions",
                             {"model": model, "temperature": 0.85, "max_tokens": 1500, **({"response_format": {"type": "json_object"}} if as_json else {}),
                              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
                             headers={"Authorization": f"Bearer {GROQ_API_KEY}"})
            return data["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            last = exc
    raise RuntimeError(f"groq failed: {last}")


class WriteRequest(BaseModel):
    task: str = "script"
    prompt: str = Field(min_length=1, max_length=6000)
    lang: str = "sw"
    tone: str = "friendly"
    length: str = "medium"
    platform: str = ""


@app.post("/write")
def write(req: WriteRequest, request: Request, authorization=Header(default=None)):
    trusted = require_access(request, authorization, "write")
    if not (GEMINI_API_KEY or GROQ_API_KEY):
        raise HTTPException(503, "the writing assistant is off: add GEMINI_API_KEY or GROQ_API_KEY on the server")
    if req.task not in TASKS:
        raise HTTPException(422, "unknown task")
    if not trusted:
        charge_public(visitor(request), len(req.prompt) + 800)
    system = (f"You are the writing assistant inside Digital Studio, a creative app used in Tanzania and East Africa. "
              f"Always answer in {LANG_NAME.get(req.lang, 'Kiswahili')}. Tone: {TONES.get(req.tone, 'warm and friendly')}. "
              f"{LENGTHS.get(req.length, '')} "
              + (f"It is for {req.platform}; follow that platform's style and length. " if req.platform else "")
              + "Write plain text only: no markdown symbols such as #, ** or bullet asterisks (hashtags are fine where asked). "
              "Do not invent facts, statistics, prices or medical claims; if something must be filled in, leave a clear blank like ___.")
    user = f"Task: {TASKS[req.task]}\n\nTopic or text from the user:\n{req.prompt.strip()}"
    try:
        as_json = req.task == "design"
        text = call_gemini(system, user, as_json) if GEMINI_API_KEY else call_groq(system, user, as_json)
    except Exception:
        log.exception("write failed")
        raise HTTPException(502, "the writing service didn't answer; try again")
    if req.task == "design":
        m = re.search(r"\{.*\}", text, re.S)
        try:
            data = json.loads(m.group(0) if m else text)
        except Exception:
            raise HTTPException(502, "the design answer was not complete; try again")
        return {"text": "", "task": req.task, "data": data}
    text = re.sub(r"^\s*#{1,6}\s+", "", text, flags=re.M).replace("**", "")
    return {"text": text, "task": req.task}


# ---- free photos (v6): Openverse, openly licensed images; the server fetches the file so the app can edit it -------
OPENVERSE = "https://api.openverse.org/v1"
UA = {"User-Agent": "DigitalStudio/1.0 (+https://digital-studio1.netlify.app)"}
_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def ov_get(path):
    req = urllib.request.Request(OPENVERSE + path, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


@app.get("/images")
def images(request: Request, q: str = "", page: int = 1, authorization=Header(default=None)):
    trusted = require_access(request, authorization)
    q = q.strip()[:80]
    if not q:
        raise HTTPException(422, "type what to search for")
    if not trusted:
        charge_public(visitor(request), 40)
    from urllib.parse import urlencode
    try:
        data = ov_get("/images/?" + urlencode({"q": q, "page": max(1, min(page, 5)), "license_type": "commercial,modification", "mature": "false"}))
    except Exception:
        log.exception("openverse search failed")
        raise HTTPException(502, "the photo library didn't answer; try again")
    out = []
    for it in data.get("results", []):
        out.append({"id": it.get("id"), "thumb": it.get("thumbnail"), "w": it.get("width"), "h": it.get("height"), "title": it.get("title") or "",
                    "creator": it.get("creator") or "", "license": (it.get("license") or "").upper(), "license_version": it.get("license_version") or "",
                    "attribution": it.get("attribution") or "", "page": it.get("foreign_landing_url") or ""})
    return {"results": out, "page": page}


@app.get("/image")
def image(request: Request, id: str = "", authorization=Header(default=None)):
    trusted = require_access(request, authorization)
    if not _ID.match(id or ""):
        raise HTTPException(422, "bad image id")
    if not trusted:
        charge_public(visitor(request), 60)
    try:
        info = ov_get(f"/images/{id}/")
    except Exception:
        raise HTTPException(404, "image not found")
    for url in [info.get("url"), info.get("thumbnail")]:   # the address comes from Openverse, not from the visitor
        if not url or not url.startswith("https://"):
            continue
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                ctype = r.headers.get("Content-Type", "").split(";")[0]
                if not ctype.startswith("image/"):
                    continue
                body = r.read(12 * 1024 * 1024 + 1)
                if len(body) > 12 * 1024 * 1024:
                    continue
                return Response(body, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})
        except Exception:
            continue
    raise HTTPException(502, "couldn't download that photo; pick another")
