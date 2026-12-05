/* Showcase site behaviour. Inlined into dist/index.html by build_site.py. No network access of any kind. */
(function () {
  "use strict";
  var doc = document.documentElement;
  doc.classList.remove("no-js");
  doc.classList.add("js");
  var qs = new URLSearchParams(location.search);
  var shot = qs.has("shot");
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (shot) doc.classList.add("shot");
  if (qs.get("nav") === "0") doc.classList.add("nonav");
  if (reduce) doc.classList.add("reduce");

  /* ------------------------------------------------------------ reveal on scroll */
  var rev = Array.prototype.slice.call(document.querySelectorAll("[data-reveal]"));
  if (shot || reduce || !("IntersectionObserver" in window)) {
    rev.forEach(function (el) { el.classList.add("in"); });
  } else {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (en.isIntersecting) { en.target.classList.add("in"); io.unobserve(en.target); }
      });
    }, { rootMargin: "0px 0px -8% 0px" });
    rev.forEach(function (el) { io.observe(el); });
  }

  /* ------------------------------------------------------------ decision timeline */
  var steps = Array.prototype.slice.call(document.querySelectorAll(".step"));
  var panels = Array.prototype.slice.call(document.querySelectorAll(".pv"));
  var rail = Array.prototype.slice.call(document.querySelectorAll(".rail-node"));
  var clock = document.getElementById("panel-clock");
  var date = document.getElementById("panel-date");
  var tag = document.getElementById("panel-tag");
  var count = document.getElementById("panel-count");
  var cur = -1;
  function setStep(i) {
    if (!steps.length) return;
    i = Math.max(0, Math.min(steps.length - 1, i));
    if (i === cur) return;
    cur = i;
    steps.forEach(function (s, k) { s.classList.toggle("active", k === i); s.setAttribute("aria-current", k === i ? "step" : "false"); });
    panels.forEach(function (p, k) { p.classList.toggle("active", k === i); });
    rail.forEach(function (r, k) { r.classList.toggle("active", k === i); r.classList.toggle("done", k < i); });
    var s = steps[i];
    if (clock) clock.textContent = s.getAttribute("data-clock");
    if (date) date.textContent = s.getAttribute("data-date");
    if (tag) tag.textContent = s.getAttribute("data-tag");
    if (count) count.textContent = "Step " + (i + 1) + " of " + steps.length;
  }
  function goTo(i) {
    setStep(i);
    var s = steps[cur];
    if (s && !shot) s.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
  }
  var start = parseInt(qs.get("step") || "0", 10);
  setStep(isNaN(start) ? 0 : start);
  if (!shot && "IntersectionObserver" in window && steps.length) {
    var io2 = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) { if (en.isIntersecting) setStep(parseInt(en.target.getAttribute("data-i"), 10)); });
    }, { rootMargin: "-42% 0px -52% 0px" });
    steps.forEach(function (s) { io2.observe(s); });
  }
  steps.forEach(function (s, k) {
    s.addEventListener("click", function (ev) { if (ev.target.closest("a")) return; goTo(k); });
    s.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); goTo(k); } });
  });
  rail.forEach(function (r, k) { r.addEventListener("click", function () { goTo(k); }); });
  var prev = document.getElementById("tl-prev"), next = document.getElementById("tl-next");
  if (prev) prev.addEventListener("click", function () { goTo(cur - 1); });
  if (next) next.addEventListener("click", function () { goTo(cur + 1); });
  var tl = document.getElementById("decision");
  if (tl) tl.addEventListener("keydown", function (ev) {
    if (ev.target.closest("input,textarea,video")) return;
    if (ev.key === "ArrowDown" || ev.key === "ArrowRight") { if (document.activeElement && tl.contains(document.activeElement)) { ev.preventDefault(); goTo(cur + 1); } }
    if (ev.key === "ArrowUp" || ev.key === "ArrowLeft") { if (document.activeElement && tl.contains(document.activeElement)) { ev.preventDefault(); goTo(cur - 1); } }
  });

  /* ------------------------------------------------------------ tooltips (charts) */
  var tip = document.getElementById("tip");
  function showTip(el, x, y) {
    if (!tip) return;
    tip.textContent = el.getAttribute("data-tip");
    tip.hidden = false;
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var left = Math.min(window.innerWidth - w - 10, x + 14), top = y - h - 12;
    if (top < 8) top = y + 18;
    tip.style.left = left + "px"; tip.style.top = top + "px";
  }
  document.addEventListener("pointermove", function (ev) {
    var el = ev.target.closest && ev.target.closest("[data-tip]");
    if (el) showTip(el, ev.clientX, ev.clientY); else if (tip) tip.hidden = true;
  });
  document.addEventListener("focusin", function (ev) {
    var el = ev.target.closest && ev.target.closest("[data-tip]");
    if (el) { var r = el.getBoundingClientRect(); showTip(el, r.left + r.width / 2, r.top); }
  });
  document.addEventListener("focusout", function () { if (tip) tip.hidden = true; });

  /* ------------------------------------------------------------ screenshot lightbox */
  var lb = document.getElementById("lightbox");
  if (lb && lb.showModal) {
    var img = lb.querySelector("img"), cap = lb.querySelector(".lb-cap");
    document.querySelectorAll(".shot-card").forEach(function (a) {
      a.addEventListener("click", function (ev) {
        ev.preventDefault();
        img.src = a.getAttribute("href"); img.alt = a.getAttribute("data-cap") || "";
        cap.textContent = a.getAttribute("data-cap") || "";
        lb.showModal();
      });
    });
    lb.querySelector(".lb-close").addEventListener("click", function () { lb.close(); });
    lb.addEventListener("click", function (ev) { if (ev.target === lb) lb.close(); });
  }

  /* ------------------------------------------------------------ late-dropped human demo (same-origin file only) */
  var late = document.getElementById("demo-late");
  if (late) {
    var v = late.querySelector("video");
    v.addEventListener("loadedmetadata", function () {
      late.hidden = false;
      var box = document.getElementById("videos");
      if (box) box.classList.add("two");
    });
  }
})();
