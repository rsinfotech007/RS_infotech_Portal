document.addEventListener("click", function (e) {
  var t = e.target.closest("[data-copy],[data-print],[data-confirm]");
  if (!t) return;
  if (t.dataset.confirm && !confirm(t.dataset.confirm)) { e.preventDefault(); return; }
  if (t.dataset.print !== undefined) { e.preventDefault(); window.print(); }
  if (t.dataset.copy) {
    e.preventDefault();
    var txt = document.getElementById(t.dataset.copy).textContent.trim(), old = t.textContent;
    (navigator.clipboard ? navigator.clipboard.writeText(txt) : Promise.reject()).then(function () { t.textContent = "Copied ✓"; })
      .catch(function () { var r = document.createRange(); r.selectNodeContents(document.getElementById(t.dataset.copy)); getSelection().removeAllRanges(); getSelection().addRange(r); t.textContent = "Selected: press Ctrl+C"; });
    setTimeout(function () { t.textContent = old; }, 3000);
  }
});
// Country -> State dropdowns: the state list follows the chosen country.
(function () {
  var c = document.getElementById("country"), s = document.getElementById("state");
  if (!c || !s || !c.dataset.states) return;
  var map = JSON.parse(c.dataset.states);
  c.addEventListener("change", function () {
    var list = map[c.value] || [];
    s.textContent = "";
    var first = document.createElement("option");
    first.value = ""; first.textContent = list.length ? "— Choose a state —" : "Not applicable";
    s.appendChild(first);
    list.forEach(function (n) { var o = document.createElement("option"); o.textContent = n; s.appendChild(o); });
  });
})();
// Add a person: show the chosen company's apps as tick boxes (all ticked at first; untick what the person must not open).
(function () {
  var c = document.getElementById("c"), box = document.getElementById("app-boxes");
  if (!c || !box || !c.dataset.apps) return;
  var map = JSON.parse(c.dataset.apps), chosen = JSON.parse(box.dataset.chosen);
  function show() {
    box.textContent = "";
    var list = map[c.value] || [];
    if (!list.length) return;
    var h = document.createElement("h2"); h.textContent = "Which apps can this person open?"; box.appendChild(h);
    list.forEach(function (a) {
      var l = document.createElement("label"), i = document.createElement("input");
      l.className = "check"; i.type = "checkbox"; i.name = "apps"; i.value = a[0]; i.checked = chosen === null || chosen.indexOf(a[0]) >= 0;
      l.appendChild(i); l.appendChild(document.createTextNode(" " + a[1])); box.appendChild(l);
    });
  }
  c.addEventListener("change", function () { chosen = null; show(); });
  show();
})();
