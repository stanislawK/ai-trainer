/* Local Design Studio shell for zero-CDN mocks in docs/design/mocks/ (ADR-0019).
 * - <studio-icon name="dumbbell" class="size-5">: loads vendored Lucide SVGs from
 *   /static/icons/lucide/<name>.svg with stroke-width 1.75 (matches Jinja icon() 1:1).
 * - Theme switcher: honors ?theme=trainer-dark|trainer-light|dark|light and adds a
 *   floating toggle button (hidden when ?chrome=0 or <html data-studio-chrome="hidden">).
 */
(() => {
  const VALID_ICON = /^[a-z0-9]+(-[a-z0-9]+)*$/;
  const iconCache = new Map();

  const normalizeTheme = (value) => {
    if (!value) return null;
    const lower = value.toLowerCase();
    if (lower === "dark" || lower === "trainer-dark") return "trainer-dark";
    if (lower === "light" || lower === "trainer-light") return "trainer-light";
    return null;
  };

  const applyTheme = (theme) => {
    const resolved = normalizeTheme(theme) || "trainer-dark";
    document.documentElement.dataset.theme = resolved;
    document.documentElement.style.colorScheme = resolved === "trainer-light" ? "light" : "dark";
    return resolved;
  };

  const loadIcon = (name) => {
    if (!iconCache.has(name)) {
      iconCache.set(
        name,
        fetch(`/static/icons/lucide/${name}.svg`)
          .then((res) => (res.ok ? res.text() : ""))
          .then((src) => {
            const start = src.indexOf("<svg");
            if (start < 0) return null;
            const headEnd = src.indexOf(">", start);
            const openTag = src.slice(start, headEnd + 1);
            const vb = openTag.match(/viewBox="([^"]+)"/)?.[1] || "0 0 24 24";
            const cap = openTag.match(/stroke-linecap="([^"]+)"/)?.[1] || "round";
            const join = openTag.match(/stroke-linejoin="([^"]+)"/)?.[1] || "round";
            const inner = src.slice(headEnd + 1, src.lastIndexOf("</svg>")).trim();
            return { vb, cap, join, inner };
          }),
      );
    }
    return iconCache.get(name);
  };

  class StudioIcon extends HTMLElement {
    static observedAttributes = ["name", "stroke"];
    connectedCallback() { this.render(); }
    attributeChangedCallback() { if (this.isConnected) this.render(); }
    async render() {
      const name = this.getAttribute("name") || "";
      if (!VALID_ICON.test(name)) return;
      const svg = await loadIcon(name);
      if (!svg || this.getAttribute("name") !== name) return;
      const stroke = this.getAttribute("stroke") || "1.75";
      const root = this.shadowRoot || this.attachShadow({ mode: "open" });
      root.innerHTML =
        `<style>:host{display:inline-block;flex:none}svg{display:block;width:100%;height:100%}</style>` +
        `<svg viewBox="${svg.vb}" fill="none" stroke="currentColor" stroke-width="${stroke}" ` +
        `stroke-linecap="${svg.cap}" stroke-linejoin="${svg.join}" aria-hidden="true">${svg.inner}</svg>`;
    }
  }
  if (!customElements.get("studio-icon")) customElements.define("studio-icon", StudioIcon);

  const params = new URLSearchParams(window.location.search);
  let currentTheme = applyTheme(params.get("theme") || document.documentElement.dataset.theme);

  const mountToggle = () => {
    if (params.get("chrome") === "0" || document.documentElement.dataset.studioChrome === "hidden") {
      return;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.studioThemeToggle = "";
    btn.setAttribute("aria-label", "Switch theme");
    Object.assign(btn.style, {
      position: "fixed", right: "16px", bottom: "16px", zIndex: "9999",
      padding: "7px 14px", borderRadius: "999px", fontSize: "12px", fontWeight: "600",
      fontFamily: "system-ui, -apple-system, sans-serif", cursor: "pointer",
      border: "1px solid rgba(128,148,176,0.35)", backdropFilter: "blur(12px)",
      background: "rgba(20,26,36,0.78)", color: "#eef2f6",
    });
    const syncLabel = () => {
      btn.textContent = currentTheme === "trainer-dark" ? "Theme: Dark" : "Theme: Light";
    };
    btn.addEventListener("click", () => {
      currentTheme = applyTheme(currentTheme === "trainer-dark" ? "trainer-light" : "trainer-dark");
      syncLabel();
    });
    syncLabel();
    document.body.appendChild(btn);
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountToggle, { once: true });
  } else {
    mountToggle();
  }
})();
