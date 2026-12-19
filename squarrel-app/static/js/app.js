/* ══════════════════════════════════════════════════════════════════════════
   SQUARREL — Main Interactive Frontend Controller (Vanilla JS)
   Exclusively for Android & Windows • Connected to Python + SQLite REST API
   ══════════════════════════════════════════════════════════════════════════ */

(function () {
  "use strict";

  const NUMBER_COLORS = {
    1: "red", 2: "red", 3: "blue", 4: "blue", 5: "green",
    6: "red", 7: "red", 8: "blue", 9: "blue", 10: "green",
    11: "red", 12: "red", 13: "red", 14: "blue", 15: "green",
    16: "red", 17: "red", 18: "blue", 19: "blue", 20: "green",
    21: "red", 22: "red", 23: "blue", 24: "blue", 25: "green"
  };

  const AVATAR_EMOJIS = ["🐿️", "🌰", "🦊", "🐻", "🐼", "🦁", "🐯", "👑", "🔥", "💎"];
  const AVATAR_COLORS = ["#f97316", "#e53935", "#0288d1", "#2e9d36", "#7c3aed", "#d97706", "#0f172a", "#db2777"];

  const state = {
    user: null,
    lang: "en",
    authModes: { signup: "phone", login: "phone" },
    selected5x: new Set(),
    selected20x: new Set(),
    ledgerFilter: "all",
    lastSeenPeriodSettled: null,
    remainingSec: 30,
    endsAt: 0,
    serverOffset: 0,
    treasury: { ton_split_percent: 70, reserve_split_percent: 30, ton_rate_inr: 480, payout_reserve: 15000, total_ton_purchased: 0 },
    freqMap: {},
    menuOpen: false,
    pollTimer: null,
    clockTimer: null,
    lastTickSec: -1,
    editEmoji: "🐿️",
    editColor: "#f97316",
    feedbackRating: 5
  };

  // ── Utilities ───────────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtINR = (n) => "₹" + Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
  const fmtBalPad = (n) => {
    const val = Math.max(0, Math.round(Number(n || 0)));
    return String(val).padStart(6, "0");
  };
  const fmtTime = (unixSec) => {
    try { return new Date(Number(unixSec) * 1000).toLocaleString("en-IN", { dateStyle: "short", timeStyle: "short" }); }
    catch { return ""; }
  };

  function toast(msg, kind = "info") {
    const stack = $("toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = "toast " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "");
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => { el.style.opacity = "0"; el.style.transform = "translateX(20px)"; setTimeout(() => el.remove(), 220); }, 3600);
  }

  // ── Android & Windows Platform Detection ────────────────────────────────
  function detectPlatform() {
    const ua = navigator.userAgent || "";
    const uaPlatform = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
    const combined = (ua + " " + uaPlatform).toLowerCase();

    if (combined.includes("android")) return { ok: true, name: "Android" };
    if (combined.includes("windows") || combined.includes("win32") || combined.includes("win64")) return { ok: true, name: "Windows" };
    if (combined.includes("iphone") || combined.includes("ipad") || combined.includes("ipod")) return { ok: false, name: "iOS / iPadOS" };
    if (combined.includes("mac os") || combined.includes("macintosh")) return { ok: false, name: "macOS" };
    if (combined.includes("cros")) return { ok: false, name: "ChromeOS" };
    if (combined.includes("linux")) return { ok: false, name: "Linux" };
    return { ok: false, name: uaPlatform || "Unknown OS" };
  }

  // ── Language & Theme ────────────────────────────────────────────────────
  function applyLanguage(lang) {
    state.lang = lang || "en";
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = window.t(el.dataset.i18n, state.lang);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.placeholder = window.t(el.dataset.i18nPlaceholder, state.lang);
    });
    document.querySelectorAll(".lang-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.lang === state.lang);
    });
  }

  function applyPreferences(user) {
    if (!user) return;
    document.body.classList.remove("theme-classic", "theme-forest", "theme-gold");
    document.body.classList.add("theme-" + (user.theme || "classic"));
    document.body.classList.toggle("compact-mode", !!user.compact_mode);
    window.SquarrelAudio.setEnabled(user.sound_enabled !== false);
    applyLanguage(user.language || "en");

    document.querySelectorAll(".theme-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.theme === (user.theme || "classic"));
    });
    const ts = $("toggleSound"), ta = $("toggleAnim"), tc = $("toggleCompact");
    if (ts) ts.checked = user.sound_enabled !== false;
    if (ta) ta.checked = user.animations_enabled !== false;
    if (tc) tc.checked = !!user.compact_mode;
  }

  // ── Build Dual 5X & 20X Boards ──────────────────────────────────────────
  function buildBoard(containerId, mult) {
    const grid = $(containerId);
    if (!grid) return;
    grid.innerHTML = "";
    for (let n = 1; n <= 25; n++) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `num-ball ball-${NUMBER_COLORS[n]}`;
      btn.dataset.num = String(n);
      btn.dataset.mult = String(mult);
      btn.textContent = String(n).padStart(2, "0");
      btn.setAttribute("aria-label", `Select number ${n} on ${mult}X board`);
      btn.addEventListener("click", () => toggleNumber(mult, n));
      grid.appendChild(btn);
    }
  }

  function toggleNumber(mult, num) {
    const set = mult === 5 ? state.selected5x : state.selected20x;
    if (set.has(num)) set.delete(num);
    else set.add(num);
    window.SquarrelAudio.select();
    refreshBoardSelections();
  }

  function refreshBoardSelections(activeBets = []) {
    const bidVal = Math.max(0, Number($("bidAmountInput").value || 0));
    const countMap = { 5: {}, 20: {} };
    for (const b of activeBets) {
      const m = Number(b.multiplier);
      const n = Number(b.number);
      if (countMap[m]) countMap[m][n] = (countMap[m][n] || 0) + 1;
    }

    [5, 20].forEach((mult) => {
      const set = mult === 5 ? state.selected5x : state.selected20x;
      const grid = $(mult === 5 ? "grid5x" : "grid20x");
      if (!grid) return;
      grid.querySelectorAll(".num-ball").forEach((btn) => {
        const n = Number(btn.dataset.num);
        btn.classList.toggle("selected", set.has(n));
        const existing = btn.querySelector(".bet-dot");
        if (existing) existing.remove();
        const cnt = countMap[mult][n] || 0;
        if (cnt > 0) {
          const dot = document.createElement("span");
          dot.className = "bet-dot";
          dot.textContent = cnt;
          btn.appendChild(dot);
        }
      });

      const summaryEl = $(mult === 5 ? "sel5xSummary" : "sel20xSummary");
      if (summaryEl) {
        if (set.size === 0) {
          summaryEl.textContent = "Tap numbers to select";
        } else {
          const total = set.size * bidVal;
          const potEach = bidVal * mult;
          summaryEl.textContent = `${set.size} selected • Cost ${fmtINR(total)} • Win ${fmtINR(potEach)}/hit`;
        }
      }
    });
  }

  function highlightWinningNumber(winNum) {
    document.querySelectorAll(".num-ball").forEach((btn) => {
      btn.classList.remove("winning-pulse");
      if (Number(btn.dataset.num) === Number(winNum)) {
        void btn.offsetWidth;
        btn.classList.add("winning-pulse");
      }
    });
    setTimeout(() => {
      document.querySelectorAll(".num-ball.winning-pulse").forEach((b) => b.classList.remove("winning-pulse"));
    }, 3200);
  }

  // ── Clock & Period Rendering ────────────────────────────────────────────
  function renderTimerBoxes(sec) {
    const clamped = Math.max(0, Math.floor(sec));
    const mm = String(Math.floor(clamped / 60)).padStart(2, "0");
    const ss = String(clamped % 60).padStart(2, "0");
    const clock = $("timerDigits");
    if (!clock) return;
    clock.classList.toggle("warn", clamped <= 10 && clamped > 5);
    clock.classList.toggle("urgent", clamped <= 5);
    const boxes = clock.querySelectorAll(".digit-box");
    if (boxes.length === 4) {
      boxes[0].textContent = mm[0];
      boxes[1].textContent = mm[1];
      boxes[2].textContent = ss[0];
      boxes[3].textContent = ss[1];
    }
  }

  function renderPeriodBoxes(periodStr) {
    const wrap = $("periodDigits");
    if (!wrap) return;
    const padded = String(periodStr || "0000000000").padStart(10, "0").slice(-10);
    if (wrap.children.length !== 10) {
      wrap.innerHTML = "";
      for (let i = 0; i < 10; i++) {
        const s = document.createElement("span");
        s.className = "digit-box";
        s.textContent = padded[i];
        wrap.appendChild(s);
      }
    } else {
      Array.from(wrap.children).forEach((el, i) => { el.textContent = padded[i]; });
    }
  }

  function startLocalClock() {
    if (state.clockTimer) clearInterval(state.clockTimer);
    state.clockTimer = setInterval(() => {
      if (!state.endsAt) return;
      const nowSrv = Math.floor(Date.now() / 1000) + state.serverOffset;
      const rem = Math.max(0, state.endsAt - nowSrv);
      state.remainingSec = rem;
      renderTimerBoxes(rem);
      if (rem !== state.lastTickSec && rem > 0 && rem <= 5 && state.user && state.user.sound_enabled) {
        window.SquarrelAudio.tick(true);
      }
      state.lastTickSec = rem;
      if (rem === 0) fetchGameState();
    }, 300);
  }

  // ── Render User Profile Card ────────────────────────────────────────────
  function renderUser() {
    const u = state.user;
    if (!u) return;
    $("sidebarUsername").textContent = u.username;
    $("sidebarAccountId").textContent = u.account_id;
    $("sidebarBalance").textContent = fmtBalPad(u.balance);
    $("mobileBalVal").textContent = Number(u.balance).toLocaleString("en-IN", { maximumFractionDigits: 2 });
    const av = $("sidebarAvatar");
    av.textContent = u.avatar_emoji || "🐿️";
    av.style.background = u.avatar_color || "#f97316";
    applyPreferences(u);
  }

  // ── Show Auth vs Dashboard ──────────────────────────────────────────────
  function showAuth(mode = "signup") {
    $("authScreen").classList.remove("hidden");
    $("dashboardScreen").classList.add("hidden");
    switchAuthForm(mode);
    stopPolling();
  }

  function showDashboard() {
    $("authScreen").classList.add("hidden");
    $("dashboardScreen").classList.remove("hidden");
    renderUser();
    fetchGameState();
    startPolling();
    startLocalClock();
  }

  function switchAuthForm(mode) {
    const isSignup = mode === "signup";
    $("signupForm").classList.toggle("hidden", !isSignup);
    $("loginForm").classList.toggle("hidden", isSignup);
  }

  function setContactMode(formName, mode) {
    state.authModes[formName] = mode;
    document.querySelectorAll(`.mode-pill[data-form="${formName}"]`).forEach((b) => {
      b.classList.toggle("active", b.dataset.mode === mode);
    });
    const prefix = $(formName + "PrefixBox");
    const input = $(formName + "Contact");
    const badge = $(formName + "Badge");
    if (mode === "phone") {
      prefix.textContent = "+91";
      input.type = "tel";
      input.placeholder = "TYPE";
      input.autocomplete = "tel";
      badge.classList.remove("email-mode");
      badge.title = "Phone (+91)";
    } else {
      prefix.textContent = "@";
      input.type = "email";
      input.placeholder = "TYPE EMAIL";
      input.autocomplete = "email";
      badge.classList.add("email-mode");
      badge.title = "Email Address";
    }
  }

  // ── Fetch Live Game State & Update UI ───────────────────────────────────
  async function fetchGameState() {
    try {
      const data = await window.SquarrelAPI.get(`/api/game/state?filter=${encodeURIComponent(state.ledgerFilter)}`);
      state.serverOffset = data.server_time - Math.floor(Date.now() / 1000);
      state.endsAt = data.ends_at;
      state.remainingSec = data.remaining_sec;
      state.treasury = data.treasury || state.treasury;
      state.freqMap = data.number_frequency || {};

      if (data.user) {
        state.user = data.user;
        $("sidebarBalance").textContent = fmtBalPad(data.user.balance);
        $("mobileBalVal").textContent = Number(data.user.balance).toLocaleString("en-IN", { maximumFractionDigits: 2 });
      }

      renderPeriodBoxes(data.period_display);
      renderTimerBoxes(data.remaining_sec);
      $("livePoolAmount").textContent = fmtINR(data.active_pool_inr);
      $("livePoolBets").textContent = `${data.active_bets_count} bet${data.active_bets_count === 1 ? "" : "s"} placed`;
      $("liveReserveAmount").textContent = fmtINR(state.treasury.payout_reserve);
      $("liveTonSplitSub").textContent = `${state.treasury.reserve_split_percent}% kept • ${state.treasury.ton_split_percent}% TON`;

      // Last opened ball & reveal notification when a new period settles
      if (data.last_settled) {
        const ls = data.last_settled;
        const winStr = String(ls.winning_number).padStart(2, "0");
        $("liveLastBallWrap").innerHTML = `<span class="mini-ball ball-${ls.winning_color}">${winStr}</span>`;

        if (state.lastSeenPeriodSettled !== null && ls.period_id > state.lastSeenPeriodSettled) {
          showRevealBanner(ls);
          if (state.user && state.user.animations_enabled !== false) {
            highlightWinningNumber(ls.winning_number);
          }
          if (Number(ls.total_payout) > 0) window.SquarrelAudio.win();
          else window.SquarrelAudio.reveal();
        }
        state.lastSeenPeriodSettled = ls.period_id;
      }

      // Recent winners ball strip
      const recWrap = $("recentBallsList");
      recWrap.innerHTML = "";
      (data.recent_rounds || []).slice(0, 12).forEach((r) => {
        const b = document.createElement("span");
        b.className = `mini-ball sm ball-${r.winning_color || "blue"}`;
        b.textContent = String(r.winning_number).padStart(2, "0");
        b.title = `Period ${r.period_id}: ${r.algorithm_note || ""}`;
        recWrap.appendChild(b);
      });

      // My active round picks
      const myWrap = $("myActiveBetsList");
      const myBets = data.my_active_bets || [];
      if (myBets.length === 0) {
        myWrap.innerHTML = `<div class="empty-mini">No bets this round</div>`;
      } else {
        myWrap.innerHTML = myBets.slice(0, 8).map((b) =>
          `<div class="my-bet-pill"><span>#${String(b.number).padStart(2, "0")} (${b.multiplier}X)</span><span>${fmtINR(b.amount)}</span></div>`
        ).join("");
      }
      refreshBoardSelections(myBets);

      // Ledger 4-column table
      renderLedger(data.ledger || []);
    } catch (err) {
      // Quiet retry on transient network error
    }
  }

  function renderLedger(rows) {
    const tbody = $("ledgerBody");
    if (!tbody) return;
    if (rows.length === 0) {
      tbody.innerHTML = `<tr><td colspan="4" style="padding:20px;color:#64748b;">No records yet for this filter.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows.map((r) => {
      const n = Number(r.win_number);
      const col = NUMBER_COLORS[n] || "blue";
      const amt = Number(r.win_amount || 0);
      const isWin = amt > 0;
      const multClass = r.multiplier_label === "20X" ? "m20" : r.multiplier_label === "5X" ? "m5" : "mnone";
      return `
        <tr class="${isWin ? "is-win-row" : ""}">
          <td>${esc(r.account_id)}</td>
          <td><span class="mini-ball sm ball-${col}">${String(n).padStart(2, "0")}</span></td>
          <td class="${isWin ? "win-amt-pos" : ""}">${isWin ? fmtINR(amt) : "—"}</td>
          <td><span class="mult-badge ${multClass}">${esc(r.multiplier_label)}</span></td>
        </tr>`;
    }).join("");
  }

  function showRevealBanner(ls) {
    const banner = $("revealBanner");
    $("revealPeriodText").textContent = `PERIOD ${String(ls.period_id).padStart(10, "0")} SETTLED`;
    const ball = $("revealBall");
    ball.className = `reveal-ball ball-${ls.winning_color || "blue"}`;
    ball.textContent = String(ls.winning_number).padStart(2, "0");
    $("revealTitle").textContent = `Number ${String(ls.winning_number).padStart(2, "0")} Opened!`;
    $("revealSub").textContent = ls.total_payout > 0
      ? `Total payouts: ${fmtINR(ls.total_payout)} • Least-selected winner`
      : "No player matched • Reserve pool protected";
    banner.classList.remove("hidden");
    clearTimeout(banner._t);
    banner._t = setTimeout(() => banner.classList.add("hidden"), 4200);
  }

  function startPolling() {
    stopPolling();
    state.pollTimer = setInterval(fetchGameState, 1600);
  }
  function stopPolling() {
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
  }

  // ── Place Bet Action ────────────────────────────────────────────────────
  async function placeBet(mult) {
    const set = mult === 5 ? state.selected5x : state.selected20x;
    if (set.size === 0) {
      window.SquarrelAudio.error();
      toast(`Tap one or more numbers on the ${mult}X board first!`, "err");
      return;
    }
    const amt = Number($("bidAmountInput").value || 0);
    if (!Number.isFinite(amt) || amt < 1) {
      toast("Enter a valid bid amount (minimum ₹1).", "err");
      return;
    }
    const btn = $(mult === 5 ? "bet5xBtn" : "bet20xBtn");
    btn.disabled = true;
    try {
      const res = await window.SquarrelAPI.post("/api/game/bet", {
        multiplier: mult,
        numbers: Array.from(set),
        amount: amt
      });
      state.user = res.user;
      set.clear();
      window.SquarrelAudio.bet();
      toast(`Placed ${mult}X bet (${res.placed.length} number${res.placed.length > 1 ? "s" : ""}) for ${fmtINR(res.total_cost)}!`, "ok");
      renderUser();
      await fetchGameState();
    } catch (err) {
      window.SquarrelAudio.error();
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  // ── Sidebar Toggle (Desktop Collapse + Android Drawer) ──────────────────
  function setMenuExpanded(expanded) {
    state.menuOpen = !!expanded;
    const list = $("sidebarMenuList");
    const icon = $("menuToggleIcon");
    const btn = $("menuToggleBtn");
    list.classList.toggle("collapsed", !state.menuOpen);
    icon.textContent = state.menuOpen ? "—" : "⌄";
    btn.setAttribute("aria-expanded", String(state.menuOpen));
  }

  function closeMobileDrawer() {
    $("leftSidebar").classList.remove("mobile-open");
    $("sidebarBackdrop").classList.add("hidden");
    document.body.classList.remove("drawer-open");
  }

  // ── Modal Management ────────────────────────────────────────────────────
  function openModal(id) {
    closeMobileDrawer();
    const el = $(id);
    if (!el) return;
    el.classList.remove("hidden");
    window.SquarrelAudio.click();

    if (id === "walletModal") loadWalletModal();
    if (id === "editProfileModal") loadEditProfileModal();
    if (id === "accountInfoModal") loadAccountInfoModal();
    if (id === "updatesModal") loadUpdatesModal();
    if (id === "giftModal") loadGiftModal();
    if (id === "membershipModal") loadMembershipModal();
    if (id === "chatModal") loadChatModal();
    if (id === "feedbackModal") loadFeedbackModal();
  }

  function closeModal(id) {
    const el = $(id);
    if (el) el.classList.add("hidden");
  }

  // ── Wallet & Telegram TON Payment API Modal ─────────────────────────────
  function updateDepositPreview() {
    const amt = Number($("depositAmount").value || 0);
    const tonPct = Number(state.treasury.ton_split_percent || 70);
    const resPct = Number((100 - tonPct).toFixed(2));
    const rate = Math.max(1, Number(state.treasury.ton_rate_inr || 480));
    const tonInr = amt * (tonPct / 100);
    const resInr = amt - tonInr;
    const estTon = tonInr / rate;
    $("modalTonPct").textContent = `${tonPct}%`;
    $("modalReservePct").textContent = `${resPct}%`;
    $("depositPreview").innerHTML =
      `Credit to your balance: <strong>${fmtINR(amt)}</strong> &nbsp;|&nbsp; ` +
      `Telegram TON Order: <strong>${fmtINR(tonInr)}</strong> (≈ <strong>${estTon.toFixed(4)} TON</strong>) &nbsp;|&nbsp; ` +
      `Winner Reserve: <strong>${fmtINR(resInr)}</strong>`;
  }

  async function loadWalletModal() {
    try {
      const data = await window.SquarrelAPI.get("/api/payments/summary");
      state.treasury = {
        ton_split_percent: data.ton_split_percent,
        reserve_split_percent: data.reserve_split_percent,
        ton_rate_inr: data.ton_rate_inr,
        payout_reserve: data.payout_reserve,
        total_ton_purchased: data.total_ton_purchased
      };
      if (state.user && state.user.ton_wallet_address) {
        $("depositTonWallet").value = state.user.ton_wallet_address;
        $("withdrawDest").value = state.user.ton_wallet_address;
      }
      updateDepositPreview();

      $("cfgTonPct").value = data.ton_split_percent;
      $("cfgTonRate").value = data.ton_rate_inr;
      $("cfgBotUser").value = data.telegram_bot_username;
      $("tgSupportLink").href = data.telegram_channel_url || "https://t.me/SquarrelTonBot";

      $("treasuryStatsGrid").innerHTML = `
        <div class="stat-tile"><div class="k">Payout Reserve</div><div class="v" style="color:#16a34a">${fmtINR(data.payout_reserve)}</div></div>
        <div class="stat-tile"><div class="k">Sent to TON (₹)</div><div class="v" style="color:#0284c7">${fmtINR(data.total_ton_allocated_inr)}</div></div>
        <div class="stat-tile"><div class="k">Est. TON Bought</div><div class="v">${Number(data.total_ton_purchased).toFixed(4)}</div></div>
        <div class="stat-tile"><div class="k">Telegram Mode</div><div class="v">${data.live_telegram_configured ? "LIVE" : "SIM"}</div></div>
      `;

      const orders = data.recent_orders || [];
      $("tonOrdersList").innerHTML = orders.length === 0
        ? `<div class="empty-mini" style="padding:12px">No Telegram TON orders yet. Make a deposit to test!</div>`
        : `<table class="mini-table"><thead><tr><th>Order</th><th>Account</th><th>Gross</th><th>TON Alloc</th><th>Reserve</th><th>Est. TON</th><th>Status</th></tr></thead><tbody>` +
          orders.map((o) =>
            `<tr><td>${esc(o.order_ref)}</td><td>${esc(o.account_id)}</td><td>${fmtINR(o.gross_amount_inr)}</td><td>${fmtINR(o.ton_allocation_inr)}</td><td>${fmtINR(o.reserve_allocation_inr)}</td><td>${Number(o.estimated_ton).toFixed(4)}</td><td><strong>${esc(o.telegram_status)}</strong></td></tr>`
          ).join("") + `</tbody></table>`;

      const wlist = data.my_withdrawals || [];
      $("withdrawHistory").innerHTML = wlist.length === 0
        ? ""
        : `<h4 class="sub-heading">Recent Withdrawals</h4>` + wlist.map((w) =>
            `<div class="list-item"><strong>${esc(w.withdraw_ref)}</strong> • ${fmtINR(w.amount_inr)} → ${esc(w.destination_type)} (${esc(w.destination_value)}) • <em>${esc(w.status)}</em></div>`
          ).join("");
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ── Other 9 Sidebar Modals ──────────────────────────────────────────────
  function loadEditProfileModal() {
    if (!state.user) return;
    $("editUsername").value = state.user.username;
    $("editTonWallet").value = state.user.ton_wallet_address || "";
    state.editEmoji = state.user.avatar_emoji || "🐿️";
    state.editColor = state.user.avatar_color || "#f97316";

    const ep = $("avatarEmojiPicker");
    ep.innerHTML = AVATAR_EMOJIS.map((em) =>
      `<button type="button" class="emoji-opt ${em === state.editEmoji ? "active" : ""}" data-em="${em}">${em}</button>`
    ).join("");
    ep.querySelectorAll(".emoji-opt").forEach((b) => b.addEventListener("click", () => {
      state.editEmoji = b.dataset.em;
      ep.querySelectorAll(".emoji-opt").forEach((x) => x.classList.toggle("active", x === b));
    }));

    const cp = $("avatarColorPicker");
    cp.innerHTML = AVATAR_COLORS.map((col) =>
      `<button type="button" class="color-opt ${col === state.editColor ? "active" : ""}" style="background:${col}" data-col="${col}" aria-label="${col}"></button>`
    ).join("");
    cp.querySelectorAll(".color-opt").forEach((b) => b.addEventListener("click", () => {
      state.editColor = b.dataset.col;
      cp.querySelectorAll(".color-opt").forEach((x) => x.classList.toggle("active", x === b));
    }));
  }

  async function loadAccountInfoModal() {
    if (!state.user) return;
    const u = state.user;
    try {
      const data = await window.SquarrelAPI.get("/api/account/transactions");
      $("accountSummaryGrid").innerHTML = `
        <div class="stat-tile"><div class="k">Balance</div><div class="v">${fmtINR(u.balance)}</div></div>
        <div class="stat-tile"><div class="k">Total Wagered</div><div class="v">${fmtINR(u.total_wagered)}</div></div>
        <div class="stat-tile"><div class="k">Total Won</div><div class="v" style="color:#16a34a">${fmtINR(u.total_won)}</div></div>
        <div class="stat-tile"><div class="k">Rounds Played</div><div class="v">${u.rounds_played}</div></div>
      `;
      $("accountDetailRows").innerHTML = `
        <div class="info-row"><strong>Account ID</strong>${esc(u.account_id)}</div>
        <div class="info-row"><strong>Contact</strong>${esc(u.contact_type === "phone" ? u.country_code + " " + u.contact_value : u.contact_value)}</div>
        <div class="info-row"><strong>Membership Tier</strong>${esc(u.membership.name)}</div>
        <div class="info-row"><strong>Referrals Invited</strong>${data.referrals_count} (Code: ${esc(u.referral_code)})</div>
      `;
      const txs = data.transactions || [];
      $("accountTxList").innerHTML = txs.length === 0
        ? `<div class="empty-mini" style="padding:12px">No transactions yet.</div>`
        : `<table class="mini-table"><thead><tr><th>Type</th><th>Amount</th><th>Balance</th><th>Description</th><th>Time</th></tr></thead><tbody>` +
          txs.map((t) =>
            `<tr><td><strong>${esc(t.tx_type)}</strong></td><td style="color:${t.amount >= 0 ? "#16a34a" : "#dc2626"};font-weight:800">${t.amount >= 0 ? "+" : ""}${fmtINR(t.amount)}</td><td>${fmtINR(t.balance_after)}</td><td>${esc(t.description)}</td><td>${fmtTime(t.created_at)}</td></tr>`
          ).join("") + `</tbody></table>`;
    } catch (err) { toast(err.message, "err"); }
  }

  async function loadUpdatesModal() {
    window.SquarrelCharts.renderFrequencyChart("freqChart", state.freqMap);
    try {
      const data = await window.SquarrelAPI.get("/api/news");
      $("newsList").innerHTML = (data.news || []).map((n) =>
        `<div class="news-item"><span class="tag-pill">${esc(n.tag)}</span><h4>${esc(n.title)}</h4><p>${esc(n.body)}</p></div>`
      ).join("");
    } catch (err) { toast(err.message, "err"); }
  }

  async function loadGiftModal() {
    try {
      const data = await window.SquarrelAPI.get("/api/bonus/info");
      $("myRefCode").textContent = data.referral_code;
      $("myRefCount").textContent = String(data.referrals_count);
      const btn = $("claimCheckinBtn");
      btn.disabled = !!data.checked_in_today;
      btn.textContent = data.checked_in_today ? "Claimed Today ✓" : "Claim Gift";
      $("promoCodesList").innerHTML = (data.promos || []).map((p) =>
        `<div class="list-item" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <div><strong>${esc(p.code)}</strong> (+${fmtINR(p.bonus_amount)})<div class="mini-sub">${esc(p.description)}</div></div>
          <span>${p.redeemed ? "✅ Used" : `<button type="button" class="chip-btn active" onclick="window._quickPromo('${esc(p.code)}')">Apply</button>`}</span>
        </div>`
      ).join("");
    } catch (err) { toast(err.message, "err"); }
  }
  window._quickPromo = (code) => { $("promoInput").value = code; };

  function loadMembershipModal() {
    if (!state.user) return;
    const m = state.user.membership;
    const w = Number(state.user.total_wagered || 0);
    const pct = Math.min(100, Math.round((w / Math.max(1, m.next_target)) * 100));
    const tiers = [
      { lvl: 1, name: "Bronze Acorn", req: "₹0+", perk: "Daily ₹25 check-in & promo access" },
      { lvl: 2, name: "Silver Squirrel", req: "₹3,000+", perk: "Daily ₹50 check-in & custom badge" },
      { lvl: 3, name: "Gold Squirrel", req: "₹15,000+", perk: "Daily ₹75 check-in & priority chat" },
      { lvl: 4, name: "Golden Acorn VIP", req: "₹50,000+", perk: "Daily ₹100 check-in & priority TON payouts" }
    ];
    $("membershipContent").innerHTML = `
      <div class="bonus-banner">
        <div><strong>Current: ${esc(m.name)} (Level ${m.level})</strong><div class="mini-sub">${esc(m.perk)}</div></div>
        <strong>${pct}%</strong>
      </div>
      <div class="tier-progress"><span style="width:${pct}%"></span></div>
      <div class="mini-sub">Total wagered: ${fmtINR(w)} / Target: ${fmtINR(m.next_target)}</div>
      <div class="list-stack">
        ${tiers.map((t) => `<div class="list-item" style="${t.lvl === m.level ? "border-color:#f97316;background:#fff7ed;color:#7c2d12" : ""}"><strong>${t.lvl === m.level ? "👑 " : ""}${t.name}</strong> (${t.req})<div class="mini-sub">${t.perk}</div></div>`).join("")}
      </div>
    `;
  }

  async function loadChatModal() {
    try {
      const data = await window.SquarrelAPI.get("/api/chat");
      renderChat(data.messages || []);
    } catch (err) { toast(err.message, "err"); }
  }

  function renderChat(msgs) {
    const box = $("chatMessagesBox");
    box.innerHTML = msgs.map((m) => {
      const isMe = state.user && m.account_id === state.user.account_id;
      return `<div class="chat-msg ${isMe ? "me" : "support"}"><div class="chat-meta">${esc(m.sender_name)} • ${fmtTime(m.created_at)}</div>${esc(m.message)}</div>`;
    }).join("");
    box.scrollTop = box.scrollHeight;
  }

  async function loadFeedbackModal() {
    try {
      const data = await window.SquarrelAPI.get("/api/feedback");
      const items = data.feedback || [];
      $("feedbackHistory").innerHTML = items.length === 0 ? "" :
        `<h4 class="sub-heading">Your Submitted Feedback</h4>` + items.map((f) =>
          `<div class="list-item"><strong>${"★".repeat(f.rating)}${"☆".repeat(5 - f.rating)}</strong> • ${esc(f.category)}<div class="mini-sub">${esc(f.message)}</div></div>`
        ).join("");
    } catch {}
  }

  // ── Event Binding ───────────────────────────────────────────────────────
  function bindEvents() {
    // Auth toggles
    $("goToLoginBtn").addEventListener("click", () => switchAuthForm("login"));
    $("goToSignupBtn").addEventListener("click", () => switchAuthForm("signup"));
    document.querySelectorAll(".mode-pill").forEach((btn) => {
      btn.addEventListener("click", () => setContactMode(btn.dataset.form, btn.dataset.mode));
    });
    document.querySelectorAll(".eye-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const input = $(btn.dataset.target);
        if (input) input.type = input.type === "password" ? "text" : "password";
      });
    });

    $("fillDemoBtn").addEventListener("click", () => {
      setContactMode("login", "phone");
      $("loginContact").value = "9999999999";
      $("loginPassword").value = "squirrel123";
      toast("Demo credentials filled! Click Log in.", "ok");
    });

    $("signupForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/auth/signup", {
          contact_type: state.authModes.signup,
          country_code: "+91",
          contact_value: $("signupContact").value.trim(),
          password: $("signupPassword").value,
          sign_in_code: $("signupCode").value.trim()
        });
        window.SquarrelAPI.setToken(res.token);
        state.user = res.user;
        window.SquarrelAudio.win();
        toast(`Welcome ${res.user.username}! ${res.message || ""}`, "ok");
        showDashboard();
      } catch (err) {
        window.SquarrelAudio.error();
        toast(err.message, "err");
      }
    });

    $("loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/auth/login", {
          contact_type: state.authModes.login,
          contact_value: $("loginContact").value.trim(),
          password: $("loginPassword").value
        });
        window.SquarrelAPI.setToken(res.token);
        state.user = res.user;
        window.SquarrelAudio.select();
        toast(`Welcome back, ${res.user.username}!`, "ok");
        showDashboard();
      } catch (err) {
        window.SquarrelAudio.error();
        toast(err.message, "err");
      }
    });

    // Forgot Password flow
    $("forgotPasswordBtn").addEventListener("click", () => openModal("forgotModal"));
    $("forgotRequestForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/auth/forgot-password", { contact_value: $("forgotContact").value.trim() });
        const box = $("forgotCodePreview");
        box.innerHTML = `Demo Recovery Code: <strong style="font-size:1.15rem;letter-spacing:2px">${esc(res.demo_reset_code)}</strong>`;
        box.classList.remove("hidden");
        $("forgotResetForm").classList.remove("hidden");
        $("resetCodeInput").value = res.demo_reset_code;
        toast("Recovery code generated!", "ok");
      } catch (err) { toast(err.message, "err"); }
    });
    $("forgotResetForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/auth/reset-password", {
          contact_value: $("forgotContact").value.trim(),
          reset_code: $("resetCodeInput").value.trim(),
          new_password: $("resetNewPassword").value
        });
        toast(res.message, "ok");
        closeModal("forgotModal");
      } catch (err) { toast(err.message, "err"); }
    });

    // Sign out
    $("signOutBtn").addEventListener("click", async () => {
      try { await window.SquarrelAPI.post("/api/auth/logout"); } catch {}
      window.SquarrelAPI.setToken("");
      state.user = null;
      state.selected5x.clear();
      state.selected20x.clear();
      closeMobileDrawer();
      showAuth("login");
      toast("Signed out cleanly.", "info");
    });

    // Sidebar toggle & mobile drawer
    $("menuToggleBtn").addEventListener("click", () => {
      window.SquarrelAudio.click();
      setMenuExpanded(!state.menuOpen);
    });
    $("mobileMenuBtn").addEventListener("click", () => {
      $("leftSidebar").classList.add("mobile-open");
      $("sidebarBackdrop").classList.remove("hidden");
      document.body.classList.add("drawer-open");
      setMenuExpanded(true);
    });
    $("sidebarBackdrop").addEventListener("click", closeMobileDrawer);

    // Menu modal triggers
    document.querySelectorAll(".menu-item-btn[data-modal]").forEach((btn) => {
      btn.addEventListener("click", () => openModal(btn.dataset.modal));
    });
    $("editProfileBtn").addEventListener("click", () => openModal("editProfileModal"));
    $("sidebarAvatar").addEventListener("click", () => openModal("editProfileModal"));
    $("openWalletBalBtn").addEventListener("click", () => openModal("walletModal"));
    $("mobileBalBtn").addEventListener("click", () => openModal("walletModal"));
    $("sidebarTonBtn").addEventListener("click", () => openModal("walletModal"));
    $("liveDepositBtn").addEventListener("click", () => openModal("walletModal"));

    // Draw Now (instant round settlement for testing the least-selected algorithm!)
    $("liveDrawNowBtn").addEventListener("click", async () => {
      try {
        const res = await window.SquarrelAPI.post("/api/game/settle-now");
        if (res.settled) {
          toast(`Drew #${String(res.settled.winning_number).padStart(2, "0")} — ${res.settled.note}`, "ok");
        }
        await fetchGameState();
      } catch (err) { toast(err.message, "err"); }
    });

    // Close modals
    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.close));
    });
    document.querySelectorAll(".modal-overlay").forEach((ov) => {
      ov.addEventListener("click", (e) => { if (e.target === ov) ov.classList.add("hidden"); });
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-overlay:not(.hidden)").forEach((m) => m.classList.add("hidden"));
        closeMobileDrawer();
      }
    });

    // BET buttons & quick bid chips
    $("bet5xBtn").addEventListener("click", () => placeBet(5));
    $("bet20xBtn").addEventListener("click", () => placeBet(20));
    $("bidAmountInput").addEventListener("input", () => refreshBoardSelections());
    document.querySelectorAll(".chip-btn[data-amt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("bidAmountInput").value = btn.dataset.amt;
        document.querySelectorAll(".chip-btn[data-amt]").forEach((x) => x.classList.toggle("active", x === btn));
        window.SquarrelAudio.click();
        refreshBoardSelections();
      });
    });

    // Ledger filter pills
    document.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ledgerFilter = btn.dataset.filter;
        document.querySelectorAll(".filter-pill").forEach((x) => x.classList.toggle("active", x === btn));
        fetchGameState();
      });
    });

    // Wallet tabs & deposit/withdraw/config forms
    document.querySelectorAll(".mtab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".mtab").forEach((x) => x.classList.toggle("active", x === btn));
        document.querySelectorAll(".wtab-panel").forEach((p) => p.classList.add("hidden"));
        $("wtab-" + btn.dataset.wtab).classList.remove("hidden");
      });
    });
    $("depositAmount").addEventListener("input", updateDepositPreview);
    document.querySelectorAll(".dep-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("depositAmount").value = btn.dataset.amt;
        updateDepositPreview();
      });
    });

    $("depositForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/payments/deposit", {
          amount: Number($("depositAmount").value),
          method: $("depositMethod").value,
          ton_wallet_address: $("depositTonWallet").value.trim()
        });
        state.user = res.user;
        renderUser();
        const r = $("depositReceipt");
        r.innerHTML =
          `<strong>✅ Deposit Credited! Order ${esc(res.order_ref)}</strong><br/>` +
          `Added to balance: <strong>${fmtINR(res.gross_amount_inr)}</strong><br/>` +
          `Telegram TON order (${res.ton_split_percent}%): <strong>${fmtINR(res.ton_allocation_inr)}</strong> (≈ ${res.estimated_ton} TON) • status: <code>${esc(res.telegram_status)}</code><br/>` +
          `Winner payout reserve (${res.reserve_split_percent}%): <strong>${fmtINR(res.reserve_allocation_inr)}</strong> (now ${fmtINR(res.payout_reserve)})<br/>` +
          `<a href="${esc(res.telegram_bot_url)}" target="_blank" rel="noopener noreferrer" style="color:#0284c7;font-weight:900">✈️ Open in Telegram Bot</a>`;
        r.classList.remove("hidden");
        window.SquarrelAudio.win();
        toast(`Deposited ${fmtINR(res.gross_amount_inr)} & queued TON order!`, "ok");
        loadWalletModal();
        fetchGameState();
      } catch (err) { toast(err.message, "err"); }
    });

    $("withdrawForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/payments/withdraw", {
          amount: Number($("withdrawAmount").value),
          destination_type: $("withdrawType").value,
          destination_value: $("withdrawDest").value.trim()
        });
        state.user = res.user;
        renderUser();
        toast(`Withdrawal ${res.withdraw_ref} submitted (${fmtINR(res.amount_inr)}).`, "ok");
        loadWalletModal();
      } catch (err) { toast(err.message, "err"); }
    });

    $("treasuryConfigForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await window.SquarrelAPI.post("/api/payments/config", {
          ton_split_percent: Number($("cfgTonPct").value),
          ton_rate_inr: Number($("cfgTonRate").value),
          telegram_bot_username: $("cfgBotUser").value.trim()
        });
        toast("Payment split API configuration saved!", "ok");
        loadWalletModal();
        fetchGameState();
      } catch (err) { toast(err.message, "err"); }
    });

    // Edit profile submit
    $("editProfileForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/profile/update", {
          username: $("editUsername").value.trim(),
          avatar_emoji: state.editEmoji,
          avatar_color: state.editColor,
          ton_wallet_address: $("editTonWallet").value.trim()
        });
        state.user = res.user;
        renderUser();
        closeModal("editProfileModal");
        toast("Profile updated!", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    // Customization theme & toggles
    document.querySelectorAll(".theme-card").forEach((c) => {
      c.addEventListener("click", async () => {
        try {
          const res = await window.SquarrelAPI.post("/api/profile/update", { theme: c.dataset.theme });
          state.user = res.user;
          applyPreferences(res.user);
          toast(`Theme switched to ${c.dataset.theme}!`, "ok");
        } catch (err) { toast(err.message, "err"); }
      });
    });
    const bindPrefToggle = (id, key) => {
      $(id).addEventListener("change", async (e) => {
        try {
          const res = await window.SquarrelAPI.post("/api/profile/update", { [key]: e.target.checked });
          state.user = res.user;
          applyPreferences(res.user);
        } catch (err) { toast(err.message, "err"); }
      });
    };
    bindPrefToggle("toggleSound", "sound_enabled");
    bindPrefToggle("toggleAnim", "animations_enabled");
    bindPrefToggle("toggleCompact", "compact_mode");

    // Language switch
    document.querySelectorAll(".lang-card").forEach((c) => {
      c.addEventListener("click", async () => {
        try {
          const res = await window.SquarrelAPI.post("/api/profile/update", { language: c.dataset.lang });
          state.user = res.user;
          applyPreferences(res.user);
          toast(c.dataset.lang === "hi" ? "भाषा हिंदी में बदल गई!" : "Language set to English!", "ok");
        } catch (err) { toast(err.message, "err"); }
      });
    });

    // Gifts & bonus
    $("claimCheckinBtn").addEventListener("click", async () => {
      try {
        const res = await window.SquarrelAPI.post("/api/bonus/checkin");
        state.user = res.user;
        renderUser();
        window.SquarrelAudio.win();
        toast(`Claimed daily gift: +${fmtINR(res.bonus_amount)}!`, "ok");
        loadGiftModal();
      } catch (err) { toast(err.message, "err"); }
    });
    $("copyRefBtn").addEventListener("click", async () => {
      const code = $("myRefCode").textContent;
      try { await navigator.clipboard.writeText(code); toast(`Copied Sign in Code: ${code}`, "ok"); }
      catch { toast(`Your code: ${code}`, "info"); }
    });
    $("redeemPromoForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/bonus/redeem", { code: $("promoInput").value.trim() });
        state.user = res.user;
        renderUser();
        $("promoInput").value = "";
        window.SquarrelAudio.win();
        toast(`Redeemed ${res.code}: +${fmtINR(res.bonus_amount)}!`, "ok");
        loadGiftModal();
      } catch (err) { toast(err.message, "err"); }
    });

    // Chat
    $("chatForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/chat", { message: $("chatInput").value.trim() });
        $("chatInput").value = "";
        renderChat(res.messages || []);
      } catch (err) { toast(err.message, "err"); }
    });

    // Feedback stars & submit
    document.querySelectorAll(".star-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.feedbackRating = Number(b.dataset.star);
        document.querySelectorAll(".star-btn").forEach((x) => {
          x.classList.toggle("active", Number(x.dataset.star) <= state.feedbackRating);
        });
      });
    });
    $("feedbackForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await window.SquarrelAPI.post("/api/feedback", {
          rating: state.feedbackRating,
          category: $("feedbackCategory").value,
          message: $("feedbackMessage").value.trim()
        });
        $("feedbackMessage").value = "";
        toast(res.message, "ok");
        loadFeedbackModal();
      } catch (err) { toast(err.message, "err"); }
    });
  }

  // ── Boot ────────────────────────────────────────────────────────────────
  async function init() {
    const plat = detectPlatform();
    if (!plat.ok) {
      $("detectedOsLabel").textContent = plat.name;
      $("platformGate").classList.remove("hidden");
      return;
    }

    buildBoard("grid5x", 5);
    buildBoard("grid20x", 20);
    bindEvents();
    applyLanguage("en");

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }

    try {
      const me = await window.SquarrelAPI.get("/api/auth/me");
      if (me.user) {
        state.user = me.user;
        showDashboard();
      } else {
        showAuth("signup");
      }
    } catch {
      showAuth("signup");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
