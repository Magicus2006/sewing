/* Техкарта изделия: режим «Обзор» (операция, осталось, полоса) и «Подробно» (расценки, сделано, на проверке).
   На телефоне по умолчанию обзор; выбор запоминается на устройстве. В обзоре касание карточки операции раскрывает детали. */
(function () {
  "use strict";
  var section = document.querySelector(".techcard-section");
  if (!section) return;
  var KEY = "techcardView";
  var saved = null;
  try { saved = window.localStorage.getItem(KEY); } catch (e) { saved = null; }
  var narrow = window.matchMedia && window.matchMedia("(max-width: 640px)").matches;
  var buttons = document.querySelectorAll("[data-set-view]");

  function setView(view) {
    section.dataset.view = view;
    buttons.forEach(function (b) { b.setAttribute("aria-pressed", b.dataset.setView === view ? "true" : "false"); });
  }
  setView(saved === "overview" || saved === "full" ? saved : (narrow ? "overview" : "full"));

  buttons.forEach(function (b) {
    b.addEventListener("click", function () {
      setView(b.dataset.setView);
      try { window.localStorage.setItem(KEY, b.dataset.setView); } catch (e) { /* хранилище недоступно: выбор не запоминается */ }
    });
  });
  document.querySelectorAll(".op-card").forEach(function (card) {
    card.addEventListener("click", function (e) {
      if (e.target.closest("a")) return;
      card.classList.toggle("open");
    });
  });
})();
