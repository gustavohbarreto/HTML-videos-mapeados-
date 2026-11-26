"""Bounded, chronological visual evidence for a review."""

import json
from zipfile import ZipFile

from .media import thumbnail
from .storage import ROLES

BATCH_SIZE = 5


def visual_batches(project):
    selection = project["selection"]
    anchors = {role: selection[role] for role in ROLES[:3]}
    indices = sorted(set(selection["grid"]).union(anchors.values()))
    batches = []
    for offset in range(0, len(indices), BATCH_SIZE):
        number = len(batches) + 1
        images = []
        for index in indices[offset:offset + BATCH_SIZE]:
            timestamp = project["references"][str(index)]["time"]
            images.append({
                "index": index,
                "time": timestamp,
                "anchors": [role for role, frame in anchors.items() if frame == index],
                "file": f"lote-{number:02}/quadro-{index:06}_{timestamp}s.jpg",
            })
        batches.append({"number": number, "images": images})
    return {
        "source_frame_count": project["analysis"]["meta"]["frame_count"],
        "selected_frame_count": len(indices),
        "batches": batches,
    }


def write_visual_archive(path, folder, manifest):
    with ZipFile(path, "w") as archive:
        archive.writestr("manifesto.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for batch in manifest["batches"]:
            for image in batch["images"]:
                archive.write(thumbnail(folder, image["index"]), image["file"])
