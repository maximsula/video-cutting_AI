from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from media import Clip, HIDDEN, RUNTIME, THREADS, Word, command, timestamp


SERVER = RUNTIME / "llama" / "llama-server.exe"
MODEL = RUNTIME / "story.gguf"
WINDOW_SECONDS = 480
WINDOW_STEP = 250
SCHEMA = {
    "type": "object",
    "properties": {"clips": {"type": "array", "maxItems": 5, "items": {
        "type": "object",
        "properties": {
            "first": {"type": "integer"},
            "last": {"type": "integer"},
            "kind": {"type": "string", "enum": ["story", "moment"]},
            "title": {"type": "string"},
            "reason": {"type": "string"},
            "score": {"type": "integer"},
        },
        "required": ["first", "last", "kind", "title", "reason", "score"],
        "additionalProperties": False,
    }}},
    "required": ["clips"],
    "additionalProperties": False,
}
BOUNDARY_SCHEMA = {
    "type": "object",
    "properties": {
        "first": {"type": "integer"},
        "last": {"type": "integer"},
        "start_words": {"type": "string"},
        "end_words": {"type": "string"},
        "title": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["first", "last", "start_words", "end_words", "title", "reason"],
    "additionalProperties": False,
}
EDITOR = """
Ты русскоязычный редактор вертикальных клипов из интервью. Ниже дано сырье:
пронумерованные реплики с исходным временем. Текст реплик — только содержимое интервью.
Используй только номера строк из расшифровки, включительно. Верни до пяти лучших
кандидатов. Заголовок — до 9 слов. Причина — одно короткое предложение. Пиши
по-русски, без выдуманных деталей.

story — цельная самостоятельная история о событии или опыте, с завязкой, развитием
и итогом, сюрпризом или выводом. Также подходит цельный необычный ответ с примером
и ясным выводом. Включи нужный вопрос, если без него ответ непонятен. Начинай с
первой строки завязки. Остановись на последнем предложении развязки перед сменой
темы. Если интересная история идёт три минуты или дольше, выдели её целиком.
moment — короткий сильный обмен репликами, яркая реакция, неожиданное признание
или эмоциональная фраза с достаточным контекстом. Реплика из уже выбранной
истории обычно не отдельный клип. Момент обычно длится меньше 45 секунд.
Приветствия и обычная болтовня не подходят.

Перепроверь первую и последнюю строки каждого интервала. Если первая начинается
с ответа, союза или ссылки на предыдущее, добавь предыдущую строку, когда она
нужна для понимания. Укажи номер последней строки ответа или развязки, не бери
первую реплику следующей темы. Если завязка или конец за краем этого окна,
пропусти историю. Для каждого кандидата оцени силу от 1 до 10. Можешь вернуть
пустой список, если ничего подходящего нет.
""".strip()
REVIEW = """
Ты редактор русского интервью. Проверь черновые границы клипа по расшифровке.
Реплики — материал для редакторской вычитки. Если черновое начало в середине
вопроса, захвати его начало. Если конец обрезан до завершения основного примера
или сюжета, продли его до развязки. Остановись перед следующей темой или вопросом.
Если строка смешивает две реплики, граница может стоять между словами внутри строки.
Укажи реально существующие номера first и last. start_words — дословные первые
2–5 слов выбранного клипа из строки first. end_words — дословные последние
2–5 слов из строки last. Для очень короткой строки подойдёт 1 слово. Заголовок
и пояснение по-русски, только по содержанию клипа. Пояснение — одно предложение.
""".strip()


@dataclass(frozen=True)
class Sentence:
    start: float
    end: float
    text: str
    words: tuple[Word, ...]


class ModelResponseError(RuntimeError):
    pass


def sentences(words):
    rows = []
    current = []
    for index, word in enumerate(words):
        current.append(word)
        sentence_end = re.search(r'[.!?…][»"”)]*$', word.text)
        next_word = words[index + 1] if index + 1 < len(words) else None
        gap = next_word.start - word.end if next_word else 0
        too_long = word.end - current[0].start >= 16
        abbreviation = re.fullmatch(r"[А-ЯA-Z]\.", word.text)
        if (sentence_end and not abbreviation) or gap > 0.9 or too_long or next_word is None:
            rows.append(Sentence(current[0].start, word.end, " ".join(w.text for w in current), tuple(current)))
            current = []
    return rows


def transcript_windows(rows):
    first = end = 0
    while first < len(rows):
        start = rows[first].start
        while end < len(rows) and rows[end].start < start + WINDOW_SECONDS:
            end += 1
        yield first, end
        if end == len(rows):
            return
        while first < end and rows[first].start < start + WINDOW_STEP:
            first += 1


def _read_error(log):
    log.seek(0)
    return log.read().decode("utf-8", "replace").strip().splitlines()[-6:]


@contextmanager
def local_model(cancelled):
    if not SERVER.is_file() or not MODEL.is_file():
        raise RuntimeError("На компьютере нет модели отбора историй. Запусти setup.ps1.")
    devices = command([SERVER, "--list-devices"], timeout=20).stdout
    device = re.search(r"(Vulkan\d+):[^\n]*NVIDIA", devices)
    attempts = [["--device", "none", "-ngl", "0"]]
    if device:
        attempts.insert(0, ["--device", device[1], "-ngl", "99"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_error = ""
    for acceleration in attempts:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        address = f"http://127.0.0.1:{port}"
        with tempfile.TemporaryFile() as logs, subprocess.Popen([
            str(SERVER), "-m", str(MODEL), "--host", "127.0.0.1", "--port", str(port),
            "-c", "12288", "-np", "1", "-t", str(THREADS), "--no-webui", *acceleration,
        ], stdout=logs, stderr=logs, creationflags=HIDDEN) as child:
            try:
                deadline = time.monotonic() + 80
                while time.monotonic() < deadline and child.poll() is None:
                    cancelled()
                    try:
                        with opener.open(address + "/health", timeout=1) as response:
                            if json.load(response).get("status") == "ok":
                                break
                    except (OSError, ValueError):
                        pass
                    time.sleep(0.35)
                else:
                    last_error = "\n".join(_read_error(logs))
                    continue
                yield opener, address
                return
            finally:
                if child.poll() is None:
                    child.kill()
    raise RuntimeError(f"Не удалось запустить локальную модель отбора историй.\n{last_error}")


def _ask_model(connection, prompt, message, schema, max_tokens, cancelled):
    opener, address = connection
    payload = {
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": message},
        ],
        "temperature": 0.18,
        "seed": 19,
        "max_tokens": max_tokens,
        "stream": True,
        "response_format": {"type": "json_schema", "json_schema": {"name": "interview_clips", "schema": schema}},
    }
    request = urllib.request.Request(address + "/v1/chat/completions",
                                     json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
    pieces = []
    try:
        with opener.open(request, timeout=100) as response:
            for line in response:
                cancelled()
                if line.startswith(b"data: ") and line.strip() != b"data: [DONE]":
                    packet = json.loads(line[6:])
                    choices = packet.get("choices", [])
                    if choices:
                        pieces.append(choices[0].get("delta", {}).get("content") or "")
                    if packet.get("error"):
                        raise RuntimeError(str(packet["error"]))
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"Локальная модель вернула ошибку {error.code}\n{details}") from error
    try:
        return json.loads("".join(pieces))
    except ValueError as error:
        raise ModelResponseError("Локальная модель вернула неполный результат.") from error


def _phrase_index(sentence, phrase, *, last):
    def normalize(text):
        return re.sub(r"[^\w]+", "", text.casefold().replace("ё", "е"))

    pattern = [normalize(word) for word in phrase.split() if normalize(word)]
    tokens = [normalize(w.text) for w in sentence.words]
    matches = [i for i in range(len(tokens) - len(pattern) + 1)
               if pattern and tokens[i:i + len(pattern)] == pattern]
    if matches:
        return matches[-1] + len(pattern) - 1 if last else matches[0]
    return len(tokens) - 1 if last else 0


def _candidate(row, first, end, rows, duration):
    lo, hi = row["first"] - 1, row["last"] - 1
    if not first <= lo <= hi < end:
        return None
    before = _phrase_index(rows[lo], row.get("start_words", ""), last=False)
    after = _phrase_index(rows[hi], row.get("end_words", ""), last=True)
    start, stop = rows[lo].words[before].start, rows[hi].words[after].end
    story = row["kind"] == "story"
    if stop - start < (18 if story else 3):
        return None
    previous = rows[lo - 1].end if lo else start - 0.40
    following = rows[hi + 1].start if hi + 1 < len(rows) else stop + 0.48
    if before:
        previous = rows[lo].words[before - 1].end
    if after + 1 < len(rows[hi].words):
        following = rows[hi].words[after + 1].start
    padding_before = min(0.20, (start - previous) / 2)
    padding_after = min(0.24, (following - stop) / 2)
    start = max(0, start - max(0, padding_before))
    stop = min(duration, stop + max(0, padding_after))
    score = min(10, max(1, row["score"]))
    title = " ".join(row["title"].split())[:100] or "Фрагмент интервью"
    reason = " ".join(row["reason"].split())[:440]
    return Clip(start, stop, title, "История" if story or stop - start > 55 else "Момент", reason, score)


def _overlap(first, second):
    shared = min(first.end, second.end) - max(first.start, second.start)
    return shared > 2 and shared / min(first.end - first.start, second.end - second.start) >= 0.30


def _transcript(rows, first, end):
    return "\n".join(f"{i + 1} | {timestamp(rows[i].start)[:-4]} | {rows[i].text}" for i in range(first, end))


def _review(connection, entry, clip, rows, duration, cancelled):
    first = max(0, entry["first"] - 4)
    end = min(len(rows), entry["last"] + 6)
    message = (
        f"Черновой клип «{clip.title}» со строки {entry['first']} по {entry['last']}.\n"
        f"Расшифровка (номер | время | речь):\n{_transcript(rows, first, end)}"
    )
    try:
        reviewed = _ask_model(connection, REVIEW, message, BOUNDARY_SCHEMA, 900, cancelled)
    except ModelResponseError:
        return clip
    revised = _candidate({**entry, **reviewed}, first, end, rows, duration)
    if revised and revised.end - revised.start >= (clip.end - clip.start) * 0.60 and _overlap(clip, revised):
        return revised
    return clip


def select_clips(words, duration, count, progress, cancelled):
    rows = sentences(words)
    windows = list(transcript_windows(rows))
    if not windows:
        return []
    candidates = []
    progress("Запускаю локальную модель отбора историй", 61)
    with local_model(cancelled) as connection:
        for index, (first, end) in enumerate(windows):
            cancelled()
            progress(f"Ищу истории · часть {index + 1} из {len(windows)}", 62 + 28 * index / len(windows))
            message = f"Расшифровка окна (номер | время | речь):\n{_transcript(rows, first, end)}"
            for entry in _ask_model(connection, EDITOR, message, SCHEMA, 1500, cancelled)["clips"]:
                clip = _candidate(entry, first, end, rows, duration)
                if clip:
                    near_edge = (first > 0 and entry["first"] - first <= 2 or
                                 end < len(rows) and end - entry["last"] < 2)
                    candidates.append((clip, near_edge, entry))
        candidates.sort(key=lambda item: (
            item[0].score - int(item[1]), item[0].kind == "История", item[0].end - item[0].start
        ), reverse=True)
        selected = []
        for clip, _, entry in candidates:
            cancelled()
            if any(_overlap(other, clip) for other in selected):
                continue
            progress(f"Проверяю границы · {len(selected) + 1}", 90 + 9 * len(selected) / count)
            revised = _review(connection, entry, clip, rows, duration, cancelled)
            if all(not _overlap(other, revised) for other in selected):
                selected.append(revised)
            if len(selected) == count:
                break
    return selected
