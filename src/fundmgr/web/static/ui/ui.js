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
})();
