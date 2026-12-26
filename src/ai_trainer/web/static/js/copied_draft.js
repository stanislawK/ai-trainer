// Copied-session draft card inline exclude/restore toggle (#955).
// Delegated from the document so htmx-swapped cards work without re-binding.
(() => {
  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const toggle = target?.closest("[data-copied-toggle]");
    if (!toggle) return;

    const row = toggle.closest("[data-exercise-row]");
    const card = toggle.closest("[data-draft-id]");
    if (!row || !card) return;

    const excluding = toggle.getAttribute("data-copied-toggle") === "exclude";
    const input = row.querySelector("[data-copied-excluded-input]");
    const active = row.querySelector("[data-copied-active]");
    const collapsed = row.querySelector("[data-copied-collapsed]");

    if (input) input.value = excluding ? "1" : "0";
    row.toggleAttribute("data-excluded", excluding);
    if (active) active.classList.toggle("hidden", excluding);
    if (collapsed) collapsed.classList.toggle("hidden", !excluding);

    const countEl = card.querySelector("[data-copied-count]");
    if (countEl) {
      const total = Number(countEl.getAttribute("data-total")) || card.querySelectorAll("[data-exercise-row]").length;
      const excludedCount = card.querySelectorAll("[data-exercise-row][data-excluded]").length;
      const kept = Math.max(0, total - excludedCount);
      countEl.textContent = `${kept} of ${total} exercises`;
    }

    const focusTarget = excluding
      ? collapsed?.querySelector("[data-copied-toggle='restore']")
      : active?.querySelector("[data-copied-toggle='exclude']");
    focusTarget?.focus();
  });
})();
