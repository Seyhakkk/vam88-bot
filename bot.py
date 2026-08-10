#!/usr/bin/env python3
"""
TikTok Watermark Bot
--------------------
Paste a TikTok / Facebook / Instagram link into the chat → the bot
downloads the video, adds your logo watermark with ffmpeg, and sends the
video back.

Works locally (START BOT.bat) and on any server (see Dockerfile).

Send a link → the bot asks: **With Logo** or **Without Logo** (tap a button).

Commands:
  /start    - welcome + how to use
  /help     - all commands
  /myid     - shows your Telegram user ID (for allowed_ids in config.json)
  /logo     - /logo on | /logo off   (toggle watermark)
  /size N   - logo size in pixels, e.g. /size 140
  /pos POS  - position: tl | tr | bl | br   (top-left, top-right, bottom-left, bottom-right)
  /opacity  - /opacity 0.3 .. /opacity 1.0
  /hd N     - upscale output: 1 (off) | 2 | 3 | 4  (4 = 4K)
  /tts TEXT  - turn text into a voice message (auto language detect,
               or pick a language: /tts km: <text>, /tts th: <text> ...)

CLI (no Telegram needed, for testing):
  python bot.py selftest            - builds a test video and watermarks it
  python bot.py url <LINK>          - downloads + watermarks a link into ./out
"""
import argparse
import asyncio
import atexit
import html
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

import yt_dlp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# Windows consoles often use cp1252 — force UTF-8 so emoji/logs print safely.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / 'config.json'
LOG_PATH = BASE / 'bot.log'
OUT_DIR = BASE / 'out'
LOCK_FILE = BASE / 'bot.lock'


def load_config():
    with open(CONFIG_PATH, encoding='utf-8') as f:
        return json.load(f)


CONFIG = load_config()
# Token comes from the BOT_TOKEN environment variable first (recommended on
# Northflank/other servers: set it as a secret, keep config.json token empty),
# falling back to config.json for local use.
TOKEN = os.environ.get('BOT_TOKEN', '').strip() or CONFIG.get('token', '').strip()
ALLOWED_IDS = {int(x) for x in CONFIG.get('allowed_ids', []) if str(x).strip()}
LOGO = BASE / CONFIG.get('logo', 'logo.png')
LOGO_SIZE = float(CONFIG.get('logo_size', 12))  # % of video width
LOGO_OPACITY = max(0.05, min(1.0, float(CONFIG.get('logo_opacity', 1.0))))
LOGO_POS = CONFIG.get('logo_position', 'tl')
MAX_UPLOAD_MB = int(CONFIG.get('max_upload_mb', 45))
# Encode speed/quality trade-off: 'faster' is a good balance (~2x faster than
# 'medium' with barely visible difference at our bitrate). 'medium' = max
# quality, 'veryfast' = max speed, 'ultrafast' = fastest.
ENCODE_PRESET = CONFIG.get('encode_preset', 'faster')
if ENCODE_PRESET not in ('ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium', 'slow', 'slower', 'veryslow'):
    ENCODE_PRESET = 'faster'
# Upper bound (seconds) for one watermark/upscale encode so a slow video can
# never hang the bot forever. On timeout the encode is abandoned with a clear
# message instead of "stuck" forever.
ENCODE_TIMEOUT = int(CONFIG.get('encode_timeout', 900))
COOKIES_FILE = CONFIG.get('cookies_file', '').strip() or None
# Convenience: if no cookies_file is set but a cookies.txt sits in this folder, use it.
if not COOKIES_FILE and (BASE / 'cookies.txt').is_file():
    COOKIES_FILE = str(BASE / 'cookies.txt')

URL_RE = re.compile(r'https?://[^\s<>"\'()]+', re.I)
TIKTOK_RE = re.compile(r'(?:tiktok\.com|douyin\.com)', re.I)
# Sites the bot can download: TikTok (+Douyin), Facebook (+fb.watch),
# Instagram (+instagr.am). yt-dlp handles all of them.
SUPPORTED_RE = re.compile(
    r'(?:tiktok\.com|douyin\.com|facebook\.com|fb\.watch|instagram\.com|instagr\.am)',
    re.I,
)


def is_tiktok_url(url: str) -> bool:
    """True if the link belongs to TikTok/Douyin (gets the TikTok-specific retries)."""
    return bool(TIKTOK_RE.search(url))
POSITIONS = {'tl': '{pad}:{pad}', 'tr': 'W-w-{pad}:{pad}', 'bl': '{pad}:H-h-{pad}', 'br': 'W-w-{pad}:H-h-{pad}'}
VIDEO_EXTS = {'.mp4', '.mov', '.mkv', '.webm', '.avi'}

# ----------------------------------------------------------------------------
# Text-to-speech (edge-tts: free Microsoft neural voices, no API key needed)
# ----------------------------------------------------------------------------
# /tts <text> — speak any text. Language is auto-detected from the characters,
# or forced with a prefix: /tts km <text>, /tts th <text>, etc.
TTS_DEFAULT_VOICE = 'en-US-JennyNeural'
TTS_VOICES = {
    'en': 'en-US-JennyNeural',
    'km': 'km-KH-SreymomNeural',   # Khmer
    'th': 'th-TH-PremwadeeNeural', # Thai
    'vi': 'vi-VN-HoaiMyNeural',    # Vietnamese
    'zh': 'zh-CN-XiaoxiaoNeural',  # Chinese
    'id': 'id-ID-GadisNeural',     # Indonesian
    'ms': 'ms-MY-YasminNeural',    # Malay
    'hi': 'hi-IN-SwaraNeural',     # Hindi
}
# Script ranges used for auto-detection (first match wins, order matters).
TTS_SCRIPTS = [
    ('km', [0x1780, 0x17FF]),  # Khmer
    ('th', [0x0E00, 0x0E7F]),  # Thai
    ('zh', [0x4E00, 0x9FFF]),  # CJK (Chinese)
    ('hi', [0x0900, 0x097F]),  # Devanagari (Hindi)
]
# Vietnamese is Latin-based: detect its distinctive diacritic letters.
TTS_VIETNAMESE_CHARS = set('ăâđêôơưĂÂĐÊÔƠƯ') | {c for c in 'áàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ'}
TTS_MAX_CHARS = 2000  # keep requests quick + under Telegram's audio limits

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    handlers=[logging.StreamHandler(), logging.FileHandler(LOG_PATH, encoding='utf-8')],
)
log = logging.getLogger('smsbot')

