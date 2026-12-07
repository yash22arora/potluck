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
    cards: new Map(), // card id → { version, nodes, closed }
    stream: null,
    retryDelay: 1000,
  };

  app.querySelector(".group-name").textContent = me.group.name;
  app.querySelector(".tonight").textContent = `Tonight, ${niceDate(me.room_date)}`;
  showMode(me.swiggy);
  wireTopBar(state);
  wireDock(state);
  maybeHomeScreenHint();

  loadHistory(state).then(() => openStream(state));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && !state.stream) openStream(state);
  });
}

// Which Swiggy this room is talking to. Never let anyone wonder whether a tap
// spends money.
const MODE_NOTES = {
  fake: "Practice with a pretend Swiggy: made-up restaurants, nothing is ordered.",
  practice: "Practice mode: real Swiggy menus and prices. Nothing is ordered or charged.",
  live: "Live: Confirm places a real Swiggy order.",
};

function showMode(mode) {
  const note = app.querySelector(".mode-note");
  if (!note || !MODE_NOTES[mode]) return;
  note.textContent = MODE_NOTES[mode];
  note.dataset.mode = mode;
  note.hidden = false;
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
  trackCards(state, m, node);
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
  if (m.kind === "potluck" && m.payload && m.payload.card) return renderCard(state, m);
  if (m.kind === "answer") {
    return el("li", "vote-line answer-line", `${mine ? "You" : m.person.name}: ${m.body}`);
  }
  if (m.kind === "action") {
    const who = mine ? "You" : m.person ? m.person.name : "Someone";
    const words = mine ? VOTE_WORDS[m.action].replace(/^is /, "are ").replace(/^votes /, "vote ")
      : VOTE_WORDS[m.action];
    return el("li", "vote-line", `${who} ${words}`);
  }
  const placed = m.kind === "potluck" && m.payload && m.payload.placed;
  const practice = m.kind === "potluck" && m.payload && m.payload.practice;
  const item = el("li", "msg" + (mine ? " mine" : "") + (m.kind === "potluck" ? " potluck" : "")
    + (placed ? " placed" : "") + (practice ? " practice" : ""));
  const name = m.kind === "potluck" ? "Potluck" : m.person ? m.person.name : "";
  item.append(el("p", "who-said", name + (m.person && m.person.role !== "flatmate" ? " (guest)" : "")));
  item.append(el("p", "bubble", m.body || ""));
  return item;
}

// --- Potluck's cards -------------------------------------------------------
//
// A card is a question only a flatmate can answer: which address, confirm this
// order, have you paid. The server decides what's still open; this page just
// follows along: a newer version of a card retires the older one, and a
// message that "closes" a card retires it for good.

const rupees = (n) => (n === null || n === undefined ? "" : `₹${n}`);

function renderCard(state, m) {
  const card = m.payload.card;
  const item = el("li", "msg potluck card-msg");
  item.append(el("p", "who-said", "Potluck"));
  const box = el("section", `card card-${card.type}`);
  box.dataset.card = card.id;
  if (card.type === "proposal") buildProposal(state, box, card);
  else if (card.type === "address") buildAddress(state, box, card, m.body);
  else if (card.type === "payment") buildPayment(state, box, card, m.body);
  else box.append(el("p", "card-lead", m.body || ""));
  box.append(el("p", "card-state"));
  item.append(box);
  return item;
}

