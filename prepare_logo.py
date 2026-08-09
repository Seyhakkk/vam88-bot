#!/usr/bin/env python3
"""
Prepare a logo for watermarking.

If the logo has a solid BLACK background (like most brand logos), this script
removes the background so only the logo itself floats over the video.
If the logo already has transparency, it is left untouched.
The original file is backed up first.

Usage:
  python prepare_logo.py                 # prepares logo.png in this folder
  python prepare_logo.py my_logo.jpg     # prepares a specific file -> writes logo.png
  python prepare_logo.py --no-backup ... # skip creating a backup
"""
import shutil
import subprocess
import sys
from pathlib import Path

# Windows consoles often use cp1252 — force UTF-8 so emoji/logs print safely.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, ValueError):
        pass

BASE = Path(__file__).resolve().parent
BACKUP_SUFFIX = '_backup'


def run(cmd):
    return subprocess.run(cmd, capture_output=True)


def probe(path: Path) -> tuple[int, int, str]:
    out = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
               '-show_entries', 'stream=width,height,pix_fmt', '-of', 'csv=p=0', str(path)])
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError('Cannot read image: ' + str(path))
    w, h, pix = out.stdout.decode().strip().split(',')
    return int(w), int(h), pix


def corner_rgba(path: Path, w: int, h: int, x: int, y: int) -> tuple[int, int, int, int]:
    out = run(['ffmpeg', '-v', 'error', '-i', str(path),
               '-vf', f'crop=8:8:{x}:{y},scale=1:1',
               '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'])
    if not out.stdout or len(out.stdout) < 4:
        return (0, 0, 0, 0)
    r, g, b, a = out.stdout[:4]
    return (r, g, b, a)


def corners(path: Path) -> tuple[bool, bool]:
    """Return (has_transparency, black_background) by sampling the 4 corners."""
    w, h, pix = probe(path)
    has_alpha = 'a' in pix
    pts = [(0, 0), (w - 8, 0), (0, h - 8), (w - 8, h - 8)]
    transparent, black = 0, 0
    for x, y in pts:
        r, g, b, a = corner_rgba(path, w, h, x, y)
        if a < 240:
            transparent += 1
        elif r <= 30 and g <= 30 and b <= 30:
            black += 1
    return transparent >= 2, black >= 3


def make_transparent(src: Path, dst: Path) -> None:
    """chromakey pure black -> alpha, output rgba PNG (scaled down to <=600px wide)."""
    cmd = [
        'ffmpeg', '-y', '-i', str(src),
        '-filter_complex',
        "[0:v]chromakey=0x000000:0.12:0.15,format=rgba,scale='min(600,iw)':-2[out]",
        '-map', '[out]', '-c:v', 'png', str(dst),
    ]
    res = run(cmd)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode('utf-8', errors='replace')[-600:])


def prepare_logo(src, dst=None, backup=True):
    """
    Ensure src is a transparent watermark PNG (dst defaults to logo.png).
    Returns (status, message):
      'ok_transparent' - already transparent, unchanged
      'ok_converted'   - black background removed -> dst
      'warn_keep'      - non-black background detected; left unchanged
      'missing'        - source file not found
    """
    src = Path(src)
    dst = Path(dst) if dst else BASE / 'logo.png'
    if not src.is_file():
        return 'missing', f'Logo file not found: {src}'

    try:
        transparent, black_bg = corners(src)
    except RuntimeError as exc:
        return 'warn_keep', str(exc)

    if transparent:
        if src.resolve() != dst.resolve():
            if backup and dst.is_file():
                shutil.copy2(dst, dst.with_name(dst.stem + BACKUP_SUFFIX + dst.suffix))
            shutil.copy2(src, dst)
        return 'ok_transparent', 'Logo already transparent — ready to use.'

    if not black_bg:
        return 'warn_keep', (
            'Logo background is not solid black — nothing removed automatically. '
            'It will be used as-is (may show a background box on the video). '
            'For a clean watermark, send a transparent PNG or one with a pure black background.'
        )

    if backup and dst.is_file():
        shutil.copy2(dst, dst.with_name(dst.stem + BACKUP_SUFFIX + dst.suffix))

    tmp = dst.with_suffix('.tmp.png')
    try:
        make_transparent(src, tmp)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
    return 'ok_converted', f'Black background removed → {dst.name} (transparent).'


def main():
    args = [a for a in sys.argv[1:]]
    backup = '--no-backup' not in args
    args = [a for a in args if a != '--no-backup']
    src = Path(args[0]) if args else BASE / 'logo.png'

    status, msg = prepare_logo(src, BASE / 'logo.png', backup=backup)
    if status == 'ok_transparent':
        print('✅', msg)
    elif status == 'ok_converted':
        print('✅', msg)
    elif status == 'warn_keep':
        print('⚠️', msg)
    else:
        print('❌', msg)
        sys.exit(1)


if __name__ == '__main__':
    main()
