/** Shared helpers: auth token, colour-scheme toggle, confirmation dialog. */
(function () {
  const params = new URLSearchParams(window.location.search);
  const token = params.get("token");
  if (token) {
    sessionStorage.setItem("pia_web_token", token);
  }

  window.piaAuthHeaders = function () {
    const stored = sessionStorage.getItem("pia_web_token");
    if (!stored) return {};
    return { "X-PIA-Token": stored };
  };

  window.piaTokenQuery = function () {
    const stored = sessionStorage.getItem("pia_web_token");
    return stored ? `?token=${encodeURIComponent(stored)}` : "";
  };

  // ---- Colour scheme: follow the system unless the user pinned the opposite one.
  // The inline script in base.html applies the stored value before first paint;
  // CSS maps <meta name="color-scheme"> to the color-scheme property.
  const SCHEME_KEY = "pia-color-scheme";
  const meta = document.querySelector('meta[name="color-scheme"]');
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

  function stored() {
    try {
      const value = localStorage.getItem(SCHEME_KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (_) {
      return null;
    }
  }

  function rendered() {
    const pinned = meta?.content;
    if (pinned === "light" || pinned === "dark") return pinned;
    return systemDark.matches ? "dark" : "light";
  }

  function applyScheme(value) {
    if (meta) meta.content = value || "light dark";
  }

  function toggleScheme() {
    const target = rendered() === "dark" ? "light" : "dark";
    const system = systemDark.matches ? "dark" : "light";
    // Toggling back to the system's scheme undoes the override instead of pinning it.
    const next = target === system ? null : target;
    try {
      if (next) localStorage.setItem(SCHEME_KEY, next);
      else localStorage.removeItem(SCHEME_KEY);
    } catch (_) {
      /* not persisted, still applied */
    }
    applyScheme(next);
  }

  // Another tab changed the override.
  window.addEventListener("storage", (event) => {
    if (event.key === SCHEME_KEY) applyScheme(stored());
  });

  document.getElementById("theme-toggle")?.addEventListener("click", toggleScheme);

  // ---- Confirmation dialog (native <dialog> in base.html) instead of window.confirm().
  const dialog = document.getElementById("pia-confirm");

  /**
   * Ask before a destructive action. Resolves true only when the confirm button is used;
   * Cancel, Esc and a click outside all resolve false.
   */
  window.piaConfirm = function (message, { title = "Are you sure?", confirmLabel = "Confirm" } = {}) {
    if (!dialog) return Promise.resolve(false);
    dialog.querySelector("#pia-confirm-title").textContent = title;
    dialog.querySelector("#pia-confirm-message").textContent = message;
    dialog.querySelector("#pia-confirm-ok").textContent = confirmLabel;
    dialog.returnValue = "";
    return new Promise((resolve) => {
      dialog.addEventListener(
        "close",
        () => {
          const ok = dialog.returnValue === "confirm";
          dialog.returnValue = "";
          resolve(ok);
        },
        { once: true }
      );
      dialog.showModal();
    });
  };

  // Light dismiss where <dialog closedby> is missing (Safari): press and release outside.
  if (dialog && !("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    dialog.addEventListener("pointerdown", (e) => {
      pressedOutside = outside(e);
    });
    dialog.addEventListener("pointerup", (e) => {
      if (pressedOutside && outside(e)) dialog.close();
    });
  }
})();
