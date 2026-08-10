# 🎬 TikTok Watermark Bot

Paste a **TikTok, Facebook or Instagram** link into your Telegram chat → the
bot **asks whether you want the video with or without your logo** (tap a
button) → downloads the video, adds your logo if you chose it, and sends the
video back. Nothing else to do.

```
You:  https://www.tiktok.com/@someone/video/123456789
Bot:  🎬 Got it! How do you want the video?
      [🎬 With Logo]  [🎥 Without Logo]  [❌ Cancel]
You:  (tap 🎬 With Logo)
Bot:  ⏳ Downloading video…
      🎨 Adding your logo…
      📤 Uploading…
      ✅ Done! [video with your logo attached]

The button choice applies to that one video only — your saved /logo setting
stays untouched. The returned video keeps the **original resolution, frame
rate and roughly the original file size** (the encoder uses a quality preset
at ~1.2x the source bitrate so the video looks like the original instead of
losing quality; audio is copied untouched).
```

## 1. Setup (on this PC)

You need: **Python 3.10+**, **ffmpeg** (on PATH), and the files in this folder.

```bash
pip install -r requirements.txt
```

Create the bot token:

1. Open Telegram → search **@BotFather** → send `/newbot`
2. Pick a name and username → BotFather gives you a **token**
3. Put the token in **`config.json`** → `"token": "123456:ABC-DEF..."`

Optional (recommended): lock the bot to only you.

1. Run the bot once, message it `/myid` → it replies with your Telegram user ID
2. Put that number in `config.json` → `"allowed_ids": [123456789]`
   (leave `[]` to let anyone use the bot)

Start it — either double-click **`START BOT.bat`** or run:

```bash
python bot.py
```

That's it. Send a TikTok, Facebook or Instagram link to your bot and it answers with the watermarked video.

> 🌐 Supported sites: `tiktok.com` · `douyin.com` · `facebook.com` / `fb.watch` · `instagram.com` / `instagr.am`.
> TikTok gets the automatic anti-block retries + no-cookies mirror fallback; Facebook/Instagram videos that
> require a logged-in account need a `cookies.txt` (see Troubleshooting).

## 2. Commands

| Command | What it does |
|---|---|
| `/start` | Welcome + how to use |
| `/help` | All commands |
| `/myid` | Your Telegram user ID (for `allowed_ids`) |
| `/logo on` / `/logo off` | Turn the watermark on/off |
| `/size 12` | Logo size as % of video width (5–40) — auto-scales for every video |
| `/pos tr` | Corner: `tl` `tr` `bl` `br` |
| `/opacity 0.8` | Logo transparency (0.05–1.0) |
| `/hd 2` | Upscale the video 2x (1 = off, up to 4 = 4K) — sharper output, bigger file |
| `/tts hello` | **Text to voice** — converts any text into a voice message (free Microsoft neural voices, auto language detection) |
| *(send an image)* | Set the watermark logo — just send a photo or file to the bot |

## 2b. Text-to-voice 🎙️

Send `/tts <text>` and the bot replies with a natural voice message. The language
is **auto-detected** from the characters, or you can force one with a 2-letter prefix:

| Code | Language |
|---|---|
| `/tts km: សួស្តី` | Khmer |
| `/tts th: สวัสดี` | Thai |
| `/tts vi: xin chào` | Vietnamese |
| `/tts zh: 你好` | Chinese |
| `/tts id: halo` | Indonesian |
| `/tts ms: hai` | Malay |
| `/tts hi: नमस्ते` | Hindi |
| `/tts en: hello` | English (default) |

Powered by [edge-tts](https://github.com/rany2/edge-tts) (Microsoft Edge neural
voices) — free, no API key, no account. Works on the server too, nothing to set up.

## 3. Your logo (the watermark)

### Easiest way — send it to the bot 🎨

1. Open your bot in Telegram (e.g. **@Vamlogo_bot**)
2. **Send it your logo image** — as a photo or as a file (📎 → File is best for quality)
3. The bot replies <b>"✅ Logo updated!"</b> — done! No files, no folders.

> 🛡️ The bot **rejects blank/solid-color images** so a working logo can never
> be overwritten by a broken picture by accident. If your image looks like a
> flat rectangle of one color, it won't be accepted — send the real logo instead.

### Or, put the file in the folder manually

Drop any logo image into this folder as **`logo.png`** (or change `"logo"` in config.json).
Sending a new logo through Telegram automatically backs up the old one as
`logo_backup_<timestamp>.png` (last 5 kept).
Defaults are set to match the badge look you showed:

- **Position: top-left corner** by default (`"logo_position": "tl"`).
- **The full badge is kept as-is** (`"logo_auto_transparent": false`) —
  the dark background is part of the design, like a brand badge.
- Want only the logo floating (no dark box)? Set `"logo_auto_transparent": true`
  (black backgrounds are auto-removed; the original is backed up first), or run
  `python prepare_logo.py` manually.
- Per-chat controls: `/pos tl|tr|bl|br`, `/size 140`, `/opacity 0.8`.
- If the background is **not** black and auto-convert is on, the bot warns you and
  uses the image as-is.

## 4. config.json options

