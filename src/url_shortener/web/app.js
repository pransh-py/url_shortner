const el = (id) => document.getElementById(id);
const API = "/api/v1";
const LIST = API + "/links";
const DETAIL = /^\/links\/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const RETURN_KEY = "url-shortener:return-path";
const MAX_RETRY_AGE = 24 * 60 * 60 * 1000;
const CACHE_NOTICE = "Changes can take about a minute to reach cached redirects.";
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const timeZone = dateFormat.resolvedOptions().timeZone;
const lifecycleButtons = ["save-expiry", "clear-expiry", "toggle-link", "delete-link"];

let session = null;
let features = { public_creation_enabled: false, github_sign_in_enabled: false };
let authEpoch = 0;
let authRequests = new AbortController();
let listRequest = 0;
let nextCursor = null;
let detail = null;
let statsRequest = null;
let changing = false;
let createDraft = null;

class ApiError extends Error {
  constructor(status, code, fields = [], retryAfter = 0) {
    super(code);
    this.status = status;
    this.code = code;
    this.fields = Array.isArray(fields) ? fields : [];
    this.retryAfter = retryAfter;
  }
}

async function api(path, options = {}) {
  const epoch = authEpoch;
  try {
    const response = await fetch(path, {
      cache: "no-store", credentials: "same-origin", mode: "same-origin", redirect: "error",
      ...options,
      signal: AbortSignal.any([authRequests.signal, AbortSignal.timeout(8000),
        ...(options.signal ? [options.signal] : [])]),
    });
    const data = response.headers.get("content-type")?.includes("json") ? await response.json() : null;
    if (epoch !== authEpoch) throw new DOMException("Session changed", "AbortError");
    if (!response.ok) {
      throw new ApiError(
        response.status, data?.code, data?.errors, Number(response.headers.get("retry-after")) || 0,
      );
    }
    if (response.status !== 204 && data === null) throw new ApiError(0, "unexpected_response");
    return { data, etag: response.headers.get("etag") };
  } catch (error) {
    if (epoch !== authEpoch) throw new DOMException("Session changed", "AbortError");
    if (error instanceof ApiError) throw error;
    throw new ApiError(0, "network_error");
  }
}

async function mutate(path, method, { body, headers = {} } = {}) {
  const owner = session.user.id;
  const options = {
    method,
    body,
    headers: {
      ...headers,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      "X-CSRF-Token": session.csrf_token,
    },
  };
  try {
    return await api(path, options);
  } catch (error) {
    if (error.code !== "csrf_rejected") throw error;
    const { data } = await api(API + "/session");
    if (data.user?.id !== owner) throw new ApiError(401, "authentication_required");
    session = data;
    options.headers["X-CSRF-Token"] = data.csrf_token;
    return api(path, options);
  }
}

function showError(id, message = "") {
  el(id).textContent = message;
  el(id).hidden = !message;
}

function showSessionError(message = "", retry = false) {
  el("session-error-text").textContent = message;
  el("session-error").hidden = !message;
  el("session-retry").hidden = !retry;
}

function clearField(input, error) {
  el(input).removeAttribute("aria-invalid");
  showError(error);
}

function clearResult() {
  el("create-result").hidden = true;
  el("create-form").hidden = false;
  el("result-url").value = "";
  el("open-result").removeAttribute("href");
}

function clearDetail() {
  statsRequest?.abort();
  statsRequest = null;
  el("stats-result").hidden = true;
  el("stats-days").replaceChildren();
  el("stats-total").textContent = "";
  el("stats-freshness").textContent = "";
  el("stats-status").textContent = "";
  showError("stats-error");
  el("stats-retry").hidden = true;
  detail = null;
  el("detail-content").hidden = true;
  el("detail-state").hidden = true;
  el("detail-state").textContent = "";
  el("detail-url").value = "";
  el("open-detail").removeAttribute("href");
  el("expiry-form").reset();
  for (const id of ["detail-destination", "detail-created", "detail-expiration"]) el(id).textContent = "";
  clearField("detail-expiry", "detail-expiry-error");
  if (el("delete-dialog").open) el("delete-dialog").close();
}

