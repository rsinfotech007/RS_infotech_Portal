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
<title>Invoice correction</title><link rel="stylesheet" href="/static/style.css"></head><body><main class="narrow">
<div class="card"><h1>Invoice correction</h1>
<p>Choose an invoice PDF. The <b>L_IC</b> line is removed, the total and the amount in words are corrected, and the new PDF downloads.</p>
{% if error %}<div class="msg error" role="alert">{{ error }}</div>{% endif %}
<form method="post" enctype="multipart/form-data" action="{{ request.script_root }}/">
<input type="hidden" name="token" value="{{ token }}">
<label for="f">Invoice PDF</label><input id="f" type="file" name="invoice" accept="application/pdf,.pdf" required>
<p><button class="wide">Correct and download</button></p></form>
<p class="muted">Your file is not saved on the server. Please check the downloaded invoice before sending it.</p>
<p><a href="/apps">Back to my apps</a></p></div></main></body></html>"""


def page(error=None, status=200):
    token = request.cookies.get("ic_csrf") or secrets.token_hex(16)
    resp = make_response(render_template_string(PAGE, error=error, token=token), status)
    resp.set_cookie("ic_csrf", token, path=request.script_root or "/", httponly=True, samesite="Lax", secure=request.is_secure)
    return resp


@app.before_request
def signed_in():
    if "portal.user" not in request.environ:  # the portal always sets it
        abort(500)


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "GET":
        return page()
    token = request.cookies.get("ic_csrf")
    if not token or not secrets.compare_digest(request.form.get("token", ""), token):
        return page("This page has expired. Please choose the file again.", 400)
    upload = request.files.get("invoice")
    if not upload or not upload.filename:
        return page("Please choose a PDF file first.", 400)
    try:
        fixed, _ = correct(upload.read())
    except Refuse as why:
        return page(str(why), 422)
    name = (os.path.splitext(secure_filename(upload.filename))[0] or "invoice") + "-corrected.pdf"
    # plain bytes, not send_file: the host's web server crashes (500) when asked to send an in-memory "file"
    return Response(fixed, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.errorhandler(413)
def too_big(_):
    return page("That file is bigger than 5 MB. An invoice is normally much smaller.", 413)


application = app
