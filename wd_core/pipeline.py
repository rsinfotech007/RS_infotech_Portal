"""Run all extractors on one batch of images and return merged fields."""
from . import aadhaar, pan, cheque, photo, form, merge, cleanup, slots


def process(paths, progress=None, recognizer=None, check_slots=True):
    """paths: {slot: [Path,...]}. Returns dict(fields, candidates, warnings, crops, photo, images)."""
    warnings, cands, crops, face = [], [], {}, None
    imgs = {s: [] for s in paths}
    for s, ps in paths.items():
        for p in ps:
            im = cleanup.load(p)
            if im is None:
                warnings.append(f"Could not read {p.name}. Skipped, enter its fields manually.")
                continue
            imgs[s].append(cleanup.resize_max(im))
    if check_slots:
        for s in ("form", "aadhaar", "pan", "bank"):
            for im in imgs.get(s, []):
                w = slots.check(s, im)
                if w:
                    warnings.append(w)
    steps = [("Aadhaar", lambda: aadhaar.extract(imgs.get("aadhaar", []))),
             ("PAN", lambda: pan.extract(imgs.get("pan", []))),
             ("Bank document", lambda: cheque.extract(imgs.get("bank", [])))]
    for i, (name, fn) in enumerate(steps):
        if progress:
            progress(i / 5, f"Reading {name}")
        try:
            cands += fn()
        except Exception as e:
            warnings.append(f"{name} extraction failed ({type(e).__name__}). Enter manually.")
    if imgs.get("form"):
        if progress:
            progress(0.6, "Reading handwritten form")
        c, crops, msg = form.extract(imgs["form"][0], recognizer)
        cands += c
        if msg:
            warnings.append(msg)
    face = pick_photo(imgs)
    if progress:
        progress(1.0, "Done")
    return {"fields": merge.merge(cands), "candidates": cands, "warnings": warnings, "crops": crops,
            "photo": face, "images": imgs}


def pick_photo(imgs):
    """Priority: uploaded photo > aadhaar crop > pan crop. Returns dict(image, label) or None."""
    for src, label in (("photo", "uploaded photo"), ("aadhaar", "from Aadhaar copy (low quality)"),
                       ("pan", "from PAN copy (low quality)")):
        for im in imgs.get(src, []):
            for card in (cleanup.split_cards(im) + [im]) if src != "photo" else [im]:
                crop, msg = photo.crop_face(card, min_blur=0 if src == "photo" else 15.0)
                if crop is not None:
                    return {"image": crop, "label": label}
    return None
