const stage = document.querySelector("#stage");
let items = [];
let currentIndex = -1;
let timer;
let playlistSignature = "";
let activeHls;
let activeLive = null;
let liveState = { available: false, takeover: false, sound: true };
let liveTakeoverActive = false;
let reconnectTimer;
const imagePreloads = new Map();
let currentItem = null;
let playerState = "idle";
let playerError = null;
let playerToken = "";
let transitionGeneration = 0;
const CACHE_KEY = "open-signage-playlist-v1";
const CURRENT_KEY = "open-signage-current-content";
const PLAYER_TOKEN_KEY = "open-signage-player-token";
const PLAYER_VERSION = document.querySelector('meta[name="open-signage-version"]')?.content || "";
const RELOAD_KEY = "open-signage-reloaded-for";
let reloadPending = false;
let transitionMs = 4000;
const WEBSITE_SETTLE_MS = 4000;
const PDF_SETTLE_MS = 1200;
const DECODE_TIMEOUT_MS = 5000;
const READY_TIMEOUT_MS = 15000;
const WATCHDOG_GRACE_MS = 30000;
let lastAdvanceAt = Date.now();
// Synchrone Playlist: Folie und Wechselzeitpunkt ergeben sich aus Uhrzeit und gemeinsamem Startzeitpunkt.
let syncConfig = { enabled: false, epoch: 0, previous_epoch: 0, offset: 0 };
let syncTimer;
const SYNC_LEAD_MS = 6000;

function sendHeartbeat(state = playerState, error = playerError) {
  playerState = state;
  playerError = error;
  fetch("/api/player/heartbeat", {
    method: "POST", headers: { "Content-Type": "application/json", "Authorization": `Bearer ${playerToken}` }, keepalive: true,
    body: JSON.stringify({
      state, content_id: currentItem?.id || null, content_name: currentItem?.name || null, error,
    }),
  }).catch(() => {});
}

function signature(value) {
  return JSON.stringify(value.map(({ id, name, kind, source, duration_seconds, position, muted, play_to_end, text_config }) =>
    [id, name, kind, source, duration_seconds, position, muted, play_to_end, text_config]));
}

function clearStage() {
  transitionGeneration += 1;
  window.clearTimeout(timer);
  window.clearTimeout(reconnectTimer);
  if (activeHls) {
    activeHls.destroy();
    activeHls = null;
  }
  if (activeLive) {
    activeLive.close();
    activeLive = null;
  }
  stage.replaceChildren();
}

function waitForEvent(element, eventName, timeoutMs = 6000) {
  return new Promise((resolve) => {
    if ((eventName === "load" && element.complete) ||
        (eventName === "canplay" && element.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA)) {
      resolve();
      return;
    }
    const timeout = window.setTimeout(resolve, timeoutMs);
    element.addEventListener(eventName, () => {
      window.clearTimeout(timeout);
      resolve();
    }, { once: true });
  });
}

// Der Browser meldet manche Ereignisse nie – etwa image.decode(), solange er keine
// Bilder zeichnet (z. B. nach dem Aus- und Einschalten des Bildschirms). Ohne Zeitlimit
// bliebe der Player dann dauerhaft auf der aktuellen Folie stehen.
function withTimeout(promise, timeoutMs) {
  return new Promise(resolve => {
    const timeout = window.setTimeout(() => resolve("timeout"), timeoutMs);
    Promise.resolve(promise).catch(() => {}).then(() => {
      window.clearTimeout(timeout);
      resolve("ready");
    });
  });
}

function settleAfter(promise, delayMs) {
  return Promise.resolve(promise).then(() => new Promise(resolve => {
    window.setTimeout(resolve, delayMs);
  }));
}

function waitForVideoFrame(video) {
  return waitForEvent(video, "canplay", 10000).then(async () => {
    try { await video.play(); } catch (_) {}
    return new Promise(resolve => {
      const timeout = window.setTimeout(resolve, 2200);
      if (typeof video.requestVideoFrameCallback === "function") {
        video.requestVideoFrameCallback(() => {
          video.requestVideoFrameCallback(() => {
            window.setTimeout(() => {
              window.clearTimeout(timeout);
              resolve();
            }, 350);
          });
        });
      } else {
        window.setTimeout(() => {
          window.clearTimeout(timeout);
          resolve();
        }, 300);
      }
    });
  });
}

