// My gyms in Settings (#967): opens the form for a new gym and the remove dialog, moves the focus
// after a swap, and says a request failed when htmx has no section to swap in.
(function () {
  function section() {
    return document.getElementById("my-gyms");
  }

  document.addEventListener("click", function (event) {
    var remove = event.target.closest("[data-gym-remove]");
    if (remove) document.getElementById(remove.dataset.gymRemove).showModal();
    if (!event.target.closest("[data-gym-add]")) return;
    var form = section().querySelector("[data-new-gym]");
    form.open = true;
    form.querySelector("[name=name]").focus();
  });

  document.addEventListener("htmx:after:swap", function (event) {
    var target = event.detail.ctx.target;
    if (!target || target.id !== "my-gyms") return;
    var next = section().querySelector("input[aria-invalid], select[aria-invalid]");
    (next || section().querySelector("h2")).focus({ preventScroll: !next });
  });

  function failed(event, hidden) {
    var gyms = event.target.closest && event.target.closest("#my-gyms");
    if (!gyms) return;
    gyms.querySelector("[data-gyms-failed]").hidden = hidden;
    // The alert sits behind an open dialog.
    var dialog = !hidden && gyms.querySelector("dialog[open]");
    if (dialog) dialog.close();
  }

  document.addEventListener("htmx:before:request", function (event) {
    failed(event, true);
  });
  // A network error or a timeout.
  document.addEventListener("htmx:error", function (event) {
    failed(event, false);
  });
  document.addEventListener("htmx:response:error", function (event) {
    var status = event.detail.ctx.response.status;
    // The section itself answers these two.
    if (status !== 404 && status !== 422) failed(event, false);
  });
})();