function buildProposal(state, box, card) {
  const head = el("header", "card-head");
  head.append(el("h3", "card-title", card.restaurant.name));
  const meta = [`For ${card.headcount}`, `to ${card.address}`];
  if (card.restaurant.eta) meta.push(`about ${card.restaurant.eta} min`);
  head.append(el("p", "card-meta", meta.join(", ")));
  box.append(head);

  const lines = el("ul", "lines");
  for (const item of card.items) {
    const li = el("li");
    li.append(el("span", "qty", `${item.quantity} ×`));
    const dish = el("span", "dish");
    const mark = el("i", `food-mark ${item.veg ? "veg" : "non-veg"}`);
    mark.setAttribute("aria-label", item.veg ? "veg" : "non-veg");
    dish.append(mark, document.createTextNode(item.name));
    li.append(dish, el("span", "amt", rupees(item.total)));
    lines.append(li);
  }
  box.append(lines);

  const bill = el("dl", "bill");
  const row = (label, value, cls) => {
    if (value === "" || value === null || value === undefined) return;
    const wrap = el("div", cls || "");
    wrap.append(el("dt", "", label), el("dd", "", value));
    bill.append(wrap);
  };
  row("Item total", rupees(card.bill.item_total));
  row("Delivery", card.bill.delivery === 0 ? "Free" : rupees(card.bill.delivery));
  row("Taxes and charges", rupees(card.bill.taxes));
  row("To pay", rupees(card.bill.to_pay), "total");
  box.append(bill);
  if (card.note) box.append(el("p", "card-meta", `Note for the restaurant: ${card.note}`));

  if (!state.me.can.confirm_order) {
    box.append(el("p", "card-note", "A flatmate confirms orders. Tell Potluck what to change."));
    return;
  }
  const actions = el("div", "card-actions");
  const pay = el("div", "pay");
  pay.setAttribute("role", "group");
  pay.setAttribute("aria-label", "Pay by");
  pay.append(el("span", "pay-label", "Pay by"));
  let chosen = null;
  const confirm = el("button", "primary", "Choose how to pay");
  confirm.disabled = true;
  for (const method of card.payments) {
    const button = el("button", "", method === "Cash" ? "Cash on delivery" : "UPI");
    button.type = "button";
    button.setAttribute("aria-pressed", "false");
    button.addEventListener("click", () => {
      chosen = method;
      for (const b of pay.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b === button));
      confirm.disabled = false;
      confirm.textContent = `Confirm order, ${rupees(card.bill.to_pay)}`;
    });
    pay.append(button);
  }
  const notThis = el("button", "quiet", "Not this");
  confirm.addEventListener("click", () =>
    answer(state, box, "confirm", { card: card.id, version: card.version, payment: chosen }));
  notThis.addEventListener("click", () =>
    answer(state, box, "not_this", { card: card.id, version: card.version }));
  actions.append(pay, confirm, notThis);
  box.append(actions);
}

// The top three, in Swiggy's order (nearest first when it had a location);
// the rest one tap away.
const TOP_ADDRESSES = 3;

function buildAddress(state, box, card, lead) {
  box.append(el("p", "card-lead", lead || "Where should food go?"));
  const canPick = state.me.can.change_address;
  const list = el("div", "options card-actions");
  const extra = [];
  card.options.forEach((option, index) => {
    const button = el("button", "option" + (option.id === card.suggested ? " suggested" : ""));
    button.type = "button";
    button.append(el("strong", "", option.tag));
    if (option.area) button.append(el("span", "", option.area));
    button.disabled = !canPick;
    button.addEventListener("click", () => answer(state, box, "address", {
      card: card.id, version: card.version, address_id: option.id, tag: option.tag,
    }));
    if (index >= TOP_ADDRESSES && option.id !== card.suggested) {
      button.hidden = true;
      extra.push(button);
    }
    list.append(button);
  });
  const tools = el("div", "option-tools");
  if (extra.length) {
    const more = el("button", "quiet", `More addresses (${extra.length})`);
    more.type = "button";
    more.addEventListener("click", () => {
      extra.forEach((b) => { b.hidden = false; });
      more.remove();
    });
    tools.append(more);
  }
  if (canPick && !card.near && locationPossible()) {
    const near = el("button", "quiet", "Nearest to me");
    near.type = "button";
    near.addEventListener("click", async () => {
      near.disabled = true;
      const location = await currentLocation({ ask: true });
      if (!location) {
        near.disabled = false;
        setStatus("Couldn't get your location. Check this site's location permission.");
        return;
      }
      answer(state, box, "locate", { card: card.id, version: card.version }, { location });
    });
    tools.append(near);
  }
  if (tools.childElementCount) list.append(tools);
  box.append(list);
  if (card.near) {
    const whose = card.near === state.me.person.name ? "you are" : `${card.near} is`;
    box.append(el("p", "card-meta", `In Swiggy's order for where ${whose}.`));
  }
  if (!canPick) {
    box.append(el("p", "card-note", "A flatmate picks where food goes."));
  }
}