function waitUntil(time, value) {
  return new Promise(resolve => window.setTimeout(() => resolve(value), Math.max(0, time - Date.now())));
}

// Blendet elements ein, sobald ready erfüllt ist. Optionen:
//   startAt       lokale Uhrzeit, vor der nicht eingeblendet wird (synchroner Ablauf)
//   beforeVisible läuft direkt vor dem Einblenden, etwa um ein Video zu starten
//   onVisible     läuft nach dem Einblenden, etwa um den nächsten Wechsel zu planen
//   hls, live     Wiedergabe-Objekte, die beim nächsten Wechsel freigegeben werden
function transitionTo(elements, ready, options = {}) {
  const transitionDuration = transitionMs;
  const generation = ++transitionGeneration;
  const nextElements = Array.isArray(elements) ? elements : [elements];
  // Noch nicht eingeblendete Folien verwerfen: Als Ausgangsfolie behandelt lägen sie
  // über der sichtbaren und blitzten auf. Bereits ausblendende räumt ihr eigener Wechsel weg.
  stage.querySelectorAll(":scope > .player-preparing:not([data-revealed])").forEach(element => element.remove());
  const previousElements = [...stage.children].filter(element => !element.classList.contains("player-leaving"));
  const previousHls = activeHls;
  const previousLive = activeLive;
  previousElements.forEach(element => {
    element.style.setProperty("--player-transition-ms", `${transitionDuration}ms`);
    element.classList.add("player-transition-source");
  });
  nextElements.forEach(element => {
    element.style.setProperty("--player-transition-ms", `${transitionDuration}ms`);
    element.classList.add("player-preparing");
    stage.append(element);
  });
  withTimeout(ready, READY_TIMEOUT_MS)
    .then(result => (options.startAt ? waitUntil(options.startAt, result) : result))
    .then((result) => {
      if (result === "timeout") sendHeartbeat("error", "Inhalt wurde nicht rechtzeitig bereit und wird ohne Vorbereitung gezeigt.");
      if (generation !== transitionGeneration) {
        // Ein vorbereitetes Video kann schon laufen und wäre sonst noch zu hören.
        nextElements.forEach(element => {
          element.querySelectorAll("video").forEach(video => video.pause());
          element.remove();
        });
        options.hls?.destroy();
        options.live?.close();
        return;
      }
      activeHls = options.hls || null;
      activeLive = options.live || null;
      options.beforeVisible?.();
      nextElements.forEach(element => { element.dataset.revealed = "true"; });
      window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
        previousElements.forEach(element => element.classList.add("player-leaving"));
      }));
      window.setTimeout(() => {
        previousElements.forEach(element => element.remove());
        nextElements.forEach(element => {
          element.classList.remove("player-preparing");
          element.classList.add("player-current");
        });
        if (previousHls && previousHls !== activeHls) previousHls.destroy();
        if (previousLive && previousLive !== activeLive) previousLive.close();
      }, transitionDuration + 200);
      options.onVisible?.();
    });
}

function preloadImage(source, highPriority = false) {
  if (!source) return Promise.resolve();
  if (imagePreloads.has(source)) return imagePreloads.get(source);
  const promise = new Promise((resolve) => {
    const image = new Image();
    image.decoding = "async";
    image.fetchPriority = highPriority ? "high" : "low";
    image.onload = () => withTimeout(image.decode?.(), DECODE_TIMEOUT_MS).then(resolve);
    image.onerror = resolve;
    image.src = source;
  });
  imagePreloads.set(source, promise);
  return promise;
}

function imageSource(item) {
  return item?.kind === "image" || (item?.kind === "text" && item.text_config?.background_kind !== "video")
    ? item.source : null;
}

