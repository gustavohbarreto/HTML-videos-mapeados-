"""Inspect the decoded sequence and export original-resolution references."""
import json
import math
import re
import shutil
import subprocess
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

MAX_DURATION = 600
MAX_FRAMES = 90_000
SAMPLE_SIZE = 96, 54
CONTAINERS = "mov,matroska,webm,avi,mpegts,mpeg,ogg,flv"
INPUT = ["-protocol_whitelist", "file", "-format_whitelist", CONTAINERS]


class MediaError(Exception):
    pass


class Cancelled(Exception):
    pass


def tools_available():
    return all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe"))


def run(arguments, stop=None):
    try:
        with subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            while True:
                if stop and stop.is_set():
                    proc.kill()
                    proc.communicate()
                    raise Cancelled
                try:
                    output, error = proc.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    pass
            if proc.returncode:
                detail = error.decode(errors="replace").strip().splitlines()
                raise MediaError("Falha no FFmpeg/FFprobe. " + (detail[-1][:280] if detail else ""))
            return output
    except FileNotFoundError as exc:
        raise MediaError("Instale FFmpeg e FFprobe e confirme que estão no PATH.") from exc


def probe(path, stop=None):
    data = json.loads(run(["ffprobe", "-v", "error", *INPUT, "-show_streams", "-show_format",
                           "-of", "json", str(path)], stop))
    video = next((s for s in data["streams"]
                  if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise MediaError("O arquivo não contém uma faixa de vídeo.")
    width, height = video["width"], video["height"]
    if not width or not height or width * height > 4096 * 4096:
        raise MediaError("Resolução do arquivo fora do limite de 16 megapixels.")
    fmt = data["format"]
    duration = fmt.get("duration")
    if duration in {"N/A", ""}:
        duration = None
    if duration and (not math.isfinite(float(duration)) or float(duration) > MAX_DURATION):
        raise MediaError("Use um vídeo de até 10 minutos.")
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    rotation = next((int(s.get("rotation", 0)) for s in video.get("side_data_list", [])
                     if "rotation" in s), 0)
    if rotation % 180:
        width, height = height, width
    ratio = video.get("display_aspect_ratio")
    if not ratio or ratio in {"0:1", "N/A"}:
        div = math.gcd(width, height)
        ratio = f"{width // div}:{height // div}"
    elif rotation % 180:
        ratio = ":".join(reversed(ratio.split(":")))
    return {
        "width": width, "height": height, "aspect": ratio, "codec": video.get("codec_name"),
        "format": fmt.get("format_name"), "size": path.stat().st_size,
        "duration": duration, "video_duration": video.get("duration"), "rotation": rotation,
        "fps": video.get("avg_frame_rate") or "0/0", "nominal_fps": video.get("r_frame_rate"),
        "pixel_format": video.get("pix_fmt"), "bit_rate": video.get("bit_rate"),
        "color": {k: video[k] for k in ("color_space", "color_range", "color_transfer",
                                      "color_primaries") if k in video},
        "stream": video["index"], "audio": ({k: audio.get(k) for k in
                    ("index", "codec_name", "sample_rate", "channels", "duration")} if audio else None),
    }


def base(path, stream):
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-threads", "2",
            "-filter_threads", "2", *INPUT, "-i", str(path), "-map", f"0:{stream}"]


def timestamps(path, meta, stop):
    raw = run(["ffprobe", "-v", "error", *INPUT, "-select_streams", str(meta["stream"]),
               "-read_intervals", "%+#90001", "-show_frames", "-show_entries",
               "frame=best_effort_timestamp_time,duration_time,pkt_duration_time,pict_type",
               "-of", "json", str(path)], stop)
    frames = json.loads(raw).get("frames", [])
    if not frames or len(frames) > MAX_FRAMES:
        raise MediaError("Vídeo sem quadros legíveis ou acima de 90.000 quadros.")
    if any("best_effort_timestamp_time" not in frame for frame in frames):
        raise MediaError("Faixa de vídeo sem timestamps confiáveis.")
    first = Decimal(frames[0]["best_effort_timestamp_time"])
    times = [Decimal(frame["best_effort_timestamp_time"]) - first for frame in frames]
    if times != sorted(times) or times[-1] > MAX_DURATION:
        raise MediaError("Cronologia da faixa inválida ou acima de 10 minutos.")
    intervals = [float(b - a) for a, b in zip(times, times[1:])]
    if len(intervals) > 1:
        interval = float(np.median(intervals))
        meta["timing"] = "VFR" if max(abs(x - interval) for x in intervals) > 0.0001 else "CFR"
        meta["frame_interval"] = interval
    else:
        meta["timing"] = "Indeterminado"
        meta["frame_interval"] = intervals[0] if intervals else None
    if not meta["duration"] or float(meta["duration"]) <= 0:
        tail = frames[-1].get("duration_time") or frames[-1].get("pkt_duration_time")
        duration = times[-1] + Decimal(tail) if tail else None
        if not duration or duration <= 0:
            raise MediaError("Duração não informada pelo fluxo de vídeo.")
        meta["duration"] = str(duration)
        meta["duration_basis"] = "Último PTS + duração do último quadro"
    else:
        meta["duration_basis"] = "Duração do contêiner informada pelo FFprobe"
    if meta["fps"] == "0/0" and len(times) > 1 and times[-1] > 0:
        from fractions import Fraction
        rate = Fraction(len(times) - 1) / Fraction(times[-1])
        meta["fps"] = str(rate.limit_denominator(10_000))
        meta["fps_basis"] = "Taxa calculada a partir dos timestamps"
    else:
        meta["fps_basis"] = "Taxa média informada pelo FFprobe"
    meta.update(frame_count=len(times), stream_start=str(first), last_frame=str(times[-1]))
    return [{"index": i, "time": str(time), "type": frame.get("pict_type")}
            for i, (time, frame) in enumerate(zip(times, frames))]


def audio_levels(path, audio, stop):
    if not audio:
        return None
    args = base(path, audio["index"])
    args[args.index("error")] = "info"
    try:
        with subprocess.Popen(args + ["-vn", "-t", str(MAX_DURATION), "-af", "volumedetect",
                                      "-f", "null", "-"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as proc:
            while True:
                if stop.is_set():
                    proc.kill()
                    proc.communicate()
                    raise Cancelled
                try:
                    _, logs = proc.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    pass
        if proc.returncode:
            return {"error": "Faixa de áudio disponível, sem medição de nível."}
        values = {key: float(value) for key, value in re.findall(
            rb"(mean_volume|max_volume): (-?\d+(?:\.\d+)?) dB", logs)}
        report = {key.decode(): value for key, value in values.items()}
        # Envelope only. This downsampled signal is not used for speech or timbre labels.
        rate = 8000
        try:
            pcm = run(base(path, audio["index"]) + ["-vn", "-t", str(MAX_DURATION), "-ac", "1",
                      "-ar", str(rate), "-f", "s16le", "-"], stop)
        except MediaError:
            return report
        samples = np.frombuffer(pcm, dtype="<i2")
        block = rate // 4
        if samples.size:
            envelope = []
            for start in range(0, samples.size, block):
                segment = samples[start:start + block].astype(np.float32) / 32768
                rms = float(np.sqrt(np.mean(segment ** 2)))
                envelope.append((start / rate, min((start + block), samples.size) / rate,
                                 round(20 * math.log10(max(rms, 1e-6)), 2)))
            # Pick the most elevated intervals, preserving temporal distribution.
            windows = np.array_split(np.asarray(envelope), min(12, len(envelope)))
            peaks = (group[group[:, 2].argmax()] for group in windows)
            report["envelope_peaks"] = [
                {"start": float(start), "end": float(end), "rms": float(level)}
                for start, end, level in peaks
            ]
        return report
    except OSError:
        return {"error": "Falha na leitura da faixa de áudio."}


def mean(values):
    return round(float(np.mean(values)), 3)


def registered_shift(previous, current):
    cross = current * previous.conj()
    magnitude = np.abs(cross)
    normalized = np.divide(cross, magnitude, out=np.zeros_like(cross), where=magnitude > 1e-8)
    peaks = np.fft.irfft2(normalized, s=SAMPLE_SIZE[::-1], axes=(0, 1))
    y, x = np.unravel_index(peaks.argmax(), peaks.shape)
    height, width = peaks.shape
    strength = float(peaks[y, x])
    neighborhood = np.copy(peaks)
    neighborhood[np.ix_([(y + delta) % height for delta in range(-2, 3)],
                        [(x + delta) % width for delta in range(-2, 3)])] = 0
    if strength < 0.20 or strength < 1.6 * float(neighborhood.max()):
        return None
    x = int(x if x <= width // 2 else x - width)
    y = int(y if y <= height // 2 else y - height)
    if abs(x) > width // 4 or abs(y) > height // 4:
        return None
    return {"x": x, "y": y, "confidence": round(strength, 3)}


def measure(path, frames, meta, stop, progress):
    width, height = SAMPLE_SIZE
    block = width * height * 3
    args = base(path, meta["stream"]) + [
        "-vf", f"scale={width}:{height}:flags=area,format=rgb24",
        "-frames:v", str(MAX_FRAMES + 1), "-fps_mode", "passthrough", "-f", "rawvideo", "-",
    ]
    # Keep one decoded frame in memory at a time. A file for stderr prevents pipe contention.
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors
    ) as proc:
        first = previous = previous_hist = previous_fft = None
        window = np.outer(np.hanning(height), np.hanning(width))
        report_interval = max(25, len(frames) // 200)
        try:
            for i, frame in enumerate(frames):
                if stop.is_set():
                    raise Cancelled
                raw = proc.stdout.read(block)
                if len(raw) != block:
                    raise MediaError("A contagem de imagens decodificadas divergiu do FFprobe.")
                rgb = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
                lum = (rgb[:, :, 0].astype(np.float32) * 0.2126 +
                       rgb[:, :, 1] * 0.7152 + rgb[:, :, 2] * 0.0722).astype(np.float32)
                hist = np.bincount(lum.astype(np.uint8).ravel() // 16, minlength=16) / lum.size
                delta = np.abs(lum - previous) if previous is not None else np.zeros_like(lum)
                if first is None:
                    first = lum
                cell = np.array([[mean(chunk) for chunk in np.array_split(row, 3, axis=1)]
                                 for row in np.array_split(delta, 3, axis=0)])
                motion = mean(delta)
                cut = bool(previous_hist is not None and motion > 35 and
                           np.abs(hist - previous_hist).sum() > 0.65)
                frequency = np.fft.rfft2((lum - lum.mean()) * window)
                shift = (registered_shift(previous_fft, frequency)
                         if previous_fft is not None and not cut else None)
                frame.update(luma=mean(lum), contrast=round(float(lum.std()), 3),
                             edges=mean(np.abs(np.diff(lum, axis=1))), motion=motion,
                             departure=mean(np.abs(lum - first)), cut=cut,
                             zone=int(cell.argmax()) if motion > 0 else None, shift=shift)
                previous, previous_hist, previous_fft = lum, hist, frequency
                if i % report_interval == 0:
                    progress("measure", i + 1, len(frames))
            if proc.stdout.read(block) or proc.wait():
                raise MediaError("O fluxo de extração não correspondeu aos timestamps verificados.")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def select(frames):
    last = len(frames) - 1
    # Departure from the opening composition and adjacent-frame change are distinct signals.
    peak = max(range(1, last), key=lambda i: (
        frames[i]["departure"] + frames[i]["motion"] * 0.65 + 10 * frames[i]["cut"], -i
    )) if last > 1 else last
    chosen = {0, peak, last}
    # Seed the ranking with cut neighborhoods and motion peaks, keeping chronological coverage.
    activity = np.array([f["motion"] * 2 + f["departure"] * .2 + 30 * f["cut"]
                         for f in frames])
    distance = np.full(len(frames), len(frames))
    indices = np.arange(len(frames))
    for index in chosen:
        distance = np.minimum(distance, np.abs(indices - index))
    scores = activity / max(float(activity.max()), 1)
    while len(chosen) < min(12, len(frames)):
        rank = scores * .65 + np.sqrt(distance / max(1, last)) * 1.2
        rank[list(chosen)] = -1
        index = int(rank.argmax())
        chosen.add(index)
        distance = np.minimum(distance, np.abs(indices - index))
    return {"initial": 0, "peak": peak, "final": last, "grid": sorted(chosen)}


def frame_path(folder, index):
    return folder / "frames" / f"{index:06}.png"


def extract(path, meta, folder, indices, stop=None):
    missing = sorted({index for index in indices if not frame_path(folder, index).is_file()})
    if not missing:
        return
    (folder / "frames").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as name:
        scratch = Path(name)
        expression = "+".join(f"eq(n\\,{index})" for index in missing)
        run(base(path, meta["stream"]) + ["-vf", f"select={expression}", "-fps_mode", "passthrough",
             "-frames:v", str(len(missing)), "-threads", "2", str(scratch / "%06d.png")], stop)
        emitted = sorted(scratch.glob("*.png"))
        if len(emitted) != len(missing):
            raise MediaError("Nem todos os quadros selecionados foram extraídos.")
        for index, temporary in zip(missing, emitted):
            temporary.replace(frame_path(folder, index))


def stamp(frame):
    return f"#{frame['index']:04}  ·  {frame['time']} s"


def make_grid(folder, frames, indices):
    cols = min(4, len(indices))
    rows = math.ceil(len(indices) / cols)
    with Image.open(frame_path(folder, indices[0])) as first:
        width, height = first.size
    scale = min(640 / width, 640 / height)
    width, height = max(1, round(width * scale)), max(1, round(height * scale))
    width = max(220, width)
    gap, label = 18, 42
    grid = Image.new("RGB", (cols * width + (cols + 1) * gap,
                            rows * (height + label) + (rows + 1) * gap), "#14131d")
    draw = ImageDraw.Draw(grid)
    font = ImageFont.load_default(size=18)
    for slot, index in enumerate(indices):
        x = gap + (slot % cols) * (width + gap)
        y = gap + (slot // cols) * (height + label + gap)
        with Image.open(frame_path(folder, index)) as image:
            picture = ImageOps.contain(image.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
            grid.paste(picture, (x + (width - picture.width) // 2, y))
        draw.text((x, y + height + 10), stamp(frames[index]), fill="#f1edf9", font=font)
    digest = "-".join(str(i) for i in indices)
    path = folder / f"grid-{digest}.png"
    if not path.is_file():
        with tempfile.TemporaryDirectory(dir=folder) as directory:
            temporary = Path(directory) / "grid.png"
            grid.save(temporary, format="PNG")
            temporary.replace(path)
    return path.name


def make_zip(folder, frames, indices):
    digest = "-".join(str(i) for i in indices)
    path = folder / f"frames-{digest}.zip"
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=folder) as scratch:
            temporary = Path(scratch) / "frames.zip"
            with zipfile.ZipFile(temporary, "w") as archive:
                for index in indices:
                    archive.write(frame_path(folder, index),
                                  f"frame-{index:06}_{frames[index]['time']}s.png")
            temporary.replace(path)
    return path.name


def analyze(path, stop, progress):
    progress("probe")
    meta = probe(path, stop)
    frames = timestamps(path, meta, stop)
    progress("measure", 0, len(frames))
    measure(path, frames, meta, stop, progress)
    progress("audio")
    levels = audio_levels(path, meta["audio"], stop)
    cuts = [f["index"] for f in frames if f["cut"]]
    luma_min = min(frames, key=lambda f: f["luma"])
    luma_max = max(frames, key=lambda f: f["luma"])
    motion_max = max(frames, key=lambda f: f["motion"])
    shifts = [frame["shift"] for frame in frames if frame["shift"]]
    return {
        "meta": meta, "frames": frames, "cuts": cuts, "audio_levels": levels,
        "registration": {"registered": len(shifts), "displaced": sum(
            bool(shift["x"] or shift["y"]) for shift in shifts)},
        "luma": {"min": luma_min["index"], "max": luma_max["index"]},
        "motion_max": motion_max["index"], "selection": select(frames),
        "basis": "Sinais RGB de todos os quadros em 96 × 54. Luma aproximada e diferença "
                 "entre quadros em escala 0–255. Cortes são candidatos heurísticos. "
                 "O registro por correlação estima deslocamento bidimensional do conteúdo, "
                 "sem atribuir sua causa à câmera ou ao cenário.",
        "limits": "Sinais globais não identificam, por si só, anatomia, piscadas, direção do "
                  "olhar, objetos, oclusões, vento, água ou movimento absoluto de câmera.",
    }


def image_reference(path, out):
    try:
        with Image.open(path, formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > 4096 * 4096 or getattr(image, "is_animated", False):
                raise MediaError("A imagem deve ser estática e ter até 16 megapixels.")
            picture = ImageOps.exif_transpose(image).convert("RGB")
            picture.save(out, format="PNG")
            return {"width": picture.width, "height": picture.height}
    except (OSError, Image.DecompressionBombError) as exc:
        raise MediaError("Use uma imagem estática PNG, JPEG ou WebP válida.") from exc



def comparison_metrics(first_path, second_path):
    with Image.open(first_path) as first, Image.open(second_path) as second:
        shape = (96, 54)
        a = np.asarray(first.convert("L").resize(shape, Image.Resampling.BOX), dtype=np.float32)
        b = np.asarray(second.convert("L").resize(shape, Image.Resampling.BOX), dtype=np.float32)
        if abs(first.width / first.height - second.width / second.height) > 0.02:
            # Do not force differently shaped compositions into a registered overlay.
            return {"luma_delta": mean(b - a), "different_aspect": True}
        delta = np.abs(a - b)
        zones = [mean(cell) for row in np.array_split(delta, 3, axis=0)
                 for cell in np.array_split(row, 3, axis=1)]
        return {"luma_delta": mean(b - a), "different_aspect": False,
                "absolute_delta": mean(delta), "zone": int(np.argmax(zones))}


def compare_video(path, original, folder, indices):
    meta = probe(path)
    frames = timestamps(path, meta, None)
    true_times = np.array([float(frame["time"]) for frame in frames])
    matches = [(i, int(np.argmin(np.abs(true_times - float(original["frames"][i]["time"])))))
               for i in indices]
    with tempfile.TemporaryDirectory(dir=folder) as name:
        temporary = Path(name)
        extract(path, meta, temporary, [target for _, target in matches])
        result = []
        for index, target in matches:
            metrics = comparison_metrics(frame_path(folder, index), frame_path(temporary, target))
            result.append({"source_time": original["frames"][index]["time"],
                           "result_time": frames[target]["time"], **metrics})
    return result



def thumbnail(folder, index):
    original = frame_path(folder, index)
    preview = original.with_name(original.stem + "-thumb-fit.jpg")
    if not preview.is_file():
        with Image.open(original) as image:
            picture = image.convert("RGB")
            picture.thumbnail((640, 480), Image.Resampling.LANCZOS)
            with tempfile.TemporaryDirectory(dir=original.parent) as directory:
                temp = Path(directory) / "thumb.jpg"
                picture.save(temp, format="JPEG", quality=86)
                temp.replace(preview)
    return preview