# Set by run_bot(); used by on_text. Kept module-level for simplicity.
_settings_provider = None

# A TikTok link waiting for the user to choose "with logo / without logo"
# on the inline buttons. Keyed by user id; replaced if they send a new link.
_pending_links: dict[int, str] = {}


# ----------------------------------------------------------------------------
# Core pipeline (download -> watermark -> size check)  -- all synchronous
# ----------------------------------------------------------------------------

def has_video_stream(path: Path) -> bool:
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v',
         '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', str(path)],
        capture_output=True,
    )
    return b'video' in out.stdout


def has_audio_stream(path: Path) -> bool:
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a',
         '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', str(path)],
        capture_output=True,
    )
    return b'audio' in out.stdout


def download_video(url: str, workdir: Path, progress=None) -> tuple[Path, str]:
    """Download a TikTok (or any yt-dlp supported) video. Returns (file, title).

    TikTok rate-limits downloaders: requests can be blocked for ~20-60 seconds.
    So we retry with short waits, and fall back to TikTok's embed URL which
    uses a different endpoint and usually still works.
    """
    # Prefer the full video+audio merge: TikTok often serves the video and
    # audio as SEPARATE streams, so picking a single file can give a silent,
    # smaller video. Merge ANY best video with ANY best audio first, then
    # fall back to a single mp4 file, then any single file.
    opts = {
        'format': 'bv*+ba/b[ext=mp4]/b',
        'outtmpl': str(workdir / 'src.%(ext)s'),
        'merge_output_format': 'mp4',
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
        'socket_timeout': 20,
        'retries': 2,
        'cookiefile': COOKIES_FILE,
        'writethumbnail': True,
    }

    tiktok = is_tiktok_url(url)
    candidates = [url]
    if tiktok:
        m = re.search(r'(?:tiktok\.com|douyin\.com)/(?:@[\w.-]+/)?(?:video|photo)/(\d+)', url, re.I)
        if m:
            candidates.append(f'https://www.tiktok.com/embed/v2/{m.group(1)}')

    delays = [0, 10, 25]
    last_err: Exception | None = None
    info = None
    for cand in candidates:
        for attempt, delay in enumerate(delays):
            if attempt:
                log.info('Download retry %d for %s after %.0fs', attempt + 1, cand, delay)
                if progress is not None:
                    progress(f'⏳ TikTok is rate-limiting… retrying ({attempt + 1}/3), wait a moment')
                time.sleep(delay)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(cand, download=True) or {}
                last_err = None
                break
            except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError) as exc:
                last_err = exc
        if last_err is None:
            break

    if last_err is not None and tiktok:
        # One more try via a different TikTok API hostname — some regions/rate
        # limits only affect the default host.
        log.info('Retrying via alternate TikTok API hostname…')
        alt_opts = dict(opts)
        alt_opts['extractor_args'] = {'tiktok': {'api_hostname': ['api16-normal-c-useast1a.tiktokv.com']}}
        try:
            with yt_dlp.YoutubeDL(alt_opts) as ydl:
                info = ydl.extract_info(url, download=True) or {}
            last_err = None
        except Exception as exc:  # noqa: BLE001
            last_err = exc

    if last_err is not None:
        if tiktok:
            log.info('yt-dlp candidates failed (%s); trying TikWM API fallback', str(last_err)[:80])
            alt = download_tikwm_fallback(url, workdir, progress)
            if alt is not None:
                return alt, 'video'
        raise last_err

    title = info.get('title') or info.get('id') or 'video'
    uploader = info.get('uploader') or info.get('creator') or ''
    video = next((p for p in workdir.glob('src.*') if p.suffix.lower() in VIDEO_EXTS), None)
    if video is None or not has_video_stream(video):
        raise RuntimeError('Download finished but no playable video file was found.')
    if not has_audio_stream(video):
        if tiktok:
            # TikTok sometimes withholds the audio on public links (rate-limited
            # videos fall back to a silent file). Try the automatic no-cookies
            # fallback; only if that also fails do we keep the silent video.
            log.warning('yt-dlp result has NO audio — trying TikWM API fallback for sound')
            alt = download_tikwm_fallback(url, workdir, progress)
            if alt is not None:
                log.info('Using TikWM fallback instead (video has audio)')
                return alt, title
            log.warning('TikWM fallback unavailable — keeping the silent video')
        else:
            # Facebook/Instagram: some videos are silent, and some need a
            # logged-in session to fetch audio — send what we got as-is.
            log.warning('Downloaded video has no audio stream — sending it as-is')
    return video, f'{title} {uploader}'.strip()


def download_tikwm_fallback(url: str, workdir: Path, progress=None) -> Path | None:
    """Automatic last-resort downloader (no cookies needed).

    TikWM is a free public TikTok mirror API that returns the full video with
    audio (no watermark). Used when yt-dlp fails or returns a silent file.
    Returns the downloaded video path (with audio) or None.
    """
    if progress is not None:
        progress('🔄 TikTok blocked the audio — trying an automatic fix…')
    try:
        api = 'https://www.tikwm.com/api/?url=' + urllib.parse.quote(url, safe='')
        req = urllib.request.Request(
            api,
            headers={
                'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                               'AppleWebKit/537.36 (KHTML, like Gecko) '
                               'Chrome/126.0 Safari/537.36'),
            },
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode('utf-8', errors='replace'))
        play = (data.get('data') or {}).get('play')
        if not play:
            log.warning('TikWM fallback: no play URL in response')
            return None
        out = workdir / 'src_tikwm.mp4'
        with yt_dlp.YoutubeDL({
            'format': 'best',
            'outtmpl': str(out),
            'quiet': True,
            'no_warnings': True,
            'socket_timeout': 30,
            'retries': 1,
        }) as ydl:
            ydl.download([play])
        if out.is_file() and has_video_stream(out) and has_audio_stream(out):
            log.info('TikWM fallback OK: %s (%d KB, with audio)', out.name, out.stat().st_size // 1024)
            return out
        log.warning('TikWM fallback downloaded but has no audio/video stream')
    except Exception as exc:  # noqa: BLE001 - fallback must never break the pipeline
        log.warning('TikWM fallback failed: %s', str(exc)[:150])
    return None


def ffmpeg_cmd(*args, timeout: int | None = None) -> subprocess.CompletedProcess:
    cmd = ['ffmpeg', '-y', *args]
    log.info('ffmpeg: %s', ' '.join(cmd))
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f'Encoding timed out after {timeout}s — the video is very large '
            f'for the server. Try /hd off, or a shorter video.'
        ) from exc
    if proc.returncode != 0:
        tail = (proc.stderr or b'').decode('utf-8', errors='replace')[-600:]
        raise RuntimeError(f'ffmpeg failed ({proc.returncode}): {tail.strip()}')
    return proc