function clearPrivateState() {
  authEpoch += 1;
  authRequests.abort();
  authRequests = new AbortController();
  session = null;
  createDraft = null;
  nextCursor = null;
  listRequest += 1;
  el("account").hidden = true;
  el("public-sign-in").hidden = true;
  el("account-name").textContent = "";
  el("sign-out").disabled = false;
  el("dashboard-view").hidden = true;
  el("detail-view").hidden = true;
  el("link-list").replaceChildren();
  el("next-links").hidden = true;
  el("state-filter").value = "";
  el("create-form").reset();
  el("destination").readOnly = false;
  el("create-expiry").readOnly = false;
  el("create-link").disabled = false;
  el("create-action").textContent = "Shorten link";
  changing = false;
  for (const id of ["create-status", "list-status", "detail-status"]) el(id).textContent = "";
  for (const id of ["create-error", "list-error", "detail-error"]) showError(id);
  clearField("destination", "destination-error");
  clearField("create-expiry", "create-expiry-error");
  clearResult();
  clearDetail();
  updateLifecycleControls();
}

function takeReturnPath() {
  try {
    const path = sessionStorage.getItem(RETURN_KEY);
    sessionStorage.removeItem(RETURN_KEY);
    return path === "/" || (path && DETAIL.test(path)) ? path : null;
  } catch {
    return null;
  }
}

function showSignIn(message = "", focus = false) {
  clearPrivateState();
  if (message) takeReturnPath();
  el("session-status").hidden = true;
  const publicHome = features.public_creation_enabled && location.pathname === "/";
  el("sign-in-view").hidden = publicHome;
  el("sign-in").hidden = !features.github_sign_in_enabled;
  el("public-sign-in").hidden = !(publicHome && features.github_sign_in_enabled);
  el("public-home").hidden = !features.public_creation_enabled;
  el("dashboard-view").hidden = !publicHome;
  el("dashboard-view").classList.toggle("public-view", publicHome);
  el("my-links-panel").hidden = true;
  el("public-intro").hidden = !publicHome;
  el("public-note").hidden = !publicHome;
  el("sign-in-intro").textContent = features.github_sign_in_enabled
    ? "Sign in to see your links and change their settings."
    : "Link management requires an account. Sign-in is currently unavailable.";
  showSessionError(message);
  if (focus) el(publicHome ? "dashboard-heading" : "sign-in-heading").focus();
}

function handleAuthFailure(error) {
  if (error.name === "AbortError") return true;
  if (error.code === "account_suspended") {
    showSignIn("This account is suspended. Contact an administrator for access.", true);
    return true;
  }
  if (error.status === 401) {
    showSignIn("Your session ended. Sign in again and check My links before retrying a recent creation.", true);
    return true;
  }
  return false;
}

function errorMessage(error) {
  const messages = {
    csrf_rejected: "The security check failed. Reload the page and try again.",
    origin_rejected: "Open the dashboard on its configured app address, then try again.",
    forbidden: "Your account does not have permission for this action.",
    access_denied: "This GitHub account is not allowed to sign in.",
    transition_not_allowed: "The link no longer allows that change. Its details have been refreshed.",
    invalid_cursor: "This page has expired. Refresh My links to start again.",
    idempotency_in_progress: "The first request is still running. Retry the same request in a moment.",
    idempotency_key_reused: "This request no longer matches its original submission. Check My links before starting again.",
  };
  if (Object.hasOwn(messages, error.code)) return messages[error.code];
  if (error.status === 429) {
    return error.retryAfter > 0
      ? `You’ve reached a limit. Try again in ${error.retryAfter} seconds.`
      : "You’ve reached a limit. Try again later.";
  }
  if (error.status === 503 || error.status === 0) return "The service is temporarily unavailable. Try again.";
  return "The request could not be completed. Try again.";
}

