"""Shared photographic authority, measured regions and prompt continuity."""
import hashlib
import json
import math
import re
from collections import defaultdict

from PIL import Image, ImageStat

REVISION = "photometry-2026-01"
BEGIN = "MANDATORY CHARACTER COLOR AND PHOTOMETRIC CONSISTENCY"
END = "END OF REQUIRED PHOTOMETRIC PROTOCOL"
RULES = (
    ("intrinsic-pigmentation", "INTRINSIC CHARACTER COLOR AND PIGMENTATION LOCK",
     "Take permanent identity, anatomy, skin tone and undertones, lips, eyes, hair, skin texture, "
     "garments, accessories and intrinsic material colors exclusively from the official character "
     "reference. Keep those properties constant. Apparent brightness and hue may vary with light, "
     "shadow, reflections, exposure and pose. Never borrow another person's pigmentation, "
     "lighten or darken intrinsic skin color, or copy the independent lighting of the identity reference."),
    ("source-photometric-transfer", "SOURCE FRAME LIGHTING AND PHOTOMETRIC TRANSFER LOCK",
     "At each instant the corresponding photographic plate is authoritative for pose, framing, "
     "geometry and light. Transfer the observed direction, asymmetry, exposure, local contrast, "
     "apparent color temperature, bounce, highlights, falloff, shadows and reflections. Match "
     "the recorded forehead, cheek, nose, eye-socket, under-chin, neck, hair, shoulder and clothing "
     "conditions where visible. Keep eyes naturally subdued in shadow when supported. Adapt "
     "shadow contours, specular response and occlusion to the approved anatomy, pose and materials. "
     "Keep environmental direction and relative intensity. Avoid copied anatomical shadows, "
     "artificial fill light, frontal or studio lighting and visibility enhancement."),
    ("cross-frame-photometry", "CROSS-FRAME PHOTOMETRIC AND CHARACTER CONSISTENCY LOCK",
     "Treat all anchors as instants of one recording with one character, camera and environment. "
     "Previously approved reconstructions support shared identity, pigmentation and material continuity "
     "only. They must never override the current plate's pose, perspective, framing or illumination. "
     "Keep intrinsic colors, saturation and grading consistent. Preserve actual differences caused "
     "by orientation, occlusion, lighting, exposure and reflections. Avoid arbitrary color shifts, "
     "independent grading and absolute brightness normalization across frames."),
)
RULE_IDS = {key for key, _, _ in RULES}

SHARED = {
    "identity": "Identity and permanent traits",
    "pigmentation": "Intrinsic pigmentation and undertones",
    "materials": "Intrinsic fabric, accessory and material colors",
    "lighting": "Shared environmental light and apparent direction",
    "camera": "Shared photographic conditions",
    "exposure": "Observed exposure variations",
    "orientation": "Orientation changes",
    "shadows": "Expected change in shadow distribution",
}
IDENTITY_FIELDS = {"identity", "pigmentation", "materials"}
REGIONS = {
    "head": "Head", "face": "Face", "visible_left": "Visible image-left side",
    "visible_right": "Visible image-right side", "lit": "Illuminated region",
    "shadow": "Shaded region", "forehead": "Forehead", "cheek": "Cheek",
    "nose": "Nose", "eyes": "Eyes and sockets", "chin": "Under the chin",
    "hair": "Hair", "neck": "Neck", "shoulder": "Shoulder", "clothing": "Clothing",
    "background": "Adjacent background", "reflection": "Reflecting surface",
}
STATUSES = ("observed", "estimated", "pending")
CHECKS = (
    "Compare identity and anatomy with the official character reference.",
    "Check intrinsic pigmentation and undertones under comparable illumination.",
    "Confirm the character appears illuminated by the scene at the corresponding instant.",
    "Check cast, contact and form shadows against the observed conditions.",
    "Check the relative asymmetry between illuminated and shaded regions.",
    "Check that approved anatomy and materials respond physically to the light.",
    "Compare apparent exposure and local contrast with the plate.",
    "Check that garment, accessory and material colors remain stable.",
    "Investigate any brightness or hue change without a physical cause.",
    "Compare the anchors side by side for continuity within one recording.",
    "Verify that the background and scene geometry remain intact.",
    "Verify that only authorized regions were edited.",
)


def permanent_rules(date):
    return [{"id": key, "text": f"{heading}\n{body}", "category": "geral",
             "enabled": True, "date": date, "mandatory": True} for key, heading, body in RULES]


