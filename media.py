from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
WHISPER = RUNTIME / "whisper-small"
DEFAULT_BACKGROUND = ROOT / "assets" / "rings.mp4"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
THREADS = min(8, os.cpu_count() or 4)
LOOP_IMAGES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
INTERVIEW_SHARES = (60, 70, 75, 50)
DEFAULT_INTERVIEW_SHARE = 50


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Clip:
    start: float
    end: float
    title: str
    kind: str = "Ручной"
    reason: str = ""
    score: int = 0


def tool(name):
    executable = shutil.which(name)
    if executable:
        return executable
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        link = Path(local_appdata) / "Microsoft" / "WinGet" / "Links" / f"{name}.exe"
        if link.is_file():
            return str(link)
    raise RuntimeError(f"Не найден {name}. Проверь установку FFmpeg.")


def command(args, **options):
    return subprocess.run(
        [str(arg) for arg in args], capture_output=True, encoding="utf-8",
        errors="replace", creationflags=HIDDEN, **options,
    )


def probe(path):
    if not path.is_file():
        raise ValueError(f"Файл не найден\n{path}")
    result = command([tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
    if result.returncode:
        raise ValueError(f"Не удалось открыть «{path.name}»\n{result.stderr.strip()}")
    return json.loads(result.stdout)


def interview_duration(path):
    meta = probe(path)
    types = {s["codec_type"] for s in meta["streams"] if not s.get("disposition", {}).get("attached_pic")}
    if not {"video", "audio"}.issubset(types):
        raise ValueError("В интервью нужны видео и звуковая дорожка.")
    duration = float(meta["format"].get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Не удалось определить длину интервью.")
    return duration


def transcribe(source, duration, language, progress, cancelled):
    from faster_whisper import WhisperModel

    stat = source.stat()
    fingerprint = f"small-v2\n{source.resolve()}\n{stat.st_size}\n{stat.st_mtime_ns}\n{language}"
    digest = hashlib.sha256(fingerprint.encode()).hexdigest()[:24]
    cache = RUNTIME / "transcripts" / f"{digest}.json"
    if cache.is_file():
        try:
            words = [Word(**item) for item in json.loads(cache.read_text(encoding="utf-8"))]
            if words:
                progress("Расшифровка найдена на диске", 60)
                return words
        except (ValueError, TypeError):
            pass

    if not (WHISPER / "model.bin").is_file():
        raise RuntimeError("На компьютере нет модели Whisper. Запусти setup.ps1.")
    progress("Загружаю модель распознавания речи", 2)
    model = WhisperModel(str(WHISPER), device="cpu", compute_type="int8",
                         cpu_threads=THREADS, local_files_only=True)
    segments, _ = model.transcribe(
        str(source), language=language or None, word_timestamps=True, vad_filter=True,
        beam_size=4, condition_on_previous_text=False,
        hallucination_silence_threshold=2, vad_parameters={"min_silence_duration_ms": 400},
    )
    words = []
    for segment in segments:
        cancelled()
        for word in segment.words or ():
            text = word.word.strip()
            if text and word.start < duration:
                words.append(Word(max(0, word.start), min(duration, word.end), text))
        done = min(duration, segment.end)
        progress(f"Расшифровка {timestamp(done)} / {timestamp(duration)}", 4 + 56 * done / duration)
    if not words:
        raise ValueError("В видео не удалось распознать речь. Проверь звук и выбранный язык.")
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache.parent, encoding="utf-8", mode="w", delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps([asdict(word) for word in words], ensure_ascii=False), encoding="utf-8")
        temporary.replace(cache)
    finally:
        temporary.unlink(missing_ok=True)
    return words


def timestamp(seconds):
    milliseconds = round(seconds * 1000)
    whole, fraction = divmod(milliseconds, 1000)
    minutes, second = divmod(whole, 60)
    hours, minute = divmod(minutes, 60)
    prefix = f"{hours:02}:" if hours else ""
    return f"{prefix}{minute:02}:{second:02}.{fraction:03}"


def parse_time(value):
    parts = value.strip().replace(",", ".").split(":")
    if not 1 <= len(parts) <= 3 or any(not re.fullmatch(r"\d+(?:\.\d+)?", part) for part in parts):
        raise ValueError("Введи время в секундах или в формате ММ:СС.мс.")
    numbers = list(map(float, parts))
    if len(parts) > 1 and (any("." in part for part in parts[:-1]) or any(num >= 60 for num in numbers[1:])):
        raise ValueError("Минуты и секунды после двоеточия должны быть меньше 60.")
    seconds = sum(num * 60 ** i for i, num in enumerate(reversed(numbers)))
    if not math.isfinite(seconds):
        raise ValueError("Время выходит за допустимые пределы.")
    return seconds


def validate_clip(clip, duration):
    if not 0 <= clip.start < clip.end <= duration + 0.0005 or clip.end - clip.start < 1:
        raise ValueError("Начало и конец должны быть внутри интервью. Минимальная длина — 1 секунда.")


def _ass_time(seconds):
    mins, cs = divmod(round(seconds * 100), 6000)
    hrs, mins = divmod(mins, 60)
    return f"{hrs}:{mins:02}:{cs // 100:02}.{cs % 100:02}"


def _write_subtitles(path, words, clip, width, height):
    font = round(width * 0.081)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes
WrapStyle: 2
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,Arial Black,{font},&H001CDFff,&H001CDFff,&H0010131C,&H85000000,-1,0,0,0,100,100,0,0,1,{width * 0.0065:.2f},{width * 0.003:.2f},5,24,24,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    visible = [word for word in words if word.start < clip.end and word.end > clip.start]
    lines = []
    for index, word in enumerate(visible):
        label = re.sub(r"[^\w‘’'ʼ-]", "", word.text, flags=re.UNICODE).upper()
        if not label:
            continue
        start = max(0, word.start - clip.start)
        next_start = visible[index + 1].start if index + 1 < len(visible) else clip.end
        end = min(clip.end, next_start, max(word.end + 0.06, word.start + 0.12)) - clip.start
        if end - start < 0.025:
            continue
        size = min(font, round(width * 1.24 / len(label)))
        position = rf"{{\pos({width // 2},{height // 2})\fs{size}\fscx90\fscy90\t(0,75,\fscx100\fscy100)}}"
        lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Main,,0,0,0,,{position}{label}\n")
    path.write_text(header + "".join(lines), encoding="utf-8")


def _scale(width, height, fit):
    if fit:
        resize = f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1"
        frame = f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x101014"
    else:
        resize = f"scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2:reset_sar=1"
        frame = f"crop={width}:{height}"
    return f"fps=30,{resize},{frame},format=yuv420p"


def render(source, background, output, clip, words, *, fit=False,
           captions=True, width=1080, interview_share=DEFAULT_INTERVIEW_SHARE,
           progress=lambda amount: None, cancelled=lambda: None):
    if interview_share not in INTERVIEW_SHARES:
        raise ValueError("Выбери одно из доступных соотношений интервью и фона.")
    duration = clip.end - clip.start
    height = width * 16 // 9
    split = round(height * interview_share / 200) * 2
    background = background or DEFAULT_BACKGROUND
    if not any(s["codec_type"] == "video" for s in probe(background)["streams"]):
        raise ValueError("Фон должен быть видео или изображением.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="clip-", dir=RUNTIME) as subtitles_dir:
        top = _scale(width, split, fit)
        bottom = _scale(width, height - split, False)
        stacked = f"[0:V:0]{top}[top];[1:v:0]{bottom}[bottom];[top][bottom]vstack=shortest=1"
        if captions:
            _write_subtitles(Path(subtitles_dir) / "words.ass", words, clip, width, height)
            stacked += ",ass=words.ass"
        image_bg = background.suffix.lower() in LOOP_IMAGES
        loop = ["-loop", "1", "-framerate", "30"] if image_bg else ["-stream_loop", "-1"]
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".mp4", delete=False) as file:
            temporary = Path(file.name)
        try:
            args = [
                tool("ffmpeg"), "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats",
                "-filter_complex_threads", "3", "-ss", f"{clip.start:.6f}", "-threads", "4", "-i", str(source.resolve()),
                *loop, "-threads", "3", "-i", str(background.resolve()), "-filter_complex", stacked + "[out]",
                "-map", "[out]", "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
                "-t", f"{duration:.6f}", "-c:v", "libx264", "-threads", "6", "-preset", "veryfast",
                "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                "-movflags", "+faststart", str(temporary.resolve()),
            ]
            with tempfile.TemporaryFile() as errors, subprocess.Popen(
                args, cwd=subtitles_dir, stdout=subprocess.PIPE, stderr=errors,
                text=True, encoding="utf-8", errors="replace", creationflags=HIDDEN,
            ) as process:
                try:
                    for line in process.stdout:
                        cancelled()
                        if line.startswith("out_time_us=") and line.strip() != "out_time_us=N/A":
                            elapsed = int(line.split("=", 1)[1]) / 1_000_000
                            progress(max(0, min(100, 100 * elapsed / duration)))
                    if process.wait():
                        errors.seek(0)
                        details = errors.read().decode("utf-8", "replace").strip()
                        raise RuntimeError(f"Ошибка при экспорте «{clip.title}»\n{details}")
                finally:
                    if process.poll() is None:
                        process.kill()
            cancelled()
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
    progress(100)
    return output


def export_batch(source, background, folder, clips, words, fit, captions, progress, cancelled,
                 *, interview_share=DEFAULT_INTERVIEW_SHARE):
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="export-", dir=folder) as batch:
        staging = Path(batch)
        for index, clip in enumerate(clips, 1):
            title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", clip.title).strip(" .")[:80].rstrip(" .")
            output = staging / f"{index:02} — {title or 'Клип'}.mp4"
            message = f"Экспорт {index}/{len(clips)} · {clip.title}"
            render(source, background, output, clip, words, fit=fit, captions=captions, interview_share=interview_share,
                   progress=lambda percent: progress(message, ((index - 1) * 100 + percent) / len(clips)),
                   cancelled=cancelled)
            while True:
                candidate = folder / output.name
                try:
                    # A hard link publishes a completed export without replacing another one.
                    os.link(output, candidate)
                except FileExistsError:
                    output = output.rename(staging / (output.stem + " (копия).mp4"))
                except OSError:
                    candidate = folder / f"{output.stem} — {staging.name[-8:]}.mp4"
                    if candidate.exists():
                        raise
                    output.rename(candidate)
                    break
                else:
                    break
            yield candidate