function showFields(error, fields) {
  let first = null;
  for (const field of error.fields ?? []) {
    if (!Object.hasOwn(fields, field.field)) continue;
    const [input, message] = fields[field.field];
    el(input).setAttribute("aria-invalid", "true");
    showError(message, field.message);
    first ??= input;
  }
  if (first === "create-expiry") expandExpiry(true);
  if (first) el(first).focus();
  return Boolean(first);
}

function localInputValue(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 19);
}

function renderState(node, link) {
  const { state } = link;
  node.dataset.state = state === "active" && link.is_expired ? "expired" : state;
  node.textContent = state.charAt(0).toUpperCase() + state.slice(1) + (link.is_expired ? " · expired" : "");
}

function parseExpiry(value, input, error) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime()) || date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) {
    showError(error, "Choose a valid date and time.");
    el(input).setAttribute("aria-invalid", "true");
    el(input).focus();
    return null;
  }
  return date.toISOString();
}

function renderShortUrl(scope, url) {
  const short = new URL(url);
  if (short.protocol !== "https:" && short.protocol !== "http:") throw new ApiError(0, "unexpected_response");
  el(scope + "-url").value = short.href;
  el("open-" + scope).href = short.href;
}

async function copyUrl(scope, status) {
  const field = el(scope + "-url");
  const epoch = authEpoch;
  try {
    await navigator.clipboard.writeText(field.value);
    if (epoch === authEpoch) el(status).textContent = "Link copied.";
  } catch {
    if (epoch !== authEpoch) return;
    field.focus();
    field.select();
    el(status).textContent = "The link is selected. Copy it from the text field.";
  }
}

function linkRow(link) {
  const row = document.createElement("li");
  row.className = "link-row";
  const linkDetails = document.createElement("a");
  linkDetails.className = "code";
  linkDetails.href = "/links/" + encodeURIComponent(link.id);
  linkDetails.textContent = link.short_url;
  const state = document.createElement("span");
  state.className = "state";
  renderState(state, link);
  const destination = document.createElement("details");
  destination.className = "url-disclosure";
  const summary = document.createElement("summary");
  const preview = document.createElement("span");
  preview.textContent = link.url;
  summary.append(preview);
  const fullUrl = document.createElement("p");
  fullUrl.textContent = link.url;
  destination.append(summary, fullUrl);
  const date = document.createElement("time");
  date.className = "row-date";
  date.dateTime = link.created_at;
  date.textContent = dateFormat.format(new Date(link.created_at));
  row.append(linkDetails, state, destination, date);
  return row;
}

async function loadLinks(cursor = null, focus = false) {
  const number = ++listRequest;
  const filter = el("state-filter").value;
  const query = new URLSearchParams();
  if (filter) query.set("state", filter);
  if (cursor) query.set("cursor", cursor);
  el("refresh-links").disabled = true;
  el("next-links").disabled = true;
  el("list-status").textContent = "Loading links…";
  showError("list-error");
  try {
    const { data } = await api(LIST + (query.size ? "?" + query : ""));
    if (number !== listRequest) return;
    el("link-list").replaceChildren(...data.items.map(linkRow));
    nextCursor = data.next_cursor;
    el("next-links").hidden = !nextCursor;
    el("list-status").textContent = data.items.length
      ? `Showing ${data.items.length} ${data.items.length === 1 ? "link" : "links"}.`
      : "No links to show.";
    if (focus) el("links-heading").focus();
  } catch (error) {
    if (number !== listRequest || handleAuthFailure(error)) return;
    el("list-status").textContent = "";
    showError("list-error", errorMessage(error));
  } finally {
    if (number === listRequest) {
      el("refresh-links").disabled = false;
      el("next-links").disabled = false;
    }
  }
}

