// MoMo Shopping Agent, LiveHunt SDK Workspace UI
// Flat editorial architecture (MoMo TechDay + Claude/ChatGPT style).
// Security: All dynamic server text goes through textContent, never innerHTML.
(() => {
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(window.location.search);
  const isEmbed = params.get("mode") === "embed" || window.self !== window.top;
  if (isEmbed) document.body.classList.add("embed");

  const TOKEN_KEY = "livehunt_widget_session_token";
  const SESSION_KEY = "livehunt_chat_session_id";
  const STATUS_VI = {
    DRAFT: "Bản nháp",
    SCHEDULED: "Chờ live phát",
    WATCHING: "Đang theo dõi live",
    EVALUATING: "Đang đánh giá giỏ live",
    WAITING_REPLY: "Đang chờ shop trả lời",
    ASKING_USER: "Cần bạn phản hồi",
    AWAITING_CONFIRMATION: "Đã bắt được deal, Chờ xác nhận",
    ORDERING: "Đang xử lý đơn hàng",
    ORDERED: "Đã đặt đơn thành công",
    CANCELLED: "Đơn đã hủy",
    ENDED: "Phiên đã kết thúc",
  };
  const AUDIO_VI = {
    listening: "Đang nghe shop",
    connecting: "Đang nối âm thanh",
    waiting_live: "Chờ mở live",
    disconnected: "Đang nối lại âm thanh",
    disabled: "Chưa bật nghe",
    stopped: "Đã tắt nghe",
  };
  const FINISHED = new Set(["ORDERED", "CANCELLED", "ENDED"]);
  const NON_CANCELLABLE_ORDER_STATUSES = new Set([
    "Cancelled",
    "NotFound",
    "Shipped",
    "OnDelivere",
    "Delivered",
    "Completed",
    "Returning",
    "Refunded",
  ]);

  let sessionToken = isEmbed ? sessionStorage.getItem(TOKEN_KEY) || localStorage.getItem(TOKEN_KEY) || "" : "";
  let sessionId = "";
  let accountId = "";
  let platformUrl = "";
  let connectPopup = null;
  const expectedAccount = params.get("account");
  const parentOrigin = document.referrer ? new URL(document.referrer).origin : null;
  let supportedPaymentMethods = ["COD"];
  let userPreferences = null;
  let favoriteNames = [];
  let pageContext = {};
  let currentDraft = {};
  let activeTask = null;
  let lastTaskMeta = { liveId: null, liveUrl: null, brand: null };
  const productOriginalPrices = new Map();
  const orderStatusById = new Map();
  const orderCardDataById = new Map();
  const cancellingOrderIds = new Set();
  let lastConfirmCard = null;
  let lastMsgId = 0;
  let renderedIds = new Set();
  let stream = null;
  let timelineStream = null;
  let timelineTaskId = null;
  let busy = false;
  let stopping = false;
  let checkoutInFlight = false;
  let momoActionBusy = false;
  let activePendingOpId = null;
  let activePendingTaskId = null;
  let lastLogSig = "";
  let pendingCheckout = null;
  let lastTaskSnapshotSig = "";
  let cachedOrders = [];
  let cachedCart = { liveId: null, liveTitle: null, hasScope: true, items: [], totalItems: 0, totalAmount: 0 };
  let drawerMode = (isEmbed || window.innerWidth <= 960) ? "closed" : "sdk";

  const money = (v) => `${Number(v || 0).toLocaleString("vi-VN")}đ`;
  const fmtTime = (iso) => {
    const d = iso ? new Date(iso) : new Date();
    return Number.isNaN(d.getTime())
      ? new Date().toLocaleTimeString("vi-VN", { hour12: false })
      : d.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  };

  // Enforce UI typography rule: no em-dash, no round bullet, no middle dot in rendered UI copy.
  function cleanUiText(raw) {
    if (typeof raw !== "string" && typeof raw !== "number") return "";
    return String(raw || "")
      .replace(/\s*[\u2014\u2022\u00b7|]\s*/g, ", ")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  async function api(method, path, body) {
    const headers = { "Content-Type": "application/json" };
    if (accountId) headers["X-LiveHunt-Account"] = accountId;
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
    if (parentOrigin) window.parent.postMessage(payload, parentOrigin);
  }

  // ---- Collapsible Right Drawer (SDK & Logs / Cart & Orders / KOC Favorites / Closed) ----

  const drawerPanels = ["sdk", "orders", "profile", "koc"];

  let lastDrawer = "sdk";

  function setDrawer(mode) {
    drawerMode = drawerPanels.includes(mode) ? mode : "closed";
    $("workspace").dataset.drawer = drawerMode;
    $("tools-toggle").setAttribute("aria-expanded", String(drawerMode !== "closed"));
    if (drawerMode !== "closed") lastDrawer = drawerMode;
    else if ($("side-pane").contains(document.activeElement)) $("tools-toggle").focus();

    for (const panel of drawerPanels) {
      const selected = drawerMode === panel;
      $(panel + "-panel").hidden = !selected;
      $("toggle-" + panel + "-btn").setAttribute("aria-expanded", String(selected));
    }

    if (drawerMode === "orders") {
      loadCartAndOrders().catch(() => {});
    } else if (drawerMode === "koc") {
      loadCreators().catch(() => {});
    }
  }

  // ---- Real-time Log Streaming Panel (Right Bottom) ----

  function classifyLogTag(text, fallback = "SDK") {
    const s = String(text || "").toLowerCase();
    if (s.includes("đặt đơn") || s.includes("đơn hàng") || s.includes("sc-")) return "ORDER";
    if (s.includes("momo") || s.includes("thanh toán")) return "MOMO";
    if (s.includes("deal") || s.includes("voucher") || s.includes("mã giảm")) return "DEAL";
    if (s.includes("nghe") || s.includes("âm thanh") || s.includes("nói:")) return "STT";
    if (s.includes("koc") || s.includes("kol") || s.includes("theo dõi")) return "KOC";
    if (s.includes("lỗi") || s.includes("chưa ") || s.includes("từ chối") || s.includes("hủy") || s.includes("huỷ")) return "ERR";
    return fallback;
  }

  function renderLogEmptyIfNeeded() {
    const list = $("log-stream");
    if (!list.childNodes.length) {
      list.append(el("div", "log-empty", "Chưa có nhật ký xử lý."));
    }
  }

  function appendLog(tag, message, atIso) {
    const clean = cleanUiText(message);
    if (!clean) return;
    const sig = `${tag}|${clean}`;
    if (sig === lastLogSig) return;
    lastLogSig = sig;

    const list = $("log-stream");
    const emptyEl = list.querySelector(".log-empty");
    if (emptyEl) emptyEl.remove();

    const row = el("div", "log-row");
    row.append(el("span", "log-time", fmtTime(atIso)));
    const tagCode = String(tag || "SDK").toUpperCase();
    const labels = { SDK: "Trợ lý", SSE: "Theo dõi", STT: "Lời bán", KOC: "Người bán",
      DEAL: "Ưu đãi", MOMO: "Ví MoMo", ORDER: "Đơn hàng", ERR: "Sự cố" };
    row.append(el("span", `log-tag t-${tagCode.toLowerCase()}`, labels[tagCode] || "Trợ lý"));
    row.append(el("span", "log-msg", clean));
    list.append(row);
    list.scrollTop = list.scrollHeight;
  }

  function setLogStreamBadge(label, cls) {
    const badge = $("log-stream-state");
    badge.textContent = label;
    badge.className = `tag ${cls}`;
  }

  function syncTimelineStream(taskId) {
    if (!taskId) {
      if (timelineStream) {
        timelineStream.close();
        timelineStream = null;
      }
      timelineTaskId = null;
      return;
    }
    if (timelineTaskId === taskId && timelineStream) return;
    if (timelineStream) timelineStream.close();
    timelineTaskId = taskId;
    try {
      const es = new EventSource(`/api/tasks/${encodeURIComponent(taskId)}/timeline`, { withCredentials: true });
      es.onmessage = (ev) => {
        try {
          const entry = JSON.parse(ev.data);
          if (entry && entry.text) {
            appendLog(classifyLogTag(entry.text, "SSE"), LiveHuntFormat.timeline(entry.text), entry.at);
          }
        } catch (_) {}
      };
      es.addEventListener("end", () => {
        es.close();
        if (timelineStream === es) timelineStream = null;
      });
      es.onerror = () => {
        es.close();
        if (timelineStream === es) timelineStream = null;
      };
      timelineStream = es;
    } catch (_) {}
  }

  // ---- Flat Tracking Context Section (Right Top) ----

  function updateContextPanel() {
    const act = (activeTask && activeTask.live_activity) || {};
    const target =
      act.target_name ||
      (activeTask && activeTask.candidate) ||
      (currentDraft && (currentDraft.targetProductName || currentDraft.query)) ||
      "";
    $("ctx-target").textContent = target ? cleanUiText(target) : "Chưa thiết lập";

    const budget = currentDraft && currentDraft.maxTotalVnd;
    $("ctx-budget").textContent = budget ? `Tối đa ${money(budget)}` : "Chưa giới hạn";

    if (favoriteNames.length) {
      const shown = favoriteNames.slice(0, 2).join(", ");
      const more = favoriteNames.length > 2 ? ` +${favoriteNames.length - 2}` : "";
      $("ctx-koc").textContent = cleanUiText(`${shown}${more}`);
    } else if (lastTaskMeta.brand) {
      $("ctx-koc").textContent = cleanUiText(lastTaskMeta.brand);
    } else {
      $("ctx-koc").textContent = "Chưa chọn";
    }

    if (activeTask) {
      const statusLabel = STATUS_VI[activeTask.status] || "Đang cập nhật";
      const audioLabel = act.audio_status && AUDIO_VI[act.audio_status] ? AUDIO_VI[act.audio_status] : null;
      $("ctx-status").textContent = cleanUiText(audioLabel ? `${statusLabel}, ${audioLabel}` : statusLabel);
      $("ctx-status-row").hidden = false;

      if (act.last_seller_speech) {
        $("ctx-speech").textContent = cleanUiText(act.last_seller_speech);
        $("ctx-speech-row").hidden = false;
      } else {
        $("ctx-speech-row").hidden = true;
      }

      const liveHref = livePathFor(act.live_id);
      const liveLink = $("ctx-open-live");
      if (liveHref) {
        liveLink.href = liveHref;
        liveLink.onclick = (e) => {
          e.preventDefault();
          openLiveOrigin(liveHref);
        };
        liveLink.hidden = false;
      } else {
        liveLink.hidden = true;
      }
      $("ctx-stop-btn").hidden = false;
    } else {
      $("ctx-status-row").hidden = true;
      $("ctx-speech-row").hidden = true;
      $("ctx-open-live").hidden = true;
      $("ctx-stop-btn").hidden = true;
    }
  }

  function livePathFor(liveId) {
    if (liveId) return `/live/${liveId}`;
    if (lastTaskMeta.liveId) return `/live/${lastTaskMeta.liveId}`;
    if (pageContext && pageContext.liveId) return `/live/${pageContext.liveId}`;
    return lastTaskMeta.liveUrl || null;
  }

  function openLiveOrigin(pathOrUrl) {
    const target = pathOrUrl || livePathFor();
    if (!target) return;
    appendLog("SDK", "Mở phiên live gốc");
    if (isEmbed && target.startsWith("/")) {
      postParent({ type: "livehunt:navigate", path: target });
    } else {
      window.open(target, "_blank", "noopener,noreferrer");
    }
  }

  function updateTaskState(task) {
    const prevId = activeTask ? activeTask.taskId : null;
    activeTask = task && !FINISHED.has(task.status) ? task : null;
    $("quick-stop-pill").hidden = !activeTask;

    const act = (task && task.live_activity) || {};
    if (act.live_id) lastTaskMeta.liveId = act.live_id;

    if (!activeTask) {
      if (prevId && task && FINISHED.has(task.status)) {
        appendLog(task.status === "ORDERED" ? "ORDER" : "SSE", STATUS_VI[task.status] || "Đã kết thúc nhiệm vụ");
      }
      syncTimelineStream(null);
      updateContextPanel();
      return;
    }

    syncTimelineStream(activeTask.taskId);
    const label = STATUS_VI[activeTask.status] || "Đang cập nhật";
    const audioText = act.audio_status && AUDIO_VI[act.audio_status] ? AUDIO_VI[act.audio_status] : null;
    const snapSig = `${activeTask.taskId}|${activeTask.status}|${act.pinned_name || ""}|${act.audio_status || ""}`;
    if (snapSig !== lastTaskSnapshotSig) {
      lastTaskSnapshotSig = snapSig;
      const summary = [label, act.pinned_name ? `Ghim ${act.pinned_name}` : null, audioText].filter(Boolean).join(", ");
      appendLog("SSE", summary);
    }

    if (!$("checkout-modal").hidden && pendingCheckout && pendingCheckout.taskId === activeTask.taskId) {
      if (activeTask.pending_order) {
        renderCheckoutPendingState(activeTask.pending_order, activeTask.taskId);
      } else if (activeTask.last_payment_outcome && !checkoutInFlight && !momoActionBusy) {
        renderCheckoutPaymentOutcome(activeTask.last_payment_outcome, Boolean(activeTask.card));
      }
    }
    updateContextPanel();
  }

  async function stopActiveTask() {
    if (stopping || !activeTask) return;
    stopping = true;
    const btns = [$("ctx-stop-btn"), $("quick-stop-pill")];
    for (const b of btns) b.disabled = true;
    $("ctx-stop-btn").textContent = "Đang ngưng...";
    appendLog("SDK", "Đã yêu cầu dừng nhiệm vụ");
    try {
      const res = await api("POST", `/tasks/${encodeURIComponent(activeTask.taskId)}/stop`, {
        sessionId: sessionId || null,
      });
      if (res.message) renderMessage(res.message);
      if (Array.isArray(res.orders)) renderPlacedOrders(res.orders);
      if (res.preferences) applyPreferencesState(res.preferences);
      updateTaskState(res.activeTask || null);
    } catch (err) {
      appendLog("ERR", `Chưa dừng được nhiệm vụ, ${err.message}`);
      renderMessage({ role: "event", text: `Chưa dừng được nhiệm vụ, ${err.message}` });
    } finally {
      stopping = false;
      for (const b of btns) b.disabled = false;
      $("ctx-stop-btn").textContent = "Dừng nhiệm vụ";
    }
  }

  // ---- Dual-Method Checkout Modal (COD default + Ví MoMo demo) ----

  function setSupportedPaymentMethods(methods) {
    if (Array.isArray(methods) && methods.length) {
      const filtered = methods.filter((m) => m === "COD" || m === "MoMo");
      if (filtered.length) {
        supportedPaymentMethods = filtered;
        return;
      }
    }
    supportedPaymentMethods = ["COD"];
  }

  function populatePaymentDropdown(preferredMethod) {
    const sel = $("checkout-payment-method");
    sel.replaceChildren();
    const labels = {
      COD: "Thanh toán khi nhận hàng (COD)",
      MoMo: "Ví MoMo",
    };
    const allowed = supportedPaymentMethods.length ? supportedPaymentMethods : ["COD"];
    for (const m of allowed) {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = labels[m] || m;
      sel.append(opt);
    }
    if (preferredMethod && allowed.includes(preferredMethod)) {
      sel.value = preferredMethod;
    } else {
      sel.value = allowed.includes("COD") ? "COD" : allowed[0];
    }
    const hint = $("checkout-method-hint");
    if (!allowed.includes("MoMo")) {
      hint.textContent = "Kết nối hiện tại chỉ cho phép Thanh toán khi nhận hàng (COD).";
      hint.hidden = false;
    } else {
      hint.textContent = "";
      hint.hidden = true;
    }
  }

  function setCheckoutLocked(locked) {
    $("checkout-payment-method").disabled = Boolean(locked);
    $("checkout-submit").disabled = Boolean(locked);
  }

  function setMoMoDemoButtonsDisabled(disabled) {
    for (const id of ["momo-action-paid", "momo-action-cancel", "momo-action-fail", "momo-action-expire"]) {
      const b = $(id);
      if (b) b.disabled = Boolean(disabled);
    }
  }

  function syncCheckoutMethodUi() {
    const method = $("checkout-payment-method").value || "COD";
    const isMoMo = method === "MoMo";
    $("checkout-demo-note").hidden = true;
    const submitBtn = $("checkout-submit");
    if (!checkoutInFlight && !activePendingOpId) {
      const totalStr = pendingCheckout && pendingCheckout.total ? ` ${money(pendingCheckout.total)}` : "";
      submitBtn.textContent = isMoMo
        ? `Thanh toán bằng Ví MoMo${totalStr}`
        : `Xác nhận đặt đơn COD${totalStr}`;
    }

    const hint = $("checkout-method-hint");
    const allowed = supportedPaymentMethods.length ? supportedPaymentMethods : ["COD"];
    if (!allowed.includes("MoMo")) {
      hint.textContent = "Kết nối hiện tại chỉ cho phép Thanh toán khi nhận hàng (COD).";
      hint.hidden = false;
      return;
    }
    if (
      !checkoutInFlight &&
      !activePendingOpId &&
      method === "COD" &&
      userPreferences &&
      userPreferences.preferredPaymentMethod === "MoMo"
    ) {
      hint.replaceChildren();
      hint.append(document.createTextNode("Gợi ý theo hồ sơ của bạn: "));
      const switchBtn = el("button", "link-btn", "Chuyển sang Ví MoMo");
      switchBtn.type = "button";
      switchBtn.onclick = () => {
        $("checkout-payment-method").value = "MoMo";
        syncCheckoutMethodUi();
      };
      hint.append(switchBtn);
      hint.hidden = false;
    } else {
      hint.replaceChildren();
      hint.hidden = true;
    }
  }

  function paymentStatusLabel(status) {
    return ({ Paid: "Đã thanh toán", Pending: "Chưa thu tiền", Failed: "Thanh toán thất bại",
      Refunded: "Đã hoàn tiền", PartiallyRefunded: "Đã hoàn tiền một phần" })[status] || "Chưa xác minh";
  }

  function renderCheckoutOrderSuccess(orderCard) {
    const pm = orderCard.paymentMethod || orderCard.payment_method || "COD";
    const ps = orderCard.paymentStatus || orderCard.payment_status;
    const code = orderCard.orderCode || orderCard.order_code || orderCard.orderId || orderCard.order_id || "";
    const tx = orderCard.paymentTransactionId || orderCard.payment_transaction_id || "";

    $("checkout-momo-box").hidden = true;
    $("checkout-status-split").hidden = true;
    const st = $("checkout-status");
    if (pm === "MoMo") {
      st.textContent = ps === "Paid"
        ? `Thanh toán MoMo thành công, Mã đơn ${code}${tx ? `, Mã GD ${tx}` : ""}`
        : `Đã tạo đơn Ví MoMo, Mã đơn ${code}, ${paymentStatusLabel(ps)}`;
    } else {
      st.textContent = `Đã tạo đơn thành công, Mã đơn ${code}, COD, ${paymentStatusLabel(ps)}`;
    }
    st.className = "checkout-status is-ok";
    st.hidden = false;

    activePendingOpId = null;
    activePendingTaskId = null;
    setCheckoutLocked(true);
    $("checkout-submit").hidden = true;
    $("checkout-cancel").textContent = "Đóng";
  }

  function renderCheckoutPendingState(pendingOrder, taskId) {
    if (!pendingOrder) return;
    const pm = pendingOrder.payment_method || "COD";
    const pay = pendingOrder.payment || {};
    const opId = pendingOrder.operation_id || "";
    activePendingOpId = opId;
    activePendingTaskId = taskId || (pendingCheckout && pendingCheckout.taskId) || null;

    if (pm === "MoMo") {
      populatePaymentDropdown("MoMo");
      $("checkout-demo-note").hidden = true;
    }
    setCheckoutLocked(true);

    if (pm === "MoMo" && pay.status === "PENDING") {
      $("checkout-status").hidden = true;
      $("checkout-status-split").hidden = true;
      $("checkout-submit").hidden = true;
      $("checkout-momo-op").textContent = opId;
      $("checkout-momo-text").textContent =
        "Đang chờ xác nhận thanh toán qua Ví MoMo. Đơn hàng sẽ được tạo ngay sau khi thanh toán thành công.";
      $("checkout-momo-box").hidden = false;
      setMoMoDemoButtonsDisabled(momoActionBusy);
      $("checkout-cancel").textContent = "Đóng tạm";
      return;
    }

    if (pm === "MoMo" && pay.status === "PAID") {
      $("checkout-momo-box").hidden = true;
      $("checkout-status").hidden = true;
      $("checkout-submit").hidden = true;
      $("checkout-split-payment").textContent =
        `Thanh toán MoMo thành công${pay.transaction_id ? `, Mã GD ${pay.transaction_id}` : ""}`;
      $("checkout-split-order").textContent =
        `Tạo đơn hàng đang chờ xác nhận và đối soát (${opId}). Hệ thống không thanh toán lần hai.`;
      $("checkout-status-split").hidden = false;
      $("checkout-cancel").textContent = "Đóng";
      return;
    }

    $("checkout-momo-box").hidden = true;
    $("checkout-status-split").hidden = true;
    const st = $("checkout-status");
    st.textContent = "Đã gửi xác nhận, đang xử lý đơn (Thanh toán khi nhận hàng)";
    st.className = "checkout-status is-info";
    st.hidden = false;
    $("checkout-submit").hidden = true;
    $("checkout-cancel").textContent = "Đóng";
  }

  function renderCheckoutPaymentOutcome(outcome, canRetryCard) {
    if (!outcome) return;
    const stCode = String(outcome.status || "").toUpperCase();
    const map = {
      FAILED: { text: "Thanh toán Ví MoMo thất bại, Chưa tạo đơn, chưa thu tiền.", cls: "is-err" },
      EXPIRED: { text: "Giao dịch Ví MoMo đã hết hạn, Chưa tạo đơn, chưa thu tiền.", cls: "is-warn" },
      CANCELLED: { text: "Bạn đã hủy thanh toán Ví MoMo, Chưa tạo đơn, chưa thu tiền.", cls: "is-warn" },
    };
    const info = map[stCode];
    if (!info) return;

    $("checkout-momo-box").hidden = true;
    $("checkout-status-split").hidden = true;
    activePendingOpId = null;
    activePendingTaskId = null;

    const st = $("checkout-status");
    st.textContent = info.text;
    st.className = `checkout-status ${info.cls}`;
    st.hidden = false;

    if (canRetryCard) {
      $("checkout-submit").hidden = false;
      setCheckoutLocked(false);
      syncCheckoutMethodUi();
      $("checkout-cancel").textContent = "Để sau";
    } else {
      $("checkout-submit").hidden = true;
      setCheckoutLocked(true);
      $("checkout-cancel").textContent = "Đóng";
    }
  }

  function openCheckoutModal(card, existingPending) {
    pendingCheckout = card;
    lastConfirmCard = card;
    activePendingOpId = null;
    activePendingTaskId = null;

    $("checkout-product").textContent = cleanUiText(card.name || "Sản phẩm livestream");
    const brandText = card.brandName || card.shopName || lastTaskMeta.brand || "LiveHunt";
    $("checkout-brand").textContent = cleanUiText(brandText);

    const evUl = $("checkout-evidence");
    evUl.replaceChildren();
    for (const ev of card.evidence || []) evUl.append(el("li", "", cleanUiText(ev)));
    evUl.hidden = !(card.evidence && card.evidence.length);

    const orig =
      card.originalPrice ||
      (card.liveProductId && productOriginalPrices.get(card.liveProductId)) ||
      (card.name && productOriginalPrices.get(card.name)) ||
      null;
    if (orig && Number(orig) > Number(card.total || 0)) {
      $("checkout-orig").textContent = money(orig);
      $("checkout-orig-row").hidden = false;
    } else {
      $("checkout-orig-row").hidden = true;
    }

    $("checkout-voucher").textContent = card.voucherApplied ? card.voucherApplied : "Không áp mã";
    $("checkout-total").textContent = money(card.total);

    const st = $("checkout-status");
    st.hidden = true;
    st.className = "checkout-status";
    st.textContent = "";
    $("checkout-status-split").hidden = true;
    $("checkout-momo-box").hidden = true;

    const livePending = existingPending || (
      activeTask && activeTask.taskId === card.taskId && activeTask.pending_order
        ? activeTask.pending_order
        : null
    );
    populatePaymentDropdown(livePending ? livePending.payment_method : "COD");

    if (livePending) {
      renderCheckoutPendingState(livePending, card.taskId);
    } else {
      $("checkout-submit").hidden = false;
      setCheckoutLocked(false);
      syncCheckoutMethodUi();
      $("checkout-cancel").textContent = "Để sau";
    }
    $("checkout-modal").hidden = false;

    appendLog("MOMO", `Mở hộp xác nhận đơn, ${card.name || "Sản phẩm"}, ${money(card.total)}`);
  }

  function closeCheckoutModal() {
    $("checkout-modal").hidden = true;
    pendingCheckout = null;
  }

  async function submitCheckoutModal() {
    if (!pendingCheckout || checkoutInFlight || busy) return;
    const card = pendingCheckout;
    const method = $("checkout-payment-method").value || "COD";
    if (!supportedPaymentMethods.includes(method)) return;

    const submitBtn = $("checkout-submit");
    const st = $("checkout-status");
    checkoutInFlight = true;
    setCheckoutLocked(true);
    $("checkout-status-split").hidden = true;
    $("checkout-momo-box").hidden = true;

    if (method === "COD") {
      submitBtn.textContent = "Đang gửi xác nhận...";
      st.textContent = "Đã gửi xác nhận, đang xử lý đơn";
      st.className = "checkout-status is-info";
      st.hidden = false;
      appendLog("ORDER", `Gửi xác nhận đặt đơn COD, ${card.name || "Sản phẩm"}, ${money(card.total)}`);
    } else {
      submitBtn.textContent = "Đang khởi tạo Ví MoMo...";
      st.textContent = "Đang khởi tạo giao dịch Ví MoMo";
      st.className = "checkout-status is-info";
      st.hidden = false;
      appendLog("MOMO", `Khởi tạo thanh toán Ví MoMo, ${card.name || "Sản phẩm"}, ${money(card.total)}`);
    }

    try {
      const res = await sendTurn({
        action: {
          type: "confirm_card",
          payload: { taskId: card.taskId, cardId: card.cardId, paymentMethod: method },
        },
      });
      const msgs = (res && res.messages) || [];
      const orderCard = msgs.flatMap((m) => m.cards || []).find((c) => c.type === "order_card");
      if (orderCard) {
        renderCheckoutOrderSuccess(orderCard);
        return;
      }
      if (res && res.activeTask && res.activeTask.pending_order) {
        renderCheckoutPendingState(res.activeTask.pending_order, res.activeTask.taskId);
        return;
      }
      if (res && res.activeTask && res.activeTask.last_payment_outcome) {
        renderCheckoutPaymentOutcome(res.activeTask.last_payment_outcome, Boolean(res.activeTask.card));
        return;
      }
      const lastReply = msgs.length ? msgs[msgs.length - 1] : null;
      st.textContent = cleanUiText((lastReply && lastReply.text) || "Chưa thể tạo đơn, kiểm tra lại trạng thái thẻ.");
      st.className = "checkout-status is-err";
      st.hidden = false;
      const cardStillValid = Boolean(res && res.activeTask && res.activeTask.card && res.activeTask.card.card_id === card.cardId);
      if (cardStillValid) {
        setCheckoutLocked(false);
        submitBtn.hidden = false;
        syncCheckoutMethodUi();
      } else {
        setCheckoutLocked(true);
        submitBtn.hidden = true;
        $("checkout-cancel").textContent = "Đóng";
      }
    } catch (err) {
      st.textContent = `Chưa hoàn tất xác nhận, ${err.message}`;
      st.className = "checkout-status is-err";
      st.hidden = false;
      setCheckoutLocked(false);
      submitBtn.hidden = false;
      syncCheckoutMethodUi();
      appendLog("ERR", `Lỗi xác nhận đơn, ${err.message}`);
    } finally {
      checkoutInFlight = false;
    }
  }

  async function completeMoMoDemo(outcome) {
    if (momoActionBusy || !activePendingTaskId || !activePendingOpId) return;
    momoActionBusy = true;
    setMoMoDemoButtonsDisabled(true);
    $("checkout-momo-text").textContent =
      outcome === "paid"
        ? "Đang xác nhận thanh toán Ví MoMo và tạo đơn hàng..."
        : "Đang cập nhật trạng thái giao dịch Ví MoMo...";
    appendLog("MOMO", `Cập nhật giao dịch Ví MoMo, ${outcome}, ${activePendingOpId}`);

    try {
      const res = await api("POST", `/tasks/${encodeURIComponent(activePendingTaskId)}/payment/momo-demo`, {
        operationId: activePendingOpId,
        outcome,
        sessionId: sessionId || null,
      });
      if (res.message) renderMessage(res.message);
      if (Array.isArray(res.orders)) renderPlacedOrders(res.orders);
      if (res.preferences) applyPreferencesState(res.preferences);
      updateTaskState(res.activeTask || null);

      if (res.order) {
        renderCheckoutOrderSuccess(res.order);
        return;
      }
      if (res.activeTask && res.activeTask.pending_order) {
        renderCheckoutPendingState(res.activeTask.pending_order, activePendingTaskId);
        return;
      }
      renderCheckoutPaymentOutcome(
        res.payment || (res.activeTask && res.activeTask.last_payment_outcome) || { status: outcome.toUpperCase() },
        Boolean(res.activeTask && res.activeTask.card)
      );
    } catch (err) {
      const st = $("checkout-status");
      st.textContent = `Lỗi xử lý Ví MoMo, ${err.message}`;
      st.className = "checkout-status is-err";
      st.hidden = false;
      setMoMoDemoButtonsDisabled(false);
      appendLog("ERR", `Lỗi Ví MoMo, ${err.message}`);
    } finally {
      momoActionBusy = false;
    }
  }

  // ---- Action Buttons & Card Renderers ----

  function renderOrderCardContents(row, card) {
    row.replaceChildren();
    row.classList.add("order-card");
    const oid = card.orderId || "";
    if (oid) {
      row.dataset.orderId = oid;
      orderCardDataById.set(oid, card);
    }
    const status = (oid && orderStatusById.get(oid)) || card.status || "Pending";
    const pm = card.paymentMethod || "COD";
    const ps = card.paymentStatus;
    const isCancelled = status === "Cancelled" || status === "NotFound";
    row.classList.toggle("is-cancelled", isCancelled);

    const kicker = el("div", "deal-kicker");
    if (status === "Cancelled") {
      kicker.append(el("span", "", "ĐƠN HÀNG ĐÃ HỦY"));
    } else if (status === "NotFound") {
      kicker.append(el("span", "", "ĐƠN HÀNG KHÔNG TỒN TẠI"));
    } else if (pm === "MoMo" && ps === "Paid") {
      kicker.append(el("span", "", "THANH TOÁN MOMO THÀNH CÔNG"));
    } else {
      kicker.append(el("span", "", "ĐẶT ĐƠN THÀNH CÔNG"));
    }
    kicker.append(el("span", "mono", card.orderCode || ORDER_STATUS_LABEL[status] || "Đã cập nhật"));
    row.append(kicker);
    row.append(el("div", "price-final", money(card.total)));

    if (status === "Cancelled") {
      row.append(el("div", "card-meta", "Đã hủy đơn, Đã hoàn kho"));
    } else if (status === "NotFound") {
      row.append(el("div", "card-meta", "Đơn hàng không còn tồn tại trên hệ thống"));
    } else if (pm === "MoMo") {
      const txPart = card.paymentTransactionId ? `, Mã GD ${card.paymentTransactionId}` : "";
      row.append(el("div", "card-meta", `Ví MoMo, ${paymentStatusLabel(ps)}${txPart}`));
    } else {
      row.append(el("div", "card-meta", `Thanh toán khi nhận hàng, ${paymentStatusLabel(ps)} (${ORDER_STATUS_LABEL[status] || "Đang cập nhật"})`));
    }
  }

  function applyOrderUpdate(update) {
    if (!update || !update.orderId) return;
    const oid = String(update.orderId);
    const status = String(update.status || "Cancelled");
    const cancellable = update.cancellable !== undefined
      ? Boolean(update.cancellable)
      : !NON_CANCELLABLE_ORDER_STATUSES.has(status);
    orderStatusById.set(oid, status);

    for (const row of document.querySelectorAll("#messages .card-row.order-card")) {
      if (row.dataset.orderId === oid) {
        const prev = orderCardDataById.get(oid) || { orderId: oid };
        renderOrderCardContents(row, Object.assign({}, prev, { status }));
      }
    }

    if (!cancellable || NON_CANCELLABLE_ORDER_STATUSES.has(status)) {
      for (const btn of document.querySelectorAll("button[data-cancel-order-id]")) {
        if (btn.dataset.cancelOrderId === oid) {
          btn.remove();
        }
      }
    }

    let touched = false;
    cachedOrders = cachedOrders.map((o) => {
      if (String(o.orderId || "") === oid) {
        touched = true;
        return Object.assign({}, o, { status, cancellable });
      }
      return o;
    });
    if (touched) renderPlacedOrders(cachedOrders);
  }

  async function triggerCancelOrder(oid, payload, fallbackLabel) {
    if (!oid || busy || cancellingOrderIds.has(oid)) return;
    cancellingOrderIds.add(oid);
    const related = Array.from(document.querySelectorAll("button[data-cancel-order-id]"))
      .filter((b) => b.dataset.cancelOrderId === oid);
    for (const b of related) {
      b.disabled = true;
      b.textContent = "Đang hủy đơn...";
    }
    try {
      const res = await sendTurn({ action: { type: "cancel_order", payload: payload || { orderId: oid } } });
      if (res && res.orderUpdate) {
        applyOrderUpdate(res.orderUpdate);
      } else {
        for (const b of related) {
          if (b.isConnected) {
            b.disabled = false;
            b.textContent = fallbackLabel || "Hủy đơn";
          }
        }
      }
    } catch (_) {
      for (const b of related) {
        if (b.isConnected) {
          b.disabled = false;
          b.textContent = fallbackLabel || "Hủy đơn";
        }
      }
    } finally {
      cancellingOrderIds.delete(oid);
    }
  }

  function makeActionButton(act, cardCtx) {
    let label = cleanUiText(act.label);
    let style = act.style || "ghost";
    if (act.actionType === "confirm_card") {
      label = "Thanh toán 1 chạm qua MoMo";
      style = "primary";
    } else if (act.actionType === "navigate") {
      label = label === "Mở live" ? "Xem Live gốc" : label;
      style = "ghost";
    } else if (act.actionType === "cancel_order") {
      const oid = String((act.payload && act.payload.orderId) || (cardCtx && cardCtx.orderId) || "");
      const effStatus = (oid && orderStatusById.get(oid)) || (cardCtx && cardCtx.status) || "";
      if (NON_CANCELLABLE_ORDER_STATUSES.has(effStatus)) {
        return null;
      }
      const btn = el("button", `btn ${style} sm`, label);
      btn.type = "button";
      btn.dataset.cancelOrderId = oid;
      btn.onclick = () => triggerCancelOrder(oid, act.payload || { orderId: oid }, label);
      return btn;
    }

    const btn = el("button", `btn ${style} sm`, label);
    btn.type = "button";
    btn.onclick = () => {
      if (act.actionType === "confirm_card" && cardCtx) {
        openCheckoutModal(cardCtx);
        return;
      }
      if (act.actionType === "navigate") {
        openLiveOrigin((act.payload || {}).path || "/");
        return;
      }
      sendTurn({ action: { type: act.actionType, payload: act.payload || {} } }).catch(() => {});
    };
    return btn;
  }

  function renderCard(card, msgActions) {
    const row = el("div", "card-row");

    if (card.type === "live_card") {
      if (card.liveId) lastTaskMeta.liveId = card.liveId;
      if (card.creatorName || card.shopName) lastTaskMeta.brand = card.creatorName || card.shopName;

      const head = el("div", "card-head");
      head.append(el("div", "card-title", cleanUiText(card.title)));
      const st = card.status === "live"
        ? el("span", "tag live", "LIVE")
        : el("span", "tag sched", card.scheduledAtText ? `LỊCH ${card.scheduledAtText}` : "SẮP PHÁT");
      head.append(st);
      row.append(head);

      const metaLine = card.creatorName && card.shopName && card.creatorName !== card.shopName
        ? `${card.creatorName}, ${card.shopName}`
        : (card.creatorName || card.shopName || "");
      row.append(el("div", "card-meta", cleanUiText(metaLine)));

      const tags = el("div", "tag-row");
      if (card.isFavorite) tags.append(el("span", "tag momo", "KOC ƯU TIÊN"));
      for (const label of LiveHuntFormat.reasons(card.reasons)) tags.append(el("span", "tag neutral", label));
      if (tags.childNodes.length) row.append(tags);
    } else if (card.type === "product_card") {
      if (card.liveId) lastTaskMeta.liveId = card.liveId;
      if (card.hostName || card.shopName) lastTaskMeta.brand = card.hostName || card.shopName;
      if (card.originalPrice) {
        if (card.liveProductId) productOriginalPrices.set(card.liveProductId, card.originalPrice);
        if (card.name) productOriginalPrices.set(card.name, card.originalPrice);
      }

      const head = el("div", "card-head");
      head.append(el("div", "card-title", cleanUiText(card.name)));
      if (card.isPinned) head.append(el("span", "tag live", "ĐANG GHIM"));
      else if (card.liveStatus === "scheduled") head.append(el("span", "tag sched", "SẮP LIVE"));
      row.append(head);

      const subInfo = [card.hostName || card.shopName, card.liveTitle].filter(Boolean).join(", ");
      row.append(el("div", "card-meta", cleanUiText(subInfo)));

      const priceLine = el("div", "price-line");
      if (card.originalPrice > card.price) {
        priceLine.append(el("span", "price-orig", money(card.originalPrice)));
      }
      priceLine.append(el("span", "price-final", money(card.price)));
      if (card.discountPct > 0) priceLine.append(el("span", "tag ok", `-${card.discountPct}%`));
      priceLine.append(el("span", "card-meta", `Còn ${card.stock}`));
      row.append(priceLine);

      const tags = el("div", "tag-row");
      if (card.isFavoriteCreator) tags.append(el("span", "tag momo", "KOC ƯU TIÊN"));
      for (const label of LiveHuntFormat.reasons(card.reasons)) tags.append(el("span", "tag ok", label));
      for (const [key, value] of Object.entries(card.attributes || {})) {
        const label = LiveHuntFormat.attribute(key, value);
        if (label) tags.append(el("span", "tag neutral", label));
      }
      if (tags.childNodes.length) row.append(tags);
    } else if (card.type === "profile_card") {
      row.classList.add("profile-card");
      const kicker = el("div", "deal-kicker");
      kicker.append(el("span", "", "HỒ SƠ MUA SẮM CÁ NHÂN"));
      kicker.append(el("span", "tag momo", card.preferredPaymentMethod === "MoMo" ? "ƯU TIÊN VÍ MOMO" : "ƯU TIÊN COD"));
      row.append(kicker);

      const summaryParts = [];
      if ((card.preferredCategories || []).length) summaryParts.push(`Ngành hàng: ${card.preferredCategories.join(", ")}`);
      if (card.defaultMaxTotalVnd) summaryParts.push(`Ngân sách mặc định: ≤ ${money(card.defaultMaxTotalVnd)}`);
      summaryParts.push(card.defaultCloseMode === "auto_order" ? "Chế độ: Tự động đặt COD" : "Chế độ: Hỏi trước khi đặt");
      if (card.favoriteCount > 0) summaryParts.push(`${card.favoriteCount} KOC yêu thích`);
      row.append(el("div", "card-meta", cleanUiText(summaryParts.join(", "))));

      const tags = el("div", "tag-row");
      for (const label of (card.specLabels || []).map(LiveHuntFormat.condition).filter(Boolean)) {
        tags.append(el("span", "tag ok", label));
      }
      if (card.totalOrders > 0) {
        const avgTxt = card.avgOrderVnd ? `, TB ${money(card.avgOrderVnd)}` : "";
        tags.append(el("span", "tag neutral", `Đã học từ ${card.totalOrders} đơn${avgTxt}`));
      }
      if (tags.childNodes.length) row.append(tags);
    } else if (card.type === "creator_card") {
      const head = el("div", "card-head");
      head.append(el("div", "card-title", cleanUiText(card.name)));
      head.append(card.activeLiveCount
        ? el("span", "tag live", `LIVE (${card.activeLiveCount})`)
        : el("span", "tag neutral", "OFFLINE"));
      row.append(head);
      const rating = card.rating ? `, Đánh giá ${card.rating}` : "";
      row.append(el("div", "card-meta", cleanUiText(`${card.shopName}${rating}`)));
    } else if (card.type === "draft_card") {
      currentDraft = Object.assign({}, currentDraft, card);
      if (card.liveId) lastTaskMeta.liveId = card.liveId;
      updateContextPanel();

      const kicker = el("div", "deal-kicker");
      kicker.append(el("span", "", "CẤU HÌNH SĂN DEAL"));
      kicker.append(el("span", "tag neutral", card.closeMode === "auto_order" ? "TỰ ĐỘNG" : "XÁC NHẬN 1 CHẠM"));
      row.append(kicker);

      row.append(el("div", "card-title", cleanUiText(card.targetProductName || "Sản phẩm khớp nhu cầu")));
      const meta = [
        card.liveTitle ? `Live: ${card.liveTitle}` : null,
        `Ngân sách: ${card.maxTotalVnd ? money(card.maxTotalVnd) : "Chưa đặt"}`,
        `SL: ${card.quantity || 1}`,
      ].filter(Boolean);
      row.append(el("div", "card-meta", cleanUiText(meta.join(", "))));
      if ((card.specLabels || []).length) {
        const tags = el("div", "tag-row");
        for (const label of card.specLabels.map(LiveHuntFormat.condition).filter(Boolean)) {
          tags.append(el("span", "tag ok", label));
        }
        if (tags.childNodes.length) row.append(tags);
      }
    } else if (card.type === "confirm_card") {
      row.classList.add("deal-card");
      const kicker = el("div", "deal-kicker");
      kicker.append(el("span", "", "DEAL KHỚP ĐIỀU KIỆN"));
      if (card.voucherApplied) {
        kicker.append(el("span", "voucher-badge", `VOUCHER ${card.voucherApplied}`));
      }
      row.append(kicker);

      row.append(el("div", "card-title", cleanUiText(card.name || "Sản phẩm đề xuất")));
      row.append(el("div", "card-meta", cleanUiText(card.brandName || card.shopName || lastTaskMeta.brand || "LiveHunt")));

      const priceLine = el("div", "price-line");
      const orig =
        card.originalPrice ||
        (card.liveProductId && productOriginalPrices.get(card.liveProductId)) ||
        (card.name && productOriginalPrices.get(card.name)) ||
        null;
      if (orig && Number(orig) > Number(card.total || 0)) {
        priceLine.append(el("span", "price-orig", money(orig)));
      }
      priceLine.append(el("span", "price-final", money(card.total)));
      row.append(priceLine);

      if ((card.evidence || []).length) {
        const ul = el("ul", "evidence-list");
        for (const ev of card.evidence) ul.append(el("li", "", cleanUiText(ev)));
        row.append(ul);
      }

      const actWrap = el("div", "actions");
      const payBtn = el("button", "btn primary sm", "Thanh toán 1 chạm qua MoMo");
      payBtn.type = "button";
      payBtn.onclick = () => openCheckoutModal(card);
      actWrap.append(payBtn);

      const liveHref = livePathFor(card.liveId);
      const viewLiveBtn = el("button", "btn ghost sm", "Xem Live gốc");
      viewLiveBtn.type = "button";
      viewLiveBtn.disabled = !liveHref;
      viewLiveBtn.onclick = () => openLiveOrigin(liveHref);
      actWrap.append(viewLiveBtn);

      const rejectAct = (msgActions || []).find((a) => a.actionType === "reject_card");
      if (rejectAct) {
        const rejBtn = el("button", "btn link sm", "Từ chối");
        rejBtn.type = "button";
        rejBtn.onclick = () => sendTurn({ action: { type: "reject_card", payload: rejectAct.payload || { taskId: card.taskId, cardId: card.cardId } } }).catch(() => {});
        actWrap.append(rejBtn);
      }
      row.append(actWrap);
      return row;
    } else if (card.type === "payment_status_card") {
      const pst = String(card.paymentStatus || "").toUpperCase();
      row.classList.add("payment-card");
      if (pst === "FAILED" || pst === "EXPIRED" || pst === "CANCELLED") row.classList.add("is-err");
      if (pst === "PAID" && card.orderStatus === "PENDING") row.classList.add("is-split");

      const kicker = el("div", "deal-kicker");
      kicker.append(el("span", "", card.paymentMethod === "MoMo" || card.isDemo ? "VÍ MOMO" : "THANH TOÁN"));
      kicker.append(el("span", "mono", card.operationId || pst));
      row.append(kicker);

      if (pst === "PAID" && card.orderStatus === "PENDING") {
        const split = el("div", "payment-split-row");
        split.append(el("div", "checkout-status is-ok", `Thanh toán MoMo thành công${card.transactionId ? `, Mã GD ${card.transactionId}` : ""}`));
        split.append(el("div", "checkout-status is-warn", "Tạo đơn hàng đang chờ xác nhận và đối soát, không thanh toán lần hai."));
        row.append(split);
      } else if (pst === "PENDING") {
        row.append(el("div", "card-meta", "Đang chờ xác nhận thanh toán qua Ví MoMo. Chưa tạo đơn."));
        const actWrap = el("div", "actions");
        const resumeBtn = el("button", "btn primary sm", "Mở hộp xác nhận Ví MoMo");
        resumeBtn.type = "button";
        resumeBtn.onclick = () => {
          const baseCard = lastConfirmCard || {
            taskId: card.taskId,
            cardId: activeTask && activeTask.card ? activeTask.card.card_id : null,
            name: (activeTask && activeTask.candidate) || "Đơn hàng livestream",
            total: (activeTask && activeTask.pending_order && activeTask.pending_order.expected_total) || 0,
            voucherApplied: activeTask && activeTask.card ? activeTask.card.voucher_applied : null,
            evidence: activeTask && activeTask.card ? activeTask.card.evidence : [],
          };
          const pendObj = (activeTask && activeTask.pending_order) || {
            operation_id: card.operationId,
            payment_method: "MoMo",
            payment: { status: "PENDING", transaction_id: card.transactionId, is_demo: true },
          };
          openCheckoutModal(baseCard, pendObj);
        };
        actWrap.append(resumeBtn);
        row.append(actWrap);
      } else {
        const labels = {
          FAILED: "Thanh toán Ví MoMo thất bại, Chưa tạo đơn, Chưa thu tiền",
          EXPIRED: "Giao dịch Ví MoMo hết hạn, Chưa tạo đơn, Chưa thu tiền",
          CANCELLED: "Người mua đã hủy thanh toán Ví MoMo, Chưa tạo đơn, Chưa thu tiền",
        };
        row.append(el("div", "card-meta", labels[pst] || cleanUiText(card.message) || `Trạng thái thanh toán: ${pst}`));
      }
      return row;
    } else if (card.type === "order_card") {
      renderOrderCardContents(row, card);
    }

    if ((card.actions || []).length) {
      const actWrap = el("div", "actions");
      for (const a of card.actions) {
        const b = makeActionButton(a, card);
        if (b) actWrap.append(b);
      }
      if (actWrap.childNodes.length) row.append(actWrap);
    }
    return row;
  }

  function renderMessage(msg, opts = {}) {
    const isHistory = Boolean(opts.isHistory);
    if (!msg || (msg.id && renderedIds.has(msg.id))) return;
    if (msg.id) {
      renderedIds.add(msg.id);
      lastMsgId = Math.max(lastMsgId, msg.id);
    }

    const role = msg.role || "assistant";
    if (role === "event" && msg.text) {
      appendLog(classifyLogTag(msg.text, "SDK"), LiveHuntFormat.timeline(msg.text), msg.createdAt);
    }

    const cards = msg.cards || [];
    const confirmCard = cards.find((c) => c.type === "confirm_card");
    if (confirmCard) {
      lastConfirmCard = confirmCard;
      const voucherNote = confirmCard.voucherApplied ? `, Voucher ${confirmCard.voucherApplied}` : "";
      appendLog("DEAL", `Bắt được deal khớp, ${confirmCard.name || "Sản phẩm"}, ${money(confirmCard.total)}${voucherNote}`, msg.createdAt);
      if (!isHistory) loadCartAndOrders({ includeOrders: false }).catch(() => {});
    }
    const orderCard = cards.find((c) => c.type === "order_card");
    if (orderCard) {
      if (orderCard.orderId && orderCard.status) {
        orderStatusById.set(orderCard.orderId, orderCard.status);
      }
      if (!isHistory) {
        const pmLabel = (orderCard.paymentMethod || "COD") === "MoMo" ? "Ví MoMo" : "COD";
        appendLog("ORDER", `Đơn ${orderCard.orderCode || ""} (${pmLabel}) tạo thành công, ${money(orderCard.total)}`, msg.createdAt);
        if (pendingCheckout && !$("checkout-modal").hidden) {
          renderCheckoutOrderSuccess(orderCard);
        }
        loadCartAndOrders().catch(() => {});
      }
    }

    const wrap = el("div", `msg ${role}`);
    if (role === "assistant") {
      const head = el("div", "msg-head");
      const icon = el("img", "msg-avatar");
      icon.src = "/static/mo-live-avatar.webp";
      icon.alt = "";
      head.append(icon, el("span", "msg-label", "Mo:Live"));
      wrap.append(head);
    }

    if (msg.text) {
      const bubble = el("div", "bubble");
      const cleanStr = cleanUiText(role === "event" ? LiveHuntFormat.timeline(msg.text) : msg.text);
      const parts = cleanStr.split(/(\*\*[^*]+\*\*)/g);
      for (const part of parts) {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          bubble.append(el("strong", "", part.slice(2, -2)));
        } else if (part) {
          bubble.append(document.createTextNode(part));
        }
      }
      wrap.append(bubble);
    }

    if (cards.length) {
      const cardsWrap = el("div", "cards");
      for (const c of cards) cardsWrap.append(renderCard(c, msg.actions));
      wrap.append(cardsWrap);
    }

    const remainingActions = (msg.actions || []).filter((a) => {
      if (confirmCard && (a.actionType === "confirm_card" || a.actionType === "reject_card")) return false;
      return true;
    });
    if (remainingActions.length) {
      const actWrap = el("div", "actions msg-actions");
      for (const a of remainingActions) {
        const b = makeActionButton(a, confirmCard || cards[0]);
        if (b) actWrap.append(b);
      }
      if (actWrap.childNodes.length) wrap.append(actWrap);
    }

    $("messages").append(wrap);
    const scroller = $("messages-scroll");
    scroller.scrollTop = scroller.scrollHeight;
  }

  // ---- Personalization Profile & KOL/KOC Favorites Picker ----

  function formatShortVnd(v) {
    const n = Number(v || 0);
    if (n >= 1_000_000) {
      const m = n / 1_000_000;
      return `${Number.isInteger(m) ? m : m.toFixed(1).replace(".", ",")}tr`;
    }
    if (n >= 1_000) return `${Math.round(n / 1_000)}k`;
    return `${n}đ`;
  }

  function applyPreferencesState(prefs) {
    if (!prefs || typeof prefs !== "object") return;
    userPreferences = prefs;
    const favs = prefs.favoriteCreators || [];
    const cats = prefs.preferredCategories || [];
    const specs = prefs.preferredSpecs || {};
    const stats = prefs.learnedStats || {};

    favoriteNames = favs.map((f) => f.name || f.shopName).filter(Boolean);
    $("koc-toggle-count").textContent = String(favs.length);

    // Sync profile form inputs
    $("pref-budget").value = prefs.defaultMaxTotalVnd ? String(prefs.defaultMaxTotalVnd) : "";
    $("pref-payment").value = prefs.preferredPaymentMethod === "MoMo" ? "MoMo" : "COD";
    $("pref-close-mode").value = prefs.defaultCloseMode === "auto_order" ? "auto_order" : "confirm_first";
    $("pref-size").value = specs.size ? String(specs.size) : "";
    $("pref-color").value = specs.color ? String(specs.color) : "";
    $("pref-capacity").value = specs.capacity_liter ? String(specs.capacity_liter) : "";

    const catSet = new Set(cats.map((c) => String(c).toLowerCase()));
    for (const chip of document.querySelectorAll(".pref-cat-chip")) {
      const label = (chip.dataset.prefCat || "").toLowerCase();
      chip.classList.toggle("is-active", catSet.has(label));
    }

    // Sync learned stats badge
    const learnedEl = $("pref-learned-note");
    const learnedBits = [];
    if (Number(stats.totalOrders || 0) > 0) {
      learnedBits.push(`Đã tự học từ ${stats.totalOrders} đơn`);
      if (stats.avgOrderVnd) learnedBits.push(`TB ${money(stats.avgOrderVnd)}`);
    } else if (Number(stats.huntsCount || 0) > 0) {
      learnedBits.push(`Đã học từ ${stats.huntsCount} phiên săn deal`);
    }
    if (learnedBits.length) {
      learnedEl.textContent = learnedBits.join(", ");
      learnedEl.hidden = false;
    } else {
      learnedEl.hidden = true;
    }

    // Personalize the primary quick-prompt chip dynamically
    const prefChip = $("quick-pref-chip");
    if (prefChip) {
      if (cats.length || specs.size || specs.color || specs.capacity_liter || prefs.defaultMaxTotalVnd) {
        prefChip.hidden = false;
        const topic = cats[0] || "Deal hợp gu";
        const specTxt = specs.size
          ? ` size ${specs.size}`
          : (specs.capacity_liter ? ` ≥ ${specs.capacity_liter}L` : "");
        const budgetTxt = prefs.defaultMaxTotalVnd ? ` ≤ ${formatShortVnd(prefs.defaultMaxTotalVnd)}` : "";
        prefChip.textContent = `${topic}${specTxt}${budgetTxt}`;
        const promptParts = [`Tìm ${topic.toLowerCase()}`];
        if (specs.size) promptParts.push(`size ${specs.size}`);
        if (specs.color) promptParts.push(`màu ${specs.color}`);
        if (specs.capacity_liter) promptParts.push(`dung tích ít nhất ${specs.capacity_liter} lít`);
        if (prefs.defaultMaxTotalVnd) promptParts.push(`dưới ${money(prefs.defaultMaxTotalVnd)}`);
        prefChip.dataset.prompt = promptParts.join(" ");
      } else {
        prefChip.hidden = true;
        prefChip.textContent = "";
        delete prefChip.dataset.prompt;
      }
    }

    updateContextPanel();
  }

  async function saveProfilePreferences() {
    const saveBtn = $("pref-save-btn");
    const statusEl = $("pref-save-status");
    const cats = [];
    for (const chip of document.querySelectorAll(".pref-cat-chip.is-active")) {
      if (chip.dataset.prefCat) cats.push(chip.dataset.prefCat);
    }
    const rawBudget = Number($("pref-budget").value || 0);
    const specs = {};
    const sz = $("pref-size").value.trim();
    if (sz) specs.size = sz.length <= 4 ? sz.toUpperCase() : sz;
    const col = $("pref-color").value.trim();
    if (col) specs.color = col;
    const rawCap = Number($("pref-capacity").value || 0);
    if (rawCap > 0) specs.capacity_liter = Number.isInteger(rawCap) ? rawCap : rawCap;

    saveBtn.disabled = true;
    statusEl.textContent = "Đang lưu...";
    try {
      const updated = await api("PUT", "/me/preferences", {
        preferredCategories: cats,
        defaultMaxTotalVnd: rawBudget > 0 ? Math.round(rawBudget) : null,
        preferredPaymentMethod: $("pref-payment").value === "MoMo" ? "MoMo" : "COD",
        defaultCloseMode: $("pref-close-mode").value === "auto_order" ? "auto_order" : "confirm_first",
        preferredSpecs: specs,
        merge: false,
      });
      applyPreferencesState(updated);
      statusEl.textContent = "Đã lưu hồ sơ";
      appendLog("SDK", "Đã cập nhật hồ sơ mua sắm cá nhân");
      setTimeout(() => { if (statusEl.textContent === "Đã lưu hồ sơ") statusEl.textContent = ""; }, 2500);
    } catch (err) {
      statusEl.textContent = `Lỗi: ${err.message}`;
    } finally {
      saveBtn.disabled = false;
    }
  }

  async function resetProfilePreferences() {
    const btn = $("pref-reset-btn");
    const statusEl = $("pref-save-status");
    btn.disabled = true;
    try {
      const updated = await api("DELETE", "/me/preferences/profile");
      applyPreferencesState(updated);
      statusEl.textContent = "Đã đặt lại hồ sơ";
      appendLog("SDK", "Đã đặt lại hồ sơ cá nhân hóa");
      setTimeout(() => { if (statusEl.textContent === "Đã đặt lại hồ sơ") statusEl.textContent = ""; }, 2500);
    } catch (err) {
      statusEl.textContent = `Lỗi: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  async function refreshFavoritesSummary() {
    try {
      const prefs = await api("GET", "/me/preferences");
      applyPreferencesState(prefs);
    } catch (_) {}
  }

  async function loadCreators() {
    const q = $("creator-q").value.trim();
    const list = $("creators-list");
    if (!list.childNodes.length) {
      list.replaceChildren(el("div", "koc-empty", "Đang tải danh sách KOL/KOC..."));
    }
    try {
      const data = await api("GET", `/discovery/creators${q ? `?q=${encodeURIComponent(q)}` : ""}`);
      list.replaceChildren();
      const creators = data.creators || [];
      if (!q) {
        const favs = creators.filter((c) => c.isFavorite);
        favoriteNames = favs.map((c) => c.name || c.shopName).filter(Boolean);
        $("koc-toggle-count").textContent = String(favs.length);
        updateContextPanel();
      }
      if (!creators.length) {
        list.append(el("div", "koc-empty", q ? `Không tìm thấy KOC khớp "${q}".` : "Chưa có KOL/KOC nào trên sàn."));
        return;
      }

      for (const c of creators) {
        const row = el("div", "koc-row");

        const info = el("div", "koc-info");
        info.title = "Bấm để xem lịch live của KOC này";
        info.onclick = () => {
          appendLog("KOC", `Xem lịch live của ${c.name}`);
          sendTurn({ action: { type: "discover_lives", payload: { status: "live,scheduled", hostId: c.kind === "host" ? c.creatorId : null, shopId: c.shopId } } }).catch(() => {});
        };

        const nameLine = el("div", "koc-name-line");
        nameLine.append(el("span", "koc-name", cleanUiText(c.name)));
        if (c.activeLiveCount > 0) {
          nameLine.append(el("span", "tag live", "LIVE"));
        } else if (c.upcomingLiveCount > 0) {
          nameLine.append(el("span", "tag sched", "SẮP LIVE"));
        } else {
          nameLine.append(el("span", "tag neutral", "OFFLINE"));
        }
        info.append(nameLine);

        const subParts = [c.shopName];
        if (c.rating) subParts.push(`Đánh giá ${c.rating}`);
        if (c.activeLiveCount > 0) subParts.push(`${c.activeLiveCount} phòng đang phát`);
        else if (c.upcomingLiveCount > 0) subParts.push(`${c.upcomingLiveCount} lịch sắp tới`);
        info.append(el("div", "koc-sub", cleanUiText(subParts.filter(Boolean).join(", "))));

        const sw = el("label", "switch");
        sw.title = c.isFavorite ? "Đang ưu tiên (bấm để bỏ)" : "Chọn ưu tiên KOC";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = Boolean(c.isFavorite);
        chk.setAttribute("aria-label", `Ưu tiên ${c.name}`);
        chk.onchange = async () => {
          chk.disabled = true;
          try {
            const res = await api("POST", "/me/favorites", {
              creatorId: c.creatorId,
              kind: c.kind,
              name: c.name,
              shopId: c.shopId,
              shopName: c.shopName,
            });
            appendLog("KOC", `${res.added ? "Đã chọn" : "Đã bỏ"} KOC ưu tiên, ${c.name}`);
            await refreshFavoritesSummary();
            await loadCreators();
          } catch (err) {
            chk.checked = !chk.checked;
            appendLog("ERR", `Không cập nhật được KOC ${c.name}, ${err.message}`);
          } finally {
            chk.disabled = false;
          }
        };
        sw.append(chk, el("span", "switch-track"));

        row.append(info, sw);
        list.append(row);
      }
    } catch (err) {
      list.replaceChildren(el("div", "koc-empty", `Chưa tải được danh sách KOC, ${err.message}`));
    }
  }

  // ---- Live Cart & Placed Orders Panel ----

  const ORDER_STATUS_LABEL = {
    Waiting: "CHỜ THANH TOÁN",
    Pending: "CHỜ XÁC NHẬN",
    Processing: "ĐANG ĐÓNG GÓI",
    Packed: "ĐÃ ĐÓNG GÓI",
    Shipped: "CHỜ VẬN CHUYỂN",
    OnDelivere: "ĐANG GIAO HÀNG",
    Delivered: "ĐÃ GIAO",
    Completed: "HOÀN THÀNH",
    Cancelled: "ĐÃ HỦY",
    Returning: "TRẢ HÀNG",
    Refunded: "ĐÃ HOÀN TIỀN",
    NotFound: "KHÔNG TỒN TẠI",
  };

  function updateOrdersBadges() {
    const activeOrders = cachedOrders.filter((o) => o && o.status !== "Cancelled" && o.status !== "NotFound").length;
    const cartQty = Number((cachedCart && cachedCart.totalItems) || 0);
    const combined = activeOrders + cartQty;
    $("orders-toggle-count").textContent = String(combined);
    $("cart-count-tag").textContent = String(cartQty);
    $("orders-count-tag").textContent = String(cachedOrders.length);
  }

  function renderLiveCart(cart) {
    cachedCart = cart || { liveId: null, liveTitle: null, hasScope: true, items: [], totalItems: 0, totalAmount: 0 };
    const list = $("live-cart-list");
    const meta = $("cart-live-meta");
    const foot = $("live-cart-footer");
    list.replaceChildren();

    if (cachedCart.liveTitle) {
      meta.textContent = `Phiên live: ${cleanUiText(cachedCart.liveTitle)}`;
      meta.hidden = false;
    } else {
      meta.hidden = true;
    }

    const items = Array.isArray(cachedCart.items) ? cachedCart.items : [];
    if (!cachedCart.hasScope) {
      foot.hidden = true;
      list.append(el("div", "koc-empty", "Kết nối hiện tại chưa cấp quyền giỏ live trên nền tảng."));
      updateOrdersBadges();
      return;
    }
    if (!items.length) {
      foot.hidden = true;
      const msg = cachedCart.liveId
        ? "Giỏ hàng trong phiên live này đang trống."
        : "Chọn một phiên live hoặc bắt đầu săn deal để xem giỏ hàng live.";
      list.append(el("div", "koc-empty", msg));
      updateOrdersBadges();
      return;
    }

    for (const it of items) {
      const row = el("div", "cart-item-row");
      const top = el("div", "cart-item-top");
      top.append(el("div", "cart-item-name", cleanUiText(it.name || "Sản phẩm")));
      top.append(el("span", "placed-order-total", money(it.lineTotal || (it.price * it.quantity))));
      row.append(top);
      const sub = el("div", "cart-item-meta");
      const stockTxt = it.stock !== null && it.stock !== undefined ? `, Còn ${it.stock}` : "";
      sub.append(el("span", "", `SL ${it.quantity}, Đơn giá ${money(it.price)}${stockTxt}`));
      row.append(sub);
      list.append(row);
    }
    $("live-cart-total").textContent = money(cachedCart.totalAmount || 0);
    foot.hidden = false;
    updateOrdersBadges();
  }

  function renderPlacedOrders(orders) {
    cachedOrders = Array.isArray(orders) ? orders : [];
    const list = $("placed-orders-list");
    list.replaceChildren();

    if (!cachedOrders.length) {
      list.append(el("div", "koc-empty", "Chưa có đơn hàng nào được đặt trong phiên này."));
      updateOrdersBadges();
      return;
    }

    for (const od of cachedOrders) {
      const oid = String(od.orderId || "");
      const status = (oid && orderStatusById.get(oid)) || od.status || "Pending";
      if (oid) orderStatusById.set(oid, status);
      const isCancelled = status === "Cancelled" || status === "NotFound";
      const cancellable = !NON_CANCELLABLE_ORDER_STATUSES.has(status) && od.cancellable !== false;
      const pm = od.paymentMethod || "COD";
      const ps = od.paymentStatus;

      const row = el("div", `placed-order-row${isCancelled ? " is-cancelled" : ""}`);
      const top = el("div", "placed-order-top");
      top.append(el("div", "placed-order-name", cleanUiText(od.productName || "Đơn hàng livestream")));
      top.append(el("span", "placed-order-total", money(od.total)));
      row.append(top);

      const meta = el("div", "placed-order-meta");
      const pmTxt = `${pm === "MoMo" ? "Ví MoMo" : "COD"}, ${paymentStatusLabel(ps)}`;
      const codeTxt = od.orderCode ? `${od.orderCode}, ` : "";
      meta.append(el("span", "", cleanUiText(`${codeTxt}${pmTxt}`)));
      row.append(meta);

      const foot = el("div", "placed-order-foot");
      const badgeCls = isCancelled ? "neutral" : (status === "Delivered" || status === "Completed" || ps === "Paid" ? "ok" : "momo");
      foot.append(el("span", `tag ${badgeCls}`, ORDER_STATUS_LABEL[status] || "Đang cập nhật"));

      if (cancellable && oid) {
        const cancelBtn = el("button", "btn ghost xs", "Hủy đơn");
        cancelBtn.type = "button";
        cancelBtn.dataset.cancelOrderId = oid;
        cancelBtn.onclick = () => triggerCancelOrder(oid, { taskId: od.taskId, orderId: oid }, "Hủy đơn");
        foot.append(cancelBtn);
      } else if (od.createdAt) {
        foot.append(el("span", "log-time", fmtTime(od.createdAt)));
      }
      row.append(foot);
      list.append(row);
    }
    updateOrdersBadges();
  }

  async function loadCartAndOrders(opts = {}) {
    const includeCart = opts.includeCart !== false;
    const includeOrders = opts.includeOrders !== false;
    const liveId =
      (activeTask && activeTask.live_activity && activeTask.live_activity.live_id) ||
      (currentDraft && currentDraft.liveId) ||
      lastTaskMeta.liveId ||
      (pageContext && pageContext.liveId) ||
      "";
    const jobs = [];
    if (includeCart) {
      const q = liveId ? `?liveId=${encodeURIComponent(liveId)}` : "";
      jobs.push(
        api("GET", `/me/cart${q}`)
          .then((res) => renderLiveCart(res))
          .catch(() => renderLiveCart(cachedCart))
      );
    }
    if (includeOrders) {
      jobs.push(
        api("GET", "/me/orders")
          .then((res) => renderPlacedOrders((res && res.orders) || []))
          .catch(() => renderPlacedOrders(cachedOrders))
      );
    }
    await Promise.all(jobs);
  }

  // ---- Session SSE Stream ----

  function openStream() {
    if (stream) stream.close();
    if (!sessionId) return;
    const q = new URLSearchParams({ afterId: String(lastMsgId) });
    if (sessionToken) q.set("token", sessionToken);
    stream = new EventSource(`/api/v1/chat/sessions/${encodeURIComponent(sessionId)}/stream?${q.toString()}`, {
      withCredentials: true,
    });
    stream.onopen = () => {
      setLogStreamBadge("Đã kết nối", "ok");
      appendLog("SSE", "Kết nối luồng thời gian thực với LiveHunt thành công");
    };
    stream.addEventListener("message", (ev) => {
      try { renderMessage(JSON.parse(ev.data)); } catch (_) {}
    });
    stream.addEventListener("task_status", (ev) => {
      try { updateTaskState(JSON.parse(ev.data)); } catch (_) {}
    });
    stream.onerror = () => {
      setLogStreamBadge("Đang nối lại", "fav");
    };
  }

  async function sendTurn({ text, action }) {
    if (busy || !sessionId) return;
    busy = true;
    $("send-btn").disabled = true;
    if (text) appendLog("SDK", `Nhận yêu cầu người dùng, ${text}`);
    else if (action && action.type) {
      const actionLabels = {
        discover_lives: "Tìm phiên live", discover_products: "Tìm sản phẩm phù hợp",
        discover_creators: "Tìm người bán", inspect_live: "Xem giỏ sản phẩm trong live",
        select_product: "Chọn sản phẩm", start_hunt: "Bắt đầu săn deal",
        toggle_favorite: "Cập nhật người bán yêu thích", set_budget: "Cập nhật ngân sách",
        set_close_mode: "Cập nhật cách chốt đơn", reset_draft: "Đặt lại yêu cầu",
        answer_prompt: "Gửi câu trả lời", reject_card: "Từ chối đề xuất",
        confirm_card: "Xác nhận đặt đơn", cancel_order: "Gửi yêu cầu hủy đơn",
        apply_profile_defaults: "Áp dụng hồ sơ mua sắm",
      };
      appendLog("SDK", actionLabels[action.type] || "Đã nhận lựa chọn của bạn");
    }
    try {
      const res = await api("POST", `/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
        text: text || null,
        action: action || null,
        context: pageContext,
      });
      if (res.draft) {
        currentDraft = res.draft;
      }
      for (const m of res.messages || []) renderMessage(m);
      if (res.orderUpdate) applyOrderUpdate(res.orderUpdate);
      if (res.preferences) applyPreferencesState(res.preferences);
      updateTaskState(res.activeTask);
      updateContextPanel();
      if (action && action.type === "toggle_favorite") {
        await refreshFavoritesSummary();
        if (drawerMode === "koc") loadCreators().catch(() => {});
      }
      return res;
    } catch (err) {
      appendLog("ERR", err.message);
      renderMessage({ role: "event", text: `Lỗi, ${err.message}` });
      throw err;
    } finally {
      busy = false;
      $("send-btn").disabled = false;
    }
  }

  async function startSession() {
    renderLogEmptyIfNeeded();
    appendLog("SDK", "Bắt đầu phiên Mo:Live");
    const res = await api("POST", "/chat/sessions", {
      sessionId: sessionId || null,
      context: pageContext,
    });
    sessionId = res.sessionId;
    sessionStorage.setItem(SESSION_KEY + ":" + accountId, sessionId);
    if (Array.isArray(res.supportedPaymentMethods)) {
      setSupportedPaymentMethods(res.supportedPaymentMethods);
    }
    currentDraft = res.draft || {};
    $("messages").replaceChildren();
    renderedIds = new Set();
    lastMsgId = 0;
    for (const m of res.messages || []) renderMessage(m, { isHistory: true });
    updateTaskState(res.activeTask);
    updateContextPanel();
    const favCount = res.favoriteCount || 0;
    $("koc-toggle-count").textContent = String(favCount);
    if (res.preferences) applyPreferencesState(res.preferences);
    renderPlacedOrders(res.orders || []);
    openStream();
    refreshFavoritesSummary().catch(() => {});
    loadCartAndOrders({ includeOrders: false }).catch(() => {});
  }

  async function boot() {
    $("close-embed").hidden = !isEmbed;

    const connEl = $("conn-indicator");
    const status = await api("GET", "/auth/status").catch(() => ({ connected: false }));
    const wrongAccount = status.connected && isEmbed && expectedAccount && status.accountId !== expectedAccount;
    if (wrongAccount && status.platformUrl && parentOrigin === new URL(status.platformUrl).origin) {
      accountId = status.accountId;
      await endBrowserSession();
      accountId = "";
    }
    if (!status.connected || wrongAccount) {
      $("account-menu").hidden = true;
      $("conn-text").disabled = true;
      connEl.className = "conn-indicator is-warn";
      $("conn-text").textContent = "Chưa kết nối LiveHunt";
      $("connect-view").hidden = false;
      $("workspace").hidden = true;
      $("reset-btn").hidden = true;
      $("tools-toggle").hidden = true;
      $("toggle-orders-btn").hidden = true;
      $("toggle-profile-btn").hidden = true;
      $("toggle-koc-btn").hidden = true;
      $("toggle-sdk-btn").hidden = true;
      if (params.has("error")) $("connect-err").hidden = false;
      return;
    }

    if (Array.isArray(status.supportedPaymentMethods)) {
      setSupportedPaymentMethods(status.supportedPaymentMethods);
    }
    connEl.className = "conn-indicator is-live";
    const lim = status.limits && status.limits.maxOrderTotalVnd
      ? `Đã kết nối, Hạn mức ${money(status.limits.maxOrderTotalVnd)}`
      : "Đã kết nối";
    accountId = status.accountId;
    platformUrl = status.platformUrl;
    sessionId = sessionStorage.getItem(SESSION_KEY + ":" + accountId) || "";
    if (sessionToken) sessionStorage.setItem(TOKEN_KEY, sessionToken);
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(SESSION_KEY);
    $("account-menu").hidden = false;
    $("account-identity").textContent = buyerLabel(accountId);
    $("account-identity").title = accountId;
    if (!isEmbed) localStorage.setItem("livehunt_active_buyer", accountId);
    if (isEmbed) {
      $("switch-account").textContent = "Đổi tài khoản trên nền tảng";
      $("switch-note").textContent = "Widget sử dụng tài khoản đang đăng nhập trên nền tảng live.";
    }
    $("conn-text").textContent = lim;
    $("conn-text").disabled = false;

    $("connect-view").hidden = true;
    $("workspace").hidden = false;
    $("reset-btn").hidden = false;
    $("tools-toggle").hidden = false;
    $("toggle-orders-btn").hidden = false;
    $("toggle-profile-btn").hidden = false;
    $("toggle-koc-btn").hidden = false;
    $("toggle-sdk-btn").hidden = false;
    $("address-warn").hidden = status.hasDefaultAddress !== false;

    setDrawer(drawerMode);
    await startSession();
  }

  // ---- Wire DOM & postMessage Events ----

  async function endBrowserSession() {
    stream?.close();
    timelineStream?.close();
    await api("POST", "/auth/logout", {}).catch(err => {
      if (err.status !== 401) throw err;
    });
    sessionToken = "";
    sessionStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(SESSION_KEY);
    sessionStorage.removeItem(SESSION_KEY + ":" + accountId);
    if (accountId) localStorage.setItem("livehunt_logout", JSON.stringify([accountId, Date.now()]));
    $("workspace").hidden = true;
    $("account-menu").hidden = true;
  }

  window.addEventListener("storage", event => {
    if (!isEmbed && accountId && event.key === "livehunt_active_buyer" && event.newValue !== accountId) {
      location.reload();
      return;
    }
    if (event.key === "livehunt_logout" && event.newValue && JSON.parse(event.newValue)[0] === accountId) {
      sessionStorage.removeItem(TOKEN_KEY);
      location.reload();
    }
  });
  window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

  $("conn-text").onclick = async () => {
    // Open synchronously to preserve the user's popup gesture.
    connectPopup = window.open("about:blank", "livehunt_connect", "width=540,height=720");
    if (!connectPopup) return window.alert("Cho phép cửa sổ bật lên để chỉnh hạn mức kết nối.");
    try {
      const { connectUrl } = await api("POST", "/auth/reauthorize", {});
      connectPopup.location.replace(connectUrl);
    } catch (err) { connectPopup.close(); window.alert(err.message); }
  };
  $("revoke-access").onclick = () => window.open(new URL("/customer/connected-apps", platformUrl), "_blank", "noopener");
  async function logout() {
    try {
      await endBrowserSession();
      if (isEmbed && expectedAccount) postParent({ type: "livehunt:logout" });
      else window.location.replace(new URL("/authentication/logout", platformUrl));
    } catch (err) { window.alert(err.message); }
  }
  function buyerLabel(id) {
    return "Khách hàng " + (id.length > 18 ? id.slice(0, 8) + "…" + id.slice(-6) : id);
  }

  const accountMenu = $("account-menu");
  $("account-close").onclick = () => {
    accountMenu.open = false;
    accountMenu.querySelector("summary").focus();
  };
  let switchingAccount = false;
  async function changeBuyer(id) {
    if (switchingAccount) return;
    switchingAccount = true;
    $("switch-error").hidden = true;
    try {
      if (isEmbed) {
        await logout();
      } else if (id) {
        await api("POST", "/auth/switch", { accountId: id });
        localStorage.setItem("livehunt_active_buyer", id);
        location.reload();
      } else {
        const result = await api("POST", "/auth/accounts", {});
        location.assign(result.connectUrl);
      }
    } catch (err) {
      $("switch-error").textContent = err.message;
      $("switch-error").hidden = false;
    } finally {
      switchingAccount = false;
    }
  }
  accountMenu.addEventListener("toggle", async () => {
    if (!accountMenu.open || isEmbed) return;
    $("saved-accounts").replaceChildren();
    $("switch-error").hidden = true;
    try {
      const result = await api("GET", "/auth/accounts");
      for (const id of result.accounts || []) {
        const btn = el("button", "", buyerLabel(id));
        btn.type = "button";
        btn.title = id;
        btn.onclick = () => changeBuyer(id);
        $("saved-accounts").append(btn);
      }
    } catch (err) {
      $("switch-error").textContent = err.message;
      $("switch-error").hidden = false;
    }
  });
  document.addEventListener("click", event => {
    if (accountMenu.open && !accountMenu.contains(event.target)) accountMenu.open = false;
  });
  accountMenu.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      accountMenu.open = false;
      accountMenu.querySelector("summary").focus();
    }
  });
  $("switch-account").onclick = () => changeBuyer();
  $("sign-out").onclick = logout;

  $("connect-btn").onclick = () => {
    if (isEmbed) {
      connectPopup = window.open("/api/connect/start?mode=popup", "livehunt_connect", "width=540,height=720");
    } else {
      window.location.href = "/api/connect/start";
    }
  };

  $("close-embed").onclick = () => postParent({ type: "livehunt:close" });

  $("tools-toggle").onclick = () => {
    setDrawer(drawerMode === "closed" ? lastDrawer : "closed");
    if (drawerMode !== "closed") $("toggle-" + drawerMode + "-btn").focus();
  };
  $("side-pane").addEventListener("keydown", event => {
    if (event.key === "Escape") setDrawer("closed");
  });
  for (const panel of drawerPanels) {
    $("toggle-" + panel + "-btn").onclick = () => setDrawer(drawerMode === panel ? "closed" : panel);
  }
  $("refresh-orders-btn").onclick = () => loadCartAndOrders().catch(() => {});

  $("reset-btn").onclick = () => {
    if (busy || !sessionId) return;
    currentDraft = {};
    updateContextPanel();
    appendLog("SDK", "Đặt lại yêu cầu săn deal");
    sendTurn({ action: { type: "reset_draft", payload: {} } }).catch(() => {});
  };

  for (const chip of document.querySelectorAll(".quick-chip")) {
    chip.onclick = () => {
      if (chip.id === "quick-stop-pill") {
        stopActiveTask();
        return;
      }
      if (chip.dataset.prompt) {
        sendTurn({ text: chip.dataset.prompt }).catch(() => {});
        return;
      }
      const act = chip.dataset.action;
      if (act) sendTurn({ action: { type: act, payload: {} } }).catch(() => {});
    };
  }

  $("ctx-stop-btn").onclick = () => stopActiveTask();

  $("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = $("input").value.trim();
    if (!val) return;
    $("input").value = "";
    sendTurn({ text: val }).catch(() => {});
  });

  $("creator-search-btn").onclick = () => loadCreators();
  $("creator-q").addEventListener("keydown", (e) => { if (e.key === "Enter") loadCreators(); });
  $("pref-save-btn").onclick = () => saveProfilePreferences().catch(() => {});
  $("pref-reset-btn").onclick = () => resetProfilePreferences().catch(() => {});
  for (const chip of document.querySelectorAll(".pref-cat-chip")) {
    chip.onclick = () => chip.classList.toggle("is-active");
  }

  $("clear-logs-btn").onclick = () => {
    $("log-stream").replaceChildren();
    lastLogSig = "";
    renderLogEmptyIfNeeded();
  };

  $("checkout-close").onclick = () => closeCheckoutModal();
  $("checkout-cancel").onclick = () => closeCheckoutModal();
  $("checkout-submit").onclick = () => submitCheckoutModal();
  $("checkout-payment-method").onchange = () => syncCheckoutMethodUi();
  $("momo-action-paid").onclick = () => completeMoMoDemo("paid");
  $("momo-action-cancel").onclick = () => completeMoMoDemo("cancelled");
  $("momo-action-fail").onclick = () => completeMoMoDemo("failed");
  $("momo-action-expire").onclick = () => completeMoMoDemo("expired");
  $("checkout-modal").addEventListener("click", (e) => {
    if (e.target === $("checkout-modal")) closeCheckoutModal();
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("checkout-modal").hidden) closeCheckoutModal();
  });

  window.addEventListener("message", (event) => {
    const msg = event.data;
    if (!msg || typeof msg !== "object") return;
    if (isEmbed && event.source === window.parent && event.origin === parentOrigin && msg.type === "livehunt:end-session") {
      endBrowserSession().then(() => event.ports[0]?.postMessage(true), () => event.ports[0]?.postMessage(false));
      return;
    }
    if (event.source === connectPopup && event.origin === window.location.origin && msg.type === "livehunt:connected" && msg.sessionToken) {
      sessionToken = msg.sessionToken;
      try { sessionStorage.setItem(TOKEN_KEY, sessionToken); } catch (_) {}
      localStorage.removeItem(TOKEN_KEY);
      location.reload();
      return;
    }
    if (event.source === window.parent && event.origin === parentOrigin && msg.type === "livehunt:context" && msg.context && typeof msg.context === "object") {
      const prevLive = pageContext.liveId;
      pageContext = Object.assign({}, msg.context);
      if (pageContext.liveId) lastTaskMeta.liveId = pageContext.liveId;
      if (sessionId && pageContext.liveId && pageContext.liveId !== prevLive) {
        appendLog("SDK", "Đã chuyển sang phiên live mới");
        api("POST", "/chat/sessions", { sessionId, context: pageContext }).catch(() => {});
      }
    }
  });

  postParent({ type: "livehunt:ready" });
  boot().catch(() => {});
})();
