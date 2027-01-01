// Optional starter-plan card after onboarding (PRD 0019 F29, ticket #1086): mirrors
// `static/js/install.js`. The server renders the card hidden; this script unhides it unless
// `localStorage["plan-starter-card:<user_id>"] === "dismissed"`, and persists dismissal permanently
// across reloads when the athlete clicks "Maybe later" or the top-right close button.
(function () {
  var PREFIX = "plan-starter-card:";
  var activeUserId = null;

  function storageKey(userId) {
    return PREFIX + userId;
  }

  function isDismissed(userId) {
    if (!userId) {
      return false;
    }
    try {
      return localStorage.getItem(storageKey(userId)) === "dismissed";
    } catch (e) {
      return false;
    }
  }

  function persistDismissal(userId) {
    if (!userId) {
      return;
    }
    try {
      localStorage.setItem(storageKey(userId), "dismissed");
    } catch (e) {
      // Storage unavailable (blocked, private mode): the card still hides on this page.
    }
  }

  function render() {
    document.querySelectorAll("[data-plan-starter-card]").forEach(function (card) {
      var userId = card.getAttribute("data-plan-starter-user");
      if (userId) {
        activeUserId = userId;
      }
      card.hidden = isDismissed(userId);
    });
  }

  document.addEventListener("click", function (event) {
    var dismiss = event.target.closest("[data-plan-starter-dismiss]");
    if (!dismiss) {
      return;
    }
    var card = dismiss.closest("[data-plan-starter-card]");
    var userId = (card && card.getAttribute("data-plan-starter-user")) || activeUserId;
    persistDismissal(userId);
    var slot = dismiss.closest("#plan-starter-slot");
    if (slot) {
      slot.hidden = true;
    }
  });

  document.addEventListener("htmx:after:swap", render);

  render();
})();