| Key | Meaning |
|---|---|
| `token` | Your BotFather token |
| `allowed_ids` | Telegram IDs allowed to use the bot (`[]` = everyone) |
| `logo` | Watermark PNG file (transparent background works best) |
| `logo_size` | Logo size as **% of video width** (5–40). Default 12 = auto-scales to look the same on every video size/orientation |
| `logo_opacity` | Default opacity 0.05–1.0 |
| `logo_position` | Default corner: `tl` (top-left) `tr` `bl` `br` |
| `logo_auto_transparent` | Auto-remove a black logo background (badge look off)? Default `false` |
| `watermark_enabled` | Watermark on by default? |
| `encode_preset` | Speed/quality: `faster` (default, good balance) · `medium` (best quality, slower) · `veryfast`/`ultrafast` (fastest) |
| `upscale` | Default upscale factor: `1` (off), `2`, `3`, `4` (4K) |
| `max_upload_mb` | Telegram upload limit guard (bots: 50 MB max) |
| `cookies_file` | Optional path to a cookies.txt if TikTok blocks you |

## 5. Testing without Telegram

```bash
python bot.py selftest        # makes a test video + applies the logo → out/
python bot.py url <LINK>      # downloads + watermarks any link → out/
```

## 6. Running on a free server (24/7, $0/month)

The same code deploys anywhere that can run a Docker container with ffmpeg.
The folder already includes a `Dockerfile`, `.gitignore` and `.dockerignore` —
ready for deployment.

### Option A — Northflank (free tier, runs 24/7) ⭐ recommended

1. **Push this folder to GitHub**
   - Create a repo at github.com/new (private is fine) and follow the instructions
   - From this folder:
     ```
     git init
     git add .
     git commit -m "first deploy"
     git branch -M main
     git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
     git push -u origin main
     ```
2. **Create a Northflank account** → northflank.com (free Sandbox tier, 24/7 compute).
   A credit/debit card is required to verify your identity — it's never charged.
3. **New Project → Add Service → Git** → connect GitHub → pick your repo
4. Northflank auto-detects the `Dockerfile` (installs ffmpeg + yt-dlp nightly)
5. **Set the bot token as a secret** (recommended):
   - In the service → **Configuration → Environment** → add variable
   - Key: `BOT_TOKEN` · Value: your BotFather token
   - The bot uses `BOT_TOKEN` first, then falls back to `config.json`
6. **Deploy** → after the build finishes, your bot is live 24/7

> 🔒 <b>Note:</b> your `config.json` contains the real bot token (needed as a
> fallback for local use). Keep the GitHub repo <b>private</b>. If you ever
> share or make the repo public, revoke the token with @BotFather → /revoke
> and generate a new one.

That's it — send a TikTok link to your bot and it works around the clock.

### Option B — Oracle Cloud "Always Free" VM (most powerful free option)
1. Sign up at oracle.com/cloud/free (needs a card for identity, never charged)
2. Create an **Always Free** Ubuntu VM (the ARM Ampere shape: 2 OCPUs / 12 GB RAM)
3. On the VM:
   ```
   sudo apt update && sudo apt install -y ffmpeg python3-pip git
   git clone https://github.com/YOUR_USER/YOUR_REPO.git && cd YOUR_REPO
   pip install -r requirements.txt
   BOT_TOKEN=123:ABC python3 bot.py   # or set it in config.json
   ```
4. Keep it running after you close SSH: use `tmux` or a systemd service
   (the bot polls Telegram constantly, so it won't be reclaimed as idle)

**Tip for any server:** if TikTok starts blocking downloads, the Dockerfile already
installs the yt-dlp nightly build (which has the newest fixes). If you still hit
blocks, set `cookies_file` to a `cookies.txt` uploaded next to `bot.py` — or
export one from your browser.

## 7. Troubleshooting

| Problem | Fix |
|---|---|
| `❌ ffmpeg not found` | Install ffmpeg and add its `bin` folder to PATH, restart terminal |
| `TikTok ... Unable to extract ... / Unexpected response ...` | TikTok is blocking/rate-limiting downloads. Wait 1-2 min and try again (the bot now retries + falls back automatically). If it keeps happening, set up **cookies.txt** (below) — it fixes most blocks |
| `Confirm you are on the latest version` | TikTok changed their site; run `UPDATE YT-DLP.bat` (installs the newest nightly build that has the fix) |
| `This post may not be comfortable... Log in for access` | The video is **age-restricted** by TikTok — only logged-in accounts can see it. Set up **cookies.txt** (below) from a logged-in TikTok account and it will work |
| Bot replies but no video | Video is over 50 MB — bot auto-shrinks, but Telegram may still refuse; try another video |
| Private TikTok account videos | TikTok may block downloads; needs cookies |

> 🔇 **No sound on some videos?** TikTok sometimes withholds the audio on
> public download links (especially when rate-limiting). The bot now **automatically
> retries through a public mirror API** (tikwm.com) which returns the full
> video with sound — no cookies needed. Note: that means silent-video links
> are forwarded to a third-party mirror service, and fallback videos come out
> slightly smaller (sound > resolution).

### Fixing TikTok blocks with cookies.txt (recommended)

1. In **Chrome/Edge**, install the **"Get cookies.txt LOCALLY"** extension
2. Open **TikTok** in that browser and log in (or at least visit tiktok.com)
3. Click the extension icon → **Export** → save the file as `cookies.txt`
4. Move it into this bot folder and set in `config.json`: `"cookies_file": "cookies.txt"`
5. Restart the bot — downloads become much more reliable
