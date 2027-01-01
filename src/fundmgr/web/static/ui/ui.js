// Behaviour shared by the redesigned pages: bottom sheets, toasts and Ask.
// Text is always set with textContent; only Ask inserts HTML, and only our own pages.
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
      if (open) { event.preventDefault(); open.close(); }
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

  // Ask opens beside the page it is about. The server sends the whole inside of the
  // sheet after every step; without JavaScript the same links open it as a page.
  var askSheet = null, askTimer = null, askTurn = 0;
  var roomy = window.matchMedia("(min-width: 900px)");

  function asPart(address) {
    var url = new URL(address, window.location.href);
    url.searchParams.set("part", "1");
    return url.toString();
  }
  function watchAsk(home) {
    clearTimeout(askTimer);
    var part = home.querySelector("[data-ask-pending]");
    if (!part || (home === askSheet && !askSheet.open)) return;
    askTimer = setTimeout(function () { loadAsk(home, part.getAttribute("data-ask-pending"), null, true); }, 1500);
  }
  // A question typed while an answer is on its way survives the refresh.
  function fillAsk(home, html, quiet) {
    var field = home.querySelector("[data-ask-field]");
    var typed = field && quiet ? field.value : "", focused = document.activeElement === field;
    // The fragment is our own template, escaped by the server.
    var inside = new DOMParser().parseFromString(html, "text/html").querySelector("[data-ask-part]");
    if (!inside) throw new Error("not an Ask page");
    home.querySelectorAll("[data-ask-part]").forEach(function (old) { old.remove(); });
    home.appendChild(inside);
    field = home.querySelector("[data-ask-field]");
    if (typed) field.value = typed;
    if (focused || (!quiet && home === askSheet && roomy.matches)) field.focus();
    if (home === askSheet && !quiet) home.scrollTop = inside.querySelector(".ask-question") ? home.scrollHeight : 0;
    watchAsk(home);
  }
  function loadAsk(home, address, body, quiet, failed) {
    var turn = ++askTurn;
    clearTimeout(askTimer);
    return fetch(asPart(address), body ? { method: "POST", body: body } : {}).then(function (response) {
      // Signed out: the login page answers instead, so let the browser go there.
      if (!response.ok || response.url.indexOf("/login") > -1) throw new Error("no answer");
      return response.text();
    }).then(function (html) {
      if (turn === askTurn) fillAsk(home, html, quiet);
    }).catch(function () {
      if (turn !== askTurn) return;
      if (failed) failed();
      else if (quiet) watchAsk(home);
    });
  }
  function openAsk(address) {
    if (!askSheet) {
      askSheet = document.createElement("dialog");
      askSheet.className = "bottom-sheet ask-sheet";
      askSheet.setAttribute("aria-label", "Ask");
      var handle = document.createElement("div");
      handle.className = "sheet-handle";
      handle.setAttribute("aria-hidden", "true");
      askSheet.appendChild(handle);
      askSheet.addEventListener("close", function () { clearTimeout(askTimer); askTurn++; });
      document.body.appendChild(askSheet);
    }
    loadAsk(askSheet, address, null, false, function () { window.location.href = address; }).then(function () {
      if (askSheet.open || !askSheet.querySelector("[data-ask-part]")) return;
      // Under an open modal sheet a plain one could not be reached.
      if (roomy.matches && !document.querySelector("dialog:modal")) askSheet.show();
      else askSheet.showModal();
      var field = askSheet.querySelector("[data-ask-field]");
      if (roomy.matches) field.focus(); else field.blur();
      watchAsk(askSheet);
    });
  }

  document.addEventListener("click", function (event) {
    var link = event.target.closest("a[data-ask]");
    if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (typeof HTMLDialogElement.prototype.showModal !== "function") return;
    event.preventDefault();
    openAsk(link.href);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && askSheet && askSheet.open && !askSheet.matches(":modal")) askSheet.close();
  });
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (event.defaultPrevented || !form.matches("[data-ask-form]")) return;
    event.preventDefault();
    var body = new URLSearchParams(new FormData(form));
    if (event.submitter && event.submitter.name) body.set(event.submitter.name, event.submitter.value);
    loadAsk(form.closest("[data-ask-home]") || askSheet, form.action, body, false, function () {
      form.removeAttribute("aria-busy");
      window.showToast("Could not reach the app. Your question is still here.");
    });
  });
  var askHome = document.querySelector("[data-ask-home]");
  if (askHome) watchAsk(askHome);

  // Selected text can be asked about, with a mouse; a phone has its own menu there.
  var pickButton = null;
  function dropPick() { if (pickButton) { pickButton.remove(); pickButton = null; } }
  function askAddress(node) {
    var spot = node.nodeType === 1 ? node : node.parentElement;
    for (; spot && !spot.matches(".sheet, .sheet-main, .sheet-panel, body"); spot = spot.parentElement) {
      var links = spot.querySelectorAll("a[data-ask]");
      if (links.length === 1) return links[0].href;
      if (links.length) break;
    }
    var band = document.querySelector(".band a[data-ask]");
    return band && band.href;
  }
  if (window.matchMedia("(hover: hover) and (min-width: 900px)").matches) {
    document.addEventListener("mousedown", function (event) {
      if (pickButton && !pickButton.contains(event.target)) dropPick();
    });
    document.addEventListener("mouseup", function (event) {
      if (pickButton || !(event.target instanceof Element) || !event.target.closest(".page") || event.target.closest("input, textarea, [data-ask-home], dialog")) return;
      setTimeout(function () {
        var selection = window.getSelection(), text = selection.toString().trim();
        if (pickButton || text.length < 3 || !selection.rangeCount) return;
        var address = askAddress(selection.getRangeAt(0).commonAncestorContainer);
        if (!address) return;
        var box = selection.getRangeAt(0).getBoundingClientRect();
        pickButton = document.createElement("button");
        pickButton.type = "button";
        pickButton.className = "ask-pick";
        pickButton.textContent = "Ask";
        pickButton.style.left = Math.max(8, box.left + window.scrollX) + "px";
        pickButton.style.top = (box.bottom + window.scrollY + 8) + "px";
        pickButton.addEventListener("click", function () {
          var url = new URL(address);
          url.searchParams.set("selected", text.slice(0, 500));
          dropPick();
          openAsk(url.toString());
        });
        document.body.appendChild(pickButton);
      }, 0);
    });
  }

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

  // A sheet the server sent open (the password question) becomes a real modal.
  document.querySelectorAll("dialog[data-modal]").forEach(function (dialog) {
    if (typeof dialog.showModal !== "function") return;
    dialog.close();
    dialog.showModal();
  });

  // A generation under way: fetch the page again and swap the part that moves.
  // When the server answers with another page, the generation is over: go there.
  if (document.querySelector("[data-live]")) {
    var again = function () {
      if (document.hidden) { setTimeout(again, 5000); return; }
      fetch(window.location.href, { cache: "no-store" }).then(function (response) {
        if (response.redirected) { window.location.replace(response.url); return null; }
        if (!response.ok) throw new Error(String(response.status));
        return response.text();
      }).then(function (text) {
        if (text === null) return;
        var now = document.querySelector("[data-live]");
        var next = new DOMParser().parseFromString(text, "text/html").querySelector("[data-live]");
        if (!next || next.dataset.live !== now.dataset.live) { window.location.reload(); return; }
        if (next.innerHTML !== now.innerHTML) now.replaceWith(document.adoptNode(next));
        setTimeout(again, 5000);
      }).catch(function () { setTimeout(again, 10000); });
    };
    setTimeout(again, 5000);
  }

  // The mixes of a generation. The number fields are the truth and what the form
  // sends; the sliders fill them in. The words are the server's (lab.py).
  document.querySelectorAll("[data-mix]").forEach(function (set) {
    var shareOf = function (text) {
      var clean = text.replace(/[\s%  ]/g, "").replace(",", ".");
      return /^\d{1,3}(\.\d+)?$/.test(clean) ? parseFloat(clean) : null;
    };
    var tidy = function (n) { return String(+n.toFixed(2)); };
    var drawMix = function () {
      var band = shareOf(set.querySelector("[data-tolerance]").value) || 0, total = 0, given = 0;
      set.querySelectorAll("[data-bucket]").forEach(function (row) {
        var value = shareOf(row.querySelector("[data-share]").value);
        var slide = row.querySelector(".mix-slide"), range = slide.querySelector("input");
        if (value !== null) { total += value; given += 1; }
        var at = Math.min(value || 0, 100), low = value ? Math.max(0, at - band) : 0;
        slide.classList.toggle("unset", value === null);
        range.step = at % 5 === 0 ? "5" : "any";
        range.value = at;
        range.setAttribute("aria-valuetext", value === null ? "any" : tidy(value) + " percent");
        slide.querySelector(".mix-fill").style.width = at + "%";
        slide.querySelector(".mix-band").style.left = low + "%";
        slide.querySelector(".mix-band").style.width = (value ? Math.min(100, at + band) - low : 0) + "%";
        row.querySelector("[data-band-words]").textContent = value === null ? "" : value === 0 ? "left out" : "± " + tidy(band);
      });
      set.classList.toggle("too-much", total > 100);
      set.querySelector("[data-total]").textContent = !given ? "No targets: the model chooses freely"
        : "Adds up to " + tidy(total) + " %" + (total > 100 ? ", which is more than all of it"
          : total === 100 ? "" : ", the other " + tidy(100 - total) + " % is free");
    };
    set.querySelectorAll("[data-needs-js]").forEach(function (part) { part.hidden = false; });
    set.addEventListener("input", function (event) {
      if (event.target.type === "range") {
        event.target.closest("[data-bucket]").querySelector("[data-share]").value = tidy(Math.round(event.target.value / 5) * 5);
      }
      drawMix();
    });
    drawMix();
  });

  // The promote sheet: the button says which kind it makes, and a closed sheet
  // leaves the run's own address behind.
  var promote = document.querySelector("[data-promote]");
  if (promote) {
    promote.addEventListener("change", function (event) {
      if (event.target.name === "kind") promote.querySelector("[data-promote-button]").textContent = event.target.dataset.label;
    });
    promote.closest("dialog").addEventListener("close", function () {
      window.history.replaceState(null, "", this.dataset.home);
    });
  }

  // The plan editor. The fields are the truth and what the form sends; the lines
  // are another way to fill them in.
  var planForm = document.querySelector("[data-plan-form]");
  if (planForm) {
    planForm.querySelectorAll("[data-needs-js]").forEach(function (part) { part.hidden = false; });
    var plot = planForm.querySelector("[data-level-plot]");
    var saveButton = planForm.querySelector("[data-save]");
    var names = { target: "target", floor: "floor", drop: "max drop" };
    var sending = false;

    var fieldOf = function (name) { return planForm.elements[name]; };
    var wasOf = function (name) { return planForm.elements["was_" + name].value; };
    // The same reading as the server's; what it would ask about is not drawn.
    var numberOf = function (text) {
      var clean = text.replace(/[\s\u00a0\u202f]/g, "");
      if (clean.indexOf(",") >= 0 && clean.indexOf(".") >= 0) clean = clean.replace(/,/g, "");
      else if (/^\d+,\d{3}$/.test(clean)) return null;
      else clean = clean.replace(",", ".");
      return /^(\d+(\.\d*)?|\.\d+)$/.test(clean) ? parseFloat(clean) : null;
    };
    var dirty = function () {
      return Array.prototype.some.call(planForm.elements, function (el) {
        var was = el.name && planForm.elements["was_" + el.name];
        return was && el.value.replace(/\r\n/g, "\n").trim() !== was.value.replace(/\r\n/g, "\n").trim();
      });
    };
    var data = plot ? { low: +plot.dataset.low, high: +plot.dataset.high, price: +plot.dataset.price, base: +plot.dataset.base } : {};
    var levelOf = function (name, value) {
      if (value === null) return null;
      return name === "drop" ? (data.base && value < 100 ? data.base * (1 - value / 100) : null) : value;
    };
    var topOf = function (level) {
      return Math.min(100, Math.max(0, 100 * (data.high - level) / (data.high - data.low)));
    };

    var draw = function () {
      Object.keys(names).forEach(function (name) {
        var input = fieldOf(name);
        if (!input) return;
        var level = levelOf(name, numberOf(input.value));
        var away = planForm.querySelector('[data-level="' + name + '"] [data-away]');
        if (away && data.price) {
          var pct = level === null ? null : 100 * (level / data.price - 1);
          away.parentNode.hidden = pct === null;
          away.textContent = pct === null ? "" : (pct > 0 ? "+" : "\u2212") + Math.abs(pct).toFixed(1) + " %";
        }
        if (!plot) return;
        var line = plot.querySelector('[data-line="' + name + '"]');
        line.hidden = level === null;
        if (level !== null) line.style.top = topOf(level) + "%";
        line.querySelector("[data-line-value]").textContent = input.value + (name === "drop" ? " %" : "");
        var old = plot.querySelector('[data-was-line="' + name + '"]');
        if (old) old.hidden = input.value.trim() === wasOf(name);
      });
      var changed = Object.keys(names).filter(function (name) {
        return fieldOf(name) && fieldOf(name).value.trim() !== wasOf(name);
      }).map(function (name) {
        return names[name] + " " + (wasOf(name) || "none") + " \u2192 " + (fieldOf(name).value.trim() || "none");
      });
      if (planForm.elements.target) saveButton.textContent = changed.length ? "Save \u00b7 " + changed.join(", ") : "Save";
    };

    var pick = function (name) {
      planForm.elements.level.value = name;
      planForm.querySelectorAll("[data-pick]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.pick === name)); });
      // A card with a problem stays in view whichever line is in hand.
      planForm.querySelectorAll("[data-level]").forEach(function (card) {
        card.hidden = card.dataset.level !== name && !card.querySelector("[aria-invalid]");
      });
      if (plot) plot.querySelectorAll("[data-line]").forEach(function (l) { l.classList.toggle("active", l.dataset.line === name); });
    };
    var put = function (name, value) {
      var decimals = name === "drop" ? 1 : data.price >= 100 ? 0 : data.price >= 10 ? 1 : data.price >= 1 ? 2 : 4;
      value = Math.max(value, 0);
      fieldOf(name).value = name === "drop" ? String(+Math.min(value, 99).toFixed(1)) : value.toFixed(decimals);
      draw();
    };
    var step = function (name, by) {
      var now = numberOf(fieldOf(name).value);
      if (now === null) {
        // A first press on an empty line starts it on the side where it can be saved.
        if (fieldOf(name).value.trim()) return;
        if (name === "drop") { put(name, 10); return; }
        now = data.price || 0;
        by = name === "floor" ? -Math.abs(by) : Math.abs(by);
      }
      // Land on whole steps, so 412.40 goes to 415 and not to 417.40.
      var size = Math.abs(by), next = by > 0 ? Math.floor(now / size + 1e-9) * size + size : Math.ceil(now / size - 1e-9) * size - size;
      if (next > 0) put(name, next);
    };

    if (planForm.elements.level) {
      planForm.addEventListener("click", function (event) {
        var chosen = event.target.closest("[data-pick]"), stepper = event.target.closest("[data-step]");
        if (chosen) pick(chosen.dataset.pick);
        if (stepper) step(stepper.closest("[data-level]").dataset.level, parseFloat(stepper.dataset.step));
      });
      planForm.addEventListener("input", draw);
      if (plot) plot.querySelectorAll("[data-handle]").forEach(function (handle) {
        var name = handle.dataset.handle, held = false;
        handle.addEventListener("pointerdown", function (event) {
          held = true;
          handle.setPointerCapture(event.pointerId);
          pick(name);
        });
        handle.addEventListener("pointermove", function (event) {
          if (!held) return;
          var box = plot.getBoundingClientRect();
          var share = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height));
          var level = data.high - share * (data.high - data.low);
          put(name, name === "drop" ? 100 * (1 - level / data.base) : level);
        });
        ["pointerup", "pointercancel"].forEach(function (end) {
          handle.addEventListener(end, function () { held = false; });
        });
        handle.addEventListener("focus", function () { pick(name); });
        handle.addEventListener("keydown", function (event) {
          var size = parseFloat(planForm.querySelector('[data-level="' + name + '"] [data-step]:last-of-type').dataset.step);
          // Up moves the line up, which for a max drop is a smaller number.
          var up = name === "drop" ? -size : size;
          if (event.key === "ArrowUp") { step(name, up); event.preventDefault(); }
          if (event.key === "ArrowDown") { step(name, -up); event.preventDefault(); }
        });
      });
      pick(planForm.elements.level.value);
      draw();
    }
    document.addEventListener("submit", function (event) { if (!event.target.matches("[data-ask-form]")) sending = true; });
    window.addEventListener("beforeunload", function (event) {
      if (!sending && dirty()) event.preventDefault();
    });
  }
})();

// Record a fill: the total follows what is typed. The server works it out again on save.
(function () {
  "use strict";
  var form = document.querySelector("[data-fill-form]");
  if (!form) return;
  var out = form.querySelector("[data-fill-total]");
  function number(name) {
    var text = form.elements[name].value.replace(/[\s\u00a0]/g, "");
    if (text.indexOf(".") < 0) text = text.replace(",", ".");
    return text === "" ? 0 : Number(text);
  }
  function draw() {
    var shares = number("shares"), price = number("price"), fee = number("fee");
    var total = shares * price + (form.elements.side.value === "sell" ? -fee : fee);
    out.textContent = shares > 0 && price > 0 && isFinite(total)
      ? total.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " SEK" : "–";
  }
  form.addEventListener("input", draw);
  draw();
})();