def video_size(path: Path) -> tuple[int, int]:
    """Read video dimensions via ffprobe. Falls back to 1080x1920 on error."""
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
         '-show_entries', 'stream=width,height', '-of', 'csv=p=0', str(path)],
        capture_output=True,
    )
    try:
        w, h = out.stdout.decode().strip().split(',')
        return int(w), int(h)
    except Exception:  # noqa: BLE001
        return 1080, 1920


def overlay_xy(pos: str, pad: int) -> str:
    """Build the ffmpeg overlay x:y expression for a corner with given padding."""
    return POSITIONS.get(pos, POSITIONS['br']).format(pad=pad)


def video_bitrate(path: Path) -> int | None:
    """Best-effort video stream bitrate in bps (None if unknown or implausible)."""
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
         '-show_entries', 'stream=bit_rate,duration', '-of', 'json', str(path)],
        capture_output=True,
    )
    try:
        data = json.loads(out.stdout.decode('utf-8', errors='replace'))
        st = data['streams'][0]
        br = st.get('bit_rate')
        dur = float(st.get('duration') or 0)
    except Exception:  # noqa: BLE001
        return None

    if isinstance(br, str) and br.isdigit():
        br = int(br)
    elif not isinstance(br, int):
        br = 0

    if br <= 0 and dur > 0:
        br = int(path.stat().st_size * 8 / dur)  # file size / duration

    # sanity clamps: accept 100 kbps .. 60 Mbps, otherwise let x264 use CRF
    if not (100_000 <= br <= 60_000_000):
        return None
    return br


def add_watermark(src: Path, dst: Path, logo: Path, logo_px: int, opacity: float, overlay_pos: str, vbr: int | None = None, upscale: float = 1.0, show_logo: bool = True):
    """Overlay the (scaled, transparent) logo onto the video, re-encode with x264.

    Keeps the original resolution (unless upscale > 1, e.g. 2 = 2x upscale to HD/4K).
    If the original video bitrate is known, it is scaled to match the output
    resolution so the file size stays sensible. With show_logo=False only the
    (optional) upscale is applied — used when the watermark is turned off.
    """
    u = max(1.0, min(4.0, float(upscale)))
    if show_logo:
        if not logo.is_file():
            raise RuntimeError(f'Logo not found: {logo}')
        scale = f'[1:v]scale={logo_px}:-1'
        if opacity < 1.0:
            scale += f',format=rgba,colorchannelmixer=aa={opacity:.2f}'
        scale += '[lg]'
        overlay = f'[0:v][lg]overlay={overlay_pos}[v]'
        if u > 1.01:
            # scale to u*w x u*h, keep even dimensions for yuv420p
            chain = (f'{scale};{overlay};'
                     f'[v]scale=trunc(iw*{u:.4f}/2)*2:trunc(ih*{u:.4f}/2)*2:'
                     f'flags=lanczos,unsharp=5:5:0.4[v]')
        else:
            chain = f'{scale};{overlay}'
        inputs = [str(src), str(logo)]
    else:
        # no logo: just upscale the source video (watermark is off).
        # (process_video only calls us here when upscale > 1, so u > 1.01 always.)
        chain = (f'[0:v]scale=trunc(iw*{u:.4f}/2)*2:trunc(ih*{u:.4f}/2)*2:'
                 f'flags=lanczos,unsharp=5:5:0.4[v]')
        inputs = [str(src)]

    # Encode with a quality preset and slightly MORE bitrate than the source.
    # Re-encoding always loses a generation: using the source's exact bitrate
    # with a fast preset makes the output visibly blockier/softer ("drops").
    # ~20% more bitrate + a fast preset ≈ same file size, near-identical look.
    # Preset is configurable (config.json "encode_preset") to trade speed/quality.
    if vbr:
        target_vbr = min(int(vbr * 1.2 * u * u), 40_000_000)  # 4x pixels at 2x upscale
        vcodec = ['-c:v', 'libx264', '-preset', ENCODE_PRESET, '-b:v', str(target_vbr),
                  '-maxrate', str(int(target_vbr * 1.15)), '-bufsize', str(int(target_vbr * 2))]
    else:
        vcodec = ['-c:v', 'libx264', '-preset', ENCODE_PRESET, '-crf', '20']
    input_args = [a for p in inputs for a in ('-i', p)]
    ffmpeg_cmd(
        *input_args,
        '-filter_complex', chain,
        '-map', '[v]', '-map', '0:a?',
        *vcodec,
        '-c:a', 'copy',
        '-movflags', '+faststart',
        str(dst),
        timeout=ENCODE_TIMEOUT,
    )


def reencode_smaller(src: Path, dst: Path, crf: int):
    """Re-encode to shrink the file (used when the result exceeds Telegram's limit)."""
    ffmpeg_cmd(
        '-i', str(src),
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(crf),
        '-c:a', 'aac', '-b:a', '96k',
        '-movflags', '+faststart',
        str(dst),
    )


def make_thumb(src_image: Path, dst_jpg: Path):
    """Convert the downloaded thumbnail (webp/jpg) to jpg (best effort)."""
    if not src_image.is_file():
        return None
    ffmpeg_cmd('-i', str(src_image), '-vf', 'scale=320:-1', str(dst_jpg))
    return dst_jpg if dst_jpg.is_file() else None