def continuity(project):
    items = {item["id"]: (item, kind)
             for kind, listing in (("reference", project.get("extra_references", [])),
                                   ("comparison", project.get("comparisons", [])))
             for item in listing if item["kind"] == "image"}
    identity = (project.get("character") or {}).get("id")
    bindings = project.get("continuity_identities", {})
    return [{"id": key, "name": items[key][0]["name"], "asset": f"{items[key][1]}/{key}"}
            for key in project.get("continuity_refs", [])
            if key in items and bindings.get(key) == identity]


def shared_context(project):
    photo = project.get("photometry") or {}
    char = project.get("character")
    char_id = char["id"] if char else None
    shared = photo.get("shared") or {}
    observed = {key: shared[key] for key in SHARED if shared.get(key) and shared.get("status") == "observed"
                and (key not in IDENTITY_FIELDS or (char_id and photo.get("character_id") == char_id))}
    return {"identity_reference": {"id": char_id, "name": char["name"]} if char else None,
            "continuity": continuity(project), "observed": observed}


def relevant_regions(project, role):
    selection = project["selection"]
    indices = {selection[key] for key in ("initial", "peak", "final")} if role == "video" else {selection[role]}
    return [item for item in (project.get("photometry") or {}).get("regions", []) if item["frame"] in indices]