function updateLifecycleControls() {
  for (const id of lifecycleButtons) el(id).disabled = changing;
  el("clear-expiry").disabled = changing || !detail?.link.expires_at;
}

function renderDetail(link, etag) {
  if (!/^"\d+"$/.test(etag ?? "")) throw new ApiError(0, "unexpected_response");
  renderShortUrl("detail", link.short_url);
  detail = { link, etag };
  renderState(el("detail-state"), link);
  el("detail-state").hidden = false;
  el("detail-content").hidden = false;
  el("detail-destination").textContent = link.url;
  el("detail-created").textContent = dateFormat.format(new Date(link.created_at));
  el("detail-expiration").textContent = link.expires_at
    ? dateFormat.format(new Date(link.expires_at)) : "No expiry";
  el("detail-expiry").value = localInputValue(link.expires_at);
  el("detail-controls").hidden = link.state === "blocked";
  el("blocked-note").hidden = link.state !== "blocked";
  el("toggle-link").textContent = link.state === "active" ? "Disable link" : "Reactivate link";
  updateLifecycleControls();
  void loadStats();
}

async function loadStats() {
  statsRequest?.abort();
  const controller = new AbortController();
  statsRequest = controller;
  const id = detail?.link.id;
  if (!id) return;
  el("stats-result").hidden = true;
  el("stats-days").replaceChildren();
  el("stats-status").textContent = "Loading recorded redirects…";
  showError("stats-error");
  el("stats-retry").hidden = true;
  const end = new Date();
  end.setUTCHours(0, 0, 0, 0);
  end.setUTCDate(end.getUTCDate() + 1);
  const start = new Date(end);
  start.setUTCDate(start.getUTCDate() - Number(el("stats-range").value));
  const query = new URLSearchParams({ from: start.toISOString().slice(0, 10), to: end.toISOString().slice(0, 10) });
  try {
    const { data } = await api(`${LIST}/${id}/stats?${query}`, { signal: controller.signal });
    if (controller.signal.aborted || detail?.link.id !== id) return;
    let total = 0;
    for (const day of data.daily) {
      const row = document.createElement("tr");
      const label = document.createElement("th");
      label.scope = "row";
      label.textContent = day.day;
      const count = document.createElement("td");
      count.textContent = String(day.count);
      row.append(label, count);
      el("stats-days").append(row);
      total += day.count;
    }
    el("stats-total").textContent = `${total.toLocaleString()} recorded redirects in this range`;
    el("stats-freshness").textContent = `Response at ${data.as_of} (UTC). Latest recorded occurrence in this range: ${data.updated_through ?? "none"}. This is not a completeness watermark.`;
    el("stats-result").hidden = false;
    el("stats-status").textContent = total ? "Statistics loaded." : "No recorded redirects in this range yet.";
  } catch (error) {
    if (controller.signal.aborted || detail?.link.id !== id || handleAuthFailure(error)) return;
    el("stats-status").textContent = "";
    showError("stats-error", error.status === 404 ? "Statistics for this link are unavailable." : "Statistics are temporarily unavailable. Your link settings still work.");
    el("stats-retry").hidden = error.status === 404;
  }
}

async function loadDetail() {
  el("detail-retry").hidden = true;
  el("detail-status").textContent = "Loading link…";
  showError("detail-error");
  try {
    const { data, etag } = await api(API + location.pathname);
    if (data.state === "deleted") throw new ApiError(404, "not_found");
    renderDetail(data, etag);
    el("detail-status").textContent = "";
    return true;
  } catch (error) {
    if (handleAuthFailure(error)) return false;
    clearDetail();
    el("detail-status").textContent = "";
    showError("detail-error", error.status === 404 ? "This link is unavailable." : errorMessage(error));
    el("detail-retry").hidden = error.status === 404;
    return false;
  }
}

