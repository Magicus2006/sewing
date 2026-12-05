/* Цена за изделие, количество и сумма: меняется цена или количество, и пересчитывается сумма;
   меняется сумма, и пересчитывается цена. Окончательный расчёт делает сервер. */
(function () {
  "use strict";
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
  // у начальника цеха на странице изделия есть только количество: цены и суммы нет
  if (price && qty && total) {
    price.addEventListener("input", fromPriceOrQty);
    qty.addEventListener("input", fromPriceOrQty);
    total.addEventListener("input", fromTotal);
  }

})();
