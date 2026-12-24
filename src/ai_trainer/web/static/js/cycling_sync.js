// The cycling sync card (#856): says a request failed when htmx has no card to swap in.
(function () {
  function alertFor(event) {
    var card = event.target.closest && event.target.closest("#cycling-sync");
    return card && card.querySelector("[data-cycling-failed]");
  }

  function set(event, hidden) {
    var alert = alertFor(event);
    if (alert) alert.hidden = hidden;
  }

  document.addEventListener("htmx:before:request", function (event) {
    set(event, true);
  });
  // A network error or a timeout.
  document.addEventListener("htmx:error", function (event) {
    set(event, false);
  });
  document.addEventListener("htmx:response:error", function (event) {
    var status = event.detail.ctx.response.status;
    // The card itself answers these two.
    if (status !== 409 && status !== 503) set(event, false);
  });
})();
