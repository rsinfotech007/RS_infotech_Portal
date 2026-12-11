"""The record being checked, kept on disk until it is saved or discarded: tmp/worker_digitizer/<owner>-<random>/
holds draft.json plus the downscaled document images. The owner prefix is "<portal company>-<user>-", so one user
can never open another's draft. Nothing here runs in the background: old folders are swept on each upload."""
import io
import json
import os
import secrets
import shutil
import time

from . import merge

MAX_SIDE = 2000
MAX_PIXELS = 50_000_000   # refuse decompression bombs
MAX_AGE = 3600


def _folders(root, company_id, user_id):
    if not root.is_dir():
        return []
    return [d for d in root.iterdir() if d.is_dir() and d.name.startswith(f"{company_id}-{user_id}-")]


def new(root, company_id, user_id):
    d = root / f"{company_id}-{user_id}-{secrets.token_hex(8)}"
    d.mkdir(parents=True)
    return d


def discard(root, company_id, user_id):
    for d in _folders(root, company_id, user_id):
        shutil.rmtree(d, ignore_errors=True)


def sweep(root, max_age=MAX_AGE):
    """Delete anything in the draft folder that has not been touched for an hour."""
    if not root.is_dir():
        return
    for p in root.iterdir():
        try:
            if time.time() - p.stat().st_mtime > max_age:
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
        except OSError:
            pass


def current(root, company_id, user_id):
    """(folder, data) of this user's draft, or (None, None). Opening it keeps it alive for another hour."""
    found = [d for d in _folders(root, company_id, user_id) if (d / "draft.json").is_file()]
    if not found:
        return None, None
    d = max(found, key=lambda p: (p / "draft.json").stat().st_mtime)
    try:
        data = json.loads((d / "draft.json").read_text(encoding="utf-8"))
        os.utime(d)
    except (OSError, ValueError):
        return None, None
    return d, data


def write(folder, data):
    part = folder / "draft.part"
    part.write_text(json.dumps(data, default=float), encoding="utf-8")
    part.replace(folder / "draft.json")


def blank(folder, edits=None):
    data = {"id": folder.name, "fields": merge.merge([]), "candidates": [], "warnings": [], "edits": edits or {},
            "crops": {}, "images": {}, "photo": None}
    write(folder, data)
    return data


def jpeg(stream, side=MAX_SIDE, quality=92):
    """Any uploaded picture -> upright JPEG bytes with the long side at most `side`. Raises ValueError."""
    from PIL import Image, ImageOps
    try:
        im = Image.open(stream)
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("picture too large")
        im.draft("RGB", (side, side))   # JPEGs decode at reduced size, which saves memory
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((side, side))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality)
        return out.getvalue()
    except Exception as e:
        raise ValueError(str(e)) from e


def stage(folder, files):
    """files: {slot: [FileStorage]}. Returns ({slot: [Path]}, warnings)."""
    paths, warnings = {}, []
    for slot, items in files.items():
        paths[slot] = []
        for f in items:
            try:
                data = jpeg(f.stream)
            except ValueError:
                warnings.append(f"Could not read {f.filename}. Skipped, enter its fields by hand.")
                continue
            p = folder / f"{slot}_{len(paths[slot]) + 1}.jpg"
            p.write_bytes(data)
            paths[slot].append(p)
    return paths, warnings


def store(folder, result, paths, warnings, edits):
    """Save the pipeline's result (numpy images become files)."""
    import cv2

    def keep(name, img):
        ok, buf = cv2.imencode("." + name.rsplit(".", 1)[1], img)
        if ok:
            (folder / name).write_bytes(buf.tobytes())
        return name if ok else None

    crops = {}
    for key, c in result["crops"].items():
        ink = c.get("tight")
        crops[key] = keep(f"crop_{key}.png", ink if ink is not None else c["raw"])
    photo = None
    if result["photo"]:
        photo = {"file": keep("photo.jpg", result["photo"]["image"]), "label": result["photo"]["label"]}
    data = {"id": folder.name, "fields": result["fields"], "candidates": result["candidates"],
            "warnings": warnings + result["warnings"], "edits": edits, "crops": crops,
            "images": {s: [p.name for p in ps] for s, ps in paths.items()}, "photo": photo}
    write(folder, data)
    return data
