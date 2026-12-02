// LiveHunt Chatbot Widget (runs inside standalone / or sandboxed /widget?mode=embed iframe).
// All dynamic server text goes through textContent — never innerHTML.
(() => {
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(window.location.search);
  const isEmbed = params.get("mode") === "embed" || window.self !== window.top;
  if (isEmbed) document.body.classList.add("embed");

  const TOKEN_KEY = "livehunt_widget_session_token";
  const SESSION_KEY = "livehunt_chat_session_id";
  const STATUS_VI = {
    SCHEDULED: "🗓️ Chờ live phát",
    WATCHING: "👁️ Đang xem live",
    EVALUATING: "🔎 Đang đánh giá giỏ live",
    WAITING_REPLY: "💬 Đang chờ shop trả lời",
    ASKING_USER: "❓ Cần bạn phản hồi",
    AWAITING_CONFIRMATION: "🧾 Chờ bạn xác nhận đơn",
    ORDERING: "⏳ Đang đặt đơn COD",
    ORDERED: "✅ Đã đặt đơn thành công",
    CANCELLED: "Đơn đã huỷ",
    ENDED: "Đã kết thúc",
  };
  const AUDIO_VI = {
    listening: { text: "🎧 Đang nghe shop", cls: "audio-on" },
    connecting: { text: "⏳ Đang nối tiếng", cls: "audio-warn" },
    waiting_live: { text: "🗓️ Chờ mở live", cls: "audio-off" },
    disconnected: { text: "⚠️ Đang nối lại tiếng", cls: "audio-warn" },
    disabled: { text: "🔇 Chưa bật nghe", cls: "audio-off" },
    stopped: { text: "🔇 Đã tắt nghe", cls: "audio-off" },
  };
  const FINISHED = new Set(["ORDERED", "CANCELLED", "ENDED"]);

  let sessionToken = sessionStorage.getItem(TOKEN_KEY) || localStorage.getItem(TOKEN_KEY) || "";
  let sessionId = localStorage.getItem(SESSION_KEY) || "";
  let pageContext = {};
  let activeTask = null;
  let lastMsgId = 0;
  let renderedIds = new Set();
  let stream = null;
  let busy = false;
  let stopping = false;
  let countdownTimer = null;

  const money = (v) => `${Number(v || 0).toLocaleString("vi-VN")}đ`;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  async function api(method, path, body) {
    const headers = { "Content-Type": "application/json" };
    if (sessionToken) headers["Authorization"] = `Bearer ${sessionToken}`;
    const res = await fetch(`/api/v1${path}`, {
      method,
      headers,
      credentials: "include",
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw Object.assign(new Error(data.message || data.code || "Có lỗi, thử lại sau"), { status: res.status });
    }
    return data;
  }

  function postParent(payload) {
    if (!isEmbed || !window.parent || window.parent === window) return;
    window.parent.postMessage(payload, "*");
  }

  function setActiveTab(name) {
    for (const btn of document.querySelectorAll(".tab")) {
      btn.classList.toggle("active", btn.dataset.tab === name);
    }
    $("chat-view").hidden = name !== "chat";
    $("creators-view").hidden = name !== "creators";
    if (name === "creators") loadCreators().catch(() => {});
  }

  function clearCountdown() {
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
  }

  function renderPendingQuestionLine(pq) {
    const line = $("task-question-line");
    if (!pq || !pq.text) {
      line.hidden = true;
      clearCountdown();
      return;
    }
    const update = () => {
      let suffix = "";
      if (pq.timeout_at) {
        const rem = Math.max(0, Math.ceil((new Date(pq.timeout_at).getTime() - Date.now()) / 1000));
        suffix = rem > 0 ? ` · chờ trả lời (${rem}s)` : " · đang kiểm tra phản hồi";
      }
      line.textContent = `💬 Đã hỏi shop: “${pq.text}”${suffix}`;
      line.hidden = false;
    };
    clearCountdown();
    update();
    if (pq.timeout_at) {
      countdownTimer = setInterval(update, 1000);
    }
  }

  function updateTaskBar(task) {
    activeTask = task && !FINISHED.has(task.status) ? task : null;
    $("quick-stop-pill").hidden = !activeTask;
    if (!activeTask) {
      clearCountdown();
      $("task-bar").hidden = true;
      return;
    }
    $("task-bar").hidden = false;
    const label = STATUS_VI[activeTask.status] || activeTask.status;
    const cand = activeTask.candidate ? ` · ${activeTask.candidate}` : "";
    $("task-bar-text").textContent = `${label}${cand}`;

    const act = activeTask.live_activity || {};
    const audioPill = $("task-audio-pill");
    const audioInfo = act.audio_status ? AUDIO_VI[act.audio_status] : null;
    if (audioInfo) {
      audioPill.textContent = audioInfo.text;
      audioPill.className = `pill ${audioInfo.cls}`;
      audioPill.hidden = false;
    } else {
      audioPill.hidden = true;
    }

    const metaParts = [];
    if (act.pinned_name) metaParts.push(`📌 Đang ghim: ${act.pinned_name}`);
    if (typeof act.questions_asked === "number" && act.max_questions) {
      metaParts.push(`Hỏi shop: ${act.questions_asked}/${act.max_questions}`);
    }
    const metaEl = $("task-meta-line");
    if (metaParts.length) {
      metaEl.textContent = metaParts.join(" · ");
      metaEl.hidden = false;
    } else {
      metaEl.hidden = true;
    }

    renderPendingQuestionLine(act.pending_question);

    const speechEl = $("task-speech-line");
    if (act.last_seller_speech) {
      speechEl.textContent = `🎙️ Shop vừa nói: “${act.last_seller_speech}”`;
      speechEl.hidden = false;
    } else {
      speechEl.hidden = true;
    }

    $("task-bar-detail").hidden = metaEl.hidden && $("task-question-line").hidden && speechEl.hidden;
  }

  async function stopActiveTask() {
    if (stopping || !activeTask) return;
    stopping = true;
    const stopBtn = $("task-bar-stop");
    const quickStop = $("quick-stop-pill");
    stopBtn.disabled = true;
    quickStop.disabled = true;
    stopBtn.textContent = "Đang ngưng...";
    try {
      const res = await api("POST", `/tasks/${encodeURIComponent(activeTask.taskId)}/stop`, {
        sessionId: sessionId || null,
      });
      if (res.message) renderMessage(res.message);
      updateTaskBar(res.activeTask || null);
    } catch (err) {
      renderMessage({ role: "event", text: `⚠️ Chưa ngưng được task: ${err.message}` });
    } finally {
      stopping = false;
      stopBtn.disabled = false;
      quickStop.disabled = false;
      stopBtn.textContent = "⏹ Ngưng task";
    }
  }

  function makeActionButton(act) {
    const btn = el("button", `chip ${act.style || "ghost"}`, act.label);
    btn.type = "button";
    btn.onclick = () => {
      if (act.actionType === "navigate") {
        const path = (act.payload || {}).path || "/";
        if (isEmbed) postParent({ type: "livehunt:navigate", path });
        else window.open(path, "_blank", "noopener,noreferrer");
        return;
      }
      sendTurn({ action: { type: act.actionType, payload: act.payload || {} } });
    };
    return btn;
  }

  function renderCard(card) {
    const box = el("div", "card");
    if (card.type === "confirm_card") box.classList.add("highlight");
    if (card.type === "order_card") box.classList.add("success");

    if (card.type === "live_card") {
      const head = el("div", "card-head");
      head.append(el("div", "card-title", card.title));
      const st = card.status === "live"
        ? el("span", "pill live", "● LIVE")
        : el("span", "pill sched", card.scheduledAtText ? `🗓 ${card.scheduledAtText}` : "🗓 Sắp phát");
      head.append(st);
      box.append(head);

      const meta = el("div", "card-meta", `${card.creatorName || card.shopName} · ${card.shopName}`);
      box.append(meta);

      const tags = el("div", "tags");
      if (card.isFavorite) tags.append(el("span", "pill fav", "⭐ KOC yêu thích"));
      for (const r of (card.reasons || []).slice(0, 2)) tags.append(el("span", "pill", r));
      if (tags.childNodes.length) box.append(tags);
    } else if (card.type === "product_card") {
      const head = el("div", "card-head");
      head.append(el("div", "card-title", card.name));
      if (card.isPinned) head.append(el("span", "pill live", "📌 Đang ghim"));
      else if (card.liveStatus === "scheduled") head.append(el("span", "pill sched", "🗓 Sắp live"));
      box.append(head);

      const priceRow = el("div", "price-row");
      priceRow.append(el("span", "price", money(card.price)));
      if (card.originalPrice > card.price) priceRow.append(el("span", "orig-price", money(card.originalPrice)));
      if (card.discountPct > 0) priceRow.append(el("span", "pill ok", `-${card.discountPct}%`));
      priceRow.append(el("span", "card-meta", `Còn ${card.stock}`));
      box.append(priceRow);

      box.append(el("div", "card-meta", `${card.hostName || card.shopName} · ${card.liveTitle || ""}`));
      const tags = el("div", "tags");
      if (card.isFavoriteCreator) tags.append(el("span", "pill fav", "⭐ KOC yêu thích"));
      for (const [k, v] of Object.entries(card.attributes || {})) tags.append(el("span", "pill", `${k}: ${v}`));
      if (tags.childNodes.length) box.append(tags);
    } else if (card.type === "creator_card") {
      const head = el("div", "card-head");
      head.append(el("div", "card-title", card.name));
      if (card.isFavorite) head.append(el("span", "pill fav", "⭐ Yêu thích"));
      box.append(head);
      const rating = card.rating ? ` · ★ ${card.rating}` : "";
      box.append(el("div", "card-meta", `${card.shopName}${rating}`));
      const tags = el("div", "tags");
      if (card.activeLiveCount) tags.append(el("span", "pill live", `${card.activeLiveCount} đang live`));
      if (card.upcomingLiveCount) tags.append(el("span", "pill sched", `${card.upcomingLiveCount} lịch sắp phát`));
      for (const t of (card.tags || []).slice(0, 3)) tags.append(el("span", "pill", `#${t}`));
      if (tags.childNodes.length) box.append(tags);
    } else if (card.type === "draft_card") {
      box.append(el("div", "card-title", `🎯 Mục tiêu: ${card.targetProductName || "Chưa chọn"}`));
      const lines = [
        card.liveTitle ? `Live: ${card.liveTitle}` : null,
        `Ngân sách tối đa: ${card.maxTotalVnd ? money(card.maxTotalVnd) : "Chưa đặt"}`,
        `Số lượng: ${card.quantity || 1} · ${card.closeMode === "auto_order" ? "Tự đặt COD" : "Hỏi trước khi đặt"}`,
      ].filter(Boolean);
      box.append(el("div", "card-meta", lines.join(" | ")));
      if ((card.specLabels || []).length) {
        const tags = el("div", "tags");
        for (const s of card.specLabels) tags.append(el("span", "pill ok", s));
        box.append(tags);
      }
    } else if (card.type === "confirm_card") {
      box.append(el("div", "card-title", `🧾 Xác nhận đặt đơn COD: ${card.name || "Sản phẩm"}`));
      const voucher = card.voucherApplied ? ` · Mã ${card.voucherApplied}` : "";
      box.append(el("div", "price", `${money(card.total)}${voucher}`));
      if ((card.evidence || []).length) {
        const ul = el("ul", "evidence-list");
        for (const ev of card.evidence) ul.append(el("li", "", ev));
        box.append(ul);
      }
    } else if (card.type === "order_card") {
      box.append(el("div", "card-title", `✅ Đơn hàng ${card.orderCode || ""}`));
      box.append(el("div", "price", money(card.total)));
      box.append(el("div", "card-meta", `Trạng thái: ${card.status || "Pending"} · Thanh toán COD`));
    }

    if ((card.actions || []).length) {
      const actWrap = el("div", "actions");
      for (const a of card.actions) actWrap.append(makeActionButton(a));
      box.append(actWrap);
    }
    return box;
  }

  function renderMessage(msg) {
    if (!msg || (msg.id && renderedIds.has(msg.id))) return;
    if (msg.id) {
      renderedIds.add(msg.id);
      lastMsgId = Math.max(lastMsgId, msg.id);
    }
    const wrap = el("div", `msg ${msg.role || "assistant"}`);
    if (msg.text) {
      // Render simple **bold** segments safely without innerHTML
      const bubble = el("div", "bubble");
      const parts = String(msg.text).split(/(\*\*[^*]+\*\*)/g);
      for (const part of parts) {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          bubble.append(el("strong", "", part.slice(2, -2)));
        } else if (part) {
          bubble.append(document.createTextNode(part));
        }
      }
      wrap.append(bubble);
    }
    if ((msg.cards || []).length) {
      const cardsWrap = el("div", "cards");
      for (const c of msg.cards) cardsWrap.append(renderCard(c));
      wrap.append(cardsWrap);
    }
    if ((msg.actions || []).length) {
      const actWrap = el("div", "actions");
      for (const a of msg.actions) actWrap.append(makeActionButton(a));
      wrap.append(actWrap);
    }
    $("messages").append(wrap);
    $("messages").scrollTop = $("messages").scrollHeight;
  }

  async function refreshFavoriteBadge() {
    try {
      const prefs = await api("GET", "/me/preferences");
      $("fav-badge").textContent = String((prefs.favoriteCreators || []).length);
    } catch (_) {}
  }

  async function loadCreators() {
    const q = $("creator-q").value.trim();
    const list = $("creators-list");
    list.replaceChildren(el("div", "card-meta", "Đang tải danh sách KOL/KOC..."));
    try {
      const data = await api("GET", `/discovery/creators${q ? `?q=${encodeURIComponent(q)}` : ""}`);
      list.replaceChildren();
      const creators = data.creators || [];
      if (!creators.length) {
        list.append(el("div", "card-meta", "Chưa có KOL/KOC nào phù hợp."));
        return;
      }
      for (const c of creators) {
        const card = renderCard({
          type: "creator_card",
          ...c,
          actions: [
            {
              label: c.isFavorite ? "★ Bỏ yêu thích" : "☆ Yêu thích KOL/KOC",
              style: c.isFavorite ? "ghost" : "primary",
              actionType: "__local_fav",
              payload: c,
            },
            {
              label: "Xem lịch live",
              style: "ghost",
              actionType: "discover_lives",
              payload: { hostId: c.kind === "host" ? c.creatorId : null, shopId: c.shopId },
            },
          ],
        });
        // Wire direct toggle inside the Creators tab without leaving the tab
        const favBtn = card.querySelector("button");
        if (favBtn) {
          favBtn.onclick = async () => {
            favBtn.disabled = true;
            try {
              await api("POST", "/me/favorites", {
                creatorId: c.creatorId, kind: c.kind, name: c.name, shopId: c.shopId, shopName: c.shopName,
              });
              await refreshFavoriteBadge();
              await loadCreators();
            } finally {
              favBtn.disabled = false;
            }
          };
        }
        const liveBtn = card.querySelectorAll("button")[1];
        if (liveBtn) {
          liveBtn.onclick = () => {
            setActiveTab("chat");
            sendTurn({ action: { type: "discover_lives", payload: { hostId: c.kind === "host" ? c.creatorId : null, shopId: c.shopId } } });
          };
        }
        list.append(card);
      }
    } catch (err) {
      list.replaceChildren(el("div", "alert", err.message));
    }
  }

  function openStream() {
    if (stream) stream.close();
    if (!sessionId) return;
    const q = new URLSearchParams({ afterId: String(lastMsgId) });
    if (sessionToken) q.set("token", sessionToken);
    stream = new EventSource(`/api/v1/chat/sessions/${encodeURIComponent(sessionId)}/stream?${q.toString()}`, {
      withCredentials: true,
    });
    stream.addEventListener("message", (ev) => {
      try { renderMessage(JSON.parse(ev.data)); } catch (_) {}
    });
    stream.addEventListener("task_status", (ev) => {
      try { updateTaskBar(JSON.parse(ev.data)); } catch (_) {}
    });
  }

  async function sendTurn({ text, action }) {
    if (busy || !sessionId) return;
    busy = true;
    $("send-btn").disabled = true;
    try {
      const res = await api("POST", `/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
        text: text || null,
        action: action || null,
        context: pageContext,
      });
      for (const m of res.messages || []) renderMessage(m);
      updateTaskBar(res.activeTask);
      if (action && action.type === "toggle_favorite") refreshFavoriteBadge();
    } catch (err) {
      renderMessage({ role: "event", text: `⚠️ ${err.message}` });
    } finally {
      busy = false;
      $("send-btn").disabled = false;
    }
  }

  async function startSession() {
    const res = await api("POST", "/chat/sessions", {
      sessionId: sessionId || null,
      context: pageContext,
    });
    sessionId = res.sessionId;
    localStorage.setItem(SESSION_KEY, sessionId);
    $("messages").replaceChildren();
    renderedIds = new Set();
    lastMsgId = 0;
    for (const m of res.messages || []) renderMessage(m);
    updateTaskBar(res.activeTask);
    $("fav-badge").textContent = String(res.favoriteCount || 0);
    openStream();
  }

  async function boot() {
    $("close-embed").hidden = !isEmbed;
    $("legacy-link").hidden = isEmbed;

    const status = await api("GET", "/auth/status").catch(() => ({ connected: false }));
    if (!status.connected) {
      $("connect-view").hidden = false;
      $("tabs").hidden = true;
      $("chat-view").hidden = true;
      $("creators-view").hidden = true;
      if (params.has("error")) $("connect-err").hidden = false;
      return;
    }

    $("connect-view").hidden = true;
    $("tabs").hidden = false;
    $("chat-view").hidden = false;
    $("address-warn").hidden = status.hasDefaultAddress !== false;
    const lim = status.limits && status.limits.maxOrderTotalVnd ? `Hạn mức ${money(status.limits.maxOrderTotalVnd)}` : "Đã kết nối";
    $("subtitle").textContent = `${lim} · Săn deal & KOL/KOC`;
    await startSession();
  }

  // ---- Wire DOM & postMessage events ------------------------------------

  $("connect-btn").onclick = () => {
    if (isEmbed) {
      window.open("/api/connect/start?mode=popup", "livehunt_connect", "width=540,height=720");
    } else {
      window.location.href = "/api/connect/start";
    }
  };

  $("close-embed").onclick = () => postParent({ type: "livehunt:close" });

  for (const tab of document.querySelectorAll(".tab")) {
    tab.onclick = () => setActiveTab(tab.dataset.tab);
  }

  for (const pill of document.querySelectorAll(".quick-pill")) {
    pill.onclick = () => {
      if (pill.id === "quick-stop-pill") {
        stopActiveTask();
        return;
      }
      const act = pill.dataset.action;
      if (act === "discover_creators") {
        setActiveTab("creators");
        return;
      }
      sendTurn({ action: { type: act, payload: {} } });
    };
  }

  $("task-bar-stop").onclick = () => stopActiveTask();

  $("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = $("input").value.trim();
    if (!val) return;
    $("input").value = "";
    sendTurn({ text: val });
  });

  $("creator-search-btn").onclick = () => loadCreators();
  $("creator-q").addEventListener("keydown", (e) => { if (e.key === "Enter") loadCreators(); });

  window.addEventListener("message", (event) => {
    const msg = event.data;
    if (!msg || typeof msg !== "object") return;
    // Same-origin popup finished OAuth-like grant connect!
    if (event.origin === window.location.origin && msg.type === "livehunt:connected" && msg.sessionToken) {
      sessionToken = msg.sessionToken;
      try { sessionStorage.setItem(TOKEN_KEY, sessionToken); } catch (_) {}
      try { localStorage.setItem(TOKEN_KEY, sessionToken); } catch (_) {}
      boot().catch(() => {});
      return;
    }
    // Host livestream page updated current route context ({ liveId, shopId, pageUrl })
    if (msg.type === "livehunt:context" && msg.context && typeof msg.context === "object") {
      const prevLive = pageContext.liveId;
      pageContext = Object.assign({}, msg.context);
      if (sessionId && pageContext.liveId && pageContext.liveId !== prevLive) {
        api("POST", "/chat/sessions", { sessionId, context: pageContext }).catch(() => {});
      }
    }
  });

  postParent({ type: "livehunt:ready" });
  boot().catch(() => {});
})();