async function changeDetail(method, patch) {
  if (!detail || changing) return;
  const epoch = authEpoch;
  const { etag } = detail;
  changing = true;
  updateLifecycleControls();
  showError("detail-error");
  clearField("detail-expiry", "detail-expiry-error");
  el("detail-status").textContent = "Saving change…";
  try {
    const result = await mutate(API + location.pathname, method, {
      headers: { "If-Match": etag },
      body: patch === undefined ? undefined : JSON.stringify(patch),
    });
    if (method === "DELETE") {
      clearDetail();
      el("detail-status").textContent = "Link deleted. " + CACHE_NOTICE;
      el("detail-heading").focus();
    } else {
      renderDetail(result.data, result.etag);
      el("detail-status").textContent = "Change saved. " + CACHE_NOTICE;
    }
  } catch (error) {
    if (handleAuthFailure(error)) return;
    el("detail-status").textContent = "";
    if (error.status === 412 || error.status === 409) {
      clearDetail();
      if (await loadDetail()) {
        showError("detail-error", error.status === 412
          ? "This link changed elsewhere. Review the latest details before saving again."
          : errorMessage(error));
        el("detail-heading").focus();
      }
    } else if (error.status === 404) {
      clearDetail();
      showError("detail-error", "This link is unavailable.");
    } else if (!showFields(error, { expires_at: ["detail-expiry", "detail-expiry-error"] })) {
      showError("detail-error", errorMessage(error));
    }
  } finally {
    if (epoch === authEpoch) {
      changing = false;
      updateLifecycleControls();
    }
  }
}

async function sendCreation(draft) {
  const { signal } = authRequests;
  for (let attempt = 1; ; attempt += 1) {
    if (signal.aborted) throw new DOMException("Session changed", "AbortError");
    if (Date.now() >= draft.started + MAX_RETRY_AGE) throw new ApiError(409, "retry_expired");
    try {
      if (draft.public) {
        return await api(API + "/public/links", {
          method: "POST", body: draft.body,
          headers: { "Content-Type": "application/json", "Idempotency-Key": draft.key },
        });
      }
      return await mutate(LIST, "POST", {
        body: draft.body,
        headers: { "Idempotency-Key": draft.key },
      });
    } catch (error) {
      const retryable = error.status === 0 || error.status === 503 || error.code === "idempotency_in_progress";
      const seconds = Math.max(1, error.retryAfter || 0);
      if (!retryable || attempt === 3 || seconds > 10) throw error;
      el("create-status").textContent = "Waiting to retry the same request…";
      await new Promise(resolve => setTimeout(resolve, seconds * 1000));
    }
  }
}

async function createLink(event) {
  event.preventDefault();
  const button = el("create-link");
  if (button.disabled || (!session && !features.public_creation_enabled)) return;
  const epoch = authEpoch;
  clearResult();
  showError("create-error");
  clearField("destination", "destination-error");
  clearField("create-expiry", "create-expiry-error");
  const url = el("destination").value.trim();
  const expiry = el("create-expiry").value;
  const expires_at = expiry ? parseExpiry(expiry, "create-expiry", "create-expiry-error") : null;
  if (expiry && !expires_at) {
    expandExpiry(true);
    expiryInput.focus();
    return;
  }
  const body = JSON.stringify(expiry ? { url, expires_at } : { url });
  // The server may already have saved the original submission before a retry.
  const retry = createDraft?.body === body && createDraft.public === !session;
  if (!retry && expiry && Date.parse(expires_at) <= Date.now()) {
    expandExpiry(true);
    showError("create-expiry-error", "Choose a future date and time.");
    el("create-expiry").setAttribute("aria-invalid", "true");
    el("create-expiry").focus();
    return;
  }
  if (!retry) {
    createDraft = { body, key: crypto.randomUUID(), started: Date.now(), public: !session };
  }
  button.disabled = true;
  el("destination").readOnly = true;
  el("create-expiry").readOnly = true;
  el("create-action").textContent = "Shortening…";
  el("create-status").textContent = "";
  try {
    const { data } = await sendCreation(createDraft);
    renderShortUrl("result", data.short_url);
    createDraft = null;
    el("create-form").hidden = true;
    el("create-result").hidden = false;
    el("copy-result").focus({ preventScroll: true });
    el("create-status").textContent = "Short link created.";
    el("create-form").reset();
    if (session) void loadLinks();
  } catch (error) {
    if (handleAuthFailure(error)) return;
    el("create-status").textContent = "";
    if (error.status === 422) createDraft = null;
    if (error.code === "retry_expired") {
      showError("create-error", session
        ? "Check My links for this URL before starting a new request."
        : "This retry has expired. Start a new submission if you still need a short link.");
    } else if (!showFields(error, {
      url: ["destination", "destination-error"],
      expires_at: ["create-expiry", "create-expiry-error"],
    })) {
      showError("create-error", errorMessage(error));
    }
  } finally {
    if (epoch === authEpoch) {
      button.disabled = false;
      el("create-action").textContent = createDraft ? "Retry creation" : "Shorten link";
      el("destination").readOnly = false;
      el("create-expiry").readOnly = false;
    }
  }
}