function preloadPlaylist(playlist, firstIndex = 0) {
  const activeSources = new Set(playlist.map(imageSource).filter(Boolean));
  for (const source of imagePreloads.keys()) {
    if (!activeSources.has(source)) imagePreloads.delete(source);
  }
  const firstPromise = preloadImage(imageSource(playlist[firstIndex]), true);
  playlist.forEach((item, index) => {
    if (index !== firstIndex) preloadImage(imageSource(item));
  });
  return firstPromise;
}

function showPlaceholder() {
  clearStage();
  const placeholder = document.createElement("div");
  placeholder.className = "placeholder";
  placeholder.innerHTML = "<strong>Open Signage</strong><span>Warte auf Inhalte …</span>";
  stage.append(placeholder);
  currentItem = null;
  sendHeartbeat("idle", null);
}

// Nach der Anzeigedauer zur nächsten Folie. Im synchronen Ablauf plant syncStep die Wechsel.
function scheduleAdvance(item) {
  if (syncActive()) return;
  timer = window.setTimeout(advance, item.duration_seconds * 1000);
}

function advance() {
  lastAdvanceAt = Date.now();
  if (liveTakeoverActive) return;
  if (!items.length) return showPlaceholder();
  if (syncActive()) return syncStep();
  currentIndex = (currentIndex + 1) % items.length;
  show(items[currentIndex]);
}

