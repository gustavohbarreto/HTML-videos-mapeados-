"""Select measured visual candidates without assigning semantic labels to pixels."""
import numpy as np


def normalized(values):
    scale = np.percentile(values, 95) if len(values) else 0
    return np.clip(values / max(float(scale), 0.001), 0, 1)


def observations(frames):
    times = np.asarray([float(frame["time"]) for frame in frames])
    motion = np.asarray([frame["motion"] for frame in frames])
    signatures = np.asarray([frame.get("regional_luma", [frame["luma"]]) for frame in frames])
    opening = np.asarray([frame["departure"] for frame in frames])
    closing = np.abs(signatures - signatures[-1]).mean(axis=1)
    sharpness = np.asarray([frame["edges"] for frame in frames])
    position = (times - times[0]) / max(float(times[-1] - times[0]), 0.001)
    if times[-1] == times[0]:
        position = np.linspace(0, 1, len(times))
    # Evaluate stability over a short window rather than privileging one abrupt frame.
    left = np.searchsorted(times, times - .10, side="left")
    right = np.searchsorted(times, times + .10, side="right")
    cumulative = np.r_[0, motion.cumsum()]
    mean_motion = (cumulative[right] - cumulative[left]) / (right - left)
    return position, motion, mean_motion, signatures, opening, closing, sharpness


def plan(frames):
    n = len(frames)
    last = n - 1
    pos, motion, mean_motion, signatures, opening, closing, sharpness = observations(frames)
    score = (.40 * normalized(opening) + .25 * normalized(closing) +
             .15 * normalized(sharpness) + .12 * (1 - normalized(mean_motion)) +
             .08 * normalized(motion) - .30 * pos ** 6)
    cuts = np.asarray([frame["cut"] for frame in frames])
    score -= .18 * cuts
    candidates = []
    for index in sorted(range(1, last), key=lambda i: (-score[i], i)):
        if all(abs(pos[index] - pos[item["index"]]) >= .12 for item in candidates):
            candidates.append({"index": index, "time": frames[index]["time"], "score": round(float(score[index]), 3),
                               "basis": (f"Diferença da abertura {opening[index]:.2f}/255, atividade média "
                                         f"local {mean_motion[index]:.2f}/255 e bordas "
                                         f"{sharpness[index]:.2f}/255. A posição no vídeo e a distância "
                                         "do estado final também pesam na escolha.")})
        if len(candidates) == 5:
            break
    peak = candidates[0]["index"] if candidates else last
    grid = balanced_grid(pos, motion, cuts, signatures, (0, peak, last))
    return {"initial": 0, "peak": peak, "final": last, "grid": grid}, candidates


def balanced_grid(pos, motion, cuts, signatures, anchors):
    count = min(12, len(pos))
    chosen = set(anchors)
    if len(pos) <= count:
        return list(range(len(pos)))
    activity = .55 * normalized(motion) + .45 * np.asarray(cuts)
    # First fill chronologically underrepresented intervals. Enforce spacing except
    # where sparse or coincident timestamps leave no alternatives.
    target_gap = 1 / (count - 1)
    while len(chosen) < count:
        points = sorted(chosen)
        distance = np.min(np.abs(pos[:, None] - pos[points]), axis=1)
        novelty = np.min(np.stack([np.abs(signatures - signatures[index]).mean(axis=1)
                                  for index in points]), axis=0)
        score = 2.7 * np.minimum(distance / target_gap, 2) + .38 * normalized(novelty) + .25 * activity
        score[points] = -np.inf
        separated = distance >= .48 * target_gap
        if np.any(separated & np.isfinite(score)):
            score[~separated] = -np.inf
        chosen.add(int(score.argmax()))
    return sorted(chosen)


def signals(frames):
    """Flag exposure, edit and activity candidates, grouped by category."""
    motion = np.asarray([frame["motion"] for frame in frames])
    luma = np.asarray([frame["luma"] for frame in frames])
    candidates = []
    bounds = np.linspace(0, len(frames), min(9, len(frames) + 1), dtype=int)
    for start, end in zip(bounds[:-1], bounds[1:]):
        peak = int(start + motion[start:end].argmax())
        variation = float(np.ptp(luma[start:end]))
        categories = []
        if motion[peak] > 0.25:
            categories.append(("atividade", peak, f"Variação consecutiva de {motion[peak]:.2f}/255."))
        if variation >= 5:
            index = int(start + np.abs(luma[start:end] - luma[start]).argmax())
            categories.append(("exposição", index, f"Amplitude de luma de {variation:.2f}/255 na janela."))
        for kind, index, why in categories:
            candidates.append({"kind": kind, "start_frame": int(start), "end_frame": int(end - 1),
                               "frame": index, "time": frames[index]["time"], "description": why})
    cuts = [frame for frame in frames if frame["cut"]]
    for frame in cuts[:30]:
        candidates.append({"kind": "corte", "start_frame": max(0, frame["index"] - 1),
                           "end_frame": frame["index"], "frame": frame["index"], "time": frame["time"],
                           "description": "Mudança coincidente de histograma e conteúdo."})
    return sorted(candidates, key=lambda item: item["frame"])