async function signOut() {
  const epoch = authEpoch;
  el("sign-out").disabled = true;
  showSessionError();
  try {
    await mutate(API + "/auth/logout", "POST");
    showSignIn("You’re signed out.", true);
  } catch (error) {
    if (!handleAuthFailure(error)) showSessionError(errorMessage(error));
  } finally {
    if (epoch === authEpoch) el("sign-out").disabled = false;
  }
}

async function boot() {
  el("sign-in-view").hidden = true;
  el("session-status").hidden = false;
  showSessionError();
  const epoch = authEpoch;
  try {
    const availability = await api(API + "/public/config");
    features = availability.data;
    const { data } = await api(API + "/session");
    if (!data.user) {
      showSignIn();
      return;
    }
    session = data;
    el("public-sign-in").hidden = true;
    el("dashboard-view").classList.remove("public-view");
    el("my-links-panel").hidden = DETAIL.test(location.pathname);
    el("public-intro").hidden = true;
    el("public-note").hidden = true;
    const returnPath = takeReturnPath();
    if (location.pathname === "/" && returnPath && returnPath !== "/") {
      location.replace(returnPath);
      return;
    }
    el("account-name").textContent = data.user.login ? `@${data.user.login}` : "GitHub account";
    el("account").hidden = false;
    if (DETAIL.test(location.pathname)) {
      el("detail-view").hidden = false;
      void loadDetail();
    } else {
      el("dashboard-view").hidden = false;
      void loadLinks();
    }
  } catch (error) {
    if (!handleAuthFailure(error)) showSessionError(errorMessage(error), true);
  } finally {
    if (epoch === authEpoch) el("session-status").hidden = true;
  }
}

function expandExpiry(open) {
  el("expiry-options").hidden = !open;
  el("choose-expiry").setAttribute("aria-expanded", String(open));
}

const expiryInput = el("create-expiry");
const expiryToggle = el("choose-expiry");
expiryToggle.addEventListener("click", () => {
  if (el("expiry-options").hidden) expandExpiry(true);
  else finishExpiry();
});
expiryInput.addEventListener("invalid", () => expandExpiry(true));
expiryInput.addEventListener("input", () => {
  clearField("create-expiry", "create-expiry-error");
  el("expiry-value").textContent = expiryInput.value
    ? dateFormat.format(new Date(expiryInput.value)) : "Set expiry";
});

function finishExpiry() {
  if (!expiryInput.reportValidity()) return;
  expandExpiry(false);
  expiryToggle.focus();
}

