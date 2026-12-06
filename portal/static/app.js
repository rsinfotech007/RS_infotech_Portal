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
