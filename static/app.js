/* Every POST goes through fetch with the X-Requested-With header (the server refuses it otherwise). */
(function () {
  function all(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }

  // Phone photos are several MB each: shrink them before sending (the server shrinks to 2000 px anyway).
  async function shrink(file) {
    if (!/^image\//.test(file.type) || file.size < 700000 || !window.createImageBitmap) return file;
    try {
      var bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
      var s = Math.min(1, 2000 / Math.max(bmp.width, bmp.height));
      var c = document.createElement("canvas");
      c.width = Math.round(bmp.width * s);
      c.height = Math.round(bmp.height * s);
      var x = c.getContext("2d");
      x.fillStyle = "#fff";
      x.fillRect(0, 0, c.width, c.height);
      x.drawImage(bmp, 0, 0, c.width, c.height);
      var blob = await new Promise(function (done) { c.toBlob(done, "image/jpeg", 0.92); });
      return blob ? new File([blob], file.name.replace(/\.\w+$/, "") + ".jpg", { type: "image/jpeg" }) : file;
    } catch (e) { return file; }
  }

  document.addEventListener("submit", async function (e) {
    var form = e.target, button = e.submitter;
    if (form.method !== "post") return;
    e.preventDefault();
    if (form.dataset.busy) return;                       // a double tap sends once
    if (button && button.dataset.confirm && !window.confirm(button.dataset.confirm)) return;
    var url = (button && button.getAttribute("formaction")) || form.getAttribute("action") || location.href;
    var body = new FormData(form);
    if (button && button.name) body.append(button.name, button.value);
    form.dataset.busy = "1";
    if (button) button.disabled = true;
    var wait;
    if (form.dataset.wait) {
      wait = document.createElement("p");
      wait.className = "notice ok";
      wait.setAttribute("role", "status");
      wait.textContent = form.dataset.wait;
      form.appendChild(wait);
    }
    try {
      var multipart = form.enctype === "multipart/form-data";
      if (multipart) {
        var inputs = Array.prototype.slice.call(form.querySelectorAll("input[type=file]"));
        for (var i = 0; i < inputs.length; i++) {
          if (!inputs[i].files.length || inputs[i].matches(":disabled")) continue;
          body.delete(inputs[i].name);
          for (var j = 0; j < inputs[i].files.length; j++) body.append(inputs[i].name, await shrink(inputs[i].files[j]));
        }
      }
      var r = await fetch(url, { method: "POST", headers: { "X-Requested-With": "fetch" },
                                 body: multipart ? body : new URLSearchParams(body) });
      if (r.redirected) { location.assign(r.url); if (r.url === location.href) location.reload(); return; }
      var page = await r.text();
      document.open(); document.write(page); document.close();
    } catch (err) {
      window.alert("Could not reach the server. Check the connection and try again.");
      delete form.dataset.busy;
      if (button) button.disabled = false;
      if (wait) wait.remove();
    }
  });

  all("[data-autosubmit]").forEach(function (el) {
    el.addEventListener("change", function () { el.form.requestSubmit(); });
  });

  // Upload: the documents open up once a company is chosen.
  all("[data-unlocks]").forEach(function (select) {
    var box = document.getElementById(select.dataset.unlocks);
    function sync() { box.disabled = !select.value; }
    select.addEventListener("change", sync);
    sync();
  });

  all("[data-preview]").forEach(function (input) {
    input.addEventListener("change", function () {
      var img = document.getElementById(input.dataset.preview);
      if (input.files.length) { img.src = URL.createObjectURL(input.files[0]); img.hidden = false; }
    });
  });

  // Register table: choosing 2 shifts opens the second In and Out for that day.
  all("[data-shifts]").forEach(function (select) {
    select.addEventListener("change", function () {
      Array.prototype.forEach.call(select.closest("fieldset").querySelectorAll("[data-second]"), function (el) {
        el.hidden = select.value !== "2";
      });
    });
  });

  // Register table: show each day's hours, so a misread time (a 23-hour day) stands out.
  all("fieldset.day").forEach(function (box) {
    function minutes(key) {
      var m = /^\s*(\d{1,2})[:.]?(\d{2})\s*$/.exec(box.querySelector("[name^='" + key + "_']").value);
      return m && +m[1] < 24 && +m[2] < 60 ? m[1] * 60 + +m[2] : null;
    }
    function span(a, b) { return a === null || b === null ? 0 : (b - a + 1440) % 1440; }
    function show() {
      var total = span(minutes("in"), minutes("out"));
      if (box.querySelector("[data-shifts]").value === "2") total += span(minutes("in2"), minutes("out2"));
      var text = total ? "Hours this day: " + Math.floor(total / 60) + "h " + ("0" + (total % 60)).slice(-2) + "m" : "";
      if (total > 16 * 60) text += " - very long, please check";
      box.querySelector("[data-hours]").textContent = text;
    }
    box.addEventListener("input", show);
    box.addEventListener("change", show);
    show();
  });

  // Salary sheet: the pop-up over a figure that differs from the uploaded file. Fixed, so the scrolling table
  // cannot cut it off.
  var tip = null;
  function hideTip() { if (tip) { tip.remove(); tip = null; } }
  function showTip(e) {
    var cell = e.target.closest && e.target.closest("td[data-tip]");
    if (!cell) return;
    hideTip();
    tip = document.createElement("div");
    tip.className = "tip";
    tip.setAttribute("role", "tooltip");
    tip.textContent = cell.dataset.tip;
    document.body.appendChild(tip);
    var at = cell.getBoundingClientRect(), box = tip.getBoundingClientRect();
    tip.style.left = Math.max(8, Math.min(at.left, window.innerWidth - box.width - 8)) + "px";
    tip.style.top = (at.bottom + box.height + 8 < window.innerHeight ? at.bottom + 4 : Math.max(8, at.top - box.height - 4)) + "px";
  }
  document.addEventListener("mouseover", showTip);
  document.addEventListener("focusin", showTip);
  document.addEventListener("mouseout", function (e) { if (e.target.closest && e.target.closest("td[data-tip]")) hideTip(); });
  document.addEventListener("focusout", hideTip);
  document.addEventListener("scroll", hideTip, true);

  // Invoice: number the lines and show the amounts as they are typed (the server works them out again).
  var invoice = document.getElementById("invoice");
  if (invoice) {
    var lines = document.getElementById("lines");
    var num = function (text) { var n = String(text).replace(/,/g, "").trim(); return /^\d+(\.\d{1,2})?$/.test(n) ? Number(n) : null; };
    var half = function (x) { return Math.floor(x + 0.5 + 1e-7); };
    var rs = function (x) { return x.toLocaleString("en-IN"); };
    var work = function () {
      var rows = Array.prototype.slice.call(lines.querySelectorAll(".billline"));
      var read = rows.map(function (row) {
        var select = row.querySelector("select"), option = select.options[select.selectedIndex];
        row.querySelector(".ask").textContent = option.dataset.ask || "Amount (Rs.)";
        row.querySelector(".itemname").hidden = select.value !== "other";
        row.querySelector(".pct").hidden = select.value !== "pf";
        return { row: row, kind: select.value, value: num(row.querySelector("[name=value]").value),
                 percent: num(row.querySelector("[name=percent]").value) };
      });
      var base = 0, sub = 0;
      read.forEach(function (l) { if ((l.kind === "wages" || l.kind === "bonus") && l.value !== null) base += half(l.value); });
      read.forEach(function (l, i) {
        var v = l.value, amount = null;
        if (v !== null && l.kind && !(l.kind === "pf" && l.percent === null)) {
          amount = l.kind === "service" ? half(base * v / 100) : l.kind === "esic" ? half(v * 3.25 / 100)
            : l.kind === "lwf" ? half(v * 2) : l.kind === "pf" ? half(v * l.percent / 100) : half(v);
          sub += amount;
        }
        l.row.querySelector(".sno").textContent = i + 1 + ".";
        l.row.querySelector("output").textContent = amount === null ? "-" : "Rs. " + rs(amount);
      });
      var gst = half(sub * 9 / 100);
      var sums = { sub: sub, sgst: gst, cgst: gst, total: sub + 2 * gst };
      Object.keys(sums).forEach(function (k) { invoice.querySelector("[data-sum=" + k + "]").textContent = "Rs. " + rs(sums[k]); });
      document.getElementById("add-line").hidden = rows.length >= Number(lines.dataset.max);
    };
    document.getElementById("add-line").addEventListener("click", function () {
      lines.appendChild(document.getElementById("line-tpl").content.cloneNode(true));
      work();
      lines.lastElementChild.querySelector("select").focus();
    });
    lines.addEventListener("click", function (e) {
      if (!e.target.matches("[data-remove]")) return;
      if (lines.querySelectorAll(".billline").length > 1) e.target.closest(".billline").remove();
      work();
    });
    lines.addEventListener("input", work);
    lines.addEventListener("change", work);
    work();
  }

  // Advance form: the Today button.
  all("[data-fill]").forEach(function (b) {
    b.addEventListener("click", function () { document.getElementById(b.dataset.fill).value = b.dataset.value; });
  });

  // Worker edit mode: Today fills the last day, and any date up to today means the worker has left.
  var endDate = document.getElementById("end_date"), remarkBox = document.getElementById("remark");
  if (endDate && remarkBox) {
    var leftIfPast = function () { if (endDate.value && endDate.value <= endDate.dataset.today) remarkBox.value = "Left"; };
    endDate.addEventListener("change", leftIfPast);
    all("[data-end]").forEach(function (b) {
      b.addEventListener("click", function () {
        endDate.value = b.dataset.end === "today" ? endDate.dataset.today : "";
        leftIfPast();
      });
    });
  }

  // Review page: copy the permanent address, count required fields, relabel edited values.
  var review = document.getElementById("review");
  if (review) {
    var same = document.getElementById("same_addr");
    var perm = document.getElementById("f_permanent_address");
    var temp = document.getElementById("f_temp_address");
    var update = function (e) {
      if (same && perm && temp) {
        temp.readOnly = same.checked;
        if (same.checked) temp.value = perm.value;
      }
      var need = all("#review [data-required]");
      var done = need.filter(function (el) { return el.value.trim(); }).length;
      document.getElementById("filled").value = need.length ? done / need.length : 1;
      document.getElementById("filled-text").textContent = done + " of " + need.length + " required fields filled";
      var box = e && e.target.closest(".field");
      if (box && e.target.name && e.target.type !== "checkbox") {
        var label = box.querySelector(".st"), value = e.target.value.trim();
        if (!label.dataset.first) { label.dataset.first = label.className; label.dataset.html = label.innerHTML; }
        if (value === box.dataset.auto.trim()) {
          label.className = label.dataset.first;
          label.innerHTML = label.dataset.html;
        } else {
          label.className = "st " + (value ? "st-manual" : "st-missing");
          label.textContent = value ? "Typed by hand" : "Empty";
        }
      }
    };
    review.addEventListener("input", update);
    review.addEventListener("change", update);
    update();
  }
})();
