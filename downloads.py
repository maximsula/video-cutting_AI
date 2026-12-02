from collections import deque
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from media import HIDDEN, RUNTIME, interview_duration, probe, tool


PICTURE_EXTENSIONS = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/bmp": ".bmp", "image/x-ms-bmp": ".bmp", "image/tiff": ".tiff",
}


@dataclass(frozen=True)
class DownloadedMedia:
    path: Path
    title: str
    duration: float | None = None


def video_url(text):
    try:
        parts = urlsplit(text.strip())
        valid = (parts.scheme in {"http", "https"} and parts.hostname
                 and parts.username is None and parts.password is None)
        if not valid or any(char.isspace() for char in text.strip()):
            raise ValueError()
        return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    except ValueError as error:
        raise ValueError("Вставь одну ссылку, начинающуюся с https:// или http://.") from error


def _read_media(folder, background):
    files = list(folder.glob("video.*"))
    if len(files) != 1:
        return None
    title = ""
    try:
        title = " ".join(json.loads((folder / "title.json").read_text(encoding="utf-8")).split())[:180]
    except (OSError, ValueError, AttributeError):
        pass
    path = files[0]
    if not background:
        return DownloadedMedia(path, title, interview_duration(path))
    streams = probe(path)["streams"]
    if not any(s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic") for s in streams):
        raise ValueError("Для фона нужно видео или изображение.")
    return DownloadedMedia(path, title)


def _download_command(url, destination, background):
    try:
        downloader = tool("yt-dlp")
    except RuntimeError as error:
        raise RuntimeError("Для загрузки по ссылке установи yt-dlp через setup.ps1.") from error
    runtime = []
    for name in ("deno", "node"):
        try:
            executable = tool(name)
        except RuntimeError:
            continue
        runtime = ["--js-runtimes", f"{name}:{executable}"]
        break
    formats = ("bestvideo[height<=1080]/best[height<=1080]/bestvideo/best" if background else
               "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best")
    return [
        downloader, "--ignore-config", "--no-plugin-dirs", "--no-color", "--encoding", "utf-8",
        *runtime, "--ffmpeg-location", tool("ffmpeg"),
        "--no-playlist", "--playlist-items", "1",
        "--match-filters", "live_status !=? is_live & live_status !=? is_upcoming",
        "--socket-timeout", "18", "--retries", "2", "--fragment-retries", "2",
        "--abort-on-unavailable-fragments", "--no-simulate", "--newline", "--progress", "--progress-delta", "0.5",
        "--progress-template", "download:CLIP_DOWNLOAD %(progress._percent_str)s",
        "--print-to-file", "after_move:%(title)j", str(destination / "title.json"),
        "--format", formats,
        "--output", str(destination / "video.%(ext)s"),
        "--", url,
    ]


def _run_download(args, log, progress, cancelled, background):
    recent = deque(maxlen=6)
    last_progress = 0.0
    with log.open("wb") as stream, log.open("r", encoding="utf-8", errors="replace") as reader, subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, creationflags=HIDDEN,
    ) as process:
        try:
            while True:
                cancelled()
                exit_code = process.poll()
                for line in reader:
                    line = line.strip()
                    update = re.fullmatch(r"CLIP_DOWNLOAD\s+(\d+(?:\.\d+)?)%", line)
                    if update:
                        last_progress = max(last_progress, min(98, float(update[1])))
                        message = "Скачиваю фон" if background else "Скачиваю интервью"
                        progress(message if last_progress < 98 else "Завершаю скачивание", last_progress)
                    elif line:
                        recent.append(line)
                if exit_code is not None:
                    if exit_code:
                        details = "\n".join(recent)[-1600:]
                        raise RuntimeError(f"Не удалось скачать видео по ссылке.\n{details}")
                    return
                time.sleep(0.20)
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill.exe", "/pid", str(process.pid), "/t", "/f"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=HIDDEN, check=False,
                    )
                if process.poll() is None:
                    process.kill()


def _download_picture(url, destination, progress, cancelled):
    request = Request(url, headers={"User-Agent": "InterviewEditor/1.0", "Accept": "image/*"})
    try:
        response = urlopen(request, timeout=12)
    except (OSError, ValueError):
        return False
    with response:
        extension = PICTURE_EXTENSIONS.get(response.headers.get_content_type())
        if not extension:
            return False
        length = response.headers.get("Content-Length", "")
        total = int(length) if length.isdigit() else 0
        downloaded = 0
        with (destination / f"video{extension}").open("wb") as file:
            while True:
                cancelled()
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                file.write(chunk)
                downloaded += len(chunk)
                progress("Скачиваю фото для фона", min(98, downloaded * 100 / total) if total else 0)
        if total and downloaded != total:
            raise RuntimeError("Фото скачалось не полностью. Попробуй ещё раз.")
        name = Path(unquote(urlsplit(response.url).path)).name
        (destination / "title.json").write_text(json.dumps(name, ensure_ascii=False), encoding="utf-8")
    return True


def _download_media(url, progress, cancelled, *, background):
    url = video_url(url)
    root = RUNTIME / "downloads"
    if background:
        root /= "background"
    root.mkdir(parents=True, exist_ok=True)
    target = root / hashlib.sha256(url.encode()).hexdigest()[:24]
    cached = _read_media(target, background)
    if cached:
        cancelled()
        progress("Фон найден на диске" if background else "Интервью найдено на диске", 100)
        return cached

    cancelled()
    progress("Открываю ссылку на фон" if background else "Открываю ссылку на интервью", 0)
    with tempfile.TemporaryDirectory(prefix="download-", dir=root) as work:
        stage = Path(work) / "media"
        stage.mkdir()
        if not background or not _download_picture(url, stage, progress, cancelled):
            _run_download(_download_command(url, stage, background), Path(work) / "download.log",
                          progress, cancelled, background)
        cancelled()
        downloaded = _read_media(stage, background)
        if not downloaded:
            if background:
                raise ValueError("Фон не скачался. Проверь, что ссылка открывает доступное фото или видео.")
            raise ValueError("Видео не скачалось. Проверь, что ссылка открывает доступную запись интервью.")
        try:
            stage.rename(target)
        except FileExistsError:
            cached = _read_media(target, background)
            if not cached:
                raise
            return cached
    progress("Фон скачан" if background else "Интервью скачано", 100)
    return DownloadedMedia(target / downloaded.path.name, downloaded.title, downloaded.duration)


def download_interview(url, progress, cancelled):
    return _download_media(url, progress, cancelled, background=False)


def download_background(url, progress, cancelled):
    return _download_media(url, progress, cancelled, background=True)