def fingerprint(project, role):
    return hashlib.sha256(json.dumps({
        "protocol": REVISION, "shared": shared_context(project), "regions": relevant_regions(project, role),
    }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def clean_string(value):
    if not isinstance(value, str) or len(value) > 2400:
        raise ValueError("As observações fotométricas devem ser textos de até 2400 caracteres.")
    return value.strip()


def parse(project, payload, frames, get_image, source):
    if not isinstance(payload, dict) or set(payload) - {"shared", "regions"}:
        raise ValueError("Envie um objeto fotométrico com shared e/ou regions.")
    previous = project.get("photometry") or {}
    shared = previous.get("shared", {})
    character_id = previous.get("character_id")
    if "shared" in payload:
        raw = payload["shared"]
        if not isinstance(raw, dict) or set(raw) - (set(SHARED) | {"status"}):
            raise ValueError("Campos do contexto fotométrico inválidos.")
        status = raw.get("status", "pending")
        if status not in STATUSES:
            raise ValueError("Informe o estado das observações fotométricas.")
        shared = {key: clean_string(value) for key, value in raw.items() if key != "status"}
        shared["status"] = status
        character_id = (project.get("character") or {}).get("id")
    if "regions" not in payload:
        return {**previous, "shared": shared, "character_id": character_id, "source": source}
    values = payload["regions"]
    if not isinstance(values, list) or len(values) > 24:
        raise ValueError("Use até 24 regiões fotométricas por projeto.")
    selected = {project["selection"][key] for key in ("initial", "peak", "final")}
    previous_regions = {(item["frame"], item["region"]): item for item in previous.get("regions", [])}
    regions = {}
    for value in values:
        if not isinstance(value, dict):
            raise ValueError("Cada região deve ser um objeto.")
        frame, region = value.get("frame"), value.get("region")
        if type(frame) is not int or not 0 <= frame < len(frames) or region not in REGIONS:
            raise ValueError("Informe um quadro real e uma região reconhecida.")
        key = (frame, region)
        if key in regions:
            raise ValueError("Região repetida no mesmo quadro.")
        if frame not in selected and key not in previous_regions:
            raise ValueError("Registre novas regiões em uma das três referências principais.")
        status = value.get("status", "pending")
        note = clean_string(value.get("note", ""))
        if status not in STATUSES or status == "observed" and not note:
            raise ValueError("Uma observação visual exige descrição e estado válidos.")
        item = {"frame": frame, "time": frames[frame]["time"], "region": region,
                "status": status, "note": note}
        bounds = value.get("bounds")
        if bounds is not None:
            if not isinstance(bounds, list) or len(bounds) != 4 or any(
                type(coord) not in (int, float) or not math.isfinite(coord) or not 0 <= coord <= 1 for coord in bounds
            ):
                raise ValueError("Use x, y, largura e altura normalizados entre 0 e 1.")
            x, y, w, h = bounds
            if w <= 0 or h <= 0 or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
                raise ValueError("A região precisa estar dentro do quadro e ter área positiva.")
            item["bounds"] = bounds
            old = previous_regions.get(key, {})
            if old.get("bounds") == bounds and "measurement" in old:
                item["measurement"] = old["measurement"]
        regions[key] = item
    measure_by_frame = defaultdict(list)
    for item in regions.values():
        if "bounds" in item and "measurement" not in item:
            measure_by_frame[item["frame"]].append(item)
    for frame, pending in measure_by_frame.items():
        with Image.open(get_image(frame)) as image:
            for item in pending:
                item["measurement"] = measure(image, item["bounds"])
    return {"shared": shared, "character_id": character_id, "regions": list(regions.values()), "source": source}


def measure(image, bounds):
    x, y, w, h = bounds
    width, height = image.size
    left, top = math.floor(x * width), math.floor(y * height)
    right = min(width, math.ceil((x + w) * width))
    bottom = min(height, math.ceil((y + h) * height))
    if right <= left or bottom <= top:
        raise ValueError("A região indicada não contém pixels.")
    with image.crop((left, top, right, bottom)).convert("L") as luma:
        stats = ImageStat.Stat(luma)
        return {"encoded_luma_mean": round(stats.mean[0], 2),
                "encoded_luma_spread": round(stats.stddev[0], 2),
                "pixel_count": (right - left) * (bottom - top)}


def without_protocol(body):
    pattern = rf"(?ms)^{re.escape(BEGIN)}\s*\n.*?^{re.escape(END)}\s*(?:\n|$)"
    return re.sub(pattern, "", body).strip()


def apply(body, project, role):
    context = shared_context(project)
    ref = context["identity_reference"]
    identity = ref["name"] if ref else "Use the official character reference when supplied. Leave intrinsic traits unknown until then."
    text = [
        BEGIN,
        "REFERENCE AUTHORITY — The corresponding original photographic plate governs scenery, pose, perspective "
        "and light at that instant. The official character reference governs intrinsic identity. Previously "
        "approved reconstructions have complementary authority for continuity only. If an instruction "
        "conflicts with these locks, follow the photographic reference hierarchy.",
        *(f"{heading}\n{description}" for _, heading, description in RULES),
        "SHARED PROJECT CONTEXT\n"
        f"Official identity reference: {identity}\n"
        + ("Approved continuity references: " + ", ".join(item["name"] for item in context["continuity"])
           if context["continuity"] else "Approved continuity references: none supplied.")
        + "\n" + ("\n".join(f"{SHARED[key]}: {value}" for key, value in context["observed"].items())
                  if context["observed"] else "Confirmed shared visual notes are pending."),
    ]
    if role == "video":
        text.append("Apply each anchor's light in its own time range. Carry continuous lighting and color "
                    "between anchors. Never use a continuity image to replace a contemporaneous anchor.")
    if context["continuity"] or (role == "video" and ref):
        next_attachment = 5 if role == "video" else 3
        order = []
        if role == "video" and ref:
            order.append(f"Attachment {next_attachment:02}: {ref['name']} — official identity only.")
            next_attachment += 1
        order.extend(f"Attachment {next_attachment+i:02}: {item['name']} — approved continuity only."
                     for i, item in enumerate(context["continuity"]))
        text.append("ADDITIONAL ATTACHMENT ORDER\n" + "\n".join(order))
    region_lines = []
    for item in relevant_regions(project, role):
        label = f"Frame {item['frame']} at {item['time']} s · {REGIONS[item['region']]}"
        if item["status"] == "observed":
            region_lines.append(f"{label} — reviewed observation: {item['note']}")
        elif item["status"] == "estimated" and item["note"]:
            region_lines.append(f"{label} — estimate, verify against the plate before use: {item['note']}")
        measured = item.get("measurement")
        if measured:
            region_lines.append(
                f"{label} — direct decoded-pixel measurement: mean encoded luma "
                f"{measured['encoded_luma_mean']}/255, spread {measured['encoded_luma_spread']}/255 across "
                f"{measured['pixel_count']} pixels. These measurements cannot establish physical incident "
                "light direction or intrinsic pigmentation."
            )
    if not region_lines:
        region_lines.append("Regional observations are pending. Inspect the visible lighting asymmetry in the "
                            "plate and adapt it to approved anatomy. Leave hidden regions unresolved.")
    text.append("FRAME-SPECIFIC PHOTOMETRIC EVIDENCE\n" + "\n".join(region_lines))
    text.append("PHOTOGRAPHIC FINAL CHECK — apply to the externally rendered output.\n"
                + "\n".join(f"{index}. {check}" for index, check in enumerate(CHECKS, 1)))
    text.append(END)
    return without_protocol(body) + "\n\n" + "\n\n".join(text)