// --- where am I (roughly) -----------------------------------------------
//
// Only ever used to let Swiggy rank saved addresses, and only sent when the
// person tapped "Nearest to me" or already allowed location for this site.
// Browsers only offer it on HTTPS or localhost.

function locationPossible() {
  return Boolean(navigator.geolocation) && window.isSecureContext;
}

async function currentLocation({ ask }) {
  if (!locationPossible()) return null;
  if (!ask) {
    try {
      const permission = await navigator.permissions.query({ name: "geolocation" });
      if (permission.state !== "granted") return null;
    } catch {
      return null;
    }
  }
  return new Promise((resolve) => {
    navigator.geolocation.getCurrentPosition(
      (pos) => resolve({ lat: pos.coords.latitude, lng: pos.coords.longitude }),
      () => resolve(null),
      { enableHighAccuracy: false, timeout: ask ? 15000 : 2500, maximumAge: 10 * 60 * 1000 },
    );
  });
}

function buildPayment(state, box, card, lead) {
  box.append(el("p", "card-lead", lead || "Pay in your UPI app."));
  box.append(el("p", "card-amount", rupees(card.amount)));
  if (!state.me.can.confirm_order) return;
  const actions = el("div", "card-actions");
  if (card.upi_url && card.upi_url.startsWith("upi://")) {
    const open = el("a", "button-link", "Open UPI app");
    open.href = card.upi_url;
    actions.append(open);
  }
  const paid = el("button", "primary", "I've paid");
  paid.addEventListener("click", () => answer(state, box, "paid", { card: card.id, version: card.version }));
  actions.append(paid);
  box.append(actions);
}

async function answer(state, box, action, payload, extra = {}) {
  box.classList.add("busy");
  for (const b of box.querySelectorAll("button")) b.disabled = true;
  await send(state, { kind: "answer", action, payload, ...extra });
  box.classList.remove("busy");
  if (!box.dataset.state) {
    for (const b of box.querySelectorAll("button")) b.disabled = false;
    const confirm = box.querySelector(".card-actions .primary");
    const unpicked = box.querySelector('.pay button[aria-pressed="true"]') === null;
    if (confirm && box.classList.contains("card-proposal") && unpicked) confirm.disabled = true;
  }
}

function trackCards(state, m, node) {
  const payload = m.payload || {};
  if (m.kind !== "potluck") return;
  if (payload.card) {
    const entry = state.cards.get(payload.card.id) || { version: 0, nodes: [], closed: false };
    if (payload.card.version > entry.version) {
      entry.nodes.forEach((n) => retire(n, "Changed: see the newer card below."));
      entry.version = payload.card.version;
    }
    entry.nodes.push(node);
    state.cards.set(payload.card.id, entry);
    if (entry.closed) retire(node, "");
  }
  for (const id of payload.closes || []) {
    const entry = state.cards.get(id) || { version: 0, nodes: [], closed: false };
    entry.closed = true;
    state.cards.set(id, entry);
    entry.nodes.forEach((n) => retire(n, ""));
  }
}

function retire(node, note) {
  const box = node.querySelector(".card");
  if (!box || box.dataset.state) return;
  box.dataset.state = note ? "changed" : "closed";
  for (const b of box.querySelectorAll("button")) b.disabled = true;
  const label = box.querySelector(".card-state");
  if (label && note) label.textContent = note;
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
  // A message can carry the sender's rough location when they've already let
  // this site have it (never asks here), so the first address card Swiggy
  // ranks is already ordered for where they are.
  if (payload.kind === "text" && !body.location) {
    const location = await currentLocation({ ask: false });
    if (location) body.location = location;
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
