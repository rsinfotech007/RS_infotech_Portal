// The browser does the batch: one invoice is sent at a time, results stay in this tab, and the zip is built here.
(function () {
  "use strict";
  var token = document.body.dataset.token, url = document.body.dataset.url;
  var $ = function (id) { return document.getElementById(id); };
  var rows = [], folder = "", selecting = false;
  var byName = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" }).compare; // 2 before 10, as Explorer does

  // folder by folder, the files of a folder first, then its subfolders
  function inOrder(a, b) {
    var x = a.path.split("/"), y = b.path.split("/");
    for (var i = 0; ; i++) {
      var lastX = i === x.length - 1, lastY = i === y.length - 1;
      if (lastX !== lastY) return lastX ? -1 : 1;
      var c = byName(x[i], y[i]);
      if (c || lastX) return c;
    }
  }

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }

  function save(blob, name) {
    var a = el("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 60000);
  }

  function fixedName(path) { return path.split("/").pop().replace(/\.pdf$/i, "") + "-corrected.pdf"; }

  // ---- zip (no compression: PDFs are already compressed) ----
  var crcTable = [];
  for (var n = 0; n < 256; n++) {
    var c = n;
    for (var k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    crcTable[n] = c >>> 0;
  }
  function crc32(bytes) {
    var c = 0xffffffff;
    for (var i = 0; i < bytes.length; i++) c = crcTable[(c ^ bytes[i]) & 255] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  }
  function record(fields) { // [[value, size in bytes], ...] little endian
    var size = fields.reduce(function (s, f) { return s + f[1]; }, 0), out = new Uint8Array(size), at = 0;
    fields.forEach(function (f) { for (var i = 0, v = f[0]; i < f[1]; i++, v = Math.floor(v / 256)) out[at++] = v % 256; });
    return out;
  }
  function zip(entries) {
    var d = new Date(), enc = new TextEncoder(), parts = [], central = [], offset = 0, centralSize = 0;
    var time = (d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1);
    var date = ((d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate();
    entries.forEach(function (e) {
      var name = enc.encode(e.name), len = e.bytes.length, crc = crc32(e.bytes);
      var common = [[20, 2], [0x0800, 2], [0, 2], [time, 2], [date, 2], [crc, 4], [len, 4], [len, 4], [name.length, 2], [0, 2]];
      var local = record([[0x04034b50, 4]].concat(common));
      var dir = record([[0x02014b50, 4], [20, 2]].concat(common, [[0, 2], [0, 2], [0, 2], [0, 4], [offset, 4]]));
      parts.push(local, name, e.bytes);
      central.push(dir, name);
      offset += local.length + name.length + len;
      centralSize += dir.length + name.length;
    });
    var end = record([[0x06054b50, 4], [0, 2], [0, 2], [entries.length, 2], [entries.length, 2], [centralSize, 4], [offset, 4], [0, 2]]);
    return new Blob(parts.concat(central, [end]), { type: "application/zip" });
  }

  // ---- the list ----
  function chosen() { return rows.filter(function (r) { return r.box && r.box.checked; }); }

  function refresh() {
    var good = rows.filter(function (r) { return r.blob; }), picked = chosen().length;
    $("download").disabled = !picked;
    $("download").textContent = picked ? "Download (" + picked + ")" : "Download";
    $("select").textContent = selecting ? "Cancel selection" : "Select";
    $("select").disabled = $("all").disabled = !good.length;
    document.body.classList.toggle("selecting", selecting);
  }

  function setSelecting(on) {
    selecting = on;
    if (!on) rows.forEach(function (r) { if (r.box) r.box.checked = false; });
    refresh();
  }

  function addRow(item, index) {
    var tr = el("tr"), pick = el("td", undefined, "pick"), status = el("td", "Waiting"), actions = el("td", undefined, "nw");
    tr.append(pick, el("td", String(index + 1), "num"), el("td", item.path), status, actions);
    $("list").appendChild(tr);
    return { path: item.path, file: item.file, pick: pick, status: status, actions: actions, blob: null, box: null };
  }

  function done(row, blob) {
    row.blob = blob;
    row.status.textContent = "Corrected";
    row.status.className = "good";
    row.box = el("input");
    row.box.type = "checkbox";
    row.box.setAttribute("aria-label", "Select " + row.path);
    row.box.onchange = refresh;
    row.pick.appendChild(row.box);
    var view = el("button", "View", "btn alt"), get = el("button", "Download", "btn alt");
    view.type = get.type = "button";
    view.onclick = function () { window.open(URL.createObjectURL(blob), "_blank"); };
    get.onclick = function () { save(blob, fixedName(row.path)); };
    row.actions.append(view, " ", get);
  }

  function failed(row, why) {
    row.status.textContent = why;
    row.status.className = "bad";
  }

  function send(row) {
    var body = new FormData();
    body.append("token", token);
    body.append("invoice", row.file, "invoice.pdf");
    return fetch(url, { method: "POST", body: body, credentials: "same-origin" }).then(function (r) {
      if (r.redirected) throw new Error("You have been logged out. Reload the page and log in again.");
      var type = r.headers.get("Content-Type") || "";
      if (r.ok && type.indexOf("application/pdf") === 0) return r.blob().then(function (b) { done(row, b); });
      if (type.indexOf("text/plain") === 0) return r.text().then(function (t) { failed(row, t); });
      failed(row, "The server could not process this file (error " + r.status + ").");
    });
  }

  function start(files, isFolder) {
    var all = Array.prototype.map.call(files, function (f) { return { file: f, path: f.webkitRelativePath || f.name }; });
    var pdfs = all.filter(function (i) { return /\.pdf$/i.test(i.path); });
    var skipped = all.length - pdfs.length;
    folder = "";
    if (isFolder && pdfs.length) {
      folder = pdfs[0].path.split("/")[0];
      pdfs.forEach(function (i) { i.path = i.path.slice(folder.length + 1); });
    }
    pdfs.sort(inOrder);
    selecting = false;
    $("list").textContent = "";
    $("results").hidden = !pdfs.length;
    rows = pdfs.map(addRow);
    var note = skipped ? " " + skipped + (skipped === 1 ? " other file was" : " other files were") + " ignored (not PDF)." : "";
    if (!pdfs.length) { $("progress").textContent = "No PDF files were found." + note; return; }
    $("files").disabled = $("dir").disabled = true;
    refresh();
    var count = 0;
    rows.reduce(function (chain, row) {
      return chain.then(function () {
        $("progress").textContent = "Working on " + (++count) + " of " + rows.length + "...";
        row.status.textContent = "Working...";
        return send(row).catch(function (e) { failed(row, e.message || "Could not reach the server."); }).then(refresh);
      });
    }, Promise.resolve()).then(function () {
      var good = rows.filter(function (r) { return r.blob; }).length, bad = rows.length - good;
      $("progress").textContent = good + " corrected" + (bad ? ", " + bad + " not corrected (see the list)" : "") + "." + note;
      $("files").disabled = $("dir").disabled = false;
    });
  }

  $("open-files").onclick = function () { $("files").click(); };
  $("open-folder").onclick = function () { $("dir").click(); };
  ["files", "dir"].forEach(function (id) {
    $(id).onchange = function () {
      var files = Array.from(this.files);
      this.value = ""; // so the same folder can be opened again
      if (files.length) start(files, id === "dir");
    };
  });

  $("select").onclick = function () { setSelecting(!selecting); };
  $("all").onclick = function () {
    selecting = true;
    rows.forEach(function (r) { if (r.box) r.box.checked = true; });
    refresh();
  };
  $("download").onclick = function () {
    var picked = chosen();
    if (picked.length === 1) return save(picked[0].blob, fixedName(picked[0].path));
    var top = (folder || "invoices") + "-corrected";
    Promise.all(picked.map(function (r) {
      return r.blob.arrayBuffer().then(function (b) { return { name: top + "/" + r.path, bytes: new Uint8Array(b) }; });
    })).then(function (entries) { save(zip(entries), top + ".zip"); });
  };
})();
