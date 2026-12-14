// AI Critical Appraisal Assistant — progressive enhancement only; every action also works as a plain form post.
(function () {
  "use strict";

  // Confirmation for destructive / costly actions
  document.addEventListener("submit", function (e) {
    var btn = e.submitter;
    var msg = (btn && btn.getAttribute("data-confirm")) || e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); }
  });

  // Upload drop zone
  var drop = document.querySelector("[data-drop]");
  if (drop) {
    var input = drop.querySelector("input[type=file]");
    var label = drop.querySelector("[data-drop-file]");
    var show = function () { label.textContent = input.files.length ? input.files[0].name : ""; };
    input.addEventListener("change", show);
    ["dragenter", "dragover"].forEach(function (n) {
      drop.addEventListener(n, function (e) { e.preventDefault(); drop.classList.add("is-over"); });
    });
    ["dragleave", "drop"].forEach(function (n) {
      drop.addEventListener(n, function (e) { e.preventDefault(); drop.classList.remove("is-over"); });
    });
    drop.addEventListener("drop", function (e) {
      if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; show(); }
    });
  }

  // Progress polling while an analysis is running
  var prog = document.querySelector("[data-status-url]");
  if (prog) {
    var order = ["ingest", "profile", "summary", "casp", "scoring", "synthesis"];
    var failures = 0;
    var tick = function () {
      fetch(prog.getAttribute("data-status-url"), { headers: { Accept: "application/json" } })
        .then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); })
        .then(function (s) {
          failures = 0;
          if (s.status !== "running" && s.status !== "queued") { window.location.reload(); return; }
          var bar = prog.querySelector("[data-bar]");
          if (bar) { bar.style.width = Math.max(4, s.progress) + "%"; }
          var detail = prog.querySelector("[data-detail]");
          if (detail) { detail.textContent = s.detail || "Working"; }
          order.forEach(function (key) {
            var li = prog.querySelector('[data-stage="' + key + '"]');
            if (!li) { return; }
            li.classList.toggle("is-done", s.completed.indexOf(key) >= 0);
            li.classList.toggle("is-now", s.stage === key && s.completed.indexOf(key) < 0);
          });
          window.setTimeout(tick, 3000);
        })
        .catch(function () {
          failures += 1;
          var detail = prog.querySelector("[data-detail]");
          if (detail && failures > 2) { detail.textContent = "Connection to the server lost; retrying"; }
          window.setTimeout(tick, 6000);
        });
    };
    window.setTimeout(tick, 1500);
  }

  // Evidence drawer: show the quoted passage in the context of its page
  var drawer = document.getElementById("drawer");
  var scrim = document.getElementById("scrim");
  if (drawer) {
    var body = drawer.querySelector("[data-drawer-body]");
    var title = drawer.querySelector("[data-drawer-title]");
    var link = drawer.querySelector("[data-drawer-pdf]");
    var close = function () { drawer.classList.remove("is-open"); scrim.classList.remove("is-open"); };
    scrim.addEventListener("click", close);
    drawer.querySelector("[data-drawer-close]").addEventListener("click", close);
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") { close(); } });
    document.addEventListener("click", function (e) {
      var el = e.target.closest("[data-evidence]");
      if (!el) { return; }
      var page = el.getAttribute("data-page");
      title.textContent = "Page " + page;
      link.href = drawer.getAttribute("data-pdf") + "#page=" + page;
      body.textContent = "Loading page text";
      drawer.classList.add("is-open");
      scrim.classList.add("is-open");
      fetch(el.getAttribute("data-url") + "?quote=" + encodeURIComponent(el.getAttribute("data-quote")))
        .then(function (r) { return r.json(); })
        .then(function (d) {
          body.textContent = "";
          if (d.error) { body.textContent = d.error; return; }
          if (!d.found) {
            var note = document.createElement("p");
            note.className = "attn";
            note.textContent = "The quotation was not located on this page of the extracted text. Check the original PDF.";
            body.appendChild(note);
          }
          var first = null;
          d.parts.forEach(function (p) {
            var node = p.hit ? document.createElement("mark") : document.createTextNode(p.t);
            if (p.hit) { node.textContent = p.t; first = first || node; }
            body.appendChild(node);
          });
          if (first) { first.scrollIntoView({ block: "center" }); }
        })
        .catch(function () { body.textContent = "The page text could not be loaded."; });
    });
  }
})();