for (const preset of document.querySelectorAll("[data-hours]")) {
  preset.addEventListener("click", () => {
    if (expiryInput.readOnly) return;
    const hours = Number(preset.dataset.hours);
    expiryInput.value = hours ? localInputValue(Date.now() + hours * 3600000) : "";
    expiryInput.dispatchEvent(new Event("input"));
    finishExpiry();
  });
}
el("finish-expiry").addEventListener("click", finishExpiry);
el("expiry-options").addEventListener("keydown", event => {
  if (event.key === "Escape") finishExpiry();
});
el("create-form").addEventListener("reset", () => {
  expandExpiry(false);
  el("expiry-value").textContent = "Set expiry";
});
el("another-link").addEventListener("click", () => {
  clearResult();
  el("create-status").textContent = "";
  el("destination").focus();
});

el("paste-link").addEventListener("click", async () => {
  const field = el("destination");
  if (field.readOnly) return;
  const initial = field.value;
  const epoch = authEpoch;
  try {
    const value = (await navigator.clipboard.readText()).trim();
    if (epoch !== authEpoch || initial !== field.value || field.readOnly || el("create-form").hidden) return;
    if (!value) throw new Error("Empty clipboard");
    field.value = value;
    field.dispatchEvent(new Event("input"));
    field.focus();
  } catch {
    if (epoch !== authEpoch || field.readOnly || el("create-form").hidden) return;
    field.focus();
    showError("destination-error", "Paste your URL directly into this field.");
  }
});
el("destination").addEventListener("input", () => clearField("destination", "destination-error"));

for (const id of ["sign-in", "public-sign-in"]) {
  el(id).addEventListener("click", () => {
    try {
      sessionStorage.setItem(RETURN_KEY, DETAIL.test(location.pathname) ? location.pathname : "/");
    } catch {
      // Sign-in still works when the browser disables session storage.
    }
  });
}
el("session-retry").addEventListener("click", boot);
el("sign-out").addEventListener("click", signOut);
el("create-form").addEventListener("submit", createLink);
for (const id of ["destination", "create-expiry"]) {
  el(id).addEventListener("input", () => {
    if (!createDraft) return;
    createDraft = null;
    el("create-action").textContent = "Shorten link";
  });
}
el("copy-result").addEventListener("click", () => copyUrl("result", "create-status"));
el("copy-detail").addEventListener("click", () => copyUrl("detail", "detail-status"));
el("refresh-links").addEventListener("click", () => loadLinks());
el("next-links").addEventListener("click", () => loadLinks(nextCursor, true));
el("state-filter").addEventListener("change", () => {
  nextCursor = null;
  el("next-links").hidden = true;
  el("link-list").replaceChildren();
  void loadLinks();
});
el("detail-retry").addEventListener("click", loadDetail);
el("expiry-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const value = el("detail-expiry").value;
  if (!value) {
    showError("detail-expiry-error", "Choose a date and time or use Clear expiry.");
    el("detail-expiry").setAttribute("aria-invalid", "true");
    el("detail-expiry").focus();
    return;
  }
  const expires_at = parseExpiry(value, "detail-expiry", "detail-expiry-error");
  if (expires_at) void changeDetail("PATCH", { expires_at });
});
el("clear-expiry").addEventListener("click", () => changeDetail("PATCH", { expires_at: null }));
el("toggle-link").addEventListener("click", () => {
  if (detail) void changeDetail("PATCH", { state: detail.link.state === "active" ? "disabled" : "active" });
});
el("delete-link").addEventListener("click", () => {
  el("delete-dialog").returnValue = "";
  el("delete-dialog").showModal();
});
el("delete-dialog").addEventListener("close", () => {
  if (el("delete-dialog").returnValue === "delete") void changeDetail("DELETE");
});

for (const id of ["create-zone", "detail-zone"]) el(id).textContent = `Time zone: ${timeZone}`;
window.addEventListener("pagehide", clearPrivateState);
window.addEventListener("pageshow", event => {
  if (event.persisted) void boot();
});
void boot();

el("stats-range").addEventListener("change", loadStats);
el("stats-retry").addEventListener("click", loadStats);
