/* Перетаскивание операций техкарты в админке: потяните за значок «⠿» слева, номера обновятся сами.
   Работает мышью и пальцем. Порядок сохраняется кнопкой «Сохранить». */
(function () {
  "use strict";
  var group = document.getElementById("operations-group");
  if (!group) return;
  var tbody = group.querySelector("table tbody");
  if (!tbody) return;
  var changed = false;

  function rows() {
    return Array.prototype.filter.call(tbody.querySelectorAll("tr"), function (tr) {
      return tr.classList.contains("form-row") && !tr.classList.contains("empty-form");
    });
  }

  function field(tr, suffix) {
    return tr.querySelector('[name$="-' + suffix + '"]');
  }

  function isCounted(tr) {
    var del = field(tr, "DELETE");
    if (del && del.checked) return false;
    var name = field(tr, "name");
    return tr.classList.contains("has_original") || (name && name.value.trim() !== "");
  }

  function renumber() {
    var n = 0;
    rows().forEach(function (tr) {
      if (!isCounted(tr)) return;
      n += 1;
      var seq = field(tr, "seq");
      if (seq) seq.value = n;
    });
  }

  function addHandle(tr) {
    if (tr.querySelector(".op-handle")) return;
    var cell = tr.querySelector("td.original") || tr.querySelector("td");
    if (!cell) return;
    var h = document.createElement("span");
    h.className = "op-handle";
    h.textContent = "⠿";
    h.title = "Перетащите, чтобы поменять порядок";
    h.setAttribute("aria-label", "Перетащить операцию");
    h.style.cssText = "cursor:grab;font-size:1.4em;padding:0 .4em;user-select:none;touch-action:none;display:inline-block";
    cell.insertBefore(h, cell.firstChild);
  }

  var dragging = null;

  tbody.addEventListener("pointerdown", function (e) {
    var handle = e.target.closest(".op-handle");
    if (!handle) return;
    dragging = handle.closest("tr");
    dragging.style.opacity = "0.5";
    handle.setPointerCapture(e.pointerId);
    e.preventDefault();
  });

  tbody.addEventListener("pointermove", function (e) {
    if (!dragging) return;
    var el = document.elementFromPoint(e.clientX, e.clientY);
    var over = el && el.closest("tr.form-row");
    if (!over || over === dragging || over.classList.contains("empty-form") || over.parentNode !== tbody) return;
    var box = over.getBoundingClientRect();
    if (e.clientY < box.top + box.height / 2) tbody.insertBefore(dragging, over);
    else tbody.insertBefore(dragging, over.nextSibling);
  });

  function drop() {
    if (!dragging) return;
    dragging.style.opacity = "";
    dragging = null;
    changed = true;
    renumber();
    var hint = document.getElementById("op-reorder-hint");
    if (hint) hint.style.display = "block";
  }
  tbody.addEventListener("pointerup", drop);
  tbody.addEventListener("pointercancel", drop);

  // перед отправкой формы номера выставляются по порядку на экране, в том числе у новых операций
  var form = group.closest("form");
  if (form) form.addEventListener("submit", function () { if (changed) renumber(); });

  // строки, добавленные кнопкой «Добавить ещё одну операцию»
  new MutationObserver(function () { rows().forEach(addHandle); }).observe(tbody, { childList: true });
  rows().forEach(addHandle);

  var hint = document.createElement("p");
  hint.id = "op-reorder-hint";
  hint.className = "help";
  hint.textContent = "Порядок изменён. Нажмите «Сохранить», чтобы применить его.";
  hint.style.display = "none";
  group.appendChild(hint);
  var tip = document.createElement("p");
  tip.className = "help";
  tip.textContent = "Чтобы поменять порядок операций, перетащите строку за значок ⠿ слева.";
  group.insertBefore(tip, group.firstChild.nextSibling);
})();