// options.startAt: lokale Uhrzeit, zu der die Folie erscheinen soll (synchroner Ablauf).
// options.slideStart: lokale Uhrzeit, zu der die Folie planmäßig begann; Videos springen an diese Stelle.
function show(item, options = {}) {
  window.clearTimeout(timer);
  window.clearTimeout(reconnectTimer);
  const previousItem = currentItem;
  let beforeVisible;
  currentItem = item;
  try { localStorage.setItem(CURRENT_KEY, String(item.id)); } catch (_) {}
  sendHeartbeat("playing", null);
  let element;
  let ready = Promise.resolve();
  if (item.kind === "image") {
    element = document.createElement("img");
    element.src = item.source;
    element.alt = item.name;
    element.fetchPriority = "high";
    element.decoding = "async";
    element.addEventListener("error", () => {
      sendHeartbeat("error", "Bild konnte nicht geladen werden.");
      advance();
    }, { once: true });
    ready = preloadImage(item.source, true).then(() => withTimeout(element.decode?.(), DECODE_TIMEOUT_MS));
  } else if (item.kind === "video") {
    element = document.createElement("video");
    element.src = item.source;
    element.muted = item.muted;
    element.playsInline = true;
    element.addEventListener("ended", advance, { once: true });
    element.addEventListener("error", () => {
      sendHeartbeat("error", "Video konnte nicht abgespielt werden.");
      advance();
    }, { once: true });
    if (options.slideStart) {
      // Synchron: erst puffern, dann zum gemeinsamen Zeitpunkt an der richtigen Stelle starten.
      element.preload = "auto";
      ready = waitForEvent(element, "canplay", 10000);
      const video = element;
      beforeVisible = () => {
        video.currentTime = Math.max(0, (Date.now() - options.slideStart) / 1000);
        video.play().catch(() => {});
      };
    } else {
      element.autoplay = true;
      ready = waitForVideoFrame(element);
    }
  } else if (item.kind === "website") {
    element = document.createElement("iframe");
    element.src = item.source;
    element.title = item.name;
    element.allow = "autoplay; fullscreen";
    ready = settleAfter(waitForEvent(element, "load", 10000), WEBSITE_SETTLE_MS);
  } else if (item.kind === "pdf") {
    element = document.createElement("iframe");
    element.src = `${item.source}#toolbar=0&navpanes=0&scrollbar=0&view=FitH`;
    element.title = item.name;
    ready = settleAfter(waitForEvent(element, "load", 10000), PDF_SETTLE_MS);
  } else if (item.kind === "text") {
    element = document.createElement("div");
    const config = item.text_config || {};
    if (config.background_kind === "video") {
      const backgroundVideo = document.createElement("video");
      backgroundVideo.className = "text-background-video";
      backgroundVideo.src = item.source;
      backgroundVideo.autoplay = true;
      backgroundVideo.muted = true;
      backgroundVideo.loop = true;
      backgroundVideo.playsInline = true;
      backgroundVideo.addEventListener("error", () => sendHeartbeat("error", "Freitext-Hintergrundvideo konnte nicht abgespielt werden."), { once: true });
      element.append(backgroundVideo);
      ready = waitForVideoFrame(backgroundVideo);
    } else {
      element.style.backgroundImage = `url("${item.source.replaceAll('"', '%22')}")`;
      ready = preloadImage(item.source, true);
    }
    const align = config.text_align || "left";
    const vertical = config.vertical_position || "center";
    const font = config.font_family || "sans";
    const size = config.font_size || "medium";
    const template = config.template_style || "standard";
    element.style.backgroundPosition = `${config.focus_x ?? 50}% ${config.focus_y ?? 50}%`;
    element.style.setProperty("--background-dim", `${config.background_dim || 0}%`);
    element.style.setProperty("--slide-text", config.text_color || "#ffffff");
    element.style.setProperty("--slide-accent", config.accent_color || "#39d98a");
    const overlay = document.createElement("div");
    const intensity = ["light", "medium", "dark"].includes(config.shadow_intensity)
      ? config.shadow_intensity : "medium";
    overlay.className = `text-overlay${config.shadow_box ? ` shadow-box shadow-box-${intensity}` : ""}`;
    [["h2", "text-headline", config.headline], ["h3", "text-subheadline", config.subheadline], ["p", "text-body", config.body]]
      .forEach(([tag, className, value]) => {
        if (!value) return;
        const text = document.createElement(tag);
        text.className = className;
        text.textContent = value;
        overlay.append(text);
      });
    element.append(overlay);
    if (config.logo_source) {
      const logo = document.createElement("img");
      logo.className = "text-logo";
      logo.src = config.logo_source;
      logo.alt = "Logo";
      element.append(logo);
    }
    element.dataset.slideClasses = `align-${align} position-${vertical} font-${font} size-${size} template-${template}`;
  } else if (item.kind === "stream") {
    showStream(item, options);
    return;
  } else if (item.kind === "live") {
    if (activeLive && previousItem?.kind === "live" && previousItem.id === item.id) {
      // Gleicher Live-Inhalt folgt auf sich selbst: Verbindung behalten, nur neu takten.
      timer = window.setTimeout(advance, item.duration_seconds * 1000);
    } else if (liveState.available) {
      showLive(item);
    } else {
      // Ohne Signal aus OBS wird der Live-Inhalt übersprungen.
      timer = window.setTimeout(advance, 1000);
    }
    return;
  }
  if (!element) {
    // Unbekannter Inhaltstyp, etwa von einem neueren Controller: überspringen.
    timer = window.setTimeout(advance, 1000);
    return;
  }
  element.className = item.kind === "text"
    ? `content text-slide ${element.dataset.slideClasses}`
    : `content content-${item.kind}`;
  const layer = document.createElement("div");
  layer.className = "player-layer";
  layer.append(element);
  transitionTo(layer, ready, { startAt: options.startAt, beforeVisible, onVisible: () => {
    if (!(item.kind === "video" && item.play_to_end)) scheduleAdvance(item);
  } });
}

