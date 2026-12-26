/* Swahle smart mirror client.
   One page, layered views. The server (SSE /mirror/events) is the source of
   truth for the takeover + tray; everything else is local view state. */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const api = (url, opts) => fetch(url, Object.assign({ method: "POST" }, opts));

  // Inline SVGs for tray icons -- the Pi's Chromium has no color-emoji font, so
  // event icons (sent as emoji chars, or as names) resolve to these instead.
  const TORTOISE = '<svg class="glyph" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path fill="currentColor" d="M10.5 6.4c-4.1 0-7 3-7 6.8 0 .9.7 1.6 1.6 1.6h10.8c.9 0 1.6-.7 1.6-1.6 0-3.8-2.9-6.8-7-6.8z"/>' +
    '<ellipse cx="18.7" cy="12.3" rx="2.6" ry="2" fill="currentColor"/>' +
    '<rect x="5.3" y="13.5" width="2.7" height="3.7" rx="1.35" fill="currentColor"/>' +
    '<rect x="13" y="13.5" width="2.7" height="3.7" rx="1.35" fill="currentColor"/>' +
    '<path fill="currentColor" d="M3.6 11.8 1.2 10.9c-.5-.2-.95.4-.6.85l1 1.5z"/></svg>';
  const DROPLET = '<svg class="glyph" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path fill="currentColor" d="M12 2.8c-.35 0-.68.18-.87.48C9.1 6.6 5.6 12 5.6 15.4a6.4 6.4 0 0 0 12.8 0c0-3.4-3.5-8.8-5.53-12.14A1.02 1.02 0 0 0 12 2.8z"/></svg>';
  const ICON_SVG = {
    "\u{1F422}": TORTOISE, tortoise: TORTOISE,           // hole/shed sighting
    "\u{1F4A7}": DROPLET, droplet: DROPLET, water: DROPLET, // pump
  };
  const iconMarkup = (icon) => ICON_SVG[icon] || `<span>${icon || "•"}</span>`;

  const layers = {
    ambient: $("#ambient"), takeover: $("#takeover"),
    menu: $("#menu"), view: $("#view"),
  };
  let current = "ambient";
  function show(name) {
    if (current === name) return;
    Object.entries(layers).forEach(([k, el]) => el.classList.toggle("show", k === name));
    current = name;
    if (name !== "menu") clearTimeout(menuTimer);
    if (name !== "view") clearTimeout(viewIdle);
    applyBrightness();  // a takeover at night lights up; back to ambient re-dims
  }

  /* ---------- connection ---------- */
  const dot = $("#status-dot");
  let es;
  function connect() {
    es = new EventSource("/mirror/events");
    es.onopen = () => dot.className = "ok";
    es.onerror = () => { dot.className = "bad"; };
    es.onmessage = (e) => {
      let msg; try { msg = JSON.parse(e.data); } catch { return; }
      if (msg.type === "state") applyState(msg);
    };
  }
  // EventSource auto-reconnects; also hard-resync on wake / visibility.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) fetch("/mirror/state").then(r => r.json()).then(applyState).catch(() => {});
  });

  /* ---------- server state ---------- */
  let serverSkew = 0; // ms: server_time - client_now
  function applyState(st) {
    if (!st) return;
    serverSkew = (st.server_time || Date.now()) - Date.now();
    renderTray(st.icons || []);
    const a = st.active;
    if (a && a.event) {
      showTakeover(a.event);
    } else if (current === "takeover") {
      show("ambient");
    }
  }

  /* ---------- takeover ---------- */
  const SIGHTING_TYPES = ["hole_sighting", "shed_sighting"];
  let takeoverEvent = null;   // the event currently on the takeover screen

  function showTakeover(ev) {
    takeoverEvent = ev;
    $("#takeover-title").textContent = ev.title || "";
    $("#takeover-sub").textContent = ev.subtitle || "";
    $("#tk-fp").hidden = !SIGHTING_TYPES.includes(ev.type);
    const img = $("#takeover-img");
    const url = ev.image_url || "";
    img.src = url ? (url + (url.includes("?") ? "&" : "?") + "t=" + Date.now()) : "";
    if (current === "menu" || current === "view") return; // don't yank an active interaction
    show("takeover");
    spookyTakeover();
    xmasTakeover();
  }
  function dismissTakeover() {
    api("/mirror/dismiss").catch(() => {});
    show("ambient");
  }
  // tap the image (or the caption backdrop) dismisses; buttons don't
  layers.takeover.addEventListener("click", (e) => {
    if (e.target.closest("#takeover-actions")) return;
    dismissTakeover();
  });
  $("#tk-back").addEventListener("click", (e) => { e.stopPropagation(); dismissTakeover(); });
  $("#tk-fp").addEventListener("click", (e) => {
    e.stopPropagation();
    askConfirm("Are you sure you don't see Cassini?", async () => {
      const ev = takeoverEvent;
      try {
        await api("/mirror/feedback/false-positive", {
          headers: { "Content-Type": "application/json" }, body: JSON.stringify(ev),
        });
      } catch { /* server will still be consistent via SSE */ }
      show("ambient");
    });
  });

  /* ---------- confirm modal ---------- */
  function askConfirm(text, onOk) {
    $("#confirm-text").textContent = text;
    $("#confirm-modal").hidden = false;
    $("#confirm-ok").onclick = () => { $("#confirm-modal").hidden = true; onOk(); };
    $("#confirm-cancel").onclick = () => { $("#confirm-modal").hidden = true; };
  }

  /* ---------- tray ---------- */
  const R = 44, CIRC = 2 * Math.PI * R;
  let lastIcons = [];
  function renderTray(icons) {
    lastIcons = icons;
    const tray = $("#tray");
    tray.innerHTML = "";
    for (const ic of icons) {
      const now = Date.now() + serverSkew;
      const frac = Math.max(0, Math.min(1, (ic.expires - now) / (ic.expires - ic.created)));
      const el = document.createElement("div");
      el.className = "tray-icon";
      el.innerHTML =
        `<svg class="ring-svg" viewBox="0 0 92 92"><circle class="track" cx="46" cy="46" r="${R}"></circle>` +
        `<circle class="ring" cx="46" cy="46" r="${R}" stroke-dasharray="${CIRC}" ` +
        `stroke-dashoffset="${CIRC * (1 - frac)}"></circle></svg>` +
        iconMarkup(ic.event.icon);
      let hold;
      el.addEventListener("pointerdown", () => {
        hold = setTimeout(() => { hold = null; api(`/mirror/icons/${ic.type}/clear`); }, 600);
      });
      el.addEventListener("pointerup", () => {
        if (hold) { clearTimeout(hold); api(`/mirror/icons/${ic.type}/open`); }
      });
      el.addEventListener("pointerleave", () => clearTimeout(hold));
      tray.appendChild(el);
    }
  }

  /* ---------- slideshow ---------- */
  let qrTimer = null;
  let photoUrls = [], camUrls = [], photoShare = 0.5, pi = 0, ci = 0;
  let seenPhotos = null, freshPhotos = [];   // uploaded-photo urls: all seen so far / queued to show next
  let slides = [], si = 0, showA = true, slideCount = 0;
  let liveRefreshTimer = null;   // refreshes the live frame in place while it's up
  const LIVE_EVERY = { v: 4 };
  let liveUrl = "/mirror/img/live/hole";
  /* Halloween montage: same person-checked pool, spooky treatment + faster cuts. */
  const SPOOKY_LINES = [
    "Something stirs in the dark\u2026",
    "Cassini was here",
    "Do not look away",
    "He sees you",
    "The shell remembers",
    "Slow and unstoppable",
    "Something is watching the yard",
    "Beware the night crawler",
    "He never sleeps\u2026",
    "The hunt is slow",
    "Boo.",
    "Happy Halloween",
    "You can't outrun him\u2026 but he can outlast you",
    "Shell-shocked",
    "Tortoise of the Underworld",
    "The Shell of Doom",
    "Beneath the shell, something hungry",
    "Slowly\u2026 slowly\u2026 closer",
    "Can't outrun him. Not that he's chasing.",
    "Turtley terrifying",
    "Tort-ure",
    "Dread. Shell. Repeat.",
    "The Hole beckons\u2026",
    "Down the burrow, into the dark",
    "Something crawls beneath the cactus",
    "Every shell has a secret",
    "No hiding in a shell\u2026",
    "Hard on the outside. Haunted on the inside.",
    "The Tortoise Knows",
    "Don't wake the tortoise",
    "Hiss\u2026 crunch\u2026 lettuce",
    "The lettuce is cursed",
    "Beware: eats hibiscus",
    "Retreat into your shell",
    "Shellfish and unholy",
    "Slow\u2026 but he always arrives",
    "He remembers who forgot the dandelions",
    "Trick or treat\u2026 or tortoise?",
    "Cassini, Lord of the Yard",
    "Something wicked this way crawls",
    "Shell yeah, it's Halloween",
    "The Midnight Munch",
    "It came from the burrow",
    "Night of the Living Shell",
    "The shell never lies",
    "Haunted by hibiscus",
    "Ancient. Armored. Angry about lettuce.",
    "Happy Halloween"];
  let theme = "", spookyEls = null, spookyTimer = null;
  function setTheme(t) {
    if (t === theme) return;
    theme = t;
    document.body.classList.toggle("halloween", t === "halloween");
    document.body.classList.toggle("christmas", t === "christmas");
    clearInterval(spookyTimer);
    stopChristmas();
    if (t === "christmas") startChristmas();
    if (t !== "halloween") { if (spookyEls) spookyEls.forEach(e => e.remove()); spookyEls = null; return; }
    const amb = $("#ambient");
    const mk = (cls) => { const e = document.createElement("div"); e.className = cls; amb.appendChild(e); return e; };
    spookyEls = [mk("spooky-tint"), mk("spooky-fog fog1"), mk("spooky-fog fog2"), mk("spooky-vignette"),
                 mk("spooky-flash"), mk("spooky-caption")];
    spookyTimer = setInterval(() => {      // lightning + bats at random
      if (effectiveBrightness() === 0) return;
      if (Math.random() < 0.18) lightning();
      if (Math.random() < 0.3) {           // a pair of glowing eyes blinks open in the dark
        const eyes = document.createElement("div");
        eyes.className = "spooky-eyes";
        const size = 14 + Math.random() * 22;
        eyes.style.setProperty("--es", size + "px");
        const edge = Math.random() < 0.5;   // mostly hug the screen edges
        eyes.style.left = (edge ? (Math.random() < 0.5 ? 3 + Math.random() * 14 : 80 + Math.random() * 14) : 20 + Math.random() * 55) + "%";
        eyes.style.top = (8 + Math.random() * 62) + "%";
        eyes.style.setProperty("--ec", Math.random() < 0.7 ? "#ffb000" : "#ff2a2a");
        eyes.innerHTML = "<i></i><i></i>";
        amb.appendChild(eyes); setTimeout(() => eyes.remove(), 4200);
      }
      if (Math.random() < 0.22) {
        const b = document.createElement("div");
        b.className = "spooky-bat"; b.textContent = "\ud83e\udd87";
        b.style.top = (5 + Math.random() * 55) + "%";
        b.style.fontSize = (40 + Math.random() * 60) + "px";
        b.style.animationDuration = (5 + Math.random() * 4) + "s";
        amb.appendChild(b); setTimeout(() => b.remove(), 10000);
      }
    }, 2500);
  }
  /* Christmas montage: same person-checked pool, snow + twinkle lights + festive turtle captions. */
  const XMAS_LINES = [
    "Merry Christmas from Cassini", "Shell-ebrate good times", "Have a turtley wonderful Christmas",
    "Tortoise the season to be jolly", "Deck the shells with holly", "All I want for Christmas is lettuce",
    "Slow night, holy night", "Jingle shells, jingle shells", "Shell yeah, it's Christmas",
    "Happy Holidays from the yard", "Cassini's nice list: lettuce, dandelions, hibiscus",
    "Santa Claws is coming to town", "Dashing through the yard\u2026 slowly", "Silent night, slow night",
    "O Come All Ye Tortoise", "Fa la la la la, la la la lettuce", "Tis the season to be shell-fish",
    "Slow-motion sleigh ride", "Away in a burrow", "Rudolph who? Meet Cassini", "Let it snow\u2026 he'll wait",
    "A very merry shell-ebration", "Holly jolly tortoise", "Wishing you a shell of a good time",
    "The Twelve Days of Lettuce", "He's making a list. Checking it twice. Slowly.", "Snow joke: he's still coming",
    "Tortoise the halls", "Sleigh bells ring, are you listenin'?", "Ho ho hold on, I'm almost there",
    "Cozy in his shell", "Season's greetings from the burrow", "Peace on earth, good will to tortoises",
    "Merry Christmas to all, and to all a good shell", "Happy Holidays"];
  const XMAS_EMERGE = ["Cassini's out for a stroll\u2026", "A visitor in the yard!", "Look who's up!",
    "Spotted: one very festive tortoise", "Surprise guest at the window", "Cassini is on the move"];
  const XMAS_COLORS = ["#ff3b3b", "#ffd23b", "#3bff6a", "#3ba8ff", "#ff5fd2"];
  let xmasEls = [], xmasTimer = null;
  function startChristmas() {
    const amb = $("#ambient");
    const lights = document.createElement("div");   // just a string of twinkling bulbs along the top
    lights.className = "xmas-lights"; amb.appendChild(lights); xmasEls.push(lights);
    for (let i = 0; i < 26; i++) {
      const b = document.createElement("i");
      b.style.setProperty("--bc", XMAS_COLORS[i % XMAS_COLORS.length]);
      b.style.animationDelay = (-Math.random() * 3) + "s";
      b.style.marginTop = (i % 2 ? 10 : 0) + "px";
      lights.appendChild(b);
    }
    enableLightSwipe(lights);
  }
  /* Run a finger along the bulbs: each one you pass pops on screen, and the
     bookcase strip blinks that bulb's color. Bulbs between two pointer samples
     all fire, so a fast swipe doesn't skip any. */
  function enableLightSwipe(lights) {
    let lastX = null, lastPost = 0;
    const bulbs = [...lights.children];
    const pop = (b) => {
      b.classList.remove("pop"); void b.offsetWidth; b.classList.add("pop");
      setTimeout(() => b.classList.remove("pop"), 600);
    };
    const sweep = (x) => {
      const lo = Math.min(lastX ?? x, x), hi = Math.max(lastX ?? x, x);
      let last = null;
      bulbs.forEach(b => {
        const r = b.getBoundingClientRect(), cx = r.left + r.width / 2;
        if (cx >= lo - r.width / 2 && cx <= hi + r.width / 2 && !b.classList.contains("pop")) { pop(b); last = b; }
      });
      lastX = x;
      const now = Date.now();
      if (last && now - lastPost > 150) {
        lastPost = now;
        fetch("/mirror/api/lights/blink", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ color: last.style.getPropertyValue("--bc") }) }).catch(() => {});
      }
    };
    lights.addEventListener("pointerdown", e => { lights.setPointerCapture(e.pointerId); lastX = null; sweep(e.clientX); });
    lights.addEventListener("pointermove", e => { if (e.buttons || e.pressure) sweep(e.clientX); });
    const end = () => { lastX = null; };
    lights.addEventListener("pointerup", end); lights.addEventListener("pointercancel", end);
  }
  function stopChristmas() {
    clearInterval(xmasTimer);
    xmasEls.forEach(e => e.remove()); xmasEls = [];
    document.querySelectorAll(".xmas-sleigh").forEach(e => e.remove());
    hideSanta();
    $("#takeover").classList.remove("xmas-tk");
  }
  /* Hidden Santa: a small Santa tucked somewhere on some slides; tapping it finds him. */
  let santaEl = null, santaFound = 0;
  try { santaFound = parseInt(localStorage.getItem("santaFound") || "0", 10) || 0; } catch { /* no storage */ }
  function hideSanta() { if (santaEl) { santaEl.remove(); santaEl = null; } }
  function placeSanta() {
    hideSanta();
    return;  // toned down: no hidden Santa
    const el = document.createElement("div");
    el.className = "xmas-santa";
    el.textContent = "\ud83c\udf85";
    const sz = 34 + Math.random() * 26;
    el.style.fontSize = sz + "px";
    el.style.left = (4 + Math.random() * 86) + "%";
    el.style.top = (14 + Math.random() * 72) + "%";
    el.style.transform = `rotate(${(Math.random() * 50 - 25) | 0}deg)`;
    const found = (e) => {
      e.stopPropagation(); e.preventDefault();
      if (el.classList.contains("found")) return;
      santaFound++;
      try { localStorage.setItem("santaFound", String(santaFound)); } catch { /* no storage */ }
      el.classList.add("found");
      el.textContent = "\ud83c\udf85 Ho ho ho! You found Santa! (" + santaFound + ")";
      setTimeout(() => { if (santaEl === el) hideSanta(); }, 2600);
    };
    el.addEventListener("pointerdown", found);
    el.addEventListener("click", (e) => e.stopPropagation());
    $("#ambient").appendChild(el);
    santaEl = el;
  }
  function xmasCaption() {
    return;  // toned down: lights only, no text
    const c = $("#ambient .xmas-caption");
    if (!c) return;
    c.textContent = XMAS_LINES[(Math.random() * XMAS_LINES.length) | 0];
    c.classList.remove("go"); void c.offsetWidth; c.classList.add("go");
  }
  function xmasTakeover() {
    const tk = $("#takeover");
    tk.classList.remove("xmas-tk");
    return;  // toned down: normal takeover during Christmas
    let e = tk.querySelector(".xmas-emerge");
    if (!e) { e = document.createElement("div"); e.className = "xmas-emerge"; tk.appendChild(e); }
    e.textContent = XMAS_EMERGE[(Math.random() * XMAS_EMERGE.length) | 0];
    e.classList.remove("go"); void e.offsetWidth; e.classList.add("go");
  }
  function lightning() {            // screen flash + the real lights (bookcase flare, shed strobe)
    document.querySelectorAll(".spooky-flash").forEach(f => {
      f.classList.remove("go"); void f.offsetWidth; f.classList.add("go");
    });
    fetch("/mirror/api/halloween/lightning", { method: "POST" }).catch(() => {});
  }
  const EMERGE_LINES = ["He emerges\u2026", "Look who's awake\u2026", "Something moved in the yard",
    "He has been spotted\u2026", "The shell stirs", "Cassini walks tonight"];
  function spookyTakeover() {
    const tk = $("#takeover");
    tk.classList.toggle("spooky-tk", theme === "halloween");
    if (theme !== "halloween") return;
    if (!tk.querySelector(".spooky-flash")) {
      const f = document.createElement("div"); f.className = "spooky-flash"; tk.appendChild(f);
      const e = document.createElement("div"); e.className = "spooky-emerge"; tk.appendChild(e);
    }
    const e = tk.querySelector(".spooky-emerge");
    e.textContent = EMERGE_LINES[(Math.random() * EMERGE_LINES.length) | 0];
    e.classList.remove("go"); void e.offsetWidth; e.classList.add("go");
    lightning();
  }
  function spookyCaption() {
    if (theme !== "halloween" || !spookyEls) return;
    const c = spookyEls[5];
    c.textContent = SPOOKY_LINES[(Math.random() * SPOOKY_LINES.length) | 0];
    c.classList.remove("go"); void c.offsetWidth; c.classList.add("go");
  }
  async function loadSlides() {
    try {
      const d = await (await fetch("/mirror/api/slideshow")).json();
      setTheme(new URLSearchParams(location.search).get("theme") ?? d.theme ?? "");
      slides = (d.slides || []).map(s => s.url).filter(Boolean);
      // A photo that wasn't in the previous list was just uploaded: show it next
      // instead of waiting for the shuffle to reach it.
      const photos = new Set(slides.filter(u => u.includes("/mirror/img/photos/")));
      // (at most a few per refresh, so importing a whole album doesn't lock the screen to it)
      if (seenPhotos) freshPhotos.push(...[...photos].filter(u => !seenPhotos.has(u)).slice(0, 5));
      seenPhotos = photos;
      photoShare = d.photo_share ?? 0.5;
      LIVE_EVERY.v = d.live_every || 4;
      $("#upload-qr").hidden = !d.upload_qr;
      if (d.upload_qr && !qrTimer) {   // the QR's signed token rotates; re-fetch it well inside its lifetime
        const reload = () => { $("#upload-qr img").src = "/mirror/qr.svg?t=" + Date.now(); };
        reload(); qrTimer = setInterval(reload, 4 * 60 * 1000);
      }
      document.body.classList.toggle("has-upload-qr", !!d.upload_qr);
      liveUrl = d.live_url || liveUrl;
      const shuffle = (a) => { for (let i = a.length - 1; i > 0; i--) {
        const j = (Math.random() * (i + 1)) | 0; [a[i], a[j]] = [a[j], a[i]]; } return a; };
      shuffle(slides);
      photoUrls = shuffle([...photos]);                          // uploaded photos / Cassini camera frames, cycled separately
      camUrls = shuffle(slides.filter(u => !photos.has(u)));
    } catch { /* keep whatever we had */ }
  }
  function nextSlide() {
    clearInterval(liveRefreshTimer);
    $("#live-badge").hidden = true;
    if (effectiveBrightness() === 0) return;  // screen is dark -- don't decode/fetch
    slideCount++;
    const isLive = theme !== "halloween" && slideCount % LIVE_EVERY.v === 0;  // montage: curated frames only
    let url;
    if (isLive) {
      url = liveUrl + "?t=" + Date.now();
    } else if (freshPhotos.length) {
      url = freshPhotos.shift();
    } else if (theme !== "halloween" && photoUrls.length) {
      // weighted mix: photoShare of slides are uploaded photos, the rest Cassini camera frames
      if (!camUrls.length || Math.random() < photoShare) url = photoUrls[pi++ % photoUrls.length];
      else url = camUrls[ci++ % camUrls.length];
    } else if (slides.length) {
      url = slides[si % slides.length]; si++;
    } else { return; }
    const incoming = document.querySelector(showA ? ".slide[data-b]" : ".slide[data-a]");
    const outgoing = document.querySelector(showA ? ".slide[data-a]" : ".slide[data-b]");
    const pre = new Image();
    pre.onload = () => {
      const isPhoto = url.includes("/mirror/img/photos/");
      incoming.style.backgroundImage = `url("${url}")`;
      incoming.style.setProperty("--img", `url("${url}")`);
      incoming.classList.toggle("photo", isPhoto);   // uploaded photos: shown whole, not cropped
      incoming.classList.add("on");
      incoming.classList.toggle("kb", !isLive && !isPhoto);   // no Ken Burns pan on the live frame or on photos
      outgoing.classList.remove("on", "kb");
      showA = !showA;
      spookyCaption();
      xmasCaption();
      placeSanta();
      if (isLive) {
        $("#live-badge").hidden = false;
        // keep the frame actually live: refresh it in place until the next slide
        liveRefreshTimer = setInterval(() => {
          const u = `${liveUrl}?t=${Date.now()}`;
          const im = new Image();
          im.onload = () => { incoming.style.backgroundImage = `url("${u}")`; };
          im.src = u;
        }, 3000);
      }
    };
    pre.onerror = () => {};
    pre.src = url;
  }
  // First run is deferred: nextSlide needs helpers (effectiveBrightness...) defined further down this file.
  setTimeout(function loop() { nextSlide(); setTimeout(loop, theme === "halloween" ? 5000 : 15000); }, 1500);

  /* ---------- menu + hotspot ---------- */
  let menuTimer, viewIdle;
  $("#hotspot").addEventListener("click", () => {
    if (current === "ambient" || current === "takeover") {
      show("menu");
      menuTimer = setTimeout(() => show("ambient"), 30000);
    }
  });
  $("#menu-close").addEventListener("click", () => show("ambient"));
  document.querySelectorAll(".menu-btn[data-view]").forEach(b =>
    b.addEventListener("click", () => openView(b.dataset.view)));
  $("#view-back").addEventListener("click", () => show("ambient"));

  // Manual screen-off: tell the backend, then drop straight to ambient so
  // the panel (once display-power.sh on the Pi actually cuts the backlight)
  // comes back to the clock/slideshow rather than a leftover menu. Any touch
  // on the dark panel wakes it back on -- that's handled by display-power.sh
  // watching the touch overlay directly, not by this page.
  $("#menu-screen-off").addEventListener("click", () => {
    api("/mirror/api/display/off").catch(() => {});
    show("ambient");
  });

  function bumpViewIdle() {
    clearTimeout(viewIdle);
    viewIdle = setTimeout(() => show("ambient"), 90000);
  }
  layers.view.addEventListener("pointerdown", bumpViewIdle);

  async function openView(name) {
    document.querySelectorAll(".subview").forEach(s => s.hidden = true);
    $("#view").classList.remove("wled-open");
    wledPage.id = null;
    show("view");
    bumpViewIdle();
    if (name === "cameras") return renderCameras();
    if (name === "controls") return renderControls();
    if (name === "cassini") return renderCassini(null);
    if (name === "forecast") return renderForecast();
  }

  /* ---------- cameras ---------- */
  let camTimer;
  async function renderCameras() {
    const box = $("#v-cameras"); box.hidden = false; box.innerHTML = "";
    clearInterval(camTimer);
    let list = [];
    try { list = (await (await fetch("/mirror/api/cameras")).json()).cameras || []; } catch {}
    for (const c of list) {
      const t = document.createElement("div");
      t.className = "cam-tile";
      t.innerHTML = `<img alt="${c.name}"><b>${c.name}</b>`;
      box.appendChild(t);
    }
    const refresh = () => box.querySelectorAll(".cam-tile img").forEach((img, i) => {
      img.src = list[i].url + "?t=" + Date.now();
    });
    refresh();
    camTimer = setInterval(() => { if (current === "view" && !$("#v-cameras").hidden) refresh(); }, 1000);
  }

  /* ---------- controls ---------- */
  const SWATCHES = ["#ffffff", "#ffb347", "#ff5555", "#55ff77", "#5599ff", "#c060ff"];
  const DEV_LABEL = { light: "Shed light", pump: "Water pump", shed: "Shed WLED", bookcase: "Bookcase WLED" };
  const KNOWN_DEVICES = [
    { id: "light", kind: "shelly" }, { id: "pump", kind: "shelly" },
    { id: "shed", kind: "wled" }, { id: "bookcase", kind: "wled" },
  ];
  let controlsCache = null;   // last-seen [{id,kind,state}], survives view switches
  let controlsTimer = null;

  const setJSON = (id, body) => api(`/mirror/api/controls/${id}/set`,
    { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  function patchRow(row, st) {
    row.classList.toggle("off-reach", st.reachable === false);
    const tog = row.querySelector(".toggle");
    if (tog && !row.classList.contains("pending") && "on" in st) tog.classList.toggle("on", !!st.on);
    const inp = row.querySelector(".bri input");
    if (inp && document.activeElement !== inp && st.brightness != null) inp.value = st.brightness;
    const sw = row.querySelector(".swatches");
    if (sw && st.color) sw.querySelectorAll(".swatch").forEach(x =>
      x.classList.toggle("sel", x.dataset.color.toLowerCase() === String(st.color).toLowerCase()));
  }

  function applyDeviceState(id, st) {
    if (!st) return;
    if (wledPage.id === id) paintWled(st);
    const row = $(`#v-controls .ctl[data-id="${id}"]`);
    if (row) patchRow(row, st);
    const d = controlsCache && controlsCache.find(x => x.id === id);
    if (d) d.state = { ...d.state, ...st };
  }

  function ctlRow(d) {
    const row = document.createElement("div");
    row.className = "ctl"; row.dataset.id = d.id;
    row.innerHTML = `<div class="name">${DEV_LABEL[d.id] || d.id}<small>${d.kind}</small></div>`;

    const tog = document.createElement("button");
    tog.className = "toggle";
    tog.onclick = async () => {
      const want = !tog.classList.contains("on");
      tog.classList.toggle("on", want);              // optimistic -- no re-render
      row.classList.add("pending");
      try {
        const r = await (await api(`/mirror/api/controls/${d.id}/toggle`)).json();
        row.classList.remove("pending");
        applyDeviceState(d.id, r);                   // reconcile just this row
      } catch {
        row.classList.remove("pending");
        tog.classList.toggle("on", !want);          // revert
      }
    };
    row.appendChild(tog);

    if (d.kind === "wled") {
      const sw = document.createElement("div"); sw.className = "swatches";
      SWATCHES.forEach(c => {
        const s = document.createElement("button");
        s.className = "swatch"; s.style.background = c; s.dataset.color = c;
        s.onclick = async () => {
          sw.querySelectorAll(".swatch").forEach(x => x.classList.toggle("sel", x === s));
          try { applyDeviceState(d.id, await (await setJSON(d.id, { color: c })).json()); } catch {}
        };
        sw.appendChild(s);
      });
      row.appendChild(sw);

      const bri = document.createElement("label"); bri.className = "bri";
      bri.innerHTML = `<input type="range" min="0" max="255">`;
      bri.querySelector("input").onchange = async (e) => {
        try { applyDeviceState(d.id, await (await setJSON(d.id, { brightness: +e.target.value })).json()); } catch {}
      };
      row.appendChild(bri);

      const gear = document.createElement("button");
      gear.className = "gear"; gear.textContent = "⚙ All controls";
      gear.onclick = () => openWled(d.id);
      row.insertBefore(gear, tog);
    }
    patchRow(row, d.state || {});
    return row;
  }

  /* ---------- WLED page: every control for one strip ---------- */
  const wledPage = { id: null, opts: null, timer: null };
  const WLED_BLANK = n => !n || n === "RSVD" || n === "-";

  function wledBtn(label, i, kind) {
    const b = document.createElement("button");
    b.textContent = label; b.dataset.i = i; b.dataset.kind = kind;
    return b;
  }

  async function openWled(id) {
    wledPage.id = id; wledPage.opts = null;
    clearInterval(controlsTimer);
    document.querySelectorAll(".subview").forEach(s => s.hidden = true);
    const box = $("#v-wled"); box.hidden = false;
    $("#view").classList.add("wled-open");
    $("#view").scrollTop = 0;
    box.innerHTML = `
      <header class="wl-head">
        <button class="ghost wl-back">‹ Controls</button>
        <h2>${DEV_LABEL[id] || id}</h2>
        <nav><button data-go="wl-color">Color</button><button data-go="wl-fx">Effects</button><button data-go="wl-pal">Palettes</button></nav>
        <button class="toggle"></button>
      </header>
      <section id="wl-color" class="wl-sec">
        <div class="swatches"></div>
        <label class="wl-slide">Brightness<input type="range" data-k="brightness" min="0" max="255"></label>
        <label class="wl-slide">Speed<input type="range" data-k="speed" min="0" max="255"></label>
        <label class="wl-slide">Intensity<input type="range" data-k="intensity" min="0" max="255"></label>
      </section>
      <section id="wl-fx" class="wl-sec"><h3>Effects</h3><div class="wl-grid" data-kind="fx"></div></section>
      <section id="wl-pal" class="wl-sec"><h3>Palettes</h3><div class="wl-grid" data-kind="pal"></div></section>`;

    box.querySelector(".wl-back").onclick = closeWled;
    box.querySelectorAll("nav button").forEach(b => b.onclick = () => {
      const t = $("#" + b.dataset.go);
      // header is sticky: leave room for it so the section title isn't hidden
      $("#view").scrollTo({ top: t.offsetTop - box.querySelector(".wl-head").offsetHeight - 8, behavior: "smooth" });
    });
    const send = async body => {
      try { applyDeviceState(id, await (await setJSON(id, body)).json()); } catch {}
    };
    box.querySelector(".toggle").onclick = async () => {
      try { applyDeviceState(id, await (await api(`/mirror/api/controls/${id}/toggle`)).json()); } catch {}
    };
    const sw = box.querySelector(".swatches");
    SWATCHES.forEach(c => {
      const b = document.createElement("button");
      b.className = "swatch"; b.style.background = c; b.dataset.color = c;
      b.onclick = () => send({ color: c });
      sw.appendChild(b);
    });
    box.querySelectorAll("input[type=range]").forEach(i =>
      i.onchange = () => send({ [i.dataset.k]: +i.value }));
    box.querySelectorAll(".wl-grid").forEach(g => g.onclick = e => {
      const b = e.target.closest("button"); if (b) send({ [b.dataset.kind]: +b.dataset.i });
    });

    // current state first (instant, from cache), then the effect/palette names
    const cached = controlsCache && controlsCache.find(x => x.id === id);
    if (cached) paintWled(cached.state || {});
    try { paintWled(await (await fetch(`/mirror/api/controls/${id}/set`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" })).json()); } catch {}
    try {
      const o = await (await fetch(`/mirror/api/controls/${id}/options`)).json();
      if (wledPage.id !== id) return;
      wledPage.opts = o;
      const fill = (kind, names) => {
        const g = box.querySelector(`.wl-grid[data-kind="${kind}"]`);
        names.forEach((n, i) => { if (!WLED_BLANK(n)) g.appendChild(wledBtn(n, i, kind)); });
      };
      fill("fx", o.effects || []); fill("pal", o.palettes || []);
      const st = (controlsCache && controlsCache.find(x => x.id === id) || {}).state;
      if (st) paintWled(st);
    } catch {}
    wledPage.timer = setInterval(async () => {
      if (current !== "view" || $("#v-wled").hidden) { clearInterval(wledPage.timer); return; }
      try {
        const d = ((await (await fetch("/mirror/api/controls")).json()).devices || []).find(x => x.id === id);
        if (d) applyDeviceState(id, d.state);
      } catch {}
    }, 10000);
  }

  function paintWled(st) {
    const box = $("#v-wled");
    if (box.hidden) return;
    if ("on" in st) box.querySelector(".toggle").classList.toggle("on", !!st.on);
    box.querySelectorAll("input[type=range]").forEach(i => {
      const v = st[i.dataset.k];
      if (v != null && document.activeElement !== i) i.value = v;
    });
    if (st.color) box.querySelectorAll(".swatch").forEach(x =>
      x.classList.toggle("sel", x.dataset.color.toLowerCase() === String(st.color).toLowerCase()));
    ["fx", "pal"].forEach(k => {
      if (!(k in st)) return;
      box.querySelectorAll(`.wl-grid[data-kind="${k}"] button`).forEach(b =>
        b.classList.toggle("sel", +b.dataset.i === st[k]));
    });
  }

  function closeWled() {
    clearInterval(wledPage.timer);
    wledPage.id = null;
    $("#view").classList.remove("wled-open");
    $("#view").scrollTop = 0;
    renderControls();
  }

  function fillControls(devices) {
    const box = $("#v-controls");
    const have = [...box.querySelectorAll(".ctl")].map(r => r.dataset.id).join(",");
    const want = devices.map(d => d.id).join(",");
    if (have !== want) {                 // first paint / structure changed -> build
      box.innerHTML = "";
      devices.forEach(d => box.appendChild(ctlRow(d)));
    } else {                             // same rows -> patch state in place, no rebuild
      devices.forEach(d => { const r = box.querySelector(`.ctl[data-id="${d.id}"]`); if (r) patchRow(r, d.state || {}); });
    }
  }

  async function renderControls() {
    const box = $("#v-controls"); box.hidden = false;
    clearInterval(controlsTimer);
    box.classList.toggle("loading", !controlsCache);
    fillControls(controlsCache || KNOWN_DEVICES.map(d => ({ ...d, state: {} })));   // instant paint
    const load = async () => {
      try {
        const devices = (await (await fetch("/mirror/api/controls")).json()).devices || [];
        controlsCache = devices;
        box.classList.remove("loading");
        if (current === "view" && !box.hidden) fillControls(devices);
      } catch {}
    };
    load();
    controlsTimer = setInterval(() => {
      if (current === "view" && !box.hidden) load(); else clearInterval(controlsTimer);
    }, 12000);
  }

  /* ---------- cassini's day ----------
     Mirrors /app/naturalist's grouping: each hole-cam "session" is one visit
     (arrived/clearest/left keyframes, not one row per frame), with its
     shed-cam correlation (if the main dashboard already analyzed that
     departure -- the mirror never triggers the LLM call itself) shown right
     on the card. Thumbnails are small; tapping one opens the shared
     lightbox full-size. */
  let cassiniDate = null;

  function fmtDur(s) {
    if (s == null) return "";
    if (s < 60) return Math.round(s) + "s";
    const m = Math.floor(s / 60);
    if (m < 60) return m + "m";
    return Math.floor(m / 60) + "h " + (m % 60) + "m";
  }

  function casThumb(url, label) {
    if (!url) return "";
    // The tappable element is the padded wrapper, not the bare <img> -- a
    // 120x90 image is a small target for the touch overlay, so this gives a
    // few extra mm of margin around it without changing the visual size.
    // draggable=false: <img> is natively draggable by default, and a touch
    // tap with any jitter can get eaten as a drag-start instead of firing a
    // click -- this was very likely why taps weren't opening the lightbox.
    return `<span class="cas-thumb-wrap" data-full="${url}">
        <img class="cas-thumb" loading="lazy" src="${url}" alt="${label}" draggable="false"></span>`;
  }

  const CAS_DIR_ARROW = { left: "←", right: "→", up: "↑", down: "↓",
    "up-left": "↖", "up-right": "↗", "down-left": "↙", "down-right": "↘",
    "toward-camera": "⊙ toward", "away-from-camera": "⊗ into hole", stayed: "•", unclear: "?" };

  function casVerifyBadge(s) {
    const v = s.verification;
    if (!v || v.verified !== false) return "";
    return `<span class="cas-badge warn">⚠ unconfirmed</span>`;
  }

  function casExitBadge(s) {
    const e = s.exit;
    if (!e || !e.direction) return "";
    const arrow = CAS_DIR_ARROW[e.direction] || "";
    const shed = e.toward_shed ? ` <span class="cas-badge shed">→ shed</span>` : "";
    return `<span class="cas-badge exit">exited ${arrow} ${e.direction}</span>${shed}`;
  }

  function casSightingBlock(s) {
    const e = s.exit, sg = s.sighting;
    if (!e || !e.toward_shed) return "";
    if (!sg) return `<div class="cas-sighting"><span class="cas-badge pending">⏳ acquisition pending</span></div>`;
    if (sg.triggered_at && !sg.completed_at) {
      return `<div class="cas-sighting"><span class="cas-badge scanning">🏚 scanning…</span></div>`;
    }
    if (sg.found) {
      return `<div class="cas-sighting">
          <span class="cas-badge found">🏚 found! ${fmtDur(sg.lag_seconds)} later</span>
          ${casThumb(sg.image_url, "shed-cam sighting")}
        </div>`;
    }
    return `<div class="cas-sighting"><span class="cas-badge miss">🏚 not spotted</span></div>`;
  }

  async function renderCassini(dateStr) {
    const view = $("#v-cassini"); view.hidden = false;
    let d;
    try {
      const q = dateStr ? "?date=" + dateStr : "";
      d = await (await fetch("/mirror/api/cassini" + q)).json();
    } catch { return; }
    cassiniDate = d.date;
    $("#cassini-date").textContent = d.is_today ? "Today" : d.date;
    const hole = $("#cassini-hole"), shed = $("#cassini-shed");
    hole.innerHTML = ""; shed.innerHTML = "";

    if (!d.hole.length) hole.innerHTML = `<p class="empty">No hole-cam visits.</p>`;
    for (const s of d.hole) {
      if (s.away_before_s != null) {
        const away = document.createElement("div");
        away.className = "cas-away";
        away.textContent = `away ${fmtDur(s.away_before_s)}`;
        hole.appendChild(away);
      }
      const kf = s.keyframes || {};
      const el = document.createElement("div");
      el.className = "cas-card";
      el.innerHTML = `
        <div class="cas-times">
          <span class="cas-arrive">▲ ${clock(s.start)}</span>
          <span class="cas-arrow">→</span>
          <span class="cas-depart">▼ ${clock(s.end)}</span>
          <span class="cas-dur">${fmtDur(s.duration_s)}</span>
          ${casVerifyBadge(s)}
        </div>
        <div class="cas-meta">${s.frames} frames · peak ${Math.round((s.peak_prob || 0) * 100)}%</div>
        <div class="cas-frames">
          ${casThumb(kf.first, "arrived")}
          ${casThumb(kf.peak, "clearest")}
          ${casThumb(kf.last, "left")}
        </div>
        ${casExitBadge(s) ? `<div class="cas-exit">${casExitBadge(s)}</div>` : ""}
        ${casSightingBlock(s)}`;
      hole.appendChild(el);
    }

    if (!d.shed.length) shed.innerHTML = `<p class="empty">No shed-cam detections.</p>`;
    for (const s of d.shed) {
      if (s.away_before_s != null) {
        const away = document.createElement("div");
        away.className = "cas-away";
        away.textContent = `away ${fmtDur(s.away_before_s)}`;
        shed.appendChild(away);
      }
      const kf = s.keyframes || {};
      const single = s.frames === 1;
      const el = document.createElement("div");
      el.className = "cas-card";
      el.innerHTML = `
        <div class="cas-times">
          <span class="cas-arrive">▲ ${clock(s.start)}</span>
          ${single ? "" : `<span class="cas-arrow">→</span>
          <span class="cas-depart">▼ ${clock(s.end)}</span>
          <span class="cas-dur">${fmtDur(s.duration_s)}</span>`}
          ${s.already_there ? `<span class="cas-badge pending">⏱ already there</span>` : ""}
        </div>
        <div class="cas-meta">${s.frames} detection${single ? "" : "s"} · peak ${Math.round((s.peak_score || 0) * 100)}%</div>
        <div class="cas-frames">
          ${casThumb(kf.first, "first seen")}
          ${single ? "" : casThumb(kf.peak, "clearest")}
          ${single ? "" : casThumb(kf.last, "last seen")}
        </div>`;
      shed.appendChild(el);
    }
  }
  document.querySelectorAll(".cassini-head [data-day]").forEach(b =>
    b.addEventListener("click", () => {
      const base = cassiniDate ? new Date(cassiniDate + "T12:00:00") : new Date();
      base.setDate(base.getDate() + (+b.dataset.day));
      renderCassini(base.toISOString().slice(0, 10));
    }));

  /* ---------- lightbox (shared -- cassini thumbnails tap to full-size) ----------
     Delegated on #view (bound once) rather than re-wired per render, so it
     can't go stale across renderCassini() re-renders / date navigation. */
  const lb = $("#lightbox"), lbImg = $("#lightbox-img");
  const LB_MAX = 6, LB_DBL_ZOOM = 2.5;
  let lbScale = 1, lbX = 0, lbY = 0;
  const lbPtrs = new Map();            // pointerId -> {x, y}
  let lbPinch = null;                  // {dist, scale} at pinch start
  let lbDrag = null;                   // {x, y, ox, oy} at pan start
  let lbMoved = false, lbDownOnImg = false, lbLastTap = 0, lbTapTimer = null;

  function lbApply() {
    // Keep the image from being panned entirely off-screen.
    const w = lbImg.clientWidth * lbScale, h = lbImg.clientHeight * lbScale;
    const mx = Math.max(0, (w - innerWidth) / 2 + 80), my = Math.max(0, (h - innerHeight) / 2 + 80);
    lbX = Math.max(-mx, Math.min(mx, lbX));
    lbY = Math.max(-my, Math.min(my, lbY));
    lbImg.style.transform = `translate(${lbX}px, ${lbY}px) scale(${lbScale})`;
  }
  function lbReset() { lbScale = 1; lbX = lbY = 0; lbPtrs.clear(); lbPinch = lbDrag = null; lbApply(); }
  function lbClose() { lb.hidden = true; lbReset(); }
  // Zoom about a screen point so the spot under the finger stays put.
  function lbZoomAt(cx, cy, next) {
    next = Math.max(1, Math.min(LB_MAX, next));
    const k = next / lbScale, ox = cx - innerWidth / 2, oy = cy - innerHeight / 2;
    lbX = ox - (ox - lbX) * k; lbY = oy - (oy - lbY) * k;
    lbScale = next;
    if (lbScale === 1) lbX = lbY = 0;
    lbApply();
  }
  function showLightbox(url) {
    lbReset();
    lbImg.src = url;
    lb.hidden = false;
  }
  const lbDist = () => { const [a, b] = [...lbPtrs.values()]; return Math.hypot(a.x - b.x, a.y - b.y); };
  const lbMid = () => { const [a, b] = [...lbPtrs.values()]; return [(a.x + b.x) / 2, (a.y + b.y) / 2]; };

  $("#lightbox-close").addEventListener("click", lbClose);
  lb.addEventListener("pointerdown", (e) => {
    if (e.target.id === "lightbox-close") return;   // let the button's own click fire
    lb.setPointerCapture(e.pointerId);
    if (lbPtrs.size === 0) lbDownOnImg = e.target === lbImg;
    lbPtrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (lbPtrs.size === 1) { lbMoved = false; lbDrag = { x: e.clientX, y: e.clientY, ox: lbX, oy: lbY }; }
    if (lbPtrs.size === 2) { lbPinch = { dist: lbDist(), scale: lbScale }; lbDrag = null; lbMoved = true; }
  });
  lb.addEventListener("pointermove", (e) => {
    if (!lbPtrs.has(e.pointerId)) return;
    lbPtrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (lbPtrs.size >= 2 && lbPinch) {
      const [mx, my] = lbMid();
      lbZoomAt(mx, my, lbPinch.scale * lbDist() / lbPinch.dist);
    } else if (lbDrag) {
      const dx = e.clientX - lbDrag.x, dy = e.clientY - lbDrag.y;
      if (Math.hypot(dx, dy) > 8) lbMoved = true;
      if (lbScale > 1) { lbX = lbDrag.ox + dx; lbY = lbDrag.oy + dy; lbApply(); }
    }
  });
  function lbUp(e) {
    if (!lbPtrs.has(e.pointerId)) return;
    const wasTap = lbPtrs.size === 1 && !lbMoved && e.type === "pointerup";
    lbPtrs.delete(e.pointerId);
    lbPinch = null;
    if (lbPtrs.size === 1) {            // pinch -> pan hand-off without a jump
      const [p] = [...lbPtrs.values()];
      lbDrag = { x: p.x, y: p.y, ox: lbX, oy: lbY };
      return;
    }
    lbDrag = null;
    if (!wasTap) return;
    const now = Date.now();
    if (now - lbLastTap < 300) {        // double-tap: toggle zoom
      clearTimeout(lbTapTimer); lbLastTap = 0;
      lbZoomAt(e.clientX, e.clientY, lbScale > 1 ? 1 : LB_DBL_ZOOM);
      return;
    }
    lbLastTap = now;
    const onImg = lbDownOnImg;
    clearTimeout(lbTapTimer);
    // Single tap: close, unless it landed on a zoomed image (then it's just a
    // pause between pans/double-taps). Delayed so a double-tap can cancel it.
    lbTapTimer = setTimeout(() => { if (!onImg || lbScale === 1) lbClose(); }, 300);
  }
  lb.addEventListener("pointerup", lbUp);
  lb.addEventListener("pointercancel", lbUp);
  lb.addEventListener("wheel", (e) => { e.preventDefault(); lbZoomAt(e.clientX, e.clientY, lbScale * (e.deltaY < 0 ? 1.2 : 1 / 1.2)); }, { passive: false });
  layers.view.addEventListener("click", (e) => {
    const t = e.target.closest("[data-full]");
    if (t) showLightbox(t.dataset.full);
  });

  /* ---------- 5-day forecast ---------- */
  let forecastCache = null;   // last-seen days, survives view switches
  let forecastSelected = 0;   // index into forecastCache -- which tile's text shows below
  function forecastDetail(d) {
    if (!d) return "";
    return (d.detail ? `<div class="fc-detail-section"><h4>${d.name}</h4><p>${d.detail}</p></div>` : "") +
      (d.night_detail && d.night_detail !== d.detail
        ? `<div class="fc-detail-section"><h4>${d.night_name || "Night"}</h4><p>${d.night_detail}</p></div>` : "");
  }
  function forecastRows(days) {
    if (!days.length) return `<p class="empty">Forecast unavailable.</p>`;
    const tiles = days.map((d, i) => `
      <div class="fc-day${i === forecastSelected ? " selected" : ""}" data-i="${i}">
        <div class="fc-name">${d.name}</div>
        <div class="fc-icon">${d.icon || "•"}</div>
        <div class="fc-short">${d.short || ""}</div>
        <div class="fc-temps">
          <span class="hi">${d.high_f != null ? d.high_f + "°" : "--"}</span>
          <span class="lo">${d.low_f != null ? d.low_f + "°" : "--"}</span>
        </div>
        ${d.precip_pct != null ? `<div class="fc-precip">💧 ${d.precip_pct}%</div>` : ""}
      </div>`).join("");
    return `<div class="fc-row">${tiles}</div><div id="fc-detail">${forecastDetail(days[forecastSelected])}</div>`;
  }
  function paintForecast(days) {
    const box = $("#v-forecast");
    box.innerHTML = forecastRows(days);
    box.querySelectorAll(".fc-day").forEach(el => el.addEventListener("click", () => {
      forecastSelected = +el.dataset.i;
      paintForecast(days);
    }));
  }
  async function renderForecast() {
    const box = $("#v-forecast"); box.hidden = false;
    forecastSelected = 0;   // today, every time the view is (re)opened
    if (forecastCache) paintForecast(forecastCache);   // instant paint
    let d;
    try { d = await (await fetch("/mirror/api/forecast")).json(); } catch { return; }
    forecastCache = d.days || [];
    if (current === "view" && !box.hidden) paintForecast(forecastCache);
  }

  /* ---------- ambient info + quiet hours ---------- */
  let quietCfg = null;      // {active, dim, takeover_dim, wake_seconds}
  let wokeUntil = 0;        // ms: touch during quiet hours un-dims until this time
  let ambientTimer = null;

  function effectiveBrightness() {
    if (!quietCfg || !quietCfg.active) return 1;
    if (Date.now() < wokeUntil) return 1;
    if (current === "menu" || current === "view") return 1;  // mid-interaction
    if (current === "takeover") return quietCfg.takeover_dim;
    return quietCfg.dim;
  }
  function applyBrightness() {
    const b = effectiveBrightness();
    document.body.style.filter = b < 1 ? `brightness(${b})` : "";
    if (Date.now() < wokeUntil) setTimeout(applyBrightness, wokeUntil - Date.now() + 50);
  }
  // a touch anywhere during quiet hours wakes the screen briefly
  document.addEventListener("pointerdown", () => {
    if (quietCfg && quietCfg.active && Date.now() >= wokeUntil) {
      wokeUntil = Date.now() + (quietCfg.wake_seconds || 30) * 1000;
      applyBrightness();
    }
  }, true);

  function setChip(sel, html, stale) {
    const el = $(sel);
    if (!html) { el.hidden = true; return; }
    el.innerHTML = html;
    el.hidden = false;
    el.classList.toggle("stale", !!stale);
  }
  function relSince(ms) {
    const m = Math.max(0, (Date.now() - ms) / 60000);
    if (m < 60) return Math.round(m) + "m";
    const h = m / 60;
    if (h < 24) return (h < 10 ? h.toFixed(1) : Math.round(h)) + "h";
    return Math.round(h / 24) + "d";
  }
  async function loadAmbient() {
    let d;
    try { d = await (await fetch("/mirror/api/ambient?hb=1")).json(); }
    catch { ambientTimer = setTimeout(loadAmbient, 60000); return; }

    quietCfg = d.quiet || null;

    const w = d.weather;
    setChip("#chip-weather", w &&
      `${w.icon} ${w.temp_f}° <span class="lo">↑${w.high_f} ↓${w.low_f}</span>`);

    const s = d.solar || {};
    const parts = [];
    if (s.pv_w != null) parts.push(`☀️ ${s.pv_w} W`);
    if (s.soc != null) parts.push(`🔋 ${s.soc}%`);
    else if (s.batt_v != null) parts.push(`🔋 ${s.batt_v} V`);
    setChip("#chip-solar", parts.length ? parts.join(' <span class="lo">·</span> ') : null, s.stale);

    const c = d.cassini || {};
    let ct = null;
    if (c.home) ct = "🐢 home";
    else if (c.last_seen) ct = `🐢 away <span class="lo">${relSince(c.last_seen)}</span>`;
    setChip("#chip-cassini", ct);

    applyBrightness();
    ambientTimer = setTimeout(loadAmbient, (d.poll_seconds || 60) * 1000);
  }

  /* ---------- helpers ---------- */
  function clock(ms) {
    return new Date(ms).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  }
  function tickClock() {
    const now = new Date();
    $("#time").textContent = now.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
    $("#date").textContent = now.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
  }
  setInterval(tickClock, 10000); tickClock();

  // re-render tray rings smoothly between server pushes
  setInterval(() => { if (lastIcons.length) renderTray(lastIcons); }, 5000);

  /* ---------- go ---------- */
  loadSlides().then(() => { nextSlide(); setInterval(loadSlides, 60000); });
  connect();
  loadAmbient();
  fetch("/mirror/state").then(r => r.json()).then(applyState).catch(() => {});
})();
