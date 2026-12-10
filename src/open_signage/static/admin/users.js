// Benutzer und Rollen (Einstellungen → Benutzer und Rollen, nur Administratoren).

// Rollen mit Bezeichnung, wie sie der Server liefert (aufsteigend nach Rechten).
let roleLabels = {};

function roleOptions(selected) {
  return Object.entries(roleLabels).map(([value, text]) => new Option(text, value, value === selected, value === selected));
}

async function changeUser(user, change, success) {
  try {
    await api(`/api/users/${user.id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(change),
    });
    notify(success);
  } catch (error) { notify(error.message, true, 6000); }
  await loadUsers();
}

function userRow(user) {
  const row = document.createElement("article");
  const label = document.createElement("span");
  const name = document.createElement("strong"); name.textContent = user.name;
  const meta = document.createElement("small");
  const own = currentSession.user && currentSession.user.id === user.id;
  meta.textContent = [
    own ? "du" : "",
    user.disabled ? "gesperrt" : "",
    user.must_change_password ? "Initialpasswort" : "",
    user.last_login ? `zuletzt ${new Date(user.last_login).toLocaleString("de-DE")}` : "noch nie angemeldet",
  ].filter(Boolean).join(" · ");
  label.append(name, document.createElement("br"), meta);

  const actions = document.createElement("div"); actions.className = "form-actions";
  const role = document.createElement("select");
  role.setAttribute("aria-label", `Rolle von ${user.name}`);
  role.append(...roleOptions(user.role));
  role.addEventListener("change", () => changeUser(user, { role: role.value }, "Rolle geändert"));

  const password = document.createElement("button"); password.className = "secondary"; password.type = "button";
  password.textContent = "Passwort setzen";
  password.addEventListener("click", () => {
    const value = window.prompt(`Neues Passwort für ${user.name} (mindestens 8 Zeichen):`);
    if (value) changeUser(user, { password: value }, "Passwort gesetzt, andere Sitzungen beendet");
  });

  const lock = document.createElement("button"); lock.className = "secondary"; lock.type = "button";
  lock.textContent = user.disabled ? "Entsperren" : "Sperren"; lock.disabled = own;
  lock.addEventListener("click", () => changeUser(user, { disabled: !user.disabled },
    user.disabled ? "Benutzer entsperrt" : "Benutzer gesperrt"));

  const remove = document.createElement("button"); remove.className = "danger"; remove.type = "button";
  remove.textContent = "Löschen"; remove.disabled = own;
  remove.addEventListener("click", async () => {
    if (!window.confirm(`Benutzer ${user.name} wirklich löschen?`)) return;
    try {
      await api(`/api/users/${user.id}`, { method: "DELETE" });
      notify("Benutzer gelöscht");
    } catch (error) { notify(error.message, true, 6000); }
    await loadUsers();
  });

  actions.append(role, password, lock, remove);
  row.append(label, actions);
  return row;
}

async function loadUsers() {
  try {
    const result = await api("/api/users");
    roleLabels = result.roles;
    document.querySelector("#user-create-form").elements.role.replaceChildren(...roleOptions("editor"));
    document.querySelector("#user-list").replaceChildren(...result.users.map(userRow));
  } catch (error) { notify(error.message, true); }
}

document.querySelector("#user-create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    await api("/api/users", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: form.get("name"), role: form.get("role"), password: form.get("password") }),
    });
    event.target.reset();
    notify("Benutzer angelegt");
    await loadUsers();
  } catch (error) { notify(error.message, true, 6000); }
});
