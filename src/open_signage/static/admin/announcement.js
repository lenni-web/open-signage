// Sofortmeldung, die auf allen Playern über dem laufenden Inhalt erscheint.

function renderAnnouncement(item) {
  const card = document.querySelector("#announcement-card");
  const state = document.querySelector("#announcement-state");
  const current = document.querySelector("#announcement-current");
  card.classList.toggle("active", Boolean(item));
  state.className = `live-signal ${item ? "off" : ""}`;
  state.textContent = item ? "Wird angezeigt" : "Keine Meldung";
  current.hidden = !item;
  if (item) {
    const until = item.until
      ? `bis ${new Date(item.until).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })} Uhr`
      : "bis zum Zurücknehmen";
    current.textContent = `„${item.text}“ – ${{ fullscreen: "Vollbild", bottom: "Laufband unten" }[item.style] || "Laufband oben"}, ${until}`;
  }
  document.querySelector("#announcement-clear").hidden = !item;
}

async function loadAnnouncement() {
  try { renderAnnouncement((await api("/api/announcement")).announcement); }
  catch (error) { notify(error.message, true); }
}

document.querySelector("#announcement-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    const result = await api("/api/announcement", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text: form.get("text"), style: form.get("style"),
        minutes: form.get("minutes") ? Number(form.get("minutes")) : null,
      }),
    });
    renderAnnouncement(result.announcement);
    notify("Sofortmeldung wird auf allen Displays angezeigt");
  } catch (error) { notify(error.message, true); }
});

document.querySelector("#announcement-clear").addEventListener("click", async () => {
  try {
    renderAnnouncement((await api("/api/announcement", { method: "DELETE" })).announcement);
    notify("Sofortmeldung zurückgenommen");
  } catch (error) { notify(error.message, true); }
});

// Abgelaufene Meldungen verschwinden auch in der Verwaltung von selbst.
window.setInterval(() => {
  if (!document.querySelector("#content-page").hidden && !document.querySelector("#admin-app").hidden &&
      !document.querySelector("#announcement-clear").hidden) loadAnnouncement();
}, 30000);

// Uhr, Datum und Countdown als Dauer-Einblendung.
async function loadOverlay() {
  try {
    const overlay = await api("/api/overlay");
    const fields = document.querySelector("#overlay-form").elements;
    fields.clock.checked = overlay.clock;
    fields.date.checked = overlay.date;
    fields.position.value = overlay.position;
    fields.countdown_label.value = overlay.countdown_label;
    fields.countdown_to.value = localDateTimeValue(overlay.countdown_to);
    previewOverlay();
  } catch (error) { notify(error.message, true); }
}

// Vorschau der noch nicht gespeicherten Eingaben, im selben Aussehen wie auf dem Player.
function previewOverlay() {
  const fields = document.querySelector("#overlay-form").elements;
  const box = document.querySelector("#overlay-preview");
  drawOverlay(box, {
    clock: fields.clock.checked, date: fields.date.checked, position: fields.position.value,
    countdown_to: fields.countdown_to.value, countdown_label: fields.countdown_label.value.trim(),
  }, new Date());
  const past = fields.countdown_to.value && new Date(fields.countdown_to.value) <= new Date();
  const note = document.querySelector("#overlay-preview-note");
  note.textContent = past ? "Der Countdown-Zeitpunkt ist vorbei, er wird nicht mehr angezeigt."
    : box.hidden ? "Es wird nichts eingeblendet." : "";
  note.hidden = !note.textContent;
}

document.querySelector("#overlay-form").addEventListener("input", previewOverlay);
document.querySelector("#overlay-preview-toggle").addEventListener("click", (event) => {
  const panel = document.querySelector("#overlay-preview-panel");
  panel.hidden = !panel.hidden;
  event.target.textContent = panel.hidden ? "Vorschau" : "Vorschau schließen";
  event.target.setAttribute("aria-expanded", String(!panel.hidden));
  previewOverlay();
});
window.setInterval(() => {
  if (!document.querySelector("#content-page").hidden) previewOverlay();
}, 1000);

document.querySelector("#overlay-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fields = event.target.elements;
  try {
    await api("/api/overlay", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        clock: fields.clock.checked, date: fields.date.checked, position: fields.position.value,
        countdown_label: fields.countdown_label.value.trim(),
        // Die Verwaltung kann in einer anderen Zeitzone laufen als der Server.
        countdown_to: fields.countdown_to.value ? new Date(fields.countdown_to.value).toISOString() : null,
      }),
    });
    notify("Einblendung gespeichert");
  } catch (error) { notify(error.message, true); }
});