def process_video(video: Path, workdir: Path, settings: dict) -> tuple[Path, Path | None]:
    """Watermark (if enabled) + shrink if needed + thumbnail. Returns (video, thumb)."""
    out = video
    upscale = max(1.0, min(4.0, float(settings.get('upscale', 1.0))))
    # Upscale applies even when the watermark is off (the user may want a
    # plain video in higher resolution).
    if settings.get('watermark', True) or upscale > 1.01:
        # Logo scales with the video: logo_px = % of the shorter side, so it
        # looks the same on portrait, landscape, square, small and 4K videos.
        w, h = video_size(video)
        pct = max(5.0, min(40.0, float(settings['size'])))
        logo_px = max(60, min(500, round(min(w, h) * pct / 100.0)))
        pad = max(8, round(min(w, h) * 0.015))
        vbr = video_bitrate(video)
        out = workdir / 'logo.mp4'
        add_watermark(video, out, settings['logo'], logo_px,
                      settings['opacity'], overlay_xy(settings['pos'], pad), vbr, upscale,
                      show_logo=settings.get('watermark', True))
        uw, uh = int(w * upscale), int(h * upscale)
        log.info('Logo %dpx on %dx%d video (%.1f%%), pad %d, upscale %g -> %dx%d, encode %s',
                 logo_px, w, h, pct, pad, upscale, uw, uh,
                 f'{min(int(vbr*1.2*upscale*upscale), 40000000)//1000}k' if vbr else 'crf20')

    limit = MAX_UPLOAD_MB * 1024 * 1024
    crf = 28
    while out.stat().st_size > limit and crf <= 36:
        small = workdir / f'small{crf}.mp4'
        reencode_smaller(out, small, crf)
        out = small
        crf += 2

    thumb = None
    # TikTok saves webp thumbnails; Facebook/Instagram usually save jpg.
    webp = (next(workdir.glob('src.webp'), None)
            or next(workdir.glob('src.jpg'), None)
            or next(workdir.glob('src.jpeg'), None))
    if webp is not None:
        try:
            thumb = make_thumb(webp, workdir / 'thumb.jpg')
        except Exception:  # noqa: BLE001 - thumbnail is a nice-to-have
            thumb = None

    return out, thumb


# ----------------------------------------------------------------------------
# Telegram bot
# ----------------------------------------------------------------------------

def is_allowed(user_id: int) -> bool:
    return (not ALLOWED_IDS) or (user_id in ALLOWED_IDS)