function showStream(item, options = {}) {
  window.clearTimeout(timer);
  window.clearTimeout(reconnectTimer);
  const video = document.createElement("video");
  video.className = "content";
  video.autoplay = true;
  video.muted = item.muted;
  video.playsInline = true;
  video.controls = false;

  const status = document.createElement("div");
  status.className = "stream-status";
  status.innerHTML = "<strong>Live-Übertragung</strong><span>Verbindung wird hergestellt …</span>";
  let streamReady;
  const ready = new Promise(resolve => { streamReady = resolve; });
  const readyFallback = window.setTimeout(streamReady, 6000);
  let streamHls = null;

  const setStatus = (text, visible = true) => {
    status.querySelector("span").textContent = text;
    status.classList.toggle("hidden", !visible);
  };
  const tryPlay = () => {
    video.play()
      .then(() => setStatus("", false))
      .catch(() => setStatus(item.muted
        ? "Stream konnte nicht automatisch gestartet werden."
        : "Autoplay mit Ton wurde vom Browser blockiert."));
  };
  const reconnect = () => {
    setStatus("Stream ist offline – neuer Versuch …");
    window.clearTimeout(reconnectTimer);
    reconnectTimer = window.setTimeout(() => {
      if (streamHls) {
        streamHls.stopLoad();
        streamHls.startLoad(-1);
      } else {
        video.load();
      }
    }, 5000);
  };

  video.addEventListener("playing", () => {
    window.clearTimeout(readyFallback);
    streamReady();
    setStatus("", false);
    sendHeartbeat("playing", null);
  });
  video.addEventListener("waiting", () => { setStatus("Livestream wird gepuffert …"); sendHeartbeat("buffering", null); });
  video.addEventListener("error", () => { sendHeartbeat("error", "Livestream-Verbindung unterbrochen."); reconnect(); });

  if (video.canPlayType("application/vnd.apple.mpegurl")) {
    video.src = item.source;
    video.addEventListener("loadedmetadata", tryPlay, { once: true });
  } else if (window.Hls?.isSupported()) {
    streamHls = new Hls({
      enableWorker: true,
      lowLatencyMode: true,
      backBufferLength: 30,
    });
    streamHls.loadSource(item.source);
    streamHls.attachMedia(video);
    streamHls.on(Hls.Events.MANIFEST_PARSED, tryPlay);
    streamHls.on(Hls.Events.ERROR, (_, data) => {
      if (!data.fatal) return;
      if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
        setStatus("Wiedergabefehler – Wiederherstellung läuft …");
        streamHls.recoverMediaError();
      } else {
        reconnect();
      }
    });
    const layer = document.createElement("div");
    layer.className = "player-layer";
    layer.append(video, status);
    transitionTo(layer, ready, { hls: streamHls, startAt: options.startAt, onVisible: () => scheduleAdvance(item) });
    return;
  } else {
    setStatus("Dieser Browser unterstützt keine HLS-Wiedergabe.");
  }
  const layer = document.createElement("div");
  layer.className = "player-layer";
  layer.append(video, status);
  transitionTo(layer, ready, { startAt: options.startAt, onVisible: () => scheduleAdvance(item) });
}

function showLive(item) {
  window.clearTimeout(timer);
  window.clearTimeout(reconnectTimer);
  const takeover = !item;
  currentItem = item || { id: null, name: "Live-Übertragung" };
  const video = document.createElement("video");
  video.className = "content";
  video.autoplay = true;
  video.playsInline = true;
  video.controls = false;
  video.muted = takeover ? !liveState.sound : item.muted;

  const status = document.createElement("div");
  status.className = "stream-status";
  status.innerHTML = "<strong>Live-Übertragung</strong><span>Verbindung wird hergestellt …</span>";
  const setStatus = (text, visible = true) => {
    status.querySelector("span").textContent = text;
    status.classList.toggle("hidden", !visible);
  };
  let liveReady;
  const ready = new Promise(resolve => { liveReady = resolve; });
  const readyFallback = window.setTimeout(liveReady, 6000);
  video.addEventListener("playing", () => {
    window.clearTimeout(readyFallback);
    liveReady();
    setStatus("", false);
    sendHeartbeat("playing", null);
  });
  video.addEventListener("loadedmetadata", () => {
    video.play().catch(() => {
      // Ohne Autoplay-Freigabe für Ton lieber stumm weiterspielen als gar nicht.
      video.muted = true;
      video.play().catch(() => setStatus("Wiedergabe wurde vom Browser blockiert."));
    });
  });

  const session = connectLive(video, {
    authHeaders: () => ({ "Authorization": `Bearer ${playerToken}` }),
    onStatus: text => setStatus(text),
    onFailure: () => {
      if (takeover) return false;
      sendHeartbeat("error", "Live-Übertragung ist nicht erreichbar.");
      advance();
      return true;
    },
  });
  const layer = document.createElement("div");
  layer.className = "player-layer";
  layer.append(video, status);
  transitionTo(layer, ready, { live: session, onVisible: () => {
    if (!takeover) timer = window.setTimeout(advance, item.duration_seconds * 1000);
  } });
}

function syncActive() {
  return syncConfig.enabled && items.length > 0;
}

