"""Validate semantic observations against the measured frame clock."""
from bisect import bisect_left, bisect_right
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from .storage import now

EVENT_KINDS = ("pose", "movement", "camera", "environment", "lighting", "visibility", "stability", "other")
EVENT_FIELDS = ("element", "description", "before", "after", "direction", "intensity", "physics", "relations")
FRAME_FIELDS = ("composition", "pose", "gaze", "environment", "visibility", "lighting", "photography", "restrictions")
VISIBILITY = ("visible", "partial", "occluded", "entering", "leaving", "outside", "uncertain")
HISTORY_META = ("updated", "source")
FIELDS = ("events", "continuity", "frame_observations", "sample_requests")


def strings(item, fields, limit=2400):
    result = {}
    for key in fields:
        value = item.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError(f"Campo inválido: {key}.")
        if value.strip():
            result[key] = value.strip()
    return result


def collection(value, limit):
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(item, dict) for item in value):
        raise ValueError("Revise a estrutura e o número de observações.")
    return value


def index(value, frames):
    if type(value) is not int or not 0 <= value < len(frames):
        raise ValueError("Um índice de evidência está fora do vídeo.")
    return value


def interval(item, frames):
    start = index(item.get("start_frame"), frames)
    end = index(item.get("end_frame"), frames)
    if end < start:
        raise ValueError("O fim do intervalo precede o início.")
    return {"start_frame": start, "end_frame": end,
            "start_time": frames[start]["time"], "end_time": frames[end]["time"]}


def support(item, frames, start, end):
    values = item.get("evidence_frames", [])
    if not isinstance(values, list) or not values or len(values) > 24:
        raise ValueError("Informe de 1 a 24 índices de quadros observados.")
    checked = sorted({index(value, frames) for value in values})
    if any(not start <= value <= end for value in checked):
        raise ValueError("Os quadros de apoio precisam pertencer ao intervalo observado.")
    return checked


def quality(item):
    confidence = item.get("confidence", "uncertain")
    review = item.get("needs_review", confidence != "high")
    if confidence not in ("uncertain", "medium", "high") or type(review) is not bool:
        raise ValueError("Confiança ou estado de revisão inválido.")
    # A low-confidence observation always remains open to review.
    return {"confidence": confidence, "needs_review": review or confidence == "uncertain"}


def identity(item):
    key = item.get("id")
    if key is None:
        return str(uuid4())
    if not isinstance(key, str) or len(key) > 80 or not key.strip():
        raise ValueError("Identificador de evidência inválido.")
    return key


def parse(payload, frames, source):
    if not isinstance(payload, dict) or set(payload) - set((*FIELDS, *HISTORY_META, "peak_recommendation")):
        raise ValueError("A evidência deve seguir o formato do pacote de revisão.")
    data = {field: [] for field in FIELDS}
    for item in collection(payload.get("events", []), 100):
        time = interval(item, frames)
        fields = strings(item, EVENT_FIELDS)
        kind = item.get("kind")
        if kind not in EVENT_KINDS or not fields.get("element") or not fields.get("description"):
            raise ValueError("Cada evento exige categoria, elemento e descrição visual.")
        data["events"].append({"id": identity(item), "kind": kind, **time, **fields,
                               **quality(item), "evidence_frames": support(
                                   item, frames, time["start_frame"], time["end_frame"])})
    for item in collection(payload.get("continuity", []), 100):
        time = interval(item, frames)
        fields = strings(item, ("element", "description", "position", "occluder", "relations"))
        state = item.get("visibility")
        if state not in VISIBILITY or not fields.get("element") or not fields.get("description"):
            raise ValueError("A continuidade exige condição de visibilidade, elemento e descrição.")
        data["continuity"].append({"id": identity(item), "visibility": state, **time, **fields,
                                  **quality(item), "evidence_frames": support(
                                      item, frames, time["start_frame"], time["end_frame"])})
    for item in collection(payload.get("frame_observations", []), 60):
        frame = index(item.get("frame"), frames)
        fields = strings(item, FRAME_FIELDS)
        if not fields:
            raise ValueError("Inclua ao menos uma observação do quadro.")
        data["frame_observations"].append({"id": identity(item), "frame": frame,
                                           "time": frames[frame]["time"], **fields, **quality(item)})
    for item in collection(payload.get("sample_requests", []), 20):
        time = interval(item, frames)
        fields = strings(item, ("reason",))
        if not fields:
            raise ValueError("Indique o motivo da amostra complementar.")
        data["sample_requests"].append({**time, **fields})
    for key in ("events", "continuity", "frame_observations"):
        results = data[key]
        if len({item["id"] for item in results}) != len(results):
            raise ValueError("Identificadores de evidência duplicados.")
        results.sort(key=lambda item: item.get("frame", item.get("start_frame")))
    recommendation = payload.get("peak_recommendation")
    if recommendation is not None:
        if not isinstance(recommendation, dict):
            raise ValueError("A recomendação intermediária deve ser um objeto.")
        frame = index(recommendation.get("frame"), frames)
        if not 0 < frame < len(frames) - 1:
            raise ValueError("A recomendação intermediária precisa estar entre os extremos do vídeo.")
        label = strings(recommendation, ("reason",))
        if not label:
            raise ValueError("Explique por que o quadro representa o acontecimento.")
        data["peak_recommendation"] = {"frame": frame, "time": frames[frame]["time"], **label}
    return {**data, "updated": now(), "source": source}


def at_frame(data, frame):
    return {
        "frame_observations": [item for item in data.get("frame_observations", []) if item["frame"] == frame],
        **{key: [item for item in data.get(key, []) if item["start_frame"] <= frame <= item["end_frame"]]
           for key in ("events", "continuity")},
    }


def for_role(project, role):
    data = project.get("evidence") or {}
    if role == "video":
        return {key: data.get(key, []) for key in FIELDS[:3]}
    return at_frame(data, project["selection"][role])


def sample(frames, start, end, count):
    if type(count) is not int or not 2 <= count <= 24:
        raise ValueError("Solicite entre 2 e 24 quadros por amostra.")
    try:
        begin, finish = Decimal(str(start)), Decimal(str(end))
        if not begin.is_finite() or not finish.is_finite():
            raise ValueError("Informe timestamps finitos.")
    except InvalidOperation as exc:
        raise ValueError("Informe timestamps em segundos.") from exc
    times = [Decimal(frame["time"]) for frame in frames]
    if not times[0] <= begin <= finish <= times[-1]:
        raise ValueError("O intervalo da amostra precisa estar dentro do vídeo.")
    low, high = bisect_left(times, begin), bisect_right(times, finish)
    if low == high:
        raise ValueError("Não há quadros neste intervalo.")
    if high - low <= count:
        return frames[low:high]
    chosen = {low, high - 1}
    for step in range(1, count - 1):
        target = begin + (finish - begin) * step / (count - 1)
        right = bisect_left(times, target, low, high)
        choices = [i for i in (right - 1, right) if low <= i < high]
        chosen.add(min(choices, key=lambda i: (abs(times[i] - target), i)))
    return [frames[i] for i in sorted(chosen)]
