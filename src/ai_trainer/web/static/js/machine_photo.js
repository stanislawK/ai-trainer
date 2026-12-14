// Machine photo capture, client-side resize (<= 1024 px JPEG, dropping EXIF), and htmx 4
// upload for gym athletes (PRD 0014 B47, F25, ADR-0037, #687).
(function () {
  var MAX_DIMENSION = 1024;
  var QUALITIES = [0.88, 0.72, 0.55, 0.38];

  function csrfToken() {
    var holder = document.documentElement.hasAttribute("hx-headers:inherited")
      ? document.documentElement
      : document.body;
    if (!holder) {
      return "";
    }
    var raw = holder.getAttribute("hx-headers:inherited");
    if (!raw) {
      return "";
    }
    try {
      var parsed = JSON.parse(raw);
      return parsed["X-CSRF-Token"] || "";
    } catch (_err) {
      return "";
    }
  }

  function decodeImage(file) {
    if (typeof createImageBitmap === "function") {
      return createImageBitmap(file).then(function (bitmap) {
        return {
          width: bitmap.width,
          height: bitmap.height,
          draw: function (ctx, w, h) {
            ctx.drawImage(bitmap, 0, 0, w, h);
          },
          close: function () {
            if (typeof bitmap.close === "function") {
              bitmap.close();
            }
          },
        };
      });
    }
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        resolve({
          width: img.naturalWidth,
          height: img.naturalHeight,
          draw: function (ctx, w, h) {
            ctx.drawImage(img, 0, 0, w, h);
          },
          close: function () {
            URL.revokeObjectURL(url);
          },
        });
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        reject(new Error("unreadable image"));
      };
      img.src = url;
    });
  }

  function canvasToBlob(canvas, quality) {
    return new Promise(function (resolve) {
      canvas.toBlob(
        function (blob) {
          resolve(blob);
        },
        "image/jpeg",
        quality
      );
    });
  }

  async function preparePhoto(file, maxBytes) {
    var source;
    try {
      source = await decodeImage(file);
    } catch (_err) {
      return { blob: file, filename: file.name || "photo" };
    }
    try {
      var largest = Math.max(source.width, source.height);
      if (!largest) {
        return { blob: file, filename: file.name || "photo" };
      }
      var scale = Math.min(1, MAX_DIMENSION / largest);
      var width = Math.max(1, Math.round(source.width * scale));
      var height = Math.max(1, Math.round(source.height * scale));
      var canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      var ctx = canvas.getContext("2d");
      if (!ctx) {
        return { blob: file, filename: file.name || "photo" };
      }
      source.draw(ctx, width, height);
      var chosen = null;
      for (var i = 0; i < QUALITIES.length; i++) {
        var candidate = await canvasToBlob(canvas, QUALITIES[i]);
        if (candidate) {
          chosen = candidate;
          if (candidate.size <= maxBytes) {
            break;
          }
        }
      }
      if (!chosen) {
        return { blob: file, filename: file.name || "photo" };
      }
      return { blob: chosen, filename: "photo.jpg" };
    } finally {
      source.close();
    }
  }

  function clearPhotoErrors() {
    document.querySelectorAll("[data-photo-error]").forEach(function (node) {
      node.remove();
    });
  }

  function showNetworkError(message) {
    clearPhotoErrors();
    var history = document.getElementById("chat-history");
    if (!history || !message) {
      return;
    }
    var card = document.createElement("div");
    card.className = "mat-content rounded-box p-4 text-[14px] text-error";
    card.setAttribute("role", "alert");
    card.setAttribute("data-photo-error", "network");
    card.textContent = message;
    history.appendChild(card);
    window.scrollTo({ top: document.documentElement.scrollHeight });
  }

  async function uploadPhoto(input) {
    var file = input.files && input.files[0];
    if (!file) {
      return;
    }
    var maxBytes = parseInt(input.getAttribute("data-photo-max-bytes") || "1500000", 10);
    var networkError = input.getAttribute("data-photo-network-error") || "";
    var form = input.closest("[data-chat-form]");
    var convField = form && form.querySelector('input[name="conversation_id"]');
    var conversationId = (convField && convField.value) || "new";
    var chatInput = form && form.querySelector("[data-chat-input]");
    var message = chatInput ? chatInput.value : "";
    input.value = "";

    var trigger = document.querySelector("[data-photo-trigger]");
    if (trigger) {
      trigger.disabled = true;
      trigger.setAttribute("aria-busy", "true");
    }

    try {
      var prepared = await preparePhoto(file, maxBytes);
      var body = new FormData();
      body.append("photo", prepared.blob, prepared.filename);
      if (message.trim() !== "") {
        body.append("message", message);
      }
      var headers = { "HX-Request": "true" };
      var token = csrfToken();
      if (token) {
        headers["X-CSRF-Token"] = token;
      }
      var response = await fetch("/c/" + encodeURIComponent(conversationId) + "/photos", {
        method: "POST",
        headers: headers,
        body: body,
      });
      var html = await response.text();
      if (response.ok) {
        clearPhotoErrors();
        var replaceUrl = response.headers.get("HX-Replace-Url");
        if (replaceUrl) {
          window.history.replaceState({}, "", replaceUrl);
        }
        if (typeof htmx !== "undefined") {
          await htmx.swap({ text: html, target: "#chat-composer", swap: "outerHTML" });
        }
      } else if (response.status === 413 || response.status === 415 || response.status === 429) {
        clearPhotoErrors();
        if (html && typeof htmx !== "undefined") {
          await htmx.swap({ text: html, target: "#chat-history", swap: "beforeend" });
        }
        window.scrollTo({ top: document.documentElement.scrollHeight });
      } else {
        showNetworkError(networkError);
      }
    } catch (_err) {
      showNetworkError(networkError);
    } finally {
      var currentTrigger = document.querySelector("[data-photo-trigger]");
      if (currentTrigger) {
        currentTrigger.disabled = false;
        currentTrigger.removeAttribute("aria-busy");
      }
    }
  }

  document.addEventListener("click", function (event) {
    var retry = event.target.closest("[data-photo-trigger], [data-photo-retry]");
    if (retry) {
      var input = document.querySelector("[data-photo-input]");
      if (input) {
        input.value = "";
        input.click();
      }
      return;
    }
    var typeExercise = event.target.closest("[data-photo-type]");
    if (typeExercise) {
      clearPhotoErrors();
      var chatInput = document.querySelector("[data-chat-input]");
      if (chatInput) {
        chatInput.focus();
      }
    }
  });

  document.addEventListener("change", function (event) {
    if (event.target.matches("[data-photo-input]")) {
      uploadPhoto(event.target);
    }
  });
})();