// Welche Folie ist zur Zeit nowMs (Serveruhr) dran? Reine Rechnung, ohne Seiteneffekte.
// Vor einem neuen gemeinsamen Start läuft der bisherige Takt weiter; zum Startzeitpunkt
// beginnen alle bei der ersten Folie.
function syncPosition(list, nowMs, config) {
  const durations = list.map(item => Math.max(1, Number(item.duration_seconds) || 10) * 1000);
  const total = durations.reduce((sum, value) => sum + value, 0);
  const beforeStart = nowMs < config.epoch;
  const epoch = beforeStart ? config.previous_epoch : config.epoch;
  let elapsed = ((nowMs - epoch) % total + total) % total;
  let index = 0;
  while (elapsed >= durations[index]) { elapsed -= durations[index]; index += 1; }
  let boundary = nowMs - elapsed + durations[index];
  let nextIndex = (index + 1) % list.length;
  if (beforeStart && boundary >= config.epoch) { boundary = config.epoch; nextIndex = 0; }
  return { index, nextIndex, elapsedMs: elapsed, durationMs: durations[index], boundary };
}

// Ablauf im synchronen Modus, in drei Schritten je Folie:
//   1. syncStep rechnet aus, welche Folie jetzt dran ist, und zeigt sie, falls nötig.
//   2. Kurz vor dem Wechselzeitpunkt bereitet prepareSyncedSlide die nächste Folie vor;
//      transitionTo blendet sie genau zum Wechselzeitpunkt ein.
//   3. Direkt nach dem Wechsel rechnet syncStep neu – so gleichen sich Abweichungen aus.
function syncStep() {
  window.clearTimeout(syncTimer);
  window.clearTimeout(timer);
  if (liveTakeoverActive || !syncActive()) return;
  const position = syncPosition(items, Date.now() + syncConfig.offset, syncConfig);
  const item = items[position.index];
  if (position.index !== currentIndex || currentItem?.id !== item.id) {
    currentIndex = position.index;
    show(item, { slideStart: Date.now() - position.elapsedMs });
  }
  lastAdvanceAt = Date.now();
  const boundary = position.boundary - syncConfig.offset;   // Wechselzeitpunkt nach der Uhr dieses Geräts
  const lead = Math.min(SYNC_LEAD_MS, position.durationMs / 2);
  syncTimer = window.setTimeout(() => prepareSyncedSlide(position, boundary), Math.max(0, boundary - lead - Date.now()));
}

function prepareSyncedSlide(position, boundary) {
  const next = items[position.nextIndex];
  if (liveTakeoverActive || !syncActive() || !next) return syncStep();
  // Ein einzelnes Bild oder Text folgt auf sich selbst: einfach stehen lassen.
  const repeatsStill = position.nextIndex === position.index && next.kind !== "video";
  if (!repeatsStill) {
    currentIndex = position.nextIndex;
    show(next, { startAt: boundary, slideStart: boundary });
  }
  syncTimer = window.setTimeout(syncStep, Math.max(0, boundary - Date.now()) + 100);
}

function applySyncConfig(sync, sentAt, receivedAt) {
  if (!sync || typeof sync !== "object") return;
  const wasActive = syncActive();
  const epoch = Number(sync.epoch) || 0;
  const previousEpoch = Number(sync.previous_epoch) || 0;
  const epochsChanged = epoch !== syncConfig.epoch || previousEpoch !== syncConfig.previous_epoch;
  if (Number.isFinite(sync.server_time)) {
    // Serverzeit minus Uhr dieses Geräts, um die halbe Laufzeit der Anfrage berichtigt.
    syncConfig.offset = sync.server_time - Math.round((sentAt + receivedAt) / 2);
  }
  syncConfig.enabled = sync.enabled === true;
  syncConfig.epoch = epoch;
  syncConfig.previous_epoch = previousEpoch;
  if (syncActive() && (!wasActive || epochsChanged)) {
    syncStep();
  } else if (wasActive && !syncActive()) {
    // Zurück zum normalen Ablauf: die aktuelle Folie läuft noch kurz, dann geht es weiter.
    window.clearTimeout(syncTimer);
    window.clearTimeout(timer);
    timer = window.setTimeout(advance, 3000);
  }
}

