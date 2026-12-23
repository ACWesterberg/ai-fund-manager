// The component page only: force a theme to check both, and show a toast.
(function () {
  "use strict";
  var choices = document.querySelectorAll("[data-theme-choice]");
  choices.forEach(function (button) {
    button.addEventListener("click", function () {
      var theme = button.getAttribute("data-theme-choice");
      if (theme) document.documentElement.setAttribute("data-theme", theme);
      else document.documentElement.removeAttribute("data-theme");
      choices.forEach(function (other) {
        other.setAttribute("aria-pressed", other === button ? "true" : "false");
      });
    });
  });
  var toast = document.getElementById("kit-toast");
  if (toast) {
    toast.addEventListener("click", function () {
      window.showToast("Saab B fill booked · 12 shares", { undo: function () {} });
    });
  }
})();
