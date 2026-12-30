// Anmeldung, Navigation, Gerätemodus und Start der Verwaltung. Wird zuletzt geladen.

function showLogin() {
  document.querySelector("#login-screen").hidden = false;
  document.querySelector("#admin-app").hidden = true;
}

// Rolle der Sitzung. Elemente mit data-admin-only blendet style.css für alle außer
// Administratoren aus; die eigentliche Prüfung macht der Server.
let currentSession = {};

function applyRole(settings) {
  currentSession = settings;
  document.body.dataset.role = settings.user.role;
  document.querySelector("#current-user").textContent = `${settings.user.name} · ${settings.user.role_label}`;
  document.querySelector("#read-only-note").hidden = settings.can_edit;
}

function showApplication(settings) {
  document.querySelector("#login-screen").hidden = true;
  document.querySelector("#admin-app").hidden = false;
  document.querySelector('#screen-settings-form [name="screen_name"]').value = settings.screen_name;
  document.querySelector("#content-heading").textContent = `Inhalte – ${settings.screen_name}`;
  document.body.dataset.profile = settings.headless ? "server" : "kiosk";
  document.querySelector("#monitoring-title").textContent = settings.headless ? "Server-Monitoring" : "Player-Monitoring";
  applyDeviceMode(settings.device_mode || "standalone");
  applyRole(settings);
  restorePageFromHash();
  if (settings.password_change_required) {
    notify("Bitte ändere jetzt das Initialpasswort unter Einstellungen.", true, 10000);
    document.querySelector('[data-page="settings-page"]')?.click();
  }
}

function applyDeviceMode(mode) {
  const wasDisplay = currentDeviceMode === "display";
  currentDeviceMode = mode;
  document.body.dataset.mode = mode;
  const displayMode = mode === "display";
  document.querySelectorAll('.nav-button[data-page="content-page"], .nav-button[data-page="library-page"], .nav-button[data-page="forwarding-page"]').forEach(item => { item.hidden = displayMode; });
  const displaysButton = document.querySelector('.nav-button[data-page="displays-page"]');
  displaysButton.hidden = mode !== "controller";
  if (mode !== "controller" && !displayMode && displaysButton.classList.contains("active")) {
    document.querySelector('.nav-button[data-page="content-page"]').click();
  }
  ["#screen-settings-form", "#storage-cleanup", "#storage-orphan-cleanup", "#backup-create", "#backup-restore-form", "#display-control-form"]
    .forEach(selector => { const item = document.querySelector(selector); if (item) item.hidden = displayMode; });
  if (displayMode && !wasDisplay) {
    document.querySelectorAll(".nav-button").forEach(item => item.classList.remove("active"));
    document.querySelectorAll(".page").forEach(page => { page.hidden = true; });
    const systemButton = document.querySelector('.nav-button[data-page="system-page"]');
    systemButton.classList.add("active"); systemButton.hidden = false;
    document.querySelector("#system-page").hidden = false;
    openSystemPage();
  } else if (wasDisplay && !displayMode) {
    document.querySelectorAll(".nav-button").forEach(item => item.classList.remove("active"));
    document.querySelectorAll(".page").forEach(page => { page.hidden = true; });
    const contentButton = document.querySelector('.nav-button[data-page="content-page"]');
    contentButton.classList.add("active"); document.querySelector("#content-page").hidden = false;
  }
}

async function loadSettings() {
  try {
    const settings = await api("/api/settings");
    document.querySelector("#content-heading").textContent = `Inhalte – ${settings.screen_name}`;
  } catch (error) { notify(error.message, true); }
}

async function openSystemPage() {
  const loaders = [loadSystemInfo(), loadMonitoring(), loadStorage()];
  if (currentSession.is_admin) loaders.push(loadUpdateStatus(), loadApplicationUpdateStatus(), loadSecurityStatus());
  await Promise.all(loaders);
}

function organizeAdministrationPages() {
  const settingsContent = document.querySelector("#settings-content");
  if (!settingsContent || settingsContent.childElementCount) return;
  [
    "#password-form",
    "#users-card",
    "#backup-create",
    "#device-form",
    "#display-control-form",
    "[data-system-action='restart_service']",
  ].forEach((selector) => {
    const card = document.querySelector(selector)?.closest("section.card, details.card");
    if (card) settingsContent.append(card);
  });
}

async function openSettingsPage() {
  if (!currentSession.is_admin) return;
  await Promise.all([loadBackups(), loadDevice(), loadDisplayControl(), loadPlayerAccess(), loadUsers()]);
}

organizeAdministrationPages();

async function boot() {
  try {
    const session = await api("/api/system/session");
    if (!session.authenticated) {
      showLogin();
      return;
    }
    showApplication(session);
    const loaders = [loadVersion()];
    if (session.device_mode !== "display") loaders.push(load(), loadLibrary(), loadPlaylists(), loadLive(), loadAnnouncement(), loadOverlay());
    await Promise.all(loaders);
  } catch (_) {
    showLogin();
  }
}

// Die geöffnete Seite steht im Adressanker (z. B. #system), damit ein Neuladen
// der Verwaltung auf derselben Seite bleibt.
function pageButton(name) {
  const button = document.querySelector(`.nav-button[data-page="${CSS.escape(name)}-page"]`);
  return button && !button.hidden && button.offsetParent !== null ? button : null;
}

function restorePageFromHash() {
  const name = window.location.hash.slice(1);
  const button = name && pageButton(name);
  if (button && !button.classList.contains("active")) button.click();
}

document.querySelectorAll(".nav-button").forEach((button) => {
  button.addEventListener("click", async () => {
    document.querySelectorAll(".nav-button").forEach(item => item.classList.remove("active"));
    document.querySelectorAll(".page").forEach(page => { page.hidden = true; });
    button.classList.add("active");
    document.querySelector(`#${button.dataset.page}`).hidden = false;
    window.history.replaceState(null, "", `#${button.dataset.page.replace(/-page$/, "")}`);
    if (button.dataset.page === "system-page") {
      await openSystemPage();
    } else if (button.dataset.page === "displays-page") {
      await loadDisplayOverview();
    } else if (button.dataset.page === "settings-page") {
      await openSettingsPage();
    } else if (button.dataset.page === "forwarding-page") {
      await Promise.all([loadForwarding(), loadRecordings()]).catch(error => notify(error.message, true));
    } else if (button.dataset.page === "library-page") {
      await loadLibrary();
    } else if (button.dataset.page === "content-page") {
      await Promise.all([load(), loadLive(), loadAnnouncement(), loadOverlay()]);
    }
  });
});

document.querySelector("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    const session = await api("/api/system/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: form.get("username"), password: form.get("password") }),
    });
    event.target.reset();
    showApplication(session);
    await Promise.all([loadVersion(), load(), loadLibrary(), loadPlaylists(), loadLive(), loadAnnouncement(), loadOverlay()]);
    notify("Anmeldung erfolgreich");
  } catch (error) { notify(error.message, true); }
});

document.querySelector("#logout").addEventListener("click", async () => {
  await api("/api/system/logout", { method: "POST" });
  showLogin();
});

boot();