// Letzte Absicherung: Steht eine Folie viel länger als ihre Anzeigedauer, geht es weiter.
// Videos mit „Bis Ende“ und Live-Übertragungen dürfen länger laufen.
function checkStalledPlayback() {
  if (liveTakeoverActive || !items.length || !currentItem || syncActive()) return;
  if (currentItem.kind === "live" || (currentItem.kind === "video" && currentItem.play_to_end)) {
    const video = stage.querySelector("video");
    if (video && !video.paused && !video.ended) return;
  }
  const expectedMs = (currentItem.duration_seconds || 10) * 1000 + transitionMs + READY_TIMEOUT_MS;
  if (Date.now() - lastAdvanceAt > expectedMs + WATCHDOG_GRACE_MS) {
    sendHeartbeat("error", `Wiedergabe hing bei „${currentItem.name}“ und wurde fortgesetzt.`);
    advance();
  }
}

// Sofortmeldung des Controllers über allen Inhalten, auch über einer Live-Übertragung.
function showAnnouncement(item) {
  const box = document.querySelector("#announcement");
  const active = Boolean(item?.text) && !(item.until && new Date(item.until) <= new Date());
  box.hidden = !active;
  if (!active) return;
  const style = ["bottom", "fullscreen"].includes(item.style) ? item.style : "top";
  box.className = `announcement announcement-${style}${style === "fullscreen" ? "" : " announcement-banner"}`;
  const text = box.querySelector("p");
  if (text.textContent !== item.text) text.textContent = item.text;
}

// Dauer-Einblendung: Uhr, Datum und Countdown in einer Ecke, nach der Uhr des Servers.
let overlayConfig = {};

function countdownText(seconds) {
  const two = value => String(value).padStart(2, "0");
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  if (days) return `${days} ${days === 1 ? "Tag" : "Tagen"} ${hours} Std.`;
  return hours ? `${hours}:${two(minutes)}:${two(seconds % 60)}` : `${minutes}:${two(seconds % 60)}`;
}

function renderOverlay() {
  const box = document.querySelector("#overlay");
  const now = new Date(Date.now() + syncConfig.offset);
  const remaining = Math.ceil((new Date(overlayConfig.countdown_to || 0) - now) / 1000);
  const lines = {
    "#overlay-clock": overlayConfig.clock
      ? now.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" }) : "",
    "#overlay-date": overlayConfig.date
      ? now.toLocaleDateString("de-DE", { weekday: "long", day: "numeric", month: "long" }) : "",
    "#overlay-countdown": remaining > 0
      ? `${overlayConfig.countdown_label || "Beginn"} in ${countdownText(remaining)}` : "",
  };
  for (const [selector, text] of Object.entries(lines)) {
    const element = box.querySelector(selector);
    element.textContent = text;
    element.hidden = !text;
  }
  box.hidden = !Object.values(lines).some(Boolean);
  box.className = `overlay overlay-${overlayConfig.position || "top-right"}`;
}

function applyLiveState(nextState) {
  liveState = nextState;
  if (liveState.takeover && !liveTakeoverActive) {
    liveTakeoverActive = true;
    showLive(null);
  } else if (!liveState.takeover && liveTakeoverActive) {
    liveTakeoverActive = false;
    advance();
  }
}

async function refreshPlaylist() {
  try {
    const response = await fetch("/api/player/content", {
      cache: "no-store", headers: { "Authorization": `Bearer ${playerToken}` },
    });
    if (!response.ok) return;
    const nextItems = await response.json();
    const nextSignature = signature(nextItems);
    if (nextSignature !== playlistSignature) {
      // Die Seiten eines PDFs teilen sich die id; die Seitenzahl unterscheidet sie.
      const current = items[currentIndex];
      items = nextItems;
      try { localStorage.setItem(CACHE_KEY, JSON.stringify(nextItems)); } catch (_) {}
      playlistSignature = nextSignature;
      const preservedIndex = items.findIndex(item => item.id === current?.id && item.page === current?.page);
      if (syncActive()) {
        // Synchron zählt nur die Uhr: eine noch passende Folie bleibt stehen, sonst wird gesprungen.
        currentIndex = preservedIndex;
        await preloadPlaylist(items, Math.max(0, preservedIndex));
        syncStep();
        return;
      }
      currentIndex = preservedIndex >= 0 ? preservedIndex - 1 : -1;
      const nextIndex = preservedIndex >= 0 ? preservedIndex : 0;
      await preloadPlaylist(items, nextIndex);
      advance();
    }
  } catch (_) {
    // Keep the current content visible during temporary server/network errors.
  }
}

