// Potluck's room. A static client of /api — nothing here is privileged.
//
// Three rules shape this file:
//   1. Every message gets a client id before it is sent, and a retry reuses
//      it, so a flaky connection never double-posts.
//   2. The server's database is the truth. The live stream is a fast path; on
//      every reconnect the client asks for everything after the last id it saw.
//   3. Nothing in localStorage is trusted to work: Safari's private mode and
//      Home Screen apps both have their own ideas about storage.

"use strict";

const app = document.getElementById("app");
const path = location.pathname.split("/").filter(Boolean);
const mode = path[0] === "g" ? "guest" : "room";
const code = path[1] || "";

const store = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch {} },
  drop(key) { try { localStorage.removeItem(key); } catch {} },
};

function randomId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

const deviceId = store.get("potluck.device") || (() => {
  const id = `dev-${randomId()}`;
  store.set("potluck.device", id);
  return id;
})();

const tokenKey = (groupId) => `potluck.token.${groupId}`;

// --- talking to the server -----------------------------------------------

class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function api(method, url, { body, token } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(url, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await response.json(); } catch {}
  if (!response.ok) {
    const err = (data && data.error) || {};
    throw new ApiError(response.status, err.code || "http_" + response.status,
      err.message || "Something went wrong. Try again.");
  }
  return data;
}

function show(templateId) {
  const node = document.getElementById(templateId).content.cloneNode(true);
  app.replaceChildren(node);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function niceDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, {
    weekday: "long", day: "numeric", month: "short",
  });
}

// --- boot ----------------------------------------------------------------

async function boot() {
  try {
    if (mode === "room") {
      const info = await api("GET", `/api/rooms/${code}`);
      const token = store.get(tokenKey(info.group.id));
      if (token && await tryEnter(token, info.group.id)) return;
      renderPicker(info);
    } else {
      const info = await api("GET", `/api/guest/${code}`);
      const token = store.get(tokenKey(info.group.id));
      if (token && await tryEnter(token, info.group.id)) return;
      if (!info.open) {
        show("tpl-closed");
        app.querySelector(".join-group").textContent = info.group.name;
        return;
      }
      renderGuestForm(info);
    }
  } catch (err) {
    app.replaceChildren(el("p", "loading",
      err.status === 404 ? "This link doesn't lead to a room. Check you copied all of it." : err.message));
  }
}

async function tryEnter(token, groupId) {
  try {
    const me = await api("GET", "/api/me", { token });
    enterRoom(token, me);
    return true;
  } catch (err) {
    if (err.status === 401) { store.drop(tokenKey(groupId)); return false; }
    throw err;
  }
}

// --- joining -------------------------------------------------------------

function renderPicker(info) {
  show("tpl-join");
  app.querySelector(".join-group").textContent = info.group.name;
  const list = app.querySelector(".names");
  const error = app.querySelector(".error");
  const pinForm = app.querySelector(".pin-form");
  let pending = null;

  async function join(person, pin) {
    error.hidden = true;
    try {
      const joined = await api("POST", `/api/rooms/${code}/join`,
        { body: { person_id: person.id, device_id: deviceId, pin: pin || undefined } });
      store.set(tokenKey(joined.group.id), joined.token);
      const me = await api("GET", "/api/me", { token: joined.token });
      enterRoom(joined.token, me);
    } catch (err) {
      if (err.code === "pin_required") {
        pending = person;
        pinForm.hidden = false;
        pinForm.querySelector(".pin-name").textContent = person.name;
        pinForm.querySelector("input").focus();
        return;
      }
      error.textContent = err.message;
      error.hidden = false;
    }
  }

  for (const person of info.people) {
    const item = el("li");
    const button = el("button", "", person.name);
    button.type = "button";
    button.dataset.claimed = String(person.claimed);
    if (person.role !== "flatmate") button.append(el("small", "", "guest"));
    else if (person.claimed) button.append(el("small", "", person.has_pin ? "has a PIN" : "on a phone"));
    button.addEventListener("click", () => join(person));
    item.append(button);
    list.append(item);
  }

  pinForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (pending) join(pending, pinForm.querySelector("input").value.trim());
  });
}

