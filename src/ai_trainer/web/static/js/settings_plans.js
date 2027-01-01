// Settings -> Training plans (#1085): opens confirmation dialogs via [data-plan-dialog].
(function () {
  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-plan-dialog]");
    if (!trigger) return;
    var dialog = document.getElementById(trigger.dataset.planDialog);
    if (dialog) dialog.showModal();
  });
})();