// Nach einem Anwendungsupdate läuft im Browser noch der alte Player. Sobald der
// Server eine andere Version meldet, lädt sich der Player neu – nicht während
// einer Live-Übernahme und je Zielversion nur einmal, damit keine Schleife entsteht.
function reloadForNewVersion(serverVersion) {
  if (!serverVersion || !PLAYER_VERSION || serverVersion === PLAYER_VERSION || reloadPending) return;
  if (liveTakeoverActive) return;
  try {
    if (sessionStorage.getItem(RELOAD_KEY) === serverVersion) return;
    sessionStorage.setItem(RELOAD_KEY, serverVersion);
  } catch (_) {}
  reloadPending = true;
  sendHeartbeat("idle", null);
  window.location.reload();
}

async function refreshPlayerConfig() {
  try {
    const sentAt = Date.now();
    const response = await fetch("/api/player/config", {
      cache: "no-store", headers: { "Authorization": `Bearer ${playerToken}` },
    });
    if (!response.ok) return;
    const config = await response.json();
    applySyncConfig(config.sync, sentAt, Date.now());
    if (Number.isInteger(config.transition_ms) && config.transition_ms >= 1000 && config.transition_ms <= 6000) {
      transitionMs = config.transition_ms;
    }
    if (config.live) applyLiveState(config.live);
    showAnnouncement(config.announcement);
    overlayConfig = config.overlay || {};
    renderOverlay();
    reloadForNewVersion(config.version);
  } catch (_) {}
}

try {
  const cached = JSON.parse(localStorage.getItem(CACHE_KEY) || "[]");
  if (Array.isArray(cached) && cached.length) {
    items = cached;
    playlistSignature = signature(cached);
    const rememberedId = Number(localStorage.getItem(CURRENT_KEY));
    currentIndex = Math.max(-1, cached.findIndex(item => item.id === rememberedId) - 1);
    preloadPlaylist(items, Math.max(0, currentIndex + 1)).then(advance);
  }
} catch (_) {}
async function startPlayer() {
  try { playerToken = localStorage.getItem(PLAYER_TOKEN_KEY) || ""; } catch (_) {}
  try {
    const response = await fetch("/api/player/bootstrap", {
      cache: "no-store",
      headers: playerToken ? { "Authorization": `Bearer ${playerToken}` } : {},
    });
    if (response.ok) playerToken = (await response.json()).token;
    else playerToken = "";
  } catch (_) {}
  if (!playerToken) {
    document.querySelector("#player-pair-form").hidden = false;
    return;
  }
  try { localStorage.setItem(PLAYER_TOKEN_KEY, playerToken); } catch (_) {}
  await refreshPlayerConfig();
  refreshPlaylist();
  window.setInterval(refreshPlaylist, 5000);
  window.setInterval(refreshPlayerConfig, 2000);
  window.setInterval(() => sendHeartbeat(), 10000);
  window.setInterval(checkStalledPlayback, 5000);
  window.setInterval(renderOverlay, 1000);
}
document.querySelector("#player-pair-form").addEventListener("submit", async event => {
  event.preventDefault();
  const error = document.querySelector("#player-pair-error");
  error.textContent = "";
  try {
    const response = await fetch("/api/player/pair", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.fromEntries(new FormData(event.target))),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || "Freischaltung fehlgeschlagen");
    playerToken = body.token;
    localStorage.setItem(PLAYER_TOKEN_KEY, playerToken);
    event.target.hidden = true;
    await startPlayer();
  } catch (failure) { error.textContent = failure.message; }
});
startPlayer();