function renderGuestForm(info) {
  show("tpl-guest");
  app.querySelector(".join-group").textContent = info.group.name;
  const form = app.querySelector(".guest-form");
  const error = app.querySelector(".error");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.hidden = true;
    try {
      const joined = await api("POST", `/api/guest/${code}/join`, { body: {
        name: form.querySelector("#guest-name").value,
        device_id: deviceId,
        remember: form.querySelector("#guest-remember").checked,
      } });
      store.set(tokenKey(joined.group.id), joined.token);
      const me = await api("GET", "/api/me", { token: joined.token });
      enterRoom(joined.token, me);
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    }
  });
}

// --- the room ------------------------------------------------------------

const VOTE_WORDS = {
  in: "is in",
  skip: "is skipping tonight",
  cook: "votes to cook",
  order: "votes to order in",
  out: "votes to go out",
};

function enterRoom(token, me) {
  show("tpl-room");
  if (me.group.invite_code) installManifest(me.group.invite_code);
  registerServiceWorker();

  const state = {
    token,
    me,
    lastId: 0,
    seen: new Map(), // server id → message
    pendingByClientId: new Map(), // client id → <li>
    stream: null,
    retryDelay: 1000,
  };

  app.querySelector(".group-name").textContent = me.group.name;
  app.querySelector(".tonight").textContent = `Tonight, ${niceDate(me.room_date)}`;
  wireTopBar(state);
  wireDock(state);
  maybeHomeScreenHint();

  loadHistory(state).then(() => openStream(state));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && !state.stream) openStream(state);
  });
}

async function loadHistory(state) {
  state.loadingHistory = true;
  try {
    const { messages } = await api("GET", `/api/room/messages?after=${state.lastId}`,
      { token: state.token });
    messages.forEach((m) => addMessage(state, m));
  } catch (err) {
    handleAuthError(err, state);
  }
  state.loadingHistory = false;
  renderEmpty(state);
  renderTally(state);
}

async function openStream(state) {
  if (state.stream) state.stream.close();
  setStatus("Connecting…");
  let ticket;
  try {
    ({ ticket } = await api("POST", "/api/room/stream-ticket", { token: state.token }));
  } catch (err) {
    if (handleAuthError(err, state)) return;
    return scheduleReconnect(state);
  }
  const source = new EventSource(`/api/room/stream?ticket=${encodeURIComponent(ticket)}&after=${state.lastId}`);
  state.stream = source;

  source.addEventListener("ready", () => {
    state.retryDelay = 1000;
    setStatus("");
  });
  source.addEventListener("message", (event) => {
    addMessage(state, JSON.parse(event.data));
    renderEmpty(state);
    renderTally(state);
  });
  source.addEventListener("rollover", () => location.reload());
  source.onerror = () => {
    // Manage reconnects ourselves: the ticket in the URL is short-lived, so
    // the browser's automatic retry would keep using a dead one.
    source.close();
    state.stream = null;
    scheduleReconnect(state);
  };
}

function scheduleReconnect(state) {
  setStatus("Offline — reconnecting");
  const delay = state.retryDelay;
  state.retryDelay = Math.min(state.retryDelay * 2, 30000);
  setTimeout(() => {
    if (!state.stream && document.visibilityState === "visible") openStream(state);
  }, delay);
}

function handleAuthError(err, state) {
  if (err.status !== 401) return false;
  store.drop(tokenKey(state.me.group.id));
  setStatus("Your pass for this room has ended. Reloading…");
  setTimeout(() => location.reload(), 1500);
  return true;
}

function setStatus(text) {
  const node = app.querySelector(".status");
  if (node) node.textContent = text;
}

// --- messages ------------------------------------------------------------

function addMessage(state, m) {
  if (state.seen.has(m.id)) return;
  state.seen.set(m.id, m);
  state.lastId = Math.max(state.lastId, m.id);

  const node = renderMessage(state, m);
  const pending = m.client_msg_id && state.pendingByClientId.get(m.client_msg_id);
  if (pending) {
    pending.replaceWith(node);
    state.pendingByClientId.delete(m.client_msg_id);
  } else {
    const feed = app.querySelector(".feed");
    const nearBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 120;
    feed.append(node);
    // Live messages follow the conversation; the history load leaves the
    // plate in view, since it is the summary of everything below it.
    if (nearBottom && !state.loadingHistory) window.scrollTo(0, document.body.scrollHeight);
  }
}

