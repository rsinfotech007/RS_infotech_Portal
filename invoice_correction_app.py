"""Invoice Correction: upload a tax invoice PDF, get it back without the L_IC line. Nothing is stored.

A portal app (see the portal's docs/APP_CONTRACT.md): no login of its own, works under /invoice-correction."""
import os
import secrets

from flask import Flask, Response, abort, make_response, render_template_string, request
from werkzeug.utils import secure_filename

from invoice_correction_pdf import Refuse, correct

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # one invoice; the host is small

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Invoice correction</title><link rel="stylesheet" href="/static/style.css">
<style>main{max-width:900px}.bar{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px}
.pick{display:none}.selecting .pick{display:table-cell}.pick input{width:22px;height:22px}.good{color:var(--good)}.bad{color:var(--bad)}
td{overflow-wrap:anywhere}</style></head>
<body data-token="{{ token }}" data-url="{{ request.script_root }}/"><main>
<div class="card"><h1>Invoice correction</h1>
<p>Open invoice PDFs, or a whole folder of them. The <b>L_IC</b> line is removed and the total and the amount in words are corrected.</p>
<p><button type="button" id="open-files">Open files</button> <button type="button" id="open-folder" class="alt">Open folder</button></p>
<input type="file" id="files" accept="application/pdf,.pdf" multiple hidden><input type="file" id="dir" webkitdirectory hidden>
<p id="progress" role="status"></p>
<p class="muted">Your files are not saved on the server. Please check the corrected invoices before sending them.</p>
<p><a href="/apps">Back to my apps</a></p></div>
<div id="results" hidden>
<div class="bar"><div><button type="button" id="select" class="alt">Select</button> <button type="button" id="all" class="alt">Select all</button></div>
<button type="button" id="download" disabled>Download</button></div>
<div class="card"><table class="sheet"><thead><tr><th class="pick">Pick</th><th>S.No</th><th>File name</th><th>Status</th><th></th></tr></thead>
<tbody id="list"></tbody></table></div></div>
</main><script src="{{ request.script_root }}/invoice_correction.js"></script></body></html>"""


def refuse(why, status):
    return Response(why, status, mimetype="text/plain")


@app.before_request
def signed_in():
    if "portal.user" not in request.environ:  # the portal always sets it
        abort(500)


@app.route("/invoice_correction.js")
def script():
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "invoice_correction.js"), "rb") as f:
        return Response(f.read(), mimetype="text/javascript", headers={"Cache-Control": "no-cache"})


@app.route("/", methods=["GET", "POST"])
def home():
    """GET: the page. POST: one invoice in, the corrected PDF (or a plain-text reason) out."""
    if request.method == "GET":
        token = request.cookies.get("ic_csrf") or secrets.token_hex(16)
        resp = make_response(render_template_string(PAGE, token=token))
        resp.set_cookie("ic_csrf", token, path=request.script_root or "/", httponly=True, samesite="Lax", secure=request.is_secure)
        return resp
    token = request.cookies.get("ic_csrf")
    if not token or not secrets.compare_digest(request.form.get("token", ""), token):
        return refuse("This page has expired. Reload it and open the files again.", 400)
    upload = request.files.get("invoice")
    if not upload or not upload.filename:
        return refuse("No PDF file was received.", 400)
    try:
        fixed, _ = correct(upload.read())
    except Refuse as why:
        return refuse(str(why), 422)
    name = (os.path.splitext(secure_filename(upload.filename))[0] or "invoice") + "-corrected.pdf"
    # plain bytes, not send_file: the host's web server crashes (500) when asked to send an in-memory "file"
    return Response(fixed, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.errorhandler(413)
def too_big(_):
    return refuse("This file is bigger than 5 MB. An invoice is normally much smaller.", 413)


application = app
