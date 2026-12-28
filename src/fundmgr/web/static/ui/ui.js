// Behaviour shared by the redesigned pages: bottom sheets and toasts.
// Text is always set with textContent, never as HTML.
(function () {
  "use strict";

  document.addEventListener("click", function (event) {
    var opener = event.target.closest("[data-open-sheet]");
    if (opener) {
      var sheet = document.getElementById(opener.getAttribute("data-open-sheet"));
      if (sheet && typeof sheet.showModal === "function") sheet.showModal();
      return;
    }
    var closer = event.target.closest("[data-close-sheet]");
    if (closer) {
      var open = closer.closest("dialog");
      if (open) open.close();
      return;
    }
    // A click on the scrim lands on the dialog element itself.
    if (event.target instanceof HTMLDialogElement && event.target.classList.contains("bottom-sheet")) {
      event.target.close();
    }
  });

  // showToast("Saab B fill booked · 12 shares", {undo: fn}) — stays 8 seconds.
  window.showToast = function (text, options) {
    var region = document.getElementById("toast-region");
    if (!region) return;
    var toast = document.createElement("div");
    toast.className = "toast";
    toast.setAttribute("role", "status");
    var label = document.createElement("span");
    label.textContent = text;
    toast.appendChild(label);
    var timer = setTimeout(function () { toast.remove(); }, 8000);
    if (options && typeof options.undo === "function") {
      var undo = document.createElement("button");
      undo.className = "ctl";
      undo.type = "button";
      undo.textContent = "Undo";
      undo.addEventListener("click", function () {
        clearTimeout(timer);
        toast.remove();
        options.undo();
      });
      toast.appendChild(undo);
    }
    region.replaceChildren(toast);
  };

  function withoutParams(names) {
    var url = new URL(window.location.href);
    names.forEach(function (name) { url.searchParams.delete(name); });
    window.history.replaceState(null, "", url.pathname + url.search);
  }

  // A toast the server sent with the page: same 8 seconds, and a reload must not
  // ask for it again.
  var served = document.querySelector("[data-served-toast]");
  if (served) {
    withoutParams(["done"]);
    setTimeout(function () { served.remove(); }, 8000);
  }

  // The open item is a modal bottom sheet, except where the right panel shows it.
  var itemSheet = document.getElementById("item-sheet");
  var wide = window.matchMedia("(min-width: 1280px)");
  if (itemSheet && typeof itemSheet.showModal === "function") {
    itemSheet.close();
    if (!wide.matches) itemSheet.showModal();
    wide.addEventListener("change", function () {
      if (wide.matches && itemSheet.open) itemSheet.close();
    });
    itemSheet.addEventListener("close", function () {
      if (!wide.matches) withoutParams(["item"]);
    });
    itemSheet.addEventListener("click", function (event) {
      if (!event.target.closest("[data-close-item]")) return;
      event.preventDefault();
      itemSheet.close();
    });
  }

  document.addEventListener("change", function (event) {
    if (event.target.matches("select[data-submit]")) event.target.form.submit();
  });

  // Booking reads Montrose first and takes a few seconds: say so by dimming, and
  // do not send it twice.
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form.method !== "post") return;
    if (form.getAttribute("aria-busy") === "true") { event.preventDefault(); return; }
    form.setAttribute("aria-busy", "true");
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll('form[aria-busy="true"]').forEach(function (form) {
      form.removeAttribute("aria-busy");
    });
  });

  // Charts: the value under the pointer, or under a finger.
  document.querySelectorAll(".chart-plot").forEach(function (plot) {
    var points = JSON.parse(plot.getAttribute("data-points") || "[]");
    if (!points.length) return;
    var cross = document.createElement("i"), dot = document.createElement("i"), tip = document.createElement("span");
    cross.className = "chart-cross";
    dot.className = "chart-dot";
    tip.className = "chart-tip";
    var parts = [cross, dot, tip];
    parts.forEach(function (part) { part.hidden = true; plot.appendChild(part); });
    function hide() { parts.forEach(function (part) { part.hidden = true; }); }
    function show(event) {
      var box = plot.getBoundingClientRect();
      var at = 100 * (event.clientX - box.left) / box.width;
      var nearest = points.reduce(function (best, point) {
        return Math.abs(point[0] - at) < Math.abs(best[0] - at) ? point : best;
      });
      parts.forEach(function (part) { part.hidden = false; });
      cross.style.left = dot.style.left = nearest[0] + "%";
      dot.style.top = nearest[1] + "%";
      tip.textContent = nearest[2] + " · " + nearest[3];
      var left = box.width * nearest[0] / 100 + 8;
      tip.style.left = Math.max(0, left + tip.offsetWidth > box.width ? left - 16 - tip.offsetWidth : left) + "px";
    }
    plot.addEventListener("pointermove", show);
    plot.addEventListener("pointerdown", show);
    plot.addEventListener("pointerleave", hide);
  });
})();
