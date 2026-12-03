/*! LiveHunt Agent Web SDK v1.0.0 — Decoupled Drop-in Widget + Headless Client API */
(function (global) {
  "use strict";

  const STYLE_ID = "livehunt-sdk-styles";

  function ensureStyles() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      .lh-launcher {
        position: fixed; right: 20px; bottom: 88px; z-index: 2147483000;
        width: 58px; height: 58px; border-radius: 999px; border: 0; cursor: pointer;
        background: linear-gradient(135deg, #a50064 0%, #d81b86 100%);
        color: #fff; box-shadow: 0 10px 28px rgba(165, 0, 100, .38);
        display: flex; align-items: center; justify-content: center;
        font: 700 24px/1 system-ui, sans-serif; transition: transform .18s ease, box-shadow .18s ease;
      }
      .lh-launcher img { width: 54px; height: 54px; max-width: none; border-radius: 50%; object-fit: cover; }
      .lh-launcher { padding: 2px; }
      .lh-launcher:hover { transform: translateY(-2px) scale(1.05); box-shadow: 0 14px 32px rgba(165, 0, 100, .48); }
      .lh-panel {
        position: fixed; right: 20px; bottom: 158px; z-index: 2147483000;
        width: min(430px, calc(100vw - 24px)); height: min(650px, calc(100vh - 180px));
        border-radius: 18px; overflow: hidden; background: #fff;
        box-shadow: 0 20px 60px rgba(15, 23, 42, .26), 0 0 0 1px rgba(15, 23, 42, .08);
        display: none; flex-direction: column;
      }
      .lh-panel.lh-open { display: flex; }
      .lh-panel iframe { width: 100%; height: 100%; border: 0; display: block; background: #fff; }
      @media (max-width: 640px) {
        .lh-panel { right: 10px; bottom: 80px; width: calc(100vw - 20px); height: calc(100vh - 110px); }
        .lh-launcher { right: 14px; bottom: 16px; }
      }
    `;
    document.head.appendChild(style);
  }

  /** Headless Client for platforms building custom UI on top of LiveHunt Agent API */
  class LiveHuntClient {
    constructor(options) {
      if (!options || !options.agentUrl) throw new Error("LiveHuntClient requires agentUrl");
      this.agentUrl = options.agentUrl.replace(/\/+$/, "");
      this.sessionToken = options.sessionToken || null;
    }

    setSessionToken(token) {
      this.sessionToken = token;
    }

    async _request(method, path, body) {
      const headers = { "Content-Type": "application/json" };
      if (this.sessionToken) headers["Authorization"] = `Bearer ${this.sessionToken}`;
      const res = await fetch(`${this.agentUrl}/api/v1${path}`, {
        method,
        headers,
        credentials: "include",
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const err = new Error(data.message || data.code || `HTTP ${res.status}`);
        err.status = res.status;
        err.code = data.code;
        throw err;
      }
      return data;
    }

    authStatus() {
      return this._request("GET", "/auth/status");
    }

    createSession(context, sessionId) {
      return this._request("POST", "/chat/sessions", { context: context || {}, sessionId: sessionId || null });
    }

    getMessages(sessionId, afterId) {
      const q = afterId ? `?afterId=${encodeURIComponent(afterId)}` : "";
      return this._request("GET", `/chat/sessions/${encodeURIComponent(sessionId)}/messages${q}`);
    }

    sendMessage(sessionId, { text, action, context } = {}) {
      return this._request("POST", `/chat/sessions/${encodeURIComponent(sessionId)}/messages`, { text, action, context });
    }

    getPreferences() {
      return this._request("GET", "/me/preferences");
    }

    toggleFavorite(creator) {
      return this._request("POST", "/me/favorites", creator);
    }

    removeFavorite(creatorId) {
      return this._request("DELETE", `/me/favorites/${encodeURIComponent(creatorId)}`);
    }

    discoverLives({ status = "live", q = "", favoriteOnly = false } = {}) {
      const params = new URLSearchParams({ status, favoriteOnly: String(favoriteOnly) });
      if (q) params.set("q", q);
      return this._request("GET", `/discovery/lives?${params.toString()}`);
    }

    discoverCreators(q = "") {
      const suffix = q ? `?q=${encodeURIComponent(q)}` : "";
      return this._request("GET", `/discovery/creators${suffix}`);
    }

    getActiveTask() {
      return this._request("GET", "/tasks/active");
    }

    stopTask(taskId, sessionId = null) {
      return this._request("POST", `/tasks/${encodeURIComponent(taskId)}/stop`, { sessionId });
    }

    streamSession(sessionId, { afterId = 0, onMessage, onTaskStatus, onError } = {}) {
      const params = new URLSearchParams({ afterId: String(afterId) });
      if (this.sessionToken) params.set("token", this.sessionToken);
      const es = new EventSource(`${this.agentUrl}/api/v1/chat/sessions/${encodeURIComponent(sessionId)}/stream?${params.toString()}`, {
        withCredentials: true,
      });
      es.addEventListener("message", (ev) => {
        try { if (onMessage) onMessage(JSON.parse(ev.data)); } catch (_) {}
      });
      es.addEventListener("task_status", (ev) => {
        try { if (onTaskStatus) onTaskStatus(JSON.parse(ev.data)); } catch (_) {}
      });
      es.onerror = (err) => { if (onError) onError(err); };
      return () => es.close();
    }
  }

  /** Drop-in sandboxed iframe widget mounted with zero agent logic inside the host platform */
  function mount(options) {
    if (!options || !options.agentUrl) throw new Error("LiveHunt.mount requires agentUrl");
    ensureStyles();

    const agentUrl = options.agentUrl.replace(/\/+$/, "");
    const agentOrigin = new URL(agentUrl, window.location.href).origin;
    let currentContext = Object.assign({}, options.context || {});
    let isOpen = Boolean(options.defaultOpen);
    let iframeLoaded = false;

    const launcher = document.createElement("button");
    launcher.type = "button";
    launcher.className = "lh-launcher";
    launcher.setAttribute("aria-label", "Mở Mo:Live");
    launcher.title = "Mo:Live, trợ lý săn deal livestream";
    const logo = document.createElement("img");
    logo.src = agentUrl + "/static/mo-live-avatar.webp";
    logo.alt = "";
    logo.width = logo.height = 54;
    launcher.appendChild(logo);

    const panel = document.createElement("div");
    panel.className = "lh-panel" + (isOpen ? " lh-open" : "");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Trợ lý Mo:Live");

    const iframe = document.createElement("iframe");
    iframe.allow = "clipboard-write";
    iframe.title = "Mo:Live";
    panel.appendChild(iframe);

    function postToIframe(payload) {
      if (!iframe.contentWindow) return;
      iframe.contentWindow.postMessage(payload, agentOrigin);
    }

    function ensureIframe() {
      if (iframeLoaded) return;
      iframeLoaded = true;
      const query = new URLSearchParams({mode: "embed"});
      if (options.accountId) query.set("account", options.accountId);
      iframe.src = agentUrl + "/widget?" + query;
      iframe.addEventListener("load", () => {
        postToIframe({ type: "livehunt:context", context: currentContext });
      });
    }

    function setOpen(next) {
      isOpen = Boolean(next);
      if (isOpen) ensureIframe();
      panel.classList.toggle("lh-open", isOpen);
      launcher.replaceChildren(isOpen ? "✕" : logo);
      if (isOpen) postToIframe({ type: "livehunt:context", context: currentContext });
    }

    launcher.addEventListener("click", () => setOpen(!isOpen));

    function onWindowMessage(event) {
      if (event.origin !== agentOrigin || event.source !== iframe.contentWindow) return;
      const msg = event.data;
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "livehunt:ready") {
        postToIframe({ type: "livehunt:context", context: currentContext });
      } else if (msg.type === "livehunt:logout") {
        options.onLogout?.();
      } else if (msg.type === "livehunt:close") {
        setOpen(false);
      } else if (msg.type === "livehunt:navigate" && typeof msg.path === "string") {
        if (typeof options.onNavigate === "function") {
          options.onNavigate(msg.path);
        } else if (msg.path.startsWith("/")) {
          window.location.href = msg.path;
        }
      }
    }

    window.addEventListener("message", onWindowMessage);
    document.body.appendChild(panel);
    document.body.appendChild(launcher);
    if (isOpen) ensureIframe();

    return {
      open: () => setOpen(true),
      close: () => setOpen(false),
      toggle: () => setOpen(!isOpen),
      setContext: (ctx) => {
        currentContext = Object.assign({}, ctx || {});
        if (iframeLoaded) postToIframe({ type: "livehunt:context", context: currentContext });
      },
      logout: () => new Promise((resolve, reject) => {
        panel.classList.remove("lh-open");
        launcher.disabled = true;
        if (!iframeLoaded || !iframe.contentWindow) return resolve();
        const channel = new MessageChannel();
        const done = (ok) => {
          clearTimeout(timer);
          channel.port1.close();
          if (ok) resolve(); else reject(new Error("Logout not confirmed"));
        };
        const timer = setTimeout(() => done(false), 3500);
        channel.port1.onmessage = event => done(event.data === true);
        iframe.contentWindow.postMessage({type: "livehunt:end-session"}, agentOrigin, [channel.port2]);
      }),
      destroy: () => {
        window.removeEventListener("message", onWindowMessage);
        panel.remove();
        launcher.remove();
      },
    };
  }

  global.LiveHunt = {
    version: "1.0.0",
    mount,
    Client: LiveHuntClient,
  };
})(typeof window !== "undefined" ? window : globalThis);
