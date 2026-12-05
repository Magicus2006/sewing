/* Окно «Новое изделие»: вкладки. Сумма и цена: money_fields.js, редактор операций: ops_editor.js. */
(function () {
  "use strict";
  var form = document.getElementById("item-form");
  if (!form) return;

  // ---------- вкладки
  var tabs = form.querySelectorAll("[data-tab]");
  var panels = form.querySelectorAll("[data-panel]");
  function show(name) {
    tabs.forEach(function (t) {
      var on = t.dataset.tab === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
    });
    panels.forEach(function (p) { p.hidden = p.dataset.panel !== name; });
  }
  tabs.forEach(function (t) { t.addEventListener("click", function () { show(t.dataset.tab); }); });
  form.querySelectorAll("[data-goto]").forEach(function (b) {
    b.addEventListener("click", function () { show(b.dataset.goto); window.scrollTo(0, 0); });
  });
  show(form.dataset.tab || "params");
})();
