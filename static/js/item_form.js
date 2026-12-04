/* Окно «Новое изделие»: вкладки, расчёт суммы и цены, редактор техкарты (копирование, перетаскивание). */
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

  // ---------- техкарта
  var body = document.getElementById("ops-body");
  var tpl = document.getElementById("op-row");

  function parseTime(v) {
    v = String(v).trim().replace(",", ".");
    if (!v) return 0;
    if (v.indexOf(":") >= 0) {
      var parts = v.split(":").map(function (x) { return parseInt(x, 10) || 0; });
      var sec = 0;
      parts.forEach(function (x) { sec = sec * 60 + x; });
      return sec;
    }
    return Math.round(parseFloat(v) || 0);
  }
  function fmtTime(sec) {
    sec = Math.round(sec);
    var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    var ss = (s < 10 ? "0" : "") + s;
    return h ? h + ":" + (m < 10 ? "0" : "") + m + ":" + ss : m + ":" + ss;
  }

  function rows() { return Array.prototype.slice.call(body.querySelectorAll("tr.op-row")); }

  function refresh() {
    var n = 0, secs = 0;
    rows().forEach(function (tr, i) {
      tr.querySelector(".op-seq").textContent = i + 1;
      var fixed = tr.querySelector(".op-mode").value === "fixed";
      tr.querySelector(".op-fixed").disabled = !fixed;
      if (!fixed) tr.querySelector(".op-fixed").value = "";
      if (tr.querySelector(".op-name").value.trim()) {
        n += 1;
        var q = parseInt(tr.querySelector(".op-qty").value, 10) || 1;
        secs += Math.round(parseTime(tr.querySelector(".op-time").value) / q);
      }
    });
    document.getElementById("ops-count").textContent = n;
    document.getElementById("ops-summary").textContent =
      n ? "Операций: " + n + " · общее время на единицу: " + fmtTime(secs) : "Операций пока нет.";
  }

  function addRow(op) {
    var tr = tpl.content.firstElementChild.cloneNode(true);
    op = op || {};
    tr.querySelector(".op-name").value = op.name || "";
    tr.querySelector(".op-time").value = op.sample_time_sec ? fmtTime(op.sample_time_sec) : "";
    tr.querySelector(".op-qty").value = op.sample_qty || 1;
    tr.querySelector(".op-mode").value = op.mode === "fixed" ? "fixed" : "time";
    tr.querySelector(".op-fixed").value = op.fixed_rate || "";
    body.appendChild(tr);
    refresh();
    return tr;
  }

  body.addEventListener("input", refresh);
  body.addEventListener("change", function (e) {
    if (e.target.classList.contains("op-time")) {
      var s = parseTime(e.target.value);
      e.target.value = s ? fmtTime(s) : "";
    }
    refresh();
  });
  body.addEventListener("click", function (e) {
    var del = e.target.closest(".op-del");
    if (del) { del.closest("tr").remove(); refresh(); }
  });
  document.getElementById("add-op").addEventListener("click", function () {
    addRow().querySelector(".op-name").focus();
  });

  // ---------- перетаскивание строк (мышь и палец)
  var dragging = null;
  body.addEventListener("pointerdown", function (e) {
    var handle = e.target.closest(".op-handle");
    if (!handle) return;
    dragging = handle.closest("tr");
    dragging.style.opacity = "0.5";
    if (handle.setPointerCapture) handle.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  body.addEventListener("pointermove", function (e) {
    if (!dragging) return;
    var el = document.elementFromPoint(e.clientX, e.clientY);
    var over = el && el.closest("tr.op-row");
    if (!over || over === dragging || over.parentNode !== body) return;
    var box = over.getBoundingClientRect();
    body.insertBefore(dragging, e.clientY < box.top + box.height / 2 ? over : over.nextSibling);
  });
  function drop() {
    if (!dragging) return;
    dragging.style.opacity = "";
    dragging = null;
    refresh();
  }
  body.addEventListener("pointerup", drop);
  body.addEventListener("pointercancel", drop);

  // ---------- копирование из техкарты или другого изделия
  var src = document.getElementById("src");
  var status = document.getElementById("copy-status");
  var templateId = document.getElementById("template-id");
  var nameInput = document.getElementById("f-name");

  function copyFrom(mode) {
    var parts = src.value.split(":");
    if (parts.length !== 2) { status.textContent = "Сначала выберите, откуда копировать."; return; }
    var hasRows = rows().some(function (tr) { return tr.querySelector(".op-name").value.trim(); });
    if (mode === "replace" && hasRows && !window.confirm("Заменить текущие операции выбранными?")) return;
    status.textContent = "Загружаю…";
    var url = form.dataset.opsUrl + "?kind=" + encodeURIComponent(parts[0]) + "&id=" + encodeURIComponent(parts[1]);
    fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("bad"); return r.json(); })
      .then(function (d) {
        if (mode === "replace") {
          body.innerHTML = "";
          templateId.value = d.template_id || "";
        }
        d.ops.forEach(addRow);
        if (!nameInput.value.trim()) nameInput.value = d.name;
        status.textContent = "Скопировано операций: " + d.ops.length + ". Их можно менять и переставлять.";
      })
      .catch(function () { status.textContent = "Не удалось загрузить операции. Попробуйте ещё раз."; });
  }
  document.getElementById("copy-replace").addEventListener("click", function () { copyFrom("replace"); });
  document.getElementById("copy-append").addEventListener("click", function () { copyFrom("append"); });

  // ---------- старт и отправка
  var initial = [];
  try { initial = JSON.parse(document.getElementById("initial-ops").textContent) || []; } catch (e) { initial = []; }
  initial.forEach(addRow);
  refresh();

  form.addEventListener("submit", function () {
    var data = rows().map(function (tr) {
      return {
        name: tr.querySelector(".op-name").value.trim(),
        sample_time_sec: parseTime(tr.querySelector(".op-time").value),
        sample_qty: parseInt(tr.querySelector(".op-qty").value, 10) || 1,
        mode: tr.querySelector(".op-mode").value,
        fixed_rate: tr.querySelector(".op-fixed").value.trim()
      };
    });
    document.getElementById("operations-json").value = JSON.stringify(data);
  });
})();