function renderMessage(state, m) {
  const mine = m.person && m.person.id === state.me.person.id;
  if (m.kind === "action") {
    const who = mine ? "You" : m.person ? m.person.name : "Someone";
    const words = mine ? VOTE_WORDS[m.action].replace(/^is /, "are ").replace(/^votes /, "vote ")
      : VOTE_WORDS[m.action];
    return el("li", "vote-line", `${who} ${words}`);
  }
  const item = el("li", "msg" + (mine ? " mine" : "") + (m.kind === "potluck" ? " potluck" : ""));
  const name = m.kind === "potluck" ? "Potluck" : m.person ? m.person.name : "";
  item.append(el("p", "who-said", name + (m.person && m.person.role !== "flatmate" ? " (guest)" : "")));
  item.append(el("p", "bubble", m.body || ""));
  return item;
}

function renderEmpty(state) {
  const feed = app.querySelector(".feed");
  const empty = feed.querySelector(".empty");
  if (state.seen.size === 0 && state.pendingByClientId.size === 0 && !empty) {
    feed.append(el("li", "empty", "Nothing yet tonight. Say if you're in."));
  } else if ((state.seen.size || state.pendingByClientId.size) && empty) {
    empty.remove();
  }
}

// Tonight's tally: each person's latest in/skip, and their latest vote.
// Skipping clears your vote; tapping "in" again means voting afresh. The
// server enforces the same rule, so this only mirrors it.
function renderTally(state) {
  const presence = new Map();
  const vote = new Map();
  const names = new Map();
  for (const m of [...state.seen.values()].sort((a, b) => a.id - b.id)) {
    if (m.kind !== "action" || !m.person) continue;
    names.set(m.person.id, m.person.name);
    if (m.action === "in" || m.action === "skip") {
      presence.set(m.person.id, m.action);
      if (m.action === "skip") vote.delete(m.person.id);
    } else if (presence.get(m.person.id) !== "skip") {
      vote.set(m.person.id, m.action);
      if (!presence.has(m.person.id)) presence.set(m.person.id, "in");
    }
  }
  const inIds = [...presence].filter(([, p]) => p === "in").map(([id]) => id);
  const skipIds = [...presence].filter(([, p]) => p === "skip").map(([id]) => id);
  const counts = { cook: 0, order: 0, out: 0 };
  for (const id of inIds) if (vote.has(id)) counts[vote.get(id)] += 1;

  app.querySelector(".in-count").textContent = String(inIds.length);
  const top = Math.max(...Object.values(counts));
  for (const [key, count] of Object.entries(counts)) {
    const katori = app.querySelector(`.katori[data-vote="${key}"]`);
    katori.querySelector("b").textContent = String(count);
    katori.classList.toggle("full", count > 0);
    katori.classList.toggle("lead", count > 0 && count === top &&
      Object.values(counts).filter((c) => c === top).length === 1);
  }

  const parts = [];
  if (inIds.length) parts.push(`In: ${inIds.map((id) => names.get(id)).join(", ")}`);
  if (skipIds.length) parts.push(`Skipping: ${skipIds.map((id) => names.get(id)).join(", ")}`);
  app.querySelector(".who").textContent = parts.join(" — ");

  const mine = state.me.person.id;
  const skipping = presence.get(mine) === "skip";
  for (const button of app.querySelectorAll(".votes button")) {
    const action = button.dataset.action;
    const isPresence = action === "in" || action === "skip";
    const pressed = isPresence ? presence.get(mine) === action : vote.get(mine) === action;
    button.setAttribute("aria-pressed", String(Boolean(pressed)));
    if (!isPresence) button.disabled = skipping;
  }
  app.querySelector(".skip-note").hidden = !skipping;
}

async function send(state, payload, optimistic) {
  const clientMsgId = randomId();
  const body = { client_msg_id: clientMsgId, ...payload };
  if (optimistic) {
    const node = optimistic();
    node.classList.add("pending");
    state.pendingByClientId.set(clientMsgId, node);
    app.querySelector(".feed").append(node);
    window.scrollTo(0, document.body.scrollHeight);
    renderEmpty(state);
  }
  // Same client id on every attempt: the server stores it once however many
  // of these get through.
  for (let attempt = 0; attempt < 4; attempt += 1) {
    try {
      const { message } = await api("POST", "/api/room/messages", { body, token: state.token });
      addMessage(state, message);
      renderTally(state);
      return true;
    } catch (err) {
      if (handleAuthError(err, state)) return false;
      if (err.status && err.status < 500) {
        setStatus(err.message);
        const node = state.pendingByClientId.get(clientMsgId);
        if (node) { node.remove(); state.pendingByClientId.delete(clientMsgId); }
        return false;
      }
      await new Promise((r) => setTimeout(r, 600 * 2 ** attempt));
    }
  }
  const node = state.pendingByClientId.get(clientMsgId);
  if (node) node.classList.replace("pending", "failed");
  setStatus("Couldn't send. Check your connection and try again.");
  return false;
}

