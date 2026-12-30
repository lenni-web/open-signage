// Darstellung der Einblendung (Uhr, Datum, Countdown) für den Player und die Vorschau in der Verwaltung.

function countdownText(seconds) {
  const two = value => String(value).padStart(2, "0");
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  if (days) return `${days} ${days === 1 ? "Tag" : "Tagen"} ${hours} Std.`;
  return hours ? `${hours}:${two(minutes)}:${two(seconds % 60)}` : `${minutes}:${two(seconds % 60)}`;
}

function drawOverlay(box, config, now) {
  const remaining = Math.ceil((new Date(config.countdown_to || 0) - now) / 1000);
  const lines = {
    ".overlay-clock": config.clock ? now.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" }) : "",
    ".overlay-date": config.date
      ? now.toLocaleDateString("de-DE", { weekday: "long", day: "numeric", month: "long" }) : "",
    ".overlay-countdown": remaining > 0
      ? `${config.countdown_label || "Beginn"} in ${countdownText(remaining)}` : "",
  };
  for (const [selector, text] of Object.entries(lines)) {
    const element = box.querySelector(selector);
    element.textContent = text;
    element.hidden = !text;
  }
  box.hidden = !Object.values(lines).some(Boolean);
  box.className = `overlay overlay-${config.position || "top-right"}`;
}