def logo_is_solid_color(path: Path) -> bool:
    """True if the image is basically a single flat color (e.g. a test pattern
    or a broken download) — such an image must never replace a real logo.

    A real logo (even a simple black-and-white one) has visible variation;
    a flat rectangle of one color has none, so we compare against the mean."""
    try:
        out = subprocess.run(
            ['ffmpeg', '-v', 'error', '-i', str(path),
             '-frames:v', '1', '-vf', 'scale=16:16,format=rgb24',
             '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
            capture_output=True,
        )
    except Exception:  # noqa: BLE001
        return True
    px = out.stdout
    if len(px) < 3:
        return True
    samples = [tuple(px[i:i + 3]) for i in range(0, len(px) - 2, 3)]
    n = len(samples)
    mean = tuple(sum(s[c] for s in samples) // n for c in range(3))
    # pixels within ±12 of the mean on every channel = a flat picture
    flat = sum(1 for s in samples if all(abs(s[c] - mean[c]) <= 12 for c in range(3)))
    return flat * 100 // n >= 98


def save_logo_image(src: Path) -> Path | None:
    """Validate + replace logo.png, keeping timestamped backups of the old one.

    Refuses to overwrite a working logo with a blank/solid-color image.
    Returns the new logo path on success, None if the image was rejected.
    """
    if not src.is_file() or src.stat().st_size == 0:
        return None
    if logo_is_solid_color(src):
        log.warning('Logo rejected: image is a single flat color (%s)', src.name)
        return None
    if LOGO.is_file():
        stamp = time.strftime('%Y%m%d_%H%M%S')
        backup = BASE / f'logo_backup_{stamp}.png'
        try:
            backup.write_bytes(LOGO.read_bytes())
        except OSError:
            pass
        # keep only the 5 most recent backups
        old = sorted(BASE.glob('logo_backup_*.png'))
        for stale in old[:-5]:
            try:
                stale.unlink()
            except OSError:
                pass
    LOGO.write_bytes(src.read_bytes())
    return LOGO


async def on_logo_image(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    """Receive the logo image through Telegram and save it as logo.png."""
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text('🔒 Sorry, this bot is private.')
        return
    msg = update.message
    # A photo caption with a supported video link is a download request, not a logo.
    caption = msg.caption or ''
    if SUPPORTED_RE.search(caption):
        return await on_text(update, _ctx)

    src = None
    try:
        if msg.photo:
            photo = msg.photo[-1]  # largest available size
            f = await photo.get_file()
            src = BASE / 'logo_incoming'
            await f.download_to_drive(custom_path=str(src))
        elif msg.document and (msg.document.mime_type or '').startswith('image/'):
            f = await msg.document.get_file()
            suffix = Path(msg.document.file_name or '.png').suffix or '.img'
            src = BASE / ('logo_incoming' + suffix)
            await f.download_to_drive(custom_path=str(src))
        else:
            await msg.reply_text('Send me an image (photo or file) to use as the logo.')
            return

        if src.stat().st_size == 0:
            raise RuntimeError('empty download')
        # Normalize whatever format we got (jpg/webp/gif/png) into a real PNG,
        # so ffmpeg never trips on an odd file extension.
        png = BASE / 'logo_incoming.png'
        ffmpeg_cmd('-i', str(src), '-frames:v', '1', str(png))
        saved = save_logo_image(png)
        for tmp in (src, png):
            tmp.unlink(missing_ok=True)
        if saved is None:
            await msg.reply_text(
                '⚠️ <b>That image looks like a blank/solid-color picture</b> — '
                'I kept your current logo.\nSend the actual logo image '
                '(e.g. the golden trident) as a <b>File</b> (📎 → File) for best quality.',
                parse_mode='HTML',
            )
            return
        # Best effort: if the new logo has a solid black background, make it
        # transparent so only the logo floats over the video (no black box).
        # backup=False: save_logo_image already made a timestamped backup.
        cleaned = False
        try:
            from prepare_logo import prepare_logo
            status, _msg = prepare_logo(LOGO, backup=False)
            cleaned = status in ('ok_converted', 'ok_transparent')
        except Exception:  # noqa: BLE001 - nice-to-have only
            pass
        await msg.reply_text(
            '✅ <b>Logo updated!</b> Saved as logo.png'
            + (' with a transparent background.' if cleaned else '.') + '\n'
            'Your next TikTok video will use this logo (top-left).\n'
            'Tip: send it as a <b>File</b> (📎 → File) for the highest quality.',
            parse_mode='HTML',
        )
    except Exception as exc:  # noqa: BLE001
        log.exception('Logo upload failed')
        if src is not None:
            src.unlink(missing_ok=True)
        (BASE / 'logo_incoming.png').unlink(missing_ok=True)
        await msg.reply_text(f'❌ Could not save the logo: {exc}')


def acquire_lock() -> bool:
    """Prevent two bot copies from running at once (they fight over Telegram)."""
    if LOCK_FILE.exists():
        try:
            pid = int(LOCK_FILE.read_text(encoding='utf-8').strip())
            try:
                os.kill(pid, 0)  # raises if the process is gone
            except OSError:
                LOCK_FILE.unlink(missing_ok=True)  # stale lock, take over
            else:
                return False  # another bot is alive
        except ValueError:
            LOCK_FILE.unlink(missing_ok=True)
    LOCK_FILE.write_text(str(os.getpid()), encoding='utf-8')
    return True


def release_lock():
    try:
        if LOCK_FILE.read_text(encoding='utf-8').strip() == str(os.getpid()):
            LOCK_FILE.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


BOT_VERSION = 'v2.7-multi'


# ----------------------------------------------------------------------------
# Text-to-speech helpers
# ----------------------------------------------------------------------------

def detect_tts_voice(text: str) -> str:
    """Pick a voice by sniffing the script of the text (Vietnamese needs
    special handling since it is Latin-based)."""
    for lang, (lo, hi) in TTS_SCRIPTS:
        if any(lo <= ord(ch) <= hi for ch in text):
            return TTS_VOICES[lang]
    if any(ch in TTS_VIETNAMESE_CHARS for ch in text):
        return TTS_VOICES['vi']
    return TTS_DEFAULT_VOICE


async def cmd_tts(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    """/tts <text> — convert text into a voice message. Use /tts km <text>
    (or th/vi/zh/id/ms/hi/en) to force a language; otherwise it is
    auto-detected from the characters."""
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text('🔒 Sorry, this bot is private.')
        return

    args = (update.message.text or '').split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        await update.message.reply_text(
            '🎙️ <b>Text-to-speech</b>\n\n'
            'Usage: <code>/tts hello world</code> — I\'ll send it as a voice message '
            '(language is auto-detected).\n\n'
            'Force a language with <code>lang:</code> prefix:\n'
            '<code>/tts km: សួស្តី</code> · <code>/tts th: สวัสดี</code> · '
            '<code>/tts vi: xin chào</code> · <code>/tts zh: 你好</code> · '
            '<code>/tts id: halo</code> · <code>/tts ms: hai</code> · '
            '<code>/tts hi: नमस्ते</code> · <code>/tts en: hello</code>',
            parse_mode='HTML',
        )
        return

    raw = args[1].strip()
    # Optional 2-letter language prefix with a colon so it can never clash with
    # normal words: /tts km: សួស្តី  (a bare "/tts hi there" stays English —
    # "hi" would otherwise look like the Hindi code).
    m = re.match(r'^([a-z]{2}):\s*(.+)$', raw, re.I)
    lang = m.group(1).lower() if m and m.group(1).lower() in TTS_VOICES else None
    text = m.group(2).strip() if lang else raw

    if not text:
        await update.message.reply_text('⚠️ Write some text after the command — e.g. <code>/tts hello</code>', parse_mode='HTML')
        return
    if len(text) > TTS_MAX_CHARS:
        await update.message.reply_text(
            f'⚠️ That\'s {len(text)} characters — maximum is {TTS_MAX_CHARS}. Send a shorter text.'
        )
        return

    voice = TTS_VOICES[lang] if lang else detect_tts_voice(text)
    lang_name = {'en': 'English', 'km': 'Khmer', 'th': 'Thai', 'vi': 'Vietnamese',
                 'zh': 'Chinese', 'id': 'Indonesian', 'ms': 'Malay', 'hi': 'Hindi'}
    label = lang_name.get(lang or '', 'auto-detected')

    status = await update.message.reply_text('🎙️ Speaking…')
    try:
        import edge_tts
    except ImportError:
        await status.edit_text('❌ TTS is not installed on this server yet (missing <code>edge-tts</code>).', parse_mode='HTML')
        return

    try:
        with tempfile.TemporaryDirectory(prefix='tts_') as tmp:
            mp3 = Path(tmp) / 'voice.mp3'
            # edge-tts is fully async (aiohttp) — awaiting it directly lets the
            # event loop keep polling while the network request is in flight.
            await edge_tts.Communicate(text, voice).save(str(mp3))
            await status.edit_text('📤 Sending…')
            with open(mp3, 'rb') as f:
                await _ctx.bot.send_audio(
                    chat_id=update.effective_chat.id,
                    audio=f,
                    title='🎙️ Text-to-Speech',
                    performer=f'Vam Bot · {label}',
                    caption=text[:200],
                )
            await status.edit_text(f'✅ Done — {label} voice · <code>{voice}</code>', parse_mode='HTML')
    except Exception as exc:  # noqa: BLE001 - surface the failure cleanly
        log.exception('TTS failed')
        await status.edit_text(f'❌ Could not make the voice message: {exc}')


async def cmd_start(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f'🎬 <b>TikTok Watermark Bot</b> <code>{BOT_VERSION}</code>\n\n'
        'Send me a <b>TikTok, Facebook or Instagram</b> link and I will:\n'
        '1️⃣ Ask you: <b>With Logo</b> or <b>Without Logo</b> (tap a button)\n'
        '2️⃣ Download the video\n'
        '3️⃣ Send it back to you\n\n'
        'Examples:\n'
        '<code>https://www.tiktok.com/@user/video/123456</code>\n'
        '<code>https://www.facebook.com/watch/?v=123456</code>\n'
        '<code>https://www.instagram.com/reel/abcdef/</code>\n\n'
        '🎙️ <b>Text-to-voice:</b> send <code>/tts hello</code> and I\'ll speak it back '
        'as a voice message (auto-detects language, or use <code>/tts km …</code>).',
        parse_mode='HTML',
    )


async def cmd_help(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        '<b>How it works</b>\n'
        'Send a TikTok / Facebook / Instagram link → tap <b>🎬 With Logo</b> '
        'or <b>🎥 Without Logo</b>.\n\n'
        '<b>Commands</b>\n'
        '/start — welcome\n'
        '/myid — your user ID\n'
        '/logo on|off — watermark on/off\n'
        '/size 12 — logo size as %% of video width\n'
        '/pos tr — tl | tr | bl | br\n'
        '/opacity 0.8 — logo transparency\n'
        '/hd 2 — upscale video 2x (1 = off, up to 4 = 4K)\n'
        '/tts hello — text to voice (auto language, or <code>/tts km …</code>)\n\n'
        '📷 <b>Set your logo:</b> just send me an image (photo or file) '
        'and I will save it as the watermark. Solid-color/blank images are '
        'rejected so a working logo is never overwritten by mistake.\n\n'
        '🔊 <b>Video has no sound / can\'t download?</b> TikTok sometimes blocks '
        'the audio, and Facebook/Instagram need a logged-in session for some '
        'videos. Fix: add a <code>cookies.txt</code> file (see the README, '
        'section "Fixing TikTok blocks with cookies.txt"). It also unlocks '
        'the full resolution.',
        parse_mode='HTML',
    )


async def cmd_myid(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    await update.message.reply_text(
        f'Your Telegram user ID: <code>{uid}</code>\n'
        'Put this number in <code>allowed_ids</code> in config.json '
        'to lock the bot to only you.',
        parse_mode='HTML',
    )


def make_setting_handlers():
    """Per-user settings (in memory; defaults come from config.json)."""
    store: dict[int, dict] = {}

    def get_settings(uid: int) -> dict:
        if uid not in store:
            store[uid] = {
                'watermark': bool(CONFIG.get('watermark_enabled', True)),
                'size': LOGO_SIZE,
                'opacity': LOGO_OPACITY,
                'pos': LOGO_POS,
                'upscale': float(CONFIG.get('upscale', 1.0)),
            }
        return store[uid]

    async def on_logo(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        if not is_allowed(update.effective_user.id):
            return
        arg = (update.message.text or '').split(maxsplit=1)
        val = arg[1].strip().lower() if len(arg) > 1 else 'on'
        s = get_settings(update.effective_user.id)
        s['watermark'] = val != 'off'
        await update.message.reply_text(
            f'✅ Watermark is now <b>{"ON" if s["watermark"] else "OFF"}</b>.',
            parse_mode='HTML',
        )

    async def on_size(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        if not is_allowed(update.effective_user.id):
            return
        arg = (update.message.text or '').split(maxsplit=1)
        if len(arg) < 2:
            await update.message.reply_text('Usage: /size 12  (percent of video width, 5–40)')
            return
        try:
            val = float(arg[1].strip())
        except ValueError:
            await update.message.reply_text('Usage: /size 12  (percent of video width, 5–40)')
            return
        s = get_settings(update.effective_user.id)
        s['size'] = max(5.0, min(40.0, val))
        await update.message.reply_text(
            f'✅ Logo size: <b>{s["size"]:.0f}%</b> of video width (auto-scales).',
            parse_mode='HTML',
        )

    async def on_pos(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        if not is_allowed(update.effective_user.id):
            return
        arg = (update.message.text or '').split(maxsplit=1)
        val = arg[1].strip().lower() if len(arg) > 1 else ''
        if val not in POSITIONS:
            await update.message.reply_text('Usage: /pos tl | tr | bl | br')
            return
        s = get_settings(update.effective_user.id)
        s['pos'] = val
        names = {'tl': 'top-left', 'tr': 'top-right', 'bl': 'bottom-left', 'br': 'bottom-right'}
        await update.message.reply_text(f'✅ Logo position: <b>{names[val]}</b>.', parse_mode='HTML')

    async def on_opacity(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        if not is_allowed(update.effective_user.id):
            return
        arg = (update.message.text or '').split(maxsplit=1)
        if len(arg) < 2:
            await update.message.reply_text('Usage: /opacity 0.8  (0.05 – 1.0)')
            return
        try:
            val = float(arg[1].strip())
        except ValueError:
            await update.message.reply_text('Usage: /opacity 0.8  (0.05 – 1.0)')
            return
        s = get_settings(update.effective_user.id)
        s['opacity'] = max(0.05, min(1.0, val))
        await update.message.reply_text(f'✅ Logo opacity: <b>{s["opacity"]:.2f}</b>.', parse_mode='HTML')

    async def on_hd(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        """/hd 2 — upscale the output video 2x (1/off = disabled, up to 4)."""
        if not is_allowed(update.effective_user.id):
            return
        arg = (update.message.text or '').split(maxsplit=1)
        val = arg[1].strip().lower() if len(arg) > 1 else '2'
        if val in ('off', '0', 'no', 'x1'):
            s = get_settings(update.effective_user.id)
            s['upscale'] = 1.0
            await update.message.reply_text('✅ HD upscale: <b>OFF</b> (original resolution).', parse_mode='HTML')
            return
        try:
            f = float(val)
        except ValueError:
            await update.message.reply_text('Usage: /hd 2  (1 = off, 2 = 2x HD, 3, 4 = 4K)')
            return
        s = get_settings(update.effective_user.id)
        s['upscale'] = max(1.0, min(4.0, f))
        if s['upscale'] <= 1.01:
            await update.message.reply_text('✅ HD upscale: <b>OFF</b> (original resolution).', parse_mode='HTML')
        else:
            await update.message.reply_text(
                f'✅ HD upscale: <b>{s["upscale"]:.1f}x</b> — your next video will be sharper.\n'
                'Note: files get bigger and processing takes a bit longer.',
                parse_mode='HTML',
            )

    return get_settings, (on_logo, on_size, on_pos, on_opacity, on_hd)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_allowed(user.id):
        await update.message.reply_text('🔒 Sorry, this bot is private.')
        return

    text = (update.message.text or '') + ' ' + (update.message.caption or '')
    url_match = URL_RE.search(text)
    if not url_match:
        await update.message.reply_text(
            'Send me a TikTok, Facebook or Instagram link, e.g. '
            '<code>https://www.tiktok.com/@user/video/123</code>',
            parse_mode='HTML',
        )
        return
    url = url_match.group(0)
    if not SUPPORTED_RE.search(url):
        await update.message.reply_text(
            'That link is not supported — send a link from '
            '<code>tiktok.com</code>, <code>facebook.com</code> or '
            '<code>instagram.com</code>.',
            parse_mode='HTML',
        )
        return

    if _settings_provider is None:
        await update.message.reply_text('Bot is still starting, try again in a moment.')
        return

    # Ask the user: with or without logo? The chosen answer applies only to
    # this one video — their saved /logo setting is left untouched.
    _pending_links[user.id] = url
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton('🎬 With Logo', callback_data='wm:on')],
        [InlineKeyboardButton('🎥 Without Logo', callback_data='wm:off')],
        [InlineKeyboardButton('❌ Cancel', callback_data='wm:cancel')],
    ])
    await update.message.reply_text(
        '🎬 Got it! How do you want the video?',
        reply_markup=keyboard,
    )


async def process_and_send(update: Update, ctx: ContextTypes.DEFAULT_TYPE, url: str, settings: dict, status):
    """Download -> watermark -> upload -> done message, editing `status` throughout."""
    # Editing the status message is never fatal: if the user deleted the
    # message, edits fail silently but the video still gets sent below.
    async def edit_status(text: str, parse_mode=None):
        try:
            await status.edit_text(text, parse_mode=parse_mode)
        except Exception:  # noqa: BLE001 - message may be gone, keep going
            pass

    try:
        with tempfile.TemporaryDirectory(prefix='twb_') as tmp:
            workdir = Path(tmp)
            loop = asyncio.get_running_loop()

            def progress(text: str):
                try:
                    asyncio.run_coroutine_threadsafe(status.edit_text(text), loop)
                except Exception:  # noqa: BLE001 - best-effort progress update
                    pass

            video, title = await asyncio.to_thread(download_video, url, workdir, progress)
            silent_src = not has_audio_stream(video)
            if silent_src:
                log.warning('No audio in download — TikTok withheld the audio stream for %s', url)
            await edit_status('🎨 Adding your logo…')

            # Encode runs in a worker thread; meanwhile ping the user every 30s
            # so a big video never looks "stuck".
            loop = asyncio.get_running_loop()
            encode_task = loop.run_in_executor(None, process_video, video, workdir, settings)
            out = thumb = None
            waited = 0
            while True:
                try:
                    out, thumb = await asyncio.wait_for(asyncio.shield(encode_task), timeout=30)
                    break
                except asyncio.TimeoutError:
                    waited += 30
                    await edit_status(
                        f'🎨 Adding your logo… still working ({waited // 60}:{waited % 60:02d}) — '
                        'big video on a small server, hang on!'
                    )
            await edit_status('📤 Uploading…')

            kwargs = {
                'chat_id': update.effective_chat.id,
                'video': open(out, 'rb'),
                'supports_streaming': True,
            }
            if thumb is not None:
                kwargs['thumbnail'] = open(thumb, 'rb')
            try:
                await ctx.bot.send_video(**kwargs)
            finally:
                for f in kwargs.values():
                    if hasattr(f, 'close'):
                        f.close()

            hd = float(settings.get('upscale', 1.0))
            note = ''
            if silent_src:
                if is_tiktok_url(url):
                    note = ('\n\n⚠️ <b>This video has no sound</b> — TikTok blocked the audio '
                            'even after the automatic fix. Try a different video, '
                            'or set up <code>cookies.txt</code> (see /help) for the most '
                            'reliable downloads.')
                else:
                    note = ('\n\n⚠️ <b>This video has no sound</b> — it came out silent. '
                            'Some Facebook/Instagram videos are silent, or need a '
                            'logged-in session (<code>cookies.txt</code>, see /help).')
            await edit_status(
                f'✅ Done! {out.stat().st_size / 1024 / 1024:.1f} MB\n'
                f'Watermark: {"ON" if settings["watermark"] else "OFF"} · '
                f'{settings["size"]:.0f}% size · opacity {settings["opacity"]:.2f}'
                + (f' · HD {hd:g}x' if hd > 1.01 else '')
                + note,
                parse_mode='HTML',
            )
    except Exception as exc:  # noqa: BLE001 - surface any failure to the user
        log.exception('Processing failed for %s', url)
        hint = ''
        err = str(exc)
        tiktok = is_tiktok_url(url)
        if tiktok and 'TikTok' in err and ('Unable to extract' in err or 'rehydration' in err or 'Unexpected response' in err):
            hint = ('\n\n💡 TikTok is blocking downloads from this computer for a moment '
                    '(rate limit). Try the <b>same link again in 1-2 minutes</b>.\n'
                    'If it keeps happening, set up <code>cookies.txt</code> — see the README, '
                    'section "Troubleshooting".')
        elif not tiktok and any(k in err.lower() for k in ('login required', 'log in', 'private account', 'sign in', 'authentication')):
            hint = ('\n\n🔒 This video needs a <b>logged-in account</b> — Facebook and '
                    'Instagram often require one. Fix: export a <code>cookies.txt</code> '
                    'from a logged-in browser session and put it in the bot folder '
                    '(see the README, section "Fixing TikTok blocks with cookies.txt").')
        elif 'Log in for access' in err or 'may not be comfortable' in err or 'comfortable for some audiences' in err:
            hint = ('\n\n🔞 This video is <b>age-restricted by TikTok</b> — TikTok only shows it '
                    'to logged-in accounts, so the bot can\'t download it without cookies.\n\n'
                    '<b>Fix (2 minutes):</b>\n'
                    '1. In Chrome, install the extension <b>"Get cookies.txt LOCALLY"</b>\n'
                    '2. Open tiktok.com and <b>log in</b>\n'
                    '3. Click the extension → <b>Export</b> → save as <code>cookies.txt</code>\n'
                    '4. Put it in the bot folder (same place as bot.py)\n'
                    '5. Restart the bot — age-restricted videos will now work')
        await edit_status(
            f'❌ Something went wrong:\n<code>{html.escape(err)}</code>{hint}\n\n'
            'Try the link again, or a different video.',
            parse_mode='HTML',
        )


async def on_choice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Inline button pressed: 'wm:on' / 'wm:off' / 'wm:cancel'."""
    q = update.callback_query
    await q.answer()
    user = q.from_user
    url = _pending_links.pop(user.id, None)

    if q.data == 'wm:cancel':
        try:
            await q.edit_message_text('❌ Cancelled.')
        except Exception:  # noqa: BLE001 - message may already be gone
            pass
        return

    if url is None:
        try:
            await q.edit_message_text('⏳ That request is no longer active — send the link again.')
        except Exception:  # noqa: BLE001
            pass
        return

    settings = dict(_settings_provider(user.id))
    settings['logo'] = LOGO
    settings['watermark'] = q.data == 'wm:on'
    try:
        await q.edit_message_text('⏳ Downloading video…')
    except Exception:  # noqa: BLE001 - message may be gone, keep going
        pass
    await process_and_send(update, ctx, url, settings, q.message)


def run_bot() -> None:
    global _settings_provider
    if not TOKEN or TOKEN.startswith('PASTE_'):
        print('❌ No bot token yet.')
        print('   1. Open Telegram → search @BotFather → /newbot → copy the token.')
        print('   2. Put it in config.json  ("token": "...").')
        print('   3. Run again.')
        sys.exit(1)
    if not LOGO.is_file():
        print(f'❌ Logo not found: {LOGO}')
        print('   Put your logo PNG in this folder and set "logo" in config.json.')
        sys.exit(1)

    if COOKIES_FILE:
        log.info('Using TikTok cookies from: %s', COOKIES_FILE)
    else:
        log.info('No cookies file — age-restricted TikTok videos will fail. See README.')

    # Optional logo auto-prepare: if enabled and the logo has a solid black
    # background, strip it so only the logo floats over videos (no black box).
    # Off by default so the full badge (dark background) is used, as requested.
    if CONFIG.get('logo_auto_transparent', False):
        try:
            from prepare_logo import prepare_logo
            status, msg = prepare_logo(LOGO)
            if status in ('ok_transparent', 'ok_converted', 'warn_keep'):
                log.info('Logo: %s', msg)
        except Exception as exc:  # noqa: BLE001 - never block startup
            log.warning('Logo auto-prepare skipped: %s', exc)

    if not acquire_lock():
        print('⚠️  The bot is already running in another window.')
        print('    Close that window first (or press Ctrl+C there), then start again.')
        sys.exit(1)
    atexit.register(release_lock)

    app = Application.builder() \
        .token(TOKEN) \
        .read_timeout(30).write_timeout(120).connect_timeout(30).pool_timeout(30) \
        .build()

    async def on_error(_update, context):
        log.error('Unhandled error: %s', context.error)

    app.add_error_handler(on_error)

    get_settings, (on_logo, on_size, on_pos, on_opacity, on_hd) = make_setting_handlers()
    _settings_provider = get_settings

    app.add_handler(CommandHandler('start', cmd_start))
    app.add_handler(CommandHandler('help', cmd_help))
    app.add_handler(CommandHandler('myid', cmd_myid))
    app.add_handler(CommandHandler('logo', on_logo))
    app.add_handler(CommandHandler('size', on_size))
    app.add_handler(CommandHandler('pos', on_pos))
    app.add_handler(CommandHandler('opacity', on_opacity))
    app.add_handler(CommandHandler('hd', on_hd))
    app.add_handler(CommandHandler('tts', cmd_tts))
    # Images received in chat become the watermark logo (registered BEFORE text
    # so a photo with a caption is treated as a logo, not a link).
    app.add_handler(MessageHandler(
        (filters.PHOTO | filters.Document.IMAGE) & ~filters.COMMAND, on_logo_image,
    ))
    app.add_handler(MessageHandler(
        (filters.TEXT | filters.CAPTION) & ~filters.COMMAND, on_text,
    ))
    # Inline buttons: "With Logo / Without Logo / Cancel" after a link.
    app.add_handler(CallbackQueryHandler(on_choice, pattern=r'^wm:'))

    print('🤖 Bot is running… (Ctrl+C to stop)')
    log.info('Started %s — link → With Logo/Without Logo buttons', BOT_VERSION)
    app.run_polling()


# ----------------------------------------------------------------------------
# CLI / self-test mode (no Telegram needed)
# ----------------------------------------------------------------------------

def run_selftest():
    print('🧪 Self-test: applying the logo to portrait (9:16), landscape (16:9) and square (1:1) videos…')
    if not LOGO.is_file():
        print(f'❌ Logo not found: {LOGO}')
        sys.exit(1)
    OUT_DIR.mkdir(exist_ok=True)
    settings = {
        'watermark': True, 'logo': LOGO,
        'size': float(LOGO_SIZE), 'opacity': LOGO_OPACITY, 'pos': LOGO_POS,
    }
    try:
        for name, (w, h) in {'portrait_9x16': (720, 1280), 'landscape_16x9': (1280, 720), 'square_1x1': (720, 720)}.items():
            with tempfile.TemporaryDirectory(prefix='twb_') as tmp:
                tdir = Path(tmp)
                src = tdir / 'src.mp4'
                ffmpeg_cmd(
                    '-f', 'lavfi', '-i', f'testsrc=duration=3:size={w}x{h}:rate=25',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                    str(src),
                )
                out, _ = process_video(src, tdir, settings)
                final = OUT_DIR / f'test_{name}_logo.mp4'
                out.replace(final)
                print(f'✅ {name} ({w}x{h}) → {final.name} ({final.stat().st_size / 1024:.0f} KB)')
    except FileNotFoundError:
        print('❌ ffmpeg not found on PATH. Install it from https://ffmpeg.org or gyan.dev')
        sys.exit(1)


def run_cli_url(url: str):
    print(f'🌐 Downloading + watermarking: {url}')
    OUT_DIR.mkdir(exist_ok=True)
    settings = {
        'watermark': True, 'logo': LOGO,
        'size': float(LOGO_SIZE), 'opacity': LOGO_OPACITY, 'pos': LOGO_POS,
    }
    try:
        with tempfile.TemporaryDirectory(prefix='twb_') as tmp:
            workdir = Path(tmp)
            video, title = download_video(url, workdir)
            out, thumb = process_video(video, workdir, settings)
            final = OUT_DIR / out.name
            out.replace(final)
            print(f'✅ Title: {title}')
            print(f'✅ Output: {final} ({final.stat().st_size / 1024 / 1024:.1f} MB)')
            if thumb:
                print(f'✅ Thumbnail: {thumb}')
    except FileNotFoundError:
        print('❌ ffmpeg not found on PATH. Install it from https://ffmpeg.org or gyan.dev')
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        log.exception('CLI download failed')
        print(f'❌ Failed: {exc}')


def main():
    parser = argparse.ArgumentParser(description='TikTok Watermark Bot')
    parser.add_argument('command', nargs='?', default='run', help='run | selftest | url')
    parser.add_argument('link', nargs='?', help='TikTok link for "url" mode')
    args = parser.parse_args()

    if args.command == 'selftest':
        run_selftest()
    elif args.command == 'url':
        if not args.link:
            print('Usage: python bot.py url <TIKTOK_LINK>')
            sys.exit(1)
        run_cli_url(args.link)
    else:
        run_bot()


if __name__ == '__main__':
    main()