// --- the dock and top bar ------------------------------------------------

function wireDock(state) {
  for (const button of app.querySelectorAll(".votes button")) {
    button.addEventListener("click", () => send(state, { kind: "action", action: button.dataset.action }));
  }
  const form = app.querySelector(".composer");
  const input = form.querySelector("input");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    send(state, { kind: "text", body: text }, () => {
      const item = el("li", "msg mine");
      item.append(el("p", "who-said", ""), el("p", "bubble", text));
      return item;
    });
  });
}

function wireTopBar(state) {
  const { me } = state;
  const menu = app.querySelector(".menu");
  const menuButton = app.querySelector(".menu-btn");
  const share = app.querySelector(".share");

  if (me.group.invite_code) {
    share.hidden = false;
    share.addEventListener("click", () => shareLink(
      `${location.origin}/r/${me.group.invite_code}`,
      `Dinner tonight? Tap in on Potluck:`,
    ));
  }
  if (me.can.invite_guests) menu.querySelector('[data-cmd="guest"]').hidden = false;
  if (me.can.reset_device) menu.querySelector('[data-cmd="reset"]').hidden = false;

  menuButton.addEventListener("click", () => {
    menu.hidden = !menu.hidden;
    menuButton.setAttribute("aria-expanded", String(!menu.hidden));
  });

  menu.addEventListener("click", async (event) => {
    const cmd = event.target.dataset && event.target.dataset.cmd;
    if (!cmd) return;
    menu.hidden = true;
    menuButton.setAttribute("aria-expanded", "false");
    try {
      if (cmd === "guest") {
        const link = await api("POST", "/api/room/guest-links", { token: state.token });
        await shareLink(link.url, "Come over for dinner tonight — join here:");
      } else if (cmd === "pin") {
        const pin = prompt("Choose a 4 to 8 digit PIN. You'll need it to use your name on another phone.");
        if (pin === null) return;
        await api("POST", "/api/me/pin", { body: { pin: pin.trim() }, token: state.token });
        setStatus("PIN set.");
      } else if (cmd === "reset") {
        const info = await api("GET", `/api/rooms/${me.group.invite_code}`);
        const claimed = info.people.filter((p) => p.claimed && p.id !== me.person.id);
        if (!claimed.length) return setStatus("Nobody else's name is in use on a phone.");
        const name = prompt(`Whose name should be freed up?\n${claimed.map((p) => p.name).join(", ")}`);
        const target = claimed.find((p) => p.name.toLowerCase() === (name || "").trim().toLowerCase());
        if (!target) return;
        await api("POST", `/api/people/${target.id}/reset`, { token: state.token });
        setStatus(`${target.name} can now pick their name on any phone.`);
      }
    } catch (err) {
      setStatus(err.message);
    }
  });
}

async function shareLink(url, text) {
  // The share sheet where there is one (phones), WhatsApp's link otherwise.
  if (navigator.share) {
    try { await navigator.share({ text: `${text} ${url}` }); return; } catch (err) {
      if (err && err.name === "AbortError") return;
    }
  }
  window.open(`https://wa.me/?text=${encodeURIComponent(`${text} ${url}`)}`, "_blank", "noopener");
}

// --- home screen ---------------------------------------------------------

function installManifest(inviteCode) {
  if (document.querySelector('link[rel="manifest"]')) return;
  const link = document.createElement("link");
  link.rel = "manifest";
  link.href = `/r/${inviteCode}/manifest.webmanifest`;
  document.head.append(link);
}

function registerServiceWorker() {
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

function maybeHomeScreenHint() {
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  const iphone = /iPhone|iPad/.test(navigator.userAgent);
  if (standalone || !iphone || store.get("potluck.hint.homescreen")) return;
  const hint = app.querySelector(".hint");
  hint.textContent = "To get tonight's reminder on this iPhone, tap Share, then Add to Home Screen. " +
    "You'll pick your name once more there.";
  hint.hidden = false;
  hint.addEventListener("click", () => {
    hint.hidden = true;
    store.set("potluck.hint.homescreen", "1");
  });
}

boot();
