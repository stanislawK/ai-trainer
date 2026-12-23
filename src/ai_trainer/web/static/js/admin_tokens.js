// The admin's tokens page (ADR-0036, ADR-0038, #455, #802). It updates the Liquid Glass expiry
// chip selector, opens the revoke dialogs, opens the dialog that shows a new token once, copies
// the token, and removes that dialog, with the token in it, when it closes. The server never sends
// the token again.
(function () {
  function showCreated() {
    var dialog = document.querySelector("#tokens [data-token-created]");
    if (dialog && !dialog.open && typeof dialog.showModal === "function") {
      dialog.showModal();
      var value = dialog.querySelector("[data-token-value]");
      if (value) {
        value.select();
      }
    }
  }

  function copied(button) {
    var idle = button.querySelector("[data-token-copy-idle]");
    var done = button.querySelector("[data-token-copy-done]");
    if (idle && done) {
      idle.hidden = true;
      done.hidden = false;
    }
  }

  function selectExpiry(chip) {
    var group = chip.closest("[data-expiry-group]");
    var form = chip.closest("form");
    if (!group || !form) {
      return;
    }
    var buttons = group.querySelectorAll("[data-expiry]");
    buttons.forEach(function (btn) {
      var active = btn === chip;
      btn.setAttribute("aria-checked", String(active));
      btn.classList.toggle("lg-clear", active);
      btn.classList.toggle("lg-ghost", !active);
      var icon = btn.querySelector("[data-expiry-icon]");
      if (icon) {
        icon.hidden = !active;
      }
    });
    var input = form.querySelector("[data-expiry-input]");
    if (input && chip.dataset.expiry) {
      input.value = chip.dataset.expiry;
    }
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!(target instanceof Element) || !target.closest("#tokens")) {
      return;
    }
    var chip = target.closest("[data-expiry]");
    if (chip) {
      selectExpiry(chip);
      return;
    }
    var copy = target.closest("[data-token-copy]");
    if (copy) {
      var value = copy.closest("dialog").querySelector("[data-token-value]");
      if (value && navigator.clipboard) {
        navigator.clipboard.writeText(value.value).then(
          function () {
            copied(copy);
          },
          function () {
            // The browser refused the clipboard: select the token so it can be copied by hand.
            value.select();
          }
        );
      } else if (value) {
        value.select();
      }
      return;
    }
    var opener = target.closest("[data-token-revoke]");
    var dialog = opener && document.getElementById(opener.dataset.tokenRevoke);
    if (dialog && typeof dialog.showModal === "function") {
      dialog.showModal();
    }
  });

  document.addEventListener("keydown", function (event) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") {
      return;
    }
    var target = event.target;
    if (!(target instanceof Element) || !target.closest("#tokens")) {
      return;
    }
    var chip = target.closest("[data-expiry]");
    var group = chip && chip.closest("[data-expiry-group]");
    if (!chip || !group) {
      return;
    }
    var buttons = Array.from(group.querySelectorAll("[data-expiry]"));
    var index = buttons.indexOf(chip);
    if (index === -1) {
      return;
    }
    event.preventDefault();
    var step = event.key === "ArrowRight" ? 1 : -1;
    var next = buttons[(index + step + buttons.length) % buttons.length];
    selectExpiry(next);
    next.focus();
  });

  // Closing the created dialog (Done or Escape) drops it, so the token leaves the page.
  document.addEventListener(
    "close",
    function (event) {
      var dialog = event.target;
      if (dialog instanceof HTMLDialogElement && dialog.matches("[data-token-created]")) {
        dialog.remove();
      }
    },
    true
  );

  document.addEventListener("htmx:after:swap", showCreated);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", showCreated);
  } else {
    showCreated();
  }
})();
