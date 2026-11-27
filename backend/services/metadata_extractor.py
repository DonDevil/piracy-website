"""Metadata extraction: filename parsing, FFprobe, sidecar files and poster artwork.

Nothing here invents facts. Values come from the filename, the container/stream metadata,
optional sidecar files written by the operator, or are left at neutral fallbacks.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

log = logging.getLogger(__name__)

MIME_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/x-matroska", ".webm": "video/webm",
    ".avi": "video/x-msvideo", ".mov": "video/quicktime", ".ts": "video/mp2t",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".vob": "video/mpeg",
}
ARTWORK_EXTS = (".jpg", ".jpeg", ".png", ".webp")

LANGUAGE_TOKENS = {
    "tamil": "Tamil", "telugu": "Telugu", "malayalam": "Malayalam", "hindi": "Hindi", "hin": "Hindi",
    "english": "English", "eng": "English", "kannada": "Kannada", "japanese": "Japanese",
    "korean": "Korean", "dual": "Dual Audio",
}
ISO639 = {
    "tam": "Tamil", "tel": "Telugu", "mal": "Malayalam", "hin": "Hindi", "eng": "English",
    "kan": "Kannada", "jpn": "Japanese", "kor": "Korean", "chi": "Chinese", "zho": "Chinese",
    "fre": "French", "fra": "French", "spa": "Spanish", "ger": "German", "deu": "German",
    "ita": "Italian", "rus": "Russian", "ara": "Arabic",
}
JUNK = {
    "2160p", "1080p", "720p", "480p", "360p", "4k", "uhd", "hd", "hq", "fhd", "hdrip", "webrip",
    "web", "dl", "web-dl", "webdl", "bluray", "brrip", "bdrip", "dvdrip", "dvdscr", "hdtv",
    "hevc", "x264", "x265", "h264", "h265", "avc", "10bit", "8bit", "amzn", "nf", "dsnp",
    "ddp5", "ddp", "dd5", "aac", "ac3", "eac3", "original", "it", "pc", "esub", "esubs",
    "proper", "repack", "uncut", "extended", "hdr", "remux",
}
JUNK_PHRASES = [r"full\s+movie", r"single\s+part", r"\(\s*\d+(?:\.\d+)?\s*[gm]b\s*\)"]
SMALL_WORDS = {"a", "an", "and", "of", "the", "in", "on", "at", "to", "for", "with", "or"}
YEAR_RE = re.compile(r"(?<!\d)(19[3-9]\d|20[0-4]\d)(?!\d)")


@dataclass
class ParsedName:
    title: str
    year: int | None = None
    languages: list[str] = field(default_factory=list)
    resolution_tag: str | None = None


def _smart_title(text: str) -> str:
    words = text.split()
    out = []
    for i, w in enumerate(words):
        out.append(w if (i and w in SMALL_WORDS) else w[:1].upper() + w[1:])
    return " ".join(out)


def parse_filename(filename: str) -> ParsedName:
    stem = Path(filename).stem
    s = stem.replace("_", " ")
    if " " not in s and s.count(".") >= 3:
        s = s.replace(".", " ")
    s = re.sub(r"^@\S+\s*[-–]?\s*", "", s)                     # leading @channel tag
    s = re.sub(r"\s@\S+\s*$", "", s)                           # trailing @channel tag
    s = re.sub(r"^[\w-]+\.(mobi|com|net|org|in|cc|co|me|io|xyz|site|link|fun|tv)\s*[-–]+\s*",
               "", s, flags=re.I)                              # leading "site.tld - " prefix
    for phrase in JUNK_PHRASES:
        s = re.sub(phrase, " ", s, flags=re.I)

    languages: list[str] = []
    for tok in re.findall(r"[A-Za-z]+", s):
        lang = LANGUAGE_TOKENS.get(tok.lower())
        if lang and lang not in languages and tok.lower() not in ("it",):
            # only treat as a language tag when it appears after the title (see below)
            languages.append(lang)
    res = re.search(r"(?<!\d)(2160p|1080p|720p|480p|4k)(?!\w)", s, flags=re.I)
    episode = None
    m_ep = re.search(r"season\s*(\d+).*?ep(?:i|isode)?\s*(\d+)", s, flags=re.I) or \
        re.search(r"\bS(\d{1,2})E(\d{1,3})\b", s, flags=re.I)
    if m_ep:
        episode = f"S{int(m_ep.group(1)):02d}E{int(m_ep.group(2)):02d}"

    year = None
    title_part = s
    years = [m for m in YEAR_RE.finditer(s) if m.start() > 0]
    if years:
        # Prefer a bracketed year, else the last plain year (titles may contain numbers).
        bracketed = [m for m in years if s[max(0, m.start() - 1)] in "([" ]
        m = bracketed[0] if bracketed else years[-1]
        year = int(m.group(1))
        title_part = s[: m.start()]
    else:
        tokens = s.split()
        cut = len(tokens)
        for i, tok in enumerate(tokens):
            low = tok.strip("()[]").lower()
            if i and (low in JUNK or low in LANGUAGE_TOKENS):
                cut = i
                break
        title_part = " ".join(tokens[:cut])

    # Remove junk tokens / language tags that ended up in the title part.
    kept = []
    for tok in title_part.split():
        low = tok.strip("()[]").lower()
        if low in JUNK or (low in LANGUAGE_TOKENS and kept):
            continue
        kept.append(tok)
    title = " ".join(kept)
    title = re.sub(r"[\(\[]\s*[\)\]]", " ", title)            # empty brackets
    title = re.sub(r"[\(\[\-–\s]+$", "", title)                # dangling separators
    title = re.sub(r"\s{2,}", " ", title).strip(" -–.")
    if episode and episode not in title:
        title = f"{title} {episode}"
    if not title:
        title = stem
    if title.islower():
        title = _smart_title(title)
    # Language tags only count if they were not part of the final title text.
    title_words = {w.lower() for w in re.findall(r"[A-Za-z]+", title)}
    languages = [l for l in languages
                 if not any(k in title_words for k, v in LANGUAGE_TOKENS.items() if v == l)]
    return ParsedName(title=title, year=year, languages=languages,
                      resolution_tag=res.group(1).lower() if res else None)


# --------------------------------------------------------------------------- ffprobe
@dataclass
class ProbeResult:
    container: str | None = None
    duration_s: float | None = None
    width: int | None = None
    height: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    frame_rate: float | None = None
    bit_rate: int | None = None
    audio_languages: list[str] = field(default_factory=list)
    tags: dict = field(default_factory=dict)
    error: str | None = None


def _rate(value: str | None) -> float | None:
    if not value or value in ("0/0", "0"):
        return None
    try:
        return round(float(Fraction(value)), 3)
    except (ValueError, ZeroDivisionError):
        return None


def ffprobe(path: Path, timeout: int = 30) -> ProbeResult:
    cmd = ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return ProbeResult(error="ffprobe not installed")
    except subprocess.TimeoutExpired:
        return ProbeResult(error=f"ffprobe timed out after {timeout}s")
    if proc.returncode != 0:
        return ProbeResult(error=proc.stderr.decode(errors="replace").strip()[:500] or "ffprobe failed")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return ProbeResult(error=f"unparseable ffprobe output: {exc}")
    fmt = data.get("format", {})
    res = ProbeResult(container=fmt.get("format_name"), tags={k.lower(): v for k, v in (fmt.get("tags") or {}).items()})
    try:
        res.duration_s = round(float(fmt["duration"]), 3) if fmt.get("duration") else None
        res.bit_rate = int(fmt["bit_rate"]) if fmt.get("bit_rate") else None
    except ValueError:
        pass
    for st in data.get("streams", []):
        kind = st.get("codec_type")
        disposition = st.get("disposition") or {}
        if kind == "video" and res.video_codec is None and not disposition.get("attached_pic"):
            res.video_codec = st.get("codec_name")
            res.width, res.height = st.get("width"), st.get("height")
            res.frame_rate = _rate(st.get("avg_frame_rate")) or _rate(st.get("r_frame_rate"))
            if res.duration_s is None and st.get("duration"):
                res.duration_s = round(float(st["duration"]), 3)
        elif kind == "audio":
            if res.audio_codec is None:
                res.audio_codec = st.get("codec_name")
            lang = (st.get("tags") or {}).get("language")
            if lang and lang != "und":
                name = ISO639.get(lang.lower(), lang)
                if name not in res.audio_languages:
                    res.audio_languages.append(name)
    return res


def fingerprint(path: Path, size: int) -> str:
    """Cheap content fingerprint (reads 128 KiB) used to recognise renamed files."""
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as fh:
        h.update(fh.read(65536))
        if size > 131072:
            fh.seek(size - 65536)
        h.update(fh.read(65536))
    return h.hexdigest()


# --------------------------------------------------------------------------- sidecars
def read_sidecar(video: Path) -> dict:
    """Operator-provided metadata next to the video: <name>.json or Kodi-style <name>.nfo."""
    out: dict = {}
    js = video.with_suffix(".json")
    if js.is_file():
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
            for key in ("title", "year", "genre", "language", "description", "cast"):
                if data.get(key):
                    out[key] = data[key]
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable sidecar %s: %s", js, exc)
    nfo = video.with_suffix(".nfo")
    if not out and nfo.is_file():
        try:
            root = ET.fromstring(nfo.read_text(encoding="utf-8", errors="replace"))
            def text(tag):
                el = root.find(tag)
                return el.text.strip() if el is not None and el.text else None
            for key, tag in (("title", "title"), ("year", "year"), ("genre", "genre"), ("description", "plot")):
                if text(tag):
                    out[key] = text(tag)
            actors = [a.findtext("name") for a in root.findall("actor") if a.findtext("name")]
            if actors:
                out["cast"] = ", ".join(actors)
        except (OSError, ET.ParseError) as exc:
            log.warning("Ignoring unreadable NFO %s: %s", nfo, exc)
    if isinstance(out.get("cast"), list):
        out["cast"] = ", ".join(map(str, out["cast"]))
    if isinstance(out.get("genre"), list):
        out["genre"] = ", ".join(map(str, out["genre"]))
    if "year" in out:
        try:
            out["year"] = int(str(out["year"])[:4])
        except ValueError:
            out.pop("year")
    return out


def describe(parsed: ParsedName, probe: ProbeResult) -> str:
    """Neutral, factual description built only from technical metadata."""
    desc = probe.tags.get("description") or probe.tags.get("synopsis") or probe.tags.get("comment")
    if desc and len(desc) > 20:
        return desc.strip()
    return ""


def quality_label(height: int | None, width: int | None = None) -> str:
    """Quality class from the frame size. Widescreen/cropped films (e.g. 1920x800) are classified by
    their width as well, so a 1920-wide encode counts as 1080p."""
    if not height:
        return "Unknown"
    height = max(height, int((width or 0) * 9 / 16))
    if height >= 2000:
        return "4K"
    if height >= 1000:
        return "1080p"
    if height >= 700:
        return "720p"
    if height >= 470:
        return "480p"
    return "SD"


# --------------------------------------------------------------------------- posters
def find_local_artwork(video: Path, single_video_in_dir: bool) -> Path | None:
    stem = video.stem
    candidates = []
    for ext in ARTWORK_EXTS:
        candidates += [video.with_suffix(ext), video.with_name(f"{stem}-poster{ext}"),
                       video.with_name(f"{stem}.poster{ext}")]
        if single_video_in_dir:
            candidates += [video.with_name(f"{n}{ext}") for n in ("poster", "folder", "cover")]
    for c in candidates:
        if c.is_file() and c.stat().st_size > 0:
            return c
    return None


def generate_thumbnail(video: Path, out: Path, duration: float | None, width: int, height: int,
                       seek_fraction: float, max_seek: int, timeout: int) -> bool:
    seek = min((duration or 60) * seek_fraction, max_seek)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.jpg")
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
          f"crop={width}:{height},format=yuvj420p")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{seek:.2f}",
           "-i", str(video), "-frames:v", "1", "-an", "-sn", "-vf", vf, "-q:v", "4", str(tmp)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        log.warning("Thumbnail generation failed for %s: %s", video.name, exc)
        tmp.unlink(missing_ok=True)
        return False
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        log.warning("Thumbnail generation failed for %s: %s", video.name,
                    proc.stderr.decode(errors="replace")[:300])
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(out)
    return True


PALETTE = [("#1f2a44", "#e50914"), ("#2b1d3a", "#f5c518"), ("#13293d", "#3dd6d0"),
           ("#3a1f1f", "#ff8a3d"), ("#1d3a2b", "#7bd389"), ("#2e2e2e", "#c792ea")]


def placeholder_svg(title: str, year: int | None, width: int = 320, height: int = 480) -> str:
    """Consistent generated placeholder poster (no external artwork)."""
    idx = int(hashlib.md5(title.encode()).hexdigest(), 16) % len(PALETTE)
    bg, accent = PALETTE[idx]
    words, lines, cur = title.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > 16 and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    lines = lines[:5]
    tspans = "".join(
        f'<tspan x="50%" dy="{0 if i == 0 else 34}">{html.escape(l)}</tspan>' for i, l in enumerate(lines))
    y0 = height / 2 - (len(lines) - 1) * 17
    yr = f'<text x="50%" y="{height - 60}" fill="{accent}" font-size="22" text-anchor="middle">{year}</text>' if year else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}"><defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="{bg}"/><stop offset="1" stop-color="#0b0b0f"/></linearGradient></defs>'
            f'<rect width="100%" height="100%" fill="url(#g)"/>'
            f'<rect x="12" y="12" width="{width - 24}" height="{height - 24}" fill="none" stroke="{accent}" stroke-opacity=".35"/>'
            f'<text x="50%" y="48" fill="{accent}" font-family="Arial,Helvetica,sans-serif" font-size="16" '
            f'font-weight="bold" text-anchor="middle" letter-spacing="4">FILMHUB</text>'
            f'<text x="50%" y="{y0}" fill="#ffffff" font-family="Arial,Helvetica,sans-serif" font-size="28" '
            f'font-weight="bold" text-anchor="middle">{tspans}</text>{yr}</svg>')
