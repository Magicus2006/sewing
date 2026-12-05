/* Окно «Новое изделие»: вкладки, расчёт суммы и цены. Редактор операций: ops_editor.js. */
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

  // ---------- цена, количество, сумма
  var price = document.getElementById("f-price");
  var qty = document.getElementById("f-qty");
  var total = document.getElementById("f-total");
  var edited = document.getElementById("edited");

  function num(v) {
    var n = parseFloat(String(v).replace(/\s/g, "").replace(",", "."));
    return isNaN(n) ? null : n;
  }
  function money(n) { return (Math.round((n + Number.EPSILON) * 100) / 100).toFixed(2).replace(".", ","); }

  function fromPriceOrQty() {
    edited.value = "price";
    var p = num(price.value), q = num(qty.value);
    if (p !== null && q !== null && q >= 1) total.value = money(p * q);
  }
  function fromTotal() {
    edited.value = "total";
    var t = num(total.value), q = num(qty.value);
    if (t !== null && q !== null && q >= 1) price.value = money(t / q);
  }
  price.addEventListener("input", fromPriceOrQty);
  qty.addEventListener("input", fromPriceOrQty);
  total.addEventListener("input", fromTotal);

})();
