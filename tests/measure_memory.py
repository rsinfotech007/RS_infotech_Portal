"""Peak memory of one full OCR run on synthetic documents (Linux only):  python tests/measure_memory.py"""
import resource
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import synthetic  # noqa: E402
import worker_digitizer_app  # noqa: E402,F401


def peak_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024   # Linux reports kilobytes


print(f"app imported: {peak_mb():.0f} MB")
with tempfile.TemporaryDirectory() as d:
    from wd_core import ocr, pipeline
    paths = {}
    for slot, data in (("form", synthetic.form()), ("aadhaar", synthetic.aadhaar())):
        p = Path(d) / f"{slot}_1.png"
        p.write_bytes(data)
        paths[slot] = [p]
    result = pipeline.process(paths)
    assert ocr.available() and result["fields"]["aadhaar_no"]["value"] == synthetic.AADHAAR, "OCR did not work"
    print(f"peak after one full OCR run: {peak_mb():.0f} MB")
