const WS_URL = 'wss://ws-subscriptions-clob.polymarket.com/ws/market';
    const MAX_ACTIVITY = 50;
    const DEBOUNCE_MS = 100;
    const BALANCE_POLL_MS = 2000;
    const FETCH_TIMEOUT_MS = 8000;
    const WS_BACKOFF_MS = [1000, 2000, 4000, 8000, 16000, 30000];  // Exponential backoff: 1s, 2s, 4s, 8s, 16s, max 30s
    const WS_HEARTBEAT_INTERVAL_MS = 10000;   // Keepalive check every 10s
    const WS_HEARTBEAT_TIMEOUT_MS = 15000;    // Reconnect if no message in 15s
    const WS_DISCONNECT_DEBOUNCE_MS = 3000;   // Do not show "Disconnected" until 3s of silence (show stale data + "Reconnecting…" meanwhile)
    const MAX_CONSECUTIVE_POLL_FAILURES = 5;   // Pause poll after 5 consecutive errors
    const POLL_PAUSE_MS = 10000;               // Pause 10s before retrying after failures
    const ARB_MAX_COMBINED = 1.10;  // YES + NO > this = corrupt orderbook, do not calculate spread

    function $(id) { return document.getElementById(id); }
    function setText(id, v) { const e = $(id); if (e) e.textContent = v; }
    function setHtml(id, v) { const e = $(id); if (e) e.innerHTML = v; }
    function setClass(id, v) { const e = $(id); if (e) e.className = v; }
    function setStyle(id, key, v) { const e = $(id); if (e && e.style) e.style[key] = v; }
    function setStyleProp(id, key, v) { const e = $(id); if (e && e.style) e.style.setProperty(key, v); }
    function classListOp(id, op, ...args) { const e = $(id); if (e && e.classList) e.classList[op](...args); }

    function fetchWithTimeout(url, opts) {
      return Promise.race([
        fetch(url, opts),
        new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), FETCH_TIMEOUT_MS))
      ]);
    }

    const store = {
      tokenAsks: {},
      arbMarkets: [],
      arbPrices: {},
      arbThreshold: 0.03,
      marketByYesToken: {},
      marketByNoToken: {},
      feeBps: 100,
      lastOpportunity: null,
      activityLog: [],
      eventFeed: [],
      activityFilter: 'all',
      wsState: 'disconnected',
      wsDisconnectedAt: null,
      lastWsMessageAt: null,
      wsConnecting: false,
      wsReconnectScheduled: false,
      status: {},
      market: {},
      positions: [],
      orders: [],
      config: {},
      sessionStats: {},
      botState: {},
      sniperSignals: {},
      sniperPositions: {},
      spotPrices: {},
      livePositions: { arb: [], sniper: [], order_client: [] },
      arbDataCache: null,
      consecutivePollFailures: 0,
      sseBackoffIdx: 0,
    };

    function ts() { return new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
    function addActivity(msg, type = '', market = '') {
      store.activityLog.unshift({ t: ts(), msg, type, market });
      if (store.activityLog.length > MAX_ACTIVITY) store.activityLog.pop();
      scheduleRender();
    }
    function fmtPct(v) { return v != null ? (v * 100).toFixed(2) + '%' : '—'; }
    function fmtUsd(v) { return v != null ? '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—'; }
    function fmtUsdSigned(v) { return v != null ? (v >= 0 ? '+' : '-') + '$' + Math.abs(Number(v)).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—'; }
    function windowRemaining(endUtc) {
      if (!endUtc) return null;
      const end = new Date(endUtc);
      const now = new Date();
      const ms = end - now;
      if (ms <= 0) return '0:00';
      const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
      return m + ':' + String(s).padStart(2, '0');
    }

    function getStartingEquityToday() {
      const key = 'polymarket_starting_equity';
      let data = { date: null, equity: null };
      try {
        data = JSON.parse(localStorage.getItem(key) || '{}');
      } catch (e) {}
      const today = new Date().toDateString();
      if (data.date !== today) {
        return null;
      }
      return data.equity;
    }
    function setStartingEquityToday(equity) {
      const today = new Date().toDateString();
      try {
        localStorage.setItem('polymarket_starting_equity', JSON.stringify({ date: today, equity }));
      } catch (e) {}
    }

    let lastEdge = null;
    let renderScheduled = false;
    let lastBalance = null;
    let summaryModalShown = false;
    const modalClose = $('modalClose');
    if (modalClose) modalClose.addEventListener('click', () => classListOp('sessionSummaryModal', 'remove', 'show'));
    const sessionModal = $('sessionSummaryModal');
    if (sessionModal) sessionModal.addEventListener('click', e => {
      if (e.target.id === 'sessionSummaryModal') e.target.classList.remove('show');
    });
    function showSessionSummaryModal(settlement) {
      if (!settlement || summaryModalShown) return;
      summaryModalShown = true;
      const ss = settlement.session_stats || {};
      const p = settlement;
      const perf = [
        ['Starting balance', fmtUsd(p.starting_balance_usd)],
        ['Final balance', fmtUsd(p.final_balance_usd)],
        ['Session P&L', fmtUsdSigned(p.pnl_usd)],
        ['Return %', ((p.pnl_usd != null && p.starting_balance_usd > 0) ? ((p.pnl_usd / p.starting_balance_usd * 100) >= 0 ? '+' : '') + (p.pnl_usd / p.starting_balance_usd * 100).toFixed(2) + '%' : '—')],
        ['Peak balance', fmtUsd(ss.peak_balance)],
        ['Min balance', fmtUsd(ss.min_balance)],
      ];
      setHtml('modalPerformance', perf.map(([l,v]) => '<div class="modal-stat"><span>' + l + '</span><span class="modal-stat-val' + (v.startsWith('+') ? ' positive' : (v.startsWith('-') ? ' negative' : '')) + '">' + v + '</span></div>').join(''));
      const act = [
        ['Buy orders placed', ss.buy_orders_placed || 0],
        ['Buy fills', ss.buy_fills || 0],
        ['Sell orders placed', ss.sell_orders_placed || 0],
        ['Sell fills', ss.sell_fills || 0],
        ['Total cost deployed', fmtUsd(ss.total_cost_usd)],
        ['Total sell proceeds', fmtUsd(ss.total_sell_proceeds_usd)],
        ['Realized P&L (sells)', fmtUsdSigned(ss.realized_pnl_from_sells)],
      ];
      setHtml('modalActivity', act.map(([l,v]) => '<div class="modal-stat"><span>' + l + '</span><span>' + v + '</span></div>').join(''));
      const posList = p.positions_at_close || [];
      setHtml('modalPositions', posList.length ? '<table class="orders-table"><thead><tr><th>Outcome</th><th>Size (USD)</th><th>Avg Price</th></tr></thead><tbody>' + posList.map(x => '<tr><td>' + x.outcome + '</td><td>' + fmtUsd(x.size) + '</td><td>' + (x.avg_price || 0).toFixed(4) + '</td></tr>').join('') + '</tbody></table>' : '<span style="color:var(--text-muted)">No positions</span>');
      const sett = [
        ['Paired shares', (p.paired_shares || 0).toFixed(2)],
        ['Paired cost', fmtUsd(p.paired_cost_usd)],
        ['Paired return', fmtUsd(p.paired_return_usd)],
        ['Unpaired Up', (p.up_unpaired_shares || 0).toFixed(2)],
        ['Unpaired Down', (p.down_unpaired_shares || 0).toFixed(2)],
      ];
      setHtml('modalSettlement', sett.map(([l,v]) => '<div class="modal-stat"><span>' + l + '</span><span>' + v + '</span></div>').join(''));
      const trades = (ss.trades || []).slice(-50).reverse();
      setHtml('modalTrades', trades.length ? trades.map(t => '<tr><td>' + (t.side || '-') + '</td><td>' + (t.outcome || '-') + '</td><td>' + (t.price || 0).toFixed(4) + '</td><td>' + (t.size || 0) + '</td><td>' + (t.pnl != null ? fmtUsdSigned(t.pnl) : '—') + '</td><td>' + (t.ts ? t.ts.slice(11, 19) : '') + '</td></tr>').join('') : '<tr><td colspan="6" style="color:var(--text-muted)">No trades</td></tr>');
      classListOp('sessionSummaryModal', 'add', 'show');
    }
    const slugForm = $('slugForm');
    if (slugForm) slugForm.addEventListener('submit', async e => {
      e.preventDefault();
      const slug = ($('slugInput') || {}).value?.trim?.() || '';
      if (!slug) return;
      const btn = $('startBtn');
      btn.disabled = true;
      try {
        const r = await fetch('/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ slug }) });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || d.error || 'Failed');
        addActivity('New window: ' + d.slug, 'won');
        summaryModalShown = false;
      } catch (err) { alert(err.message); }
      btn.disabled = false;
      pollBalance();
      connectWs();
    });

    const filterBar = $('activityFilterBar');
    if (filterBar) filterBar.querySelectorAll('.filter-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        filterBar.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        store.activityFilter = btn.dataset.filter;
        scheduleRender();
      });
    });

    let sseEventSource = null;
    const SSE_BACKOFF_MS = [1000, 2000, 4000, 8000, 30000];

    function connectSSE() {
      if (sseEventSource && sseEventSource.readyState === 1) return;
      if (sseEventSource) {
        sseEventSource.close();
        sseEventSource = null;
      }
      const base = location.origin || 'http://127.0.0.1:8000';
      const es = new EventSource(base + '/events');
      sseEventSource = es;
      es.onmessage = (e) => {
        try {
          if (e.data && e.data.trim() && !e.data.startsWith(':')) {
            const ev = JSON.parse(e.data);
            store.eventFeed.unshift(ev);
            if (store.eventFeed.length > 100) store.eventFeed.pop();
            store.sseBackoffIdx = 0;
            scheduleRender();
          }
        } catch (err) {}
      };
      es.onerror = () => {
        es.close();
        sseEventSource = null;
        const delay = SSE_BACKOFF_MS[Math.min(store.sseBackoffIdx, SSE_BACKOFF_MS.length - 1)];
        store.sseBackoffIdx++;
        setTimeout(() => { store.sseBackoffIdx = Math.max(0, store.sseBackoffIdx - 1); connectSSE(); }, delay);
      };
    }
    connectSSE();
    fetch('/events-initial').then(r => r.json()).then(d => {
      if (d.events && d.events.length) {
        store.eventFeed = (d.events || []).concat(store.eventFeed).slice(0, 100);
        scheduleRender();
      }
    }).catch(() => {});

    const resumeBtn = $('resumeBtn');
    if (resumeBtn) resumeBtn.addEventListener('click', async () => {
      try {
        await fetch('/resume', { method: 'POST' });
        addActivity('Manual resume triggered', '');
        pollBalance();
      } catch (e) { console.warn(e); }
    });

    let ws = null;
    let wsBackoffIdx = 0;
    let wsHeartbeatTimer = null;
    let wsReconnectTimer = null;

    function clearWsTimers() {
      if (wsHeartbeatTimer) { clearInterval(wsHeartbeatTimer); wsHeartbeatTimer = null; }
      if (wsReconnectTimer) { clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }
    }

    function scheduleWsReconnect() {
      if (store.wsReconnectScheduled) return;
      store.wsReconnectScheduled = true;
      const delay = WS_BACKOFF_MS[Math.min(wsBackoffIdx, WS_BACKOFF_MS.length - 1)];
      wsBackoffIdx++;
      wsReconnectTimer = setTimeout(() => {
        store.wsReconnectScheduled = false;
        connectWs();
        wsReconnectTimer = null;
      }, delay);
    }

    function connectWs() {
      if (store.wsConnecting) return;
      store.wsConnecting = true;
      fetch('/ws-tokens').then(r => r.json()).then(data => {
        const tokenIds = data.token_ids || [];
        if (tokenIds.length === 0) { store.wsConnecting = false; return; }
        store.wsState = 'reconnecting';
        store.wsDisconnectedAt = null;
        updateWsIndicator();
        if (ws) {
          ws.onclose = null;
          ws.onerror = null;
          ws.onmessage = null;
          ws.onopen = null;
          ws.close();
          ws = null;
        }
        clearWsTimers();
        ws = new WebSocket(WS_URL);
        ws.onopen = () => {
          ws.send(JSON.stringify({ type: 'market', assets_ids: tokenIds, custom_feature_enabled: true }));
          store.wsState = 'connected';
          store.wsConnecting = false;
          store.wsDisconnectedAt = null;
          store.lastWsMessageAt = Date.now();
          wsBackoffIdx = 0;
          clearWsTimers();
          wsHeartbeatTimer = setInterval(() => {
            if (!ws || ws.readyState !== 1) return;
            const elapsed = Date.now() - (store.lastWsMessageAt || 0);
            if (elapsed > WS_HEARTBEAT_TIMEOUT_MS) {
              clearWsTimers();
              ws.close();
            }
          }, WS_HEARTBEAT_INTERVAL_MS);
          updateWsIndicator();
        };
        ws.onmessage = (ev) => {
          store.lastWsMessageAt = Date.now();
          try {
            const msg = typeof ev.data === 'string' ? JSON.parse(ev.data) : JSON.parse(ev.data.toString());
            const list = Array.isArray(msg) ? msg : [msg];
            for (const m of list) {
              if (!m || typeof m !== 'object') continue;
              const tid = m.asset_id || m.assetId;
              if (!tid) continue;
              const evt = m.event_type || m.type || '';
              let ask = null;
              if (evt === 'book' && m.asks && m.asks[0]) {
                ask = typeof m.asks[0] === 'object' ? parseFloat(m.asks[0].price || m.asks[0][0]) : parseFloat(m.asks[0]);
              } else if (evt === 'price_change' && (m.side || '').toLowerCase() === 'sell') {
                ask = parseFloat(m.price);
              } else if (evt === 'best_bid_ask' && m.best_ask != null) {
                ask = parseFloat(m.best_ask);
              }
              if (ask != null && !isNaN(ask)) {
                store.tokenAsks[tid] = ask;
                scheduleRender();
              }
            }
          } catch (e) {}
        };
        ws.onclose = () => {
          store.wsConnecting = false;
          clearWsTimers();
          ws = null;
          store.wsDisconnectedAt = store.wsDisconnectedAt || Date.now();
          store.wsState = 'reconnecting';
          // Keep tokenAsks intact — show stale data while reconnecting
          updateWsIndicator();
          scheduleWsReconnect();
        };
        ws.onerror = () => {
          store.wsState = 'reconnecting';
          updateWsIndicator();
        };
      }).catch(() => {
        store.wsConnecting = false;
        scheduleWsReconnect();
      });
    }

    function getDisplayWsState() {
      if (store.wsState === 'connected') return 'connected';
      if (store.wsDisconnectedAt && (Date.now() - store.wsDisconnectedAt) > WS_DISCONNECT_DEBOUNCE_MS) return 'disconnected';
      return 'reconnecting';
    }

    function updateWsIndicator() {
      const ind = $('wsIndicator');
      const dot = $('wsDot');
      const text = $('wsStatus');
      if (!dot || !text) return;
      const display = getDisplayWsState();
      dot.className = 'ws-dot ' + (display === 'connected' ? 'connected' : display === 'reconnecting' ? 'reconnecting' : 'disconnected');
      text.textContent = display === 'connected' ? 'Live' : display === 'reconnecting' ? 'Reconnecting…' : 'Disconnected';
      ind.style.display = (store.arbMarkets?.length > 0 || store.sniperUpToken) ? 'inline-flex' : 'none';
    }

    function scheduleRender() {
      if (renderScheduled) return;
      renderScheduled = true;
      setTimeout(() => { renderScheduled = false; render(); }, DEBOUNCE_MS);
    }

    function render() {
      const st = store.status; const mkt = store.market; const cfg = store.config; const sess = store.sessionStats;
      const settlement = st?.settlement_data || null;
      const slug = st?.slug || '';
      const asset = slug.split('-')[0]?.toUpperCase() || '—';
      const isArb = store.arbMarkets.length > 0;
      const botRunning = (st?.ws_connected && slug) || (slug && settlement) || isArb;

      let upAsk = mkt?.best_ask_up; let downAsk = mkt?.best_ask_down;
      if (st?.token_mapping && store.tokenAsks[st.token_mapping.up] != null) upAsk = store.tokenAsks[st.token_mapping.up];
      if (st?.token_mapping && store.tokenAsks[st.token_mapping.down] != null) downAsk = store.tokenAsks[st.token_mapping.down];
      if (store.sniperUpToken && store.tokenAsks[store.sniperUpToken] != null) upAsk = store.tokenAsks[store.sniperUpToken];
      if (store.sniperDownToken && store.tokenAsks[store.sniperDownToken] != null) downAsk = store.tokenAsks[store.sniperDownToken];

      let cost = (upAsk != null && downAsk != null) ? upAsk + downAsk + (store.feeBps || 100) / 10000 : mkt?.effective_cost;
      if (cost != null && (upAsk + downAsk) > ARB_MAX_COMBINED) cost = null;
      let edgeVal = cost != null ? 1 - cost : mkt?.edge;
      const spreadVal = (upAsk != null && downAsk != null) && (upAsk + downAsk) <= ARB_MAX_COMBINED ? 1 - (upAsk + downAsk) : null;
      if (st?.market_closed || (cost != null && (cost < 0.5 || cost > 1.5))) cost = null;
      const saneEdge = (edgeVal != null && edgeVal >= -0.5 && edgeVal <= 0.5) ? edgeVal : null;

      const bal = st?.balance_usd;
      const startBal = st?.starting_balance_usd ?? cfg?.mode?.starting_balance_usd ?? 23404.52;
      const costDeploy = st?.cost_deployed_usd;
      const positions = store.positions;
      const bestBidUp = mkt?.best_bid_up; const bestBidDown = mkt?.best_bid_down;
      let unrealizedVal = 0;
      positions.forEach(p => {
        const shares = p.avg_price > 0 ? p.size / p.avg_price : 0;
        const bid = (p.outcome === 'Up' || p.outcome === 'up') ? bestBidUp : bestBidDown;
        if (bid != null && shares > 0) unrealizedVal += shares * bid;
      });
      const equity = bal != null ? bal + unrealizedVal : null;
      const startEquityToday = getStartingEquityToday();
      if (equity != null && startEquityToday == null) setStartingEquityToday(equity);
      const todayStart = startEquityToday ?? equity ?? startBal;
      const pnlToday = (equity != null && todayStart != null) ? equity - todayStart : null;
      const pnlLive = (equity != null && startBal != null && startBal > 0) ? equity - startBal : null;
      const pnl = settlement ? settlement.pnl_usd : (pnlToday != null ? pnlToday : pnlLive);
      const finalBal = settlement ? settlement.final_balance_usd : equity;
      const pairedShares = settlement ? settlement.paired_shares : null;
      const tradesToday = sess?.trades_today ?? 0;
      const sellTrades = (sess?.trades || []).filter(t => t.side === 'sell' && t.pnl != null);
      const avgProfit = sellTrades.length > 0 ? sellTrades.reduce((s, t) => s + (t.pnl || 0), 0) / sellTrades.length : null;
      const winRate = sess?.win_rate;

      setText('liveBadge', isArb ? 'Arb Active' : (st?.ws_connected ? 'Live Sniper Active' : 'Sniper inactive'));
      setClass('liveBadge', 'live-badge' + (isArb || st?.ws_connected ? '' : ' inactive'));
      const currentEquity = equity ?? bal;
      if (currentEquity != null && lastBalance != null && currentEquity > lastBalance) {
        const el = $('balanceMetric');
        if (el) { el.classList.add('balance-flash'); setTimeout(() => el.classList.remove('balance-flash'), 600); }
      }
      lastBalance = currentEquity;
      setText('balanceVal', bal != null ? fmtUsd(bal) : (botRunning ? '—' : fmtUsd(startBal || 23404.52)));
      setText('balanceSub', 'of ' + fmtUsd(startBal || 23404.52));
      setText('pnlVal', fmtUsdSigned(pnl));
      setClass('pnlVal', 'metric-value' + (pnl != null ? (pnl >= 0 ? ' positive' : ' negative') : ''));
      setText('pnlSub', settlement ? 'Paired: ' + (pairedShares || 0).toFixed(2) + ' shares' : (pnlToday != null ? 'Today (vs midnight)' : (costDeploy != null && costDeploy > 0 ? 'Deployed: ' + fmtUsd(costDeploy) : '—')));
      setText('recordVal', fmtUsd(finalBal));
      setText('recordSub', settlement ? 'Final balance' : 'Equity (balance + positions)');
      const pnlPct = (pnl != null && startBal != null && startBal > 0) ? (pnl / startBal * 100) : null;
      setText('winRateVal', winRate != null ? winRate.toFixed(1) + '%' : (pnlPct != null ? (pnlPct >= 0 ? '+' : '') + pnlPct.toFixed(1) + '%' : '—'));
      setStyleProp('winRateCircle', '--pct', (winRate != null ? winRate : (pnlPct != null ? Math.min(100, Math.max(0, 50 + pnlPct)) : 0)));
      setText('tradesToday', "· Today: " + tradesToday);
      const arbPnl = sess?.arb_pnl_today ?? 0;
      const sniperPnl = sess?.sniper_pnl_today ?? 0;
      const arbWr = sess?.arb_win_rate;
      const sniperWr = sess?.sniper_win_rate;
      const arbPnlEl = $('arbPnlSub');
      const sniperPnlEl = $('sniperPnlSub');
      const arbWrEl = $('arbWinRateSub');
      const sniperWrEl = $('sniperWinRateSub');
      if (arbPnlEl) arbPnlEl.textContent = 'Arb P&L: ' + fmtUsdSigned(arbPnl);
      if (sniperPnlEl) sniperPnlEl.textContent = 'Sniper P&L: ' + fmtUsdSigned(sniperPnl);
      if (arbWrEl) arbWrEl.textContent = arbWr != null ? 'Arb WR: ' + arbWr.toFixed(1) + '%' : 'Arb: —';
      if (sniperWrEl) sniperWrEl.textContent = sniperWr != null ? 'Sniper WR: ' + sniperWr.toFixed(1) + '%' : 'Sniper: —';
      setText('avgProfitPerTrade', avgProfit != null ? 'Avg: ' + fmtUsd(avgProfit) + '/trade' : '—');
      setText('costDeployed', fmtUsd(costDeploy));
      const renderBuyFills = (sess?.session_stats || {}).buy_fills ?? 0;
      const renderSellFills = (sess?.session_stats || {}).sell_fills ?? 0;
      const renderTotalTrades = renderBuyFills + renderSellFills;
      const tradesTotalEl = $('tradesTotalVal');
      if (tradesTotalEl) {
        tradesTotalEl.textContent = renderTotalTrades;
        tradesTotalEl.className = 'trades-total' + (renderTotalTrades > 0 ? ' has-trades' : '');
      }
      const tradesTotalSubEl = $('tradesTotalSub');
      if (tradesTotalSubEl) tradesTotalSubEl.textContent = botRunning ? (renderTotalTrades === 0 ? 'No fills yet — watching for opportunities' : 'Live from order client') : 'Bot not connected yet';
      const tradesExecutedBuysEl = $('tradesExecutedBuys');
      if (tradesExecutedBuysEl) tradesExecutedBuysEl.textContent = renderBuyFills;
      const tradesExecutedSellsEl = $('tradesExecutedSells');
      if (tradesExecutedSellsEl) tradesExecutedSellsEl.textContent = renderSellFills;

      const winEnd = store.arbMarkets.length ? store.arbMarkets.reduce((acc, m) => { const e = m.end_date ? new Date(m.end_date) : null; return !acc || (e && e < acc) ? e : acc; }, null) : null;
      const rem = windowRemaining(winEnd ? (winEnd.toISOString ? winEnd.toISOString() : winEnd) : st?.window_end_utc);
      if (st?.market_closed) { setText('timerPill', 'CLOSED'); setClass('timerPill', 'pill closed'); }
      else if (st?.ws_connected || isArb) { setText('timerPill', 'LIVE'); setClass('timerPill', 'pill live'); }
      else { setText('timerPill', 'WAITING'); setClass('timerPill', 'pill waiting'); }
      setText('timerVal', rem != null ? rem : (botRunning ? '—' : 'Start bot'));
      setText('syncedPill', (st?.ws_connected || store.wsState === 'connected') ? 'Synchronized' : '—');

      setText('assetName', isArb ? '4 Arb Markets' : (asset + ' Up/Down'));
      const wsDisplay = getDisplayWsState ? getDisplayWsState() : store.wsState;
      const reconnectingHint = (isArb && wsDisplay === 'reconnecting') ? ' (reconnecting)' : '';
      setText('assetStatus', (st?.market_closed ? ' Closed' : ((st?.ws_connected || isArb) ? ' Open' : '')) + reconnectingHint);
      const assetPriceStale = (upAsk != null && downAsk != null) && (upAsk + downAsk) > ARB_MAX_COMBINED;
      setText('assetPrice', st?.market_closed ? '—' : (assetPriceStale ? 'Stale' : (upAsk != null && downAsk != null ? fmtUsd(upAsk + downAsk) : '—')));
      setText('costExplain', st?.market_closed ? 'Session complete' : (cost != null ? 'Pay ' + fmtUsd(cost) + (cost < 1 ? ' → Profit ' + ((1 - cost) * 100).toFixed(0) + '¢' : ' → Lose ' + ((cost - 1) * 100).toFixed(0) + '¢') : '—'));
      setText('effectiveCost', cost != null ? fmtUsd(cost) : '—');
      setText('currentSpread', spreadVal != null ? (spreadVal * 100).toFixed(2) + '%' : '—');
      setClass('currentSpread', 'spread-val' + (spreadVal != null && spreadVal >= (store.arbThreshold || 0.03) ? ' positive' : ''));
      const lastOpp = store.lastOpportunity || st?.arb_last_opportunity_ts;
      setText('lastOpportunity', lastOpp ? new Date(lastOpp).toLocaleTimeString() : '—');
      setText('edgeDisplay', st?.market_closed ? '—' : (saneEdge != null ? (saneEdge >= 0 ? '+' : '') + (saneEdge * 100).toFixed(2) + '%' : (cost != null ? (cost < 1 ? 'Positive' : 'Negative') : '—')));

      const tsEl = $('tradeStatus');
      const tsIcon = $('tradeStatusIcon');
      const tsText = $('tradeStatusText');
      let tsState = 'waiting';
      if (!botRunning) tsState = 'waiting';
      else if (st?.market_closed) tsState = 'bad';
      else if (saneEdge != null && saneEdge >= 0.00025) tsState = 'ready';
      else if (saneEdge != null && saneEdge >= 0) tsState = 'ready';
      else if (cost != null && cost < 1.5) tsState = 'waiting';
      if (tsEl) tsEl.className = 'trade-status ' + tsState;
      if (tsIcon) tsIcon.textContent = !botRunning ? '▶' : (st?.market_closed ? '●' : (saneEdge != null && saneEdge >= 0.00025 ? '✓' : (saneEdge != null && saneEdge >= 0 ? '◐' : '○')));
      if (tsText) tsText.textContent = !botRunning ? (isArb ? 'Arb bot running' : 'Enter slug and click Start Bot') : (st?.market_closed ? 'Market closed' : (saneEdge != null && saneEdge >= 0.00025 ? 'Ready! Bot will buy when orders available' : (saneEdge != null && saneEdge >= 0 ? 'Nearly ready' : (cost != null && cost < 1.5 ? 'Waiting — cost too high' : 'Connecting…'))));

      const sumEl = $('settlementSummary');
      if (sumEl) sumEl.style.display = settlement ? 'block' : 'none';
      if (settlement) {
        setText('settlementPaired', (settlement.paired_shares || 0).toFixed(2));
        setText('settlementCost', fmtUsd(settlement.paired_cost_usd));
        setText('settlementReturn', fmtUsd(settlement.paired_return_usd));
        setText('settlementUnpairedUp', (settlement.up_unpaired_shares || 0).toFixed(2));
        setText('settlementUnpairedDown', (settlement.down_unpaired_shares || 0).toFixed(2));
      }

      const arbPos = store.livePositions?.arb || [];
      const sniperPos = store.livePositions?.sniper || [];
      const ocPos = store.livePositions?.order_client || store.positions;
      let posHtml = '';
      if (arbPos.length === 0 && sniperPos.length === 0 && (ocPos || []).length === 0) {
        posHtml = '<p style="color:var(--text-muted)">No positions</p>';
      } else {
        arbPos.forEach(p => {
          posHtml += '<div class="position-card"><strong>[ARB]</strong> ' + (p.asset || '') + ' YES+NO cost ' + fmtUsd(p.combined_cost) + '</div>';
        });
        sniperPos.forEach(p => {
          posHtml += '<div class="position-card"><strong>[SNIPER]</strong> ' + (p.asset || '') + ' ' + (p.direction || '') + ' ' + fmtUsd(p.size_usdc) + ' conf ' + (p.confidence || 0).toFixed(0) + '%</div>';
        });
        (ocPos || []).forEach(p => {
          posHtml += '<div class="position-card"><strong>Order</strong> ' + (p.outcome || '') + ' ' + fmtUsd(p.size) + ' @ ' + (p.avg_price || 0).toFixed(4) + '</div>';
        });
      }
      setHtml('positionsContainer', posHtml);
      const orders = store.orders;
      setHtml('ordersBody', orders.length === 0 ? '<tr><td colspan="4" style="color:var(--text-muted)">No open orders</td></tr>' : orders.map(o => '<tr><td>' + (o.side || 'buy').toUpperCase() + '</td><td>' + o.outcome + '</td><td>' + o.price.toFixed(4) + '</td><td>' + (o.side === 'sell' ? o.size.toFixed(2) + ' sh' : o.size) + '</td></tr>').join(''));

      const events = store.eventFeed || [];
      function fmtEvent(ev) {
        const t = ev.ts ? ev.ts.slice(11, 19) : '—';
        const strat = (ev.strategy || '').toUpperCase();
        const tag = strat === 'ARB' ? 'arb' : strat === 'SNIPER' ? 'sniper' : '';
        const isMissed = (ev.event_type || '') === 'MISSED';
        let msg = (ev.event_type || '') + ' ' + (ev.asset || '') + (ev.direction ? ' ' + ev.direction : '');
        if (ev.token_price != null) msg += ' @ ' + ev.token_price.toFixed(2);
        if (ev.size_usd != null) msg += ' ' + fmtUsd(ev.size_usd);
        if (ev.pnl_usd != null) msg += ' P&L ' + fmtUsdSigned(ev.pnl_usd);
        if (ev.pnl_pct != null) msg += ' (' + (ev.pnl_pct >= 0 ? '+' : '') + ev.pnl_pct + '%)';
        if (ev.confidence != null) msg += ' conf ' + ev.confidence.toFixed(0);
        if (ev.reason) msg += ' — ' + ev.reason;
        const cls = isMissed ? 'missed' : (ev.pnl_usd != null ? (ev.pnl_usd >= 0 ? 'won' : 'lost') : '');
        return { t, strat, tag, msg, cls, isMissed };
      }
      let filtered = events.map(fmtEvent);
      if (store.activityFilter === 'arb') filtered = filtered.filter(e => e.strat === 'ARB');
      else if (store.activityFilter === 'sniper') filtered = filtered.filter(e => e.strat === 'SNIPER');
      else if (store.activityFilter === 'missed') filtered = filtered.filter(e => e.isMissed);
      const emptyMsg = filtered.length === 0 ? (events.length === 0 ? 'Waiting for events…' : 'No events match filter') : '';
      setHtml('activityFeed', filtered.length ? filtered.slice(0, 50).map((a, i) => '<div class="activity-item ' + a.cls + (i === 0 ? ' new' : '') + '"><span class="activity-time">' + a.t + '</span><span class="event-strategy ' + a.tag + '">[' + a.strat + ']</span><span class="activity-msg ' + (a.cls === 'won' ? 'won' : (a.cls === 'lost' ? 'lost' : '')) + '">' + a.msg + '</span></div>').join('') : '<div class="activity-item"><span class="activity-time">—</span><span class="activity-msg" style="color:var(--text-muted)">' + emptyMsg + '</span></div>');

      const botState = store.botState;
      const pauseBanner = $('pauseBanner');
      if (pauseBanner) {
        if (botState && botState.state) {
          pauseBanner.style.display = 'flex';
          pauseBanner.className = 'pause-banner ' + (botState.state === 'PAUSED' ? 'paused' : 'running');
          setText('botStateText', botState.state);
          setText('pauseReasonText', botState.pause_reason || '');
          setStyle('resumeBtn', 'display', botState.state === 'PAUSED' ? 'inline-block' : 'none');
        } else { pauseBanner.style.display = 'none'; }
      }

      if (store.arbMarkets.length) {
        setStyle('heatmapSection', 'display', 'block');
        const spotPrices = store.spotPrices || {};
        const signals = store.sniperSignals || {};
        const marketsNeedingRefresh = [];
        setHtml('heatmapGrid', store.arbMarkets.map(m => {
          let yA = store.tokenAsks[m.yes_token]; let nA = store.tokenAsks[m.no_token];
          const rest = store.arbPrices?.[m.slug];
          if (yA == null && rest?.yes_ask != null) yA = rest.yes_ask;
          if (nA == null && rest?.no_ask != null) nA = rest.no_ask;
          const combined = (yA != null && nA != null) ? yA + nA : null;
          const stale = combined != null && combined > ARB_MAX_COMBINED;
          if (stale) marketsNeedingRefresh.push(m);
          const comb = !stale ? combined : null;
          const sp = comb != null ? 1 - comb : null;
          const sig = signals[m.slug] || {};
          const upConf = sig.up_signal?.confidence || 0;
          const downConf = sig.down_signal?.confidence || 0;
          const bestConf = Math.max(upConf, downConf);
          const bestDir = upConf >= downConf ? 'UP' : 'DOWN';
          const spot = spotPrices[m.asset];
          const rem = m.end_date ? windowRemaining(m.end_date) : '—';
          let cls = 'no-opp';
          if (stale) cls = 'no-opp';
          else if (sp != null && sp >= store.arbThreshold) cls = 'arb';
          else if (bestConf >= 70) cls = 'arb';
          else if (bestConf >= 50 || (sp != null && sp >= store.arbThreshold * 0.8)) cls = 'close';
          const costStr = stale ? 'Stale' : (comb != null ? fmtUsd(comb) : '—');
          const spreadStr = stale ? 'Stale' : (sp != null ? (sp * 100).toFixed(2) + '%' : '—');
          return '<div class="heatmap-card ' + cls + '"><strong>' + m.asset + '</strong><div>YES: ' + (yA != null ? yA.toFixed(2) : '—') + ' | NO: ' + (nA != null ? nA.toFixed(2) : '—') + ' | Cost: ' + costStr + '</div><div>Spot: ' + (spot != null ? fmtUsd(spot) : '—') + ' | Spread: ' + spreadStr + '</div><div>Sniper conf: ' + bestConf.toFixed(0) + '% ' + (bestConf >= 50 ? bestDir : '') + '</div><div>Window: ' + rem + '</div>' + (stale ? '<div class="arb-badge" style="background:var(--red)">STALE</div>' : (sp != null && sp >= store.arbThreshold ? '<div class="arb-badge">ARB</div>' : (bestConf >= 70 ? '<div class="arb-badge">SNIPER</div>' : ''))) + '</div>';
        }).join(''));
        if (marketsNeedingRefresh.length) {
          marketsNeedingRefresh.forEach(m => { delete store.tokenAsks[m.yes_token]; delete store.tokenAsks[m.no_token]; });
          pollBalance();
        }
      } else { setStyle('heatmapSection', 'display', 'none'); }

      const signals = store.sniperSignals || {};
      const sigGrid = $('sniperSignalGrid');
      const sniperSection = $('sniperSignalSection');
      if (sniperSection) sniperSection.style.display = (isArb && Object.keys(signals).length > 0) ? 'block' : 'none';
      const SNIPER_MIN_CONFIDENCE = 70;
      if (sigGrid && Object.keys(signals).length > 0) {
        sigGrid.innerHTML = Object.entries(signals).map(([slug, s]) => {
          const up = s.up_signal || {}; const down = s.down_signal || {};
          const best = (up.confidence || 0) >= (down.confidence || 0) ? up : down;
          const conf = best.confidence || 0;
          const dir = conf >= 50 ? (best.direction || (up.confidence >= down.confidence ? 'UP' : 'DOWN')) : '—';
          const entry = conf >= SNIPER_MIN_CONFIDENCE ? 'CONFIRMED' : (conf >= 50 ? 'WAITING' : 'NO TRADE');
          const barColor = conf >= 70 ? 'var(--green)' : (conf >= 50 ? 'var(--yellow)' : 'var(--red)');
          const confBar = '<div style="background:rgba(48,54,61,0.6);height:8px;border-radius:4px;overflow:hidden"><div style="width:' + Math.min(100, conf) + '%;height:100%;background:' + barColor + '"></div></div>';
          return '<div class="sniper-signal-card"><strong>' + (s.asset || slug) + '</strong> RSI ' + (up.rsi != null ? up.rsi.toFixed(0) : '—') + ' | MACD ' + (up.macd_hist != null ? up.macd_hist.toFixed(4) : '—') + ' | BB ' + (up.bb_position != null ? up.bb_position.toFixed(2) : '—') + ' | VWAP ' + (up.vwap_dist != null ? (up.vwap_dist * 100).toFixed(2) + '%' : '—') + '<br>Confidence ' + conf.toFixed(0) + '% ' + confBar + ' | Dir ' + dir + ' | Entry ' + entry + '</div>';
        }).join('');
      }

      const sessionStart = st?.session_start_time;
      const pnls = (sess?.trades || []).filter(t => t.pnl != null).map(t => t.pnl);
      const bestTrade = pnls.length ? Math.max(...pnls) : null;
      const worstTrade = pnls.length ? Math.min(...pnls) : null;
      const totalProfit = (sess?.arb_pnl_today || 0) + (sess?.sniper_pnl_today || 0);
      const arbTrades = sess?.arb_resolved ?? 0;
      const sniperTrades = sess?.sniper_resolved ?? 0;
      const sessionStatsRows = [
        ['Session start', sessionStart ? new Date(sessionStart).toLocaleTimeString() : '—'],
        ['Arb trades', arbTrades],
        ['Sniper trades', sniperTrades],
        ['Arb profit', fmtUsdSigned(sess?.arb_pnl_today)],
        ['Sniper profit', fmtUsdSigned(sess?.sniper_pnl_today)],
        ['Total profit', fmtUsdSigned(totalProfit)],
        ['Arb win rate', sess?.arb_win_rate != null ? sess.arb_win_rate.toFixed(1) + '%' : '—'],
        ['Sniper win rate', sess?.sniper_win_rate != null ? sess.sniper_win_rate.toFixed(1) + '%' : '—'],
        ['Best trade', fmtUsd(bestTrade)],
        ['Worst trade', fmtUsd(worstTrade)],
        ['Avg/trade', fmtUsd(avgProfit)],
      ];
      setHtml('sessionStatsGrid', sessionStatsRows.map(([l, v]) => '<div class="modal-stat"><span>' + l + '</span><span>' + v + '</span></div>').join(''));

      updateWsIndicator();
    }

    function effectiveCost(up, down, feeBps) {
      if (up == null || down == null) return null;
      return up + down + (feeBps || 0) / 10000;
    }
    function edge(up, down, feeBps) {
      const c = effectiveCost(up, down, feeBps);
      return c != null ? 1 - c : null;
    }

    let pollIntervalId = null;
    let pollWsIndicatorId = null;
    function schedulePollPause() {
      if (pollIntervalId) { clearInterval(pollIntervalId); pollIntervalId = null; }
      if (pollWsIndicatorId) { clearInterval(pollWsIndicatorId); pollWsIndicatorId = null; }
      setTimeout(() => {
        store.consecutivePollFailures = 0;
        pollIntervalId = setInterval(pollBalance, BALANCE_POLL_MS);
        pollWsIndicatorId = setInterval(updateWsIndicator, 1000);
        pollBalance();
      }, POLL_PAUSE_MS);
    }

    async function pollBalance() {
      try {
        const fetcher = (url) => fetchWithTimeout(url).then(r => r.ok ? r.json() : {}).catch(() => ({}));
        const [st, mkt, pos, ord, cfg, sess, botState, arb, wsTokens, livePos, sniperSigs, spotPrices] = await Promise.all([
          fetcher('/status'),
          fetcher('/market'),
          fetcher('/positions').then(d => d.positions !== undefined ? d : { positions: [] }),
          fetcher('/orders').then(d => d.orders !== undefined ? d : { orders: [] }),
          fetcher('/config'),
          fetcher('/session-stats'),
          fetcher('/bot-state'),
          fetcher('/arb-markets'),
          fetcher('/ws-tokens'),
          fetcher('/live-positions'),
          fetcher('/sniper-signals'),
          fetcher('/spot-prices'),
        ]);
        if (Object.keys(st).length === 0 && Object.keys(mkt).length === 0 && !arb.markets?.length) {
          store.consecutivePollFailures++;
          if (store.arbDataCache?.markets?.length) {
            store.arbMarkets = store.arbDataCache.markets;
            store.arbPrices = store.arbDataCache.arb_prices || {};
          }
          if (store.consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
            if (store.consecutivePollFailures === MAX_CONSECUTIVE_POLL_FAILURES) addActivity('Could not reach bot. Make sure python main.py --arb is running.', '');
            setText('tradeStatusText', 'Connection failed — pausing 10s…');
            schedulePollPause();
          } else if (store.arbDataCache) {
            setText('tradeStatusText', 'Reconnecting…');
          }
          updateWsIndicator();
          scheduleRender();
          return;
        }
        store.consecutivePollFailures = 0;
        if (arb.markets && arb.markets.length) {
          store.arbDataCache = { markets: arb.markets, arb_prices: arb.arb_prices || {} };
        }
        store.status = st;
        store.market = mkt;
        store.positions = pos.positions || [];
        store.orders = ord.orders || [];
        store.config = cfg;
        store.sessionStats = sess;
        store.botState = botState;
        store.feeBps = mkt.fee_bps ?? 100;
        store.livePositions = livePos && Array.isArray(livePos.arb) ? livePos : { arb: [], sniper: [], order_client: pos.positions || [] };
        store.sniperSignals = (sniperSigs && sniperSigs.signals) ? sniperSigs.signals : {};
        store.spotPrices = spotPrices || {};
        if (arb.markets && arb.markets.length) {
          store.arbMarkets = arb.markets;
          store.arbPrices = arb.arb_prices || {};
          store.arbThreshold = arb.min_profit_threshold ?? 0.03;
          store.marketByYesToken = {}; store.marketByNoToken = {};
          arb.markets.forEach(m => { store.marketByYesToken[m.yes_token] = m; store.marketByNoToken[m.no_token] = m; });
        }
        const isArbMode = st.arb_mode || store.arbMarkets.length > 0;
        if (isArbMode) {
          setStyle('slugForm', 'display', 'none');
          setStyle('arbModeMsg', 'display', 'block');
          setText('headerSubtitle', 'BTC/ETH/SOL/XRP 15-min Arb');
        } else {
          setStyle('slugForm', 'display', 'flex');
          setStyle('arbModeMsg', 'display', 'none');
          setText('headerSubtitle', '15-min Crypto Up/Down Sniper');
        }
        if (wsTokens.token_ids?.length && !store.wsConnecting && !store.wsReconnectScheduled && (!ws || ws.readyState !== 1)) connectWs();
        if (wsTokens.mode === 'sniper' && wsTokens.token_ids?.length >= 2) { store.sniperUpToken = wsTokens.token_ids[0]; store.sniperDownToken = wsTokens.token_ids[1]; }
        else if (wsTokens.mode === 'arb') { store.sniperUpToken = null; store.sniperDownToken = null; }
        const settlement = st.settlement_data || null;
        const slug = st.slug || '';
        const asset = slug.split('-')[0]?.toUpperCase() || '—';
        const isArbFromStatus = st.arb_mode || store.arbMarkets.length > 0;
        const botRunning = isArbFromStatus || st.ws_connected || (st.slug && st.settlement_data);
        setText('liveBadge', isArbFromStatus ? 'Arb Active' : (st.ws_connected ? 'Live Sniper Active' : 'Sniper inactive'));
        setClass('liveBadge', 'live-badge' + (isArbFromStatus || st.ws_connected ? '' : ' inactive'));
        const bal = st.balance_usd;
        const startBal = st.starting_balance_usd ?? (cfg?.mode?.starting_balance_usd ?? 23404.52);
        const costDeploy = st.cost_deployed_usd;
        setText('balanceVal', bal != null ? fmtUsd(bal) : (botRunning ? '—' : fmtUsd(startBal || 23404.52)));
        setText('balanceSub', 'of ' + fmtUsd(startBal || 23404.52));
        setText('costDeployed', fmtUsd(costDeploy));
        // Real-time P&L: equity = balance + unrealized position value; pnl = equity - starting
        const positions = store.positions;
        const bestBidUp = mkt.best_bid_up, bestBidDown = mkt.best_bid_down;
        let unrealizedVal = 0;
        positions.forEach(p => {
          const shares = p.avg_price > 0 ? p.size / p.avg_price : 0;
          const bid = (p.outcome === 'Up' || p.outcome === 'up') ? bestBidUp : bestBidDown;
          if (bid != null && shares > 0) unrealizedVal += shares * bid;
        });
        const equity = bal != null ? bal + unrealizedVal : null;
        const startEquityToday = getStartingEquityToday();
        if (equity != null && startEquityToday == null) setStartingEquityToday(equity);
        const todayStart = startEquityToday ?? equity ?? startBal;
        const pnlToday = (equity != null && todayStart != null) ? equity - todayStart : null;
        const pnlLive = (equity != null && startBal != null && startBal > 0) ? equity - startBal : null;
        const pnl = settlement ? settlement.pnl_usd : (pnlToday != null ? pnlToday : pnlLive);
        const finalBal = settlement ? settlement.final_balance_usd : equity;
        const pairedShares = settlement ? settlement.paired_shares : null;
        setText('pnlVal', fmtUsdSigned(pnl));
        setClass('pnlVal', 'metric-value' + (pnl != null ? (pnl >= 0 ? ' positive' : ' negative') : ''));
        setText('pnlSub', settlement ? 'Paired: ' + (pairedShares || 0).toFixed(2) + ' shares' : (pnlLive != null ? 'Live (balance + positions)' : (costDeploy != null && costDeploy > 0 ? 'Deployed: ' + fmtUsd(costDeploy) : '—')));
        const ss = sess.session_stats || {};
        const buyFills = ss.buy_fills ?? 0;
        const sellFills = ss.sell_fills ?? 0;
        const deployed = ss.total_cost_usd ?? costDeploy ?? 0;
        const pnlBannerEl = $('pnlBanner');
        if (pnlBannerEl) {
          if (botRunning || pnl != null || settlement) {
            pnlBannerEl.style.display = 'flex';
            const pnlStr = pnl != null ? fmtUsdSigned(pnl) : '';
            setText('pnlBannerText', pnl != null ? (pnl > 0 ? "You're up " + pnlStr : (pnl < 0 ? "You're down " + fmtUsd(Math.abs(pnl)) : "Flat $0.00")) : 'Calculating…');
            setClass('pnlBannerText', 'pnl-main ' + (pnl != null ? (pnl > 0 ? 'positive' : (pnl < 0 ? 'negative' : 'neutral')) : 'neutral'));
            setText('pnlBannerSub', (startBal > 0 && pnl != null) ? ((pnl / startBal * 100) >= 0 ? '+' : '') + (pnl / startBal * 100).toFixed(1) + '% vs starting balance' : '');
            pnlBannerEl.className = 'pnl-banner ' + (pnl != null ? (pnl > 0 ? 'up' : (pnl < 0 ? 'down' : 'neutral')) : 'neutral');
          } else {
            pnlBannerEl.style.display = 'none';
          }
        }
        setText('buyFillsCount', buyFills);
        setText('sellFillsCount', sellFills);
        setText('deployedAmount', fmtUsd(deployed));
        const totalTrades = buyFills + sellFills;
        setText('tradesTotalVal', totalTrades);
        setClass('tradesTotalVal', 'trades-total' + (totalTrades > 0 ? ' has-trades' : ''));
        setText('tradesTotalSub', botRunning ? (totalTrades === 0 ? 'No fills yet — watching for opportunities' : 'Live from order client') : 'Bot not connected yet');
        setText('tradesExecutedBuys', buyFills);
        setText('tradesExecutedSells', sellFills);
        setText('recordVal', fmtUsd(finalBal));
        setText('recordSub', settlement ? 'Final balance' : 'Equity (balance + positions)');
        const winRate = sess.win_rate;
        const pnlPct = (pnl != null && startBal != null && startBal > 0) ? (pnl / startBal * 100) : null;
        setText('winRateVal', winRate != null ? winRate.toFixed(1) + '%' : (pnlPct != null ? (pnlPct >= 0 ? '+' : '') + pnlPct.toFixed(1) + '%' : '—'));
        setStyleProp('winRateCircle', '--pct', winRate != null ? winRate : (pnlPct != null ? Math.min(100, Math.max(0, 50 + pnlPct)) : 0));
        const tradesToday = sess.trades_today ?? 0;
        const sellTrades = (sess.trades || []).filter(t => t.side === 'sell' && t.pnl != null);
        const avgProfit = sellTrades.length > 0 ? sellTrades.reduce((s, t) => s + (t.pnl || 0), 0) / sellTrades.length : null;
        setText('tradesToday', "· Today: " + tradesToday);
        setText('totalTrades', pairedShares != null ? pairedShares.toFixed(1) + ' paired' : (sellTrades.length > 0 ? sellTrades.length + ' resolved' : (positions.length > 0 ? positions.length + ' positions' : '—')));
        setText('avgProfitPerTrade', avgProfit != null ? 'Avg: ' + fmtUsd(avgProfit) + '/trade' : '—');
        if (st.market_closed) {
          setText('timerPill', 'CLOSED');
          setClass('timerPill', 'pill closed');
        } else if (isArbFromStatus || st.ws_connected) {
          setText('timerPill', 'LIVE');
          setClass('timerPill', 'pill live');
        } else {
          setText('timerPill', 'WAITING');
          setClass('timerPill', 'pill waiting');
        }
        const winEnd = store.arbMarkets.length ? store.arbMarkets.reduce((acc, m) => { const e = m.end_date ? new Date(m.end_date) : null; return !acc || (e && e < acc) ? e : acc; }, null) : null;
        const rem = windowRemaining(winEnd ? winEnd.toISOString?.() : st.window_end_utc);
        setText('timerVal', rem != null ? rem : (botRunning ? '—' : 'Start bot'));
        setText('syncedPill', (st.ws_connected || (isArbFromStatus && store.wsState === 'connected')) ? 'Synchronized' : '—');
        setText('assetName', isArbFromStatus ? '4 Arb Markets' : (asset + ' Up/Down'));
        setText('assetStatus', st.market_closed ? ' Closed' : ((isArbFromStatus || st.ws_connected) ? ' Open' : ''));
        let upAsk = mkt.best_ask_up, downAsk = mkt.best_ask_down;
        const mapping = st.token_mapping || st.token_ids;
        if (mapping && store.tokenAsks[mapping.up] != null) upAsk = store.tokenAsks[mapping.up];
        if (mapping && store.tokenAsks[mapping.down] != null) downAsk = store.tokenAsks[mapping.down];
        if (wsTokens.token_ids && wsTokens.token_ids.length >= 2 && !mapping) {
          if (store.tokenAsks[wsTokens.token_ids[0]] != null) upAsk = store.tokenAsks[wsTokens.token_ids[0]];
          if (store.tokenAsks[wsTokens.token_ids[1]] != null) downAsk = store.tokenAsks[wsTokens.token_ids[1]];
        }
        let cost = (upAsk != null && downAsk != null) ? upAsk + downAsk + (store.feeBps || 100) / 10000 : mkt.effective_cost;
        if (cost != null && upAsk != null && downAsk != null && (upAsk + downAsk) > ARB_MAX_COMBINED) cost = null;
        let edgeVal = (cost != null) ? 1 - cost : mkt.edge;
        const spreadVal = (upAsk != null && downAsk != null) && (upAsk + downAsk) <= ARB_MAX_COMBINED ? 1 - (upAsk + downAsk) : null;
        if (spreadVal != null && edgeVal != null && edgeVal >= (store.arbThreshold || 0.03)) store.lastOpportunity = new Date().toISOString();
        if (st.market_closed || (cost != null && (cost < 0.5 || cost > 1.5))) cost = null;
        const saneEdge = (edgeVal != null && edgeVal >= -0.5 && edgeVal <= 0.5) ? edgeVal : null;
        const assetPriceStalePoll = (upAsk != null && downAsk != null) && (upAsk + downAsk) > ARB_MAX_COMBINED;
        setText('assetPrice', st.market_closed ? '—' : (assetPriceStalePoll ? 'Stale' : (upAsk != null && downAsk != null ? fmtUsd(upAsk + downAsk) : '—')));
        setText('costExplain', st.market_closed ? 'Session complete' : (cost != null ? 'Pay ' + fmtUsd(cost) + (cost < 1 ? ' → Profit ' + ((1 - cost) * 100).toFixed(0) + '¢' : ' → Lose ' + ((cost - 1) * 100).toFixed(0) + '¢') : '—'));
        setText('effectiveCost', cost != null ? fmtUsd(cost) : '—');
        setText('currentSpread', spreadVal != null ? (spreadVal * 100).toFixed(2) + '%' : '—');
        setClass('currentSpread', 'spread-val' + (spreadVal != null && spreadVal >= (store.arbThreshold || 0.03) ? ' positive' : ''));
        const lastOpp = store.lastOpportunity || st.arb_last_opportunity_ts;
        setText('lastOpportunity', lastOpp ? new Date(lastOpp).toLocaleTimeString() : '—');
        setText('edgeDisplay', st.market_closed ? '—' : (saneEdge != null ? (saneEdge >= 0 ? '+' : '') + (saneEdge * 100).toFixed(2) + '%' : (cost != null ? (cost < 1 ? 'Positive' : 'Negative') : '—')));
        const tsEl = $('tradeStatus');
        const tsIcon = $('tradeStatusIcon');
        const tsText = $('tradeStatusText');
        if (tsIcon) tsIcon.textContent = !botRunning ? '▶' : (st.market_closed ? '●' : (saneEdge != null && saneEdge >= 0.00025 ? '✓' : (saneEdge != null && saneEdge >= 0 ? '◐' : '○')));
        if (tsText) tsText.textContent = !botRunning ? (isArbFromStatus ? 'Arb bot running' : 'Enter slug above and click Start Bot to begin') : (st.market_closed ? 'Market closed — no new trades' : (saneEdge != null && saneEdge >= 0.00025 ? 'Ready! Bot will buy when orders available' : (saneEdge != null && saneEdge >= 0 ? 'Nearly ready — edge is small, bot may still trade' : (cost != null && cost < 1.5 ? 'Waiting — cost too high (need <$1 to profit). Bot is patient.' : (botRunning ? 'Connecting to market…' : 'Click Start Bot to begin')))));
        if (tsEl) tsEl.className = 'trade-status ' + (!botRunning ? 'waiting' : (st.market_closed ? 'bad' : (saneEdge != null && saneEdge >= 0.00025 ? 'ready' : (saneEdge != null && saneEdge >= 0 ? 'ready' : 'waiting'))));
        if (saneEdge != null && lastEdge !== saneEdge && Math.abs(saneEdge) <= 0.5) { if (lastEdge !== null) addActivity((saneEdge >= 0 ? 'Profit: ' : 'Loss: ') + (saneEdge * 100).toFixed(2) + '%'); lastEdge = saneEdge; }
        if (st.last_tick_time && store.activityLog.length === 0) addActivity('Last tick: ' + st.last_tick_time.slice(11, 19));
        if (settlement && !store.activityLog.some(a => a.msg && a.msg.includes('Session closed'))) {
          const p = settlement.pnl_usd;
          addActivity('Session closed. P&L: ' + fmtUsdSigned(p), p >= 0 ? 'won' : 'lost');
        }
        if (st.market_closed && settlement) showSessionSummaryModal(settlement);
        const sumEl = $('settlementSummary');
        if (sumEl) sumEl.style.display = settlement ? 'block' : 'none';
        if (settlement) {
          setText('settlementPaired', (settlement.paired_shares || 0).toFixed(2));
          setText('settlementCost', fmtUsd(settlement.paired_cost_usd));
          setText('settlementReturn', fmtUsd(settlement.paired_return_usd));
          setText('settlementUnpairedUp', (settlement.up_unpaired_shares || 0).toFixed(2));
          setText('settlementUnpairedDown', (settlement.down_unpaired_shares || 0).toFixed(2));
        }
        setHtml('positionsBody', positions.length === 0 ? '<tr><td colspan="3" style="color:var(--text-muted)">No positions</td></tr>' : positions.map(p => '<tr><td>' + p.outcome + '</td><td>' + p.size.toFixed(2) + '</td><td>' + p.avg_price.toFixed(4) + '</td></tr>').join(''));
        const orders = store.orders;
        setHtml('ordersBody', orders.length === 0 ? '<tr><td colspan="4" style="color:var(--text-muted)">No open orders</td></tr>' : orders.map(o => '<tr><td>' + (o.side || 'buy').toUpperCase() + '</td><td>' + o.outcome + '</td><td>' + o.price.toFixed(4) + '</td><td>' + (o.side === 'sell' ? o.size.toFixed(2) + ' sh' : o.size) + '</td></tr>').join(''));

        const pauseBanner = $('pauseBanner');
        if (pauseBanner) {
          if (botState && botState.state) {
            pauseBanner.style.display = 'flex';
            pauseBanner.className = 'pause-banner ' + (botState.state === 'PAUSED' ? 'paused' : 'running');
            setText('botStateText', botState.state);
            setText('pauseReasonText', botState.pause_reason || '');
            setStyle('resumeBtn', 'display', botState.state === 'PAUSED' ? 'inline-block' : 'none');
          } else { pauseBanner.style.display = 'none'; }
        }

        if (store.arbMarkets.length) {
          setStyle('heatmapSection', 'display', 'block');
          const marketsNeedingRefreshPoll = [];
          setHtml('heatmapGrid', store.arbMarkets.map(m => {
            let yA = store.tokenAsks[m.yes_token]; let nA = store.tokenAsks[m.no_token];
            const rest = store.arbPrices?.[m.slug];
            if (yA == null && rest?.yes_ask != null) yA = rest.yes_ask;
            if (nA == null && rest?.no_ask != null) nA = rest.no_ask;
            const combined = (yA != null && nA != null) ? yA + nA : null;
            const stale = combined != null && combined > ARB_MAX_COMBINED;
            if (stale) marketsNeedingRefreshPoll.push(m);
            const comb = !stale ? combined : null;
            const sp = comb != null ? 1 - comb : null;
            const cls = stale ? 'no-opp' : (sp == null ? 'no-opp' : sp >= store.arbThreshold ? 'arb' : 'close');
            const costStr = stale ? 'Stale' : (comb != null ? fmtUsd(comb) : '—');
            const spreadStr = stale ? 'Stale' : (sp != null ? (sp * 100).toFixed(2) + '%' : '—');
            return '<div class="heatmap-card ' + cls + '"><strong>' + m.asset + '</strong><div>YES: ' + (yA != null ? yA.toFixed(2) : '—') + ' | NO: ' + (nA != null ? nA.toFixed(2) : '—') + '</div><div>Cost: ' + costStr + ' | Spread: ' + spreadStr + '</div>' + (stale ? '<div class="arb-badge" style="background:var(--red)">STALE</div>' : (sp != null && sp >= store.arbThreshold ? '<div class="arb-badge">ARB DETECTED</div>' : '')) + '</div>';
          }).join(''));
          if (marketsNeedingRefreshPoll.length) {
            marketsNeedingRefreshPoll.forEach(m => { delete store.tokenAsks[m.yes_token]; delete store.tokenAsks[m.no_token]; });
          }
        } else { setStyle('heatmapSection', 'display', 'none'); }

        const sessionStart = st.session_start_time;
        const pnls = (sess.trades || []).filter(t => t.pnl != null).map(t => t.pnl);
        const bestTrade = pnls.length ? Math.max(...pnls) : null;
        const worstTrade = pnls.length ? Math.min(...pnls) : null;
        const totalProfit = pnls.reduce((a, b) => a + b, 0);
        setHtml('sessionStatsGrid', [
          ['Session start', sessionStart ? new Date(sessionStart).toLocaleTimeString() : '—'],
          ['Trades', tradesToday],
          ['Profit (session)', fmtUsdSigned(totalProfit)],
          ['Best trade', fmtUsd(bestTrade)],
          ['Worst trade', fmtUsd(worstTrade)],
        ].map(([l, v]) => '<div class="modal-stat"><span>' + l + '</span><span>' + v + '</span></div>').join(''));

        const trades = (sess.trades || []).slice().reverse();
        const tradeItems = trades.map(t => {
          const tTime = t.ts ? t.ts.slice(11, 19) : '—';
          const side = (t.side || '').toLowerCase();
          const outcome = t.outcome || '—';
          if (side === 'buy') {
            const pr = (t.price || 0).toFixed(4);
            return { t: tTime, msg: 'Bought ' + outcome + ' ' + fmtUsd(t.size) + ' @ ' + pr, type: 'buy', itemClass: 'buy' };
          } else {
            const pnl = t.pnl;
            const cls = pnl != null ? (pnl >= 0 ? 'won' : 'lost') : '';
            return { t: tTime, msg: 'Sold ' + outcome + ' ' + fmtUsdSigned(pnl), type: 'sell', itemClass: 'sell ' + cls };
          }
        });
        let filtered = tradeItems;
        if (store.activityFilter !== 'all') {
          if (store.activityFilter === 'buys') filtered = filtered.filter(a => a.type === 'buy');
          else if (store.activityFilter === 'sells') filtered = filtered.filter(a => a.type === 'sell');
          else if (store.activityFilter === 'wins') filtered = filtered.filter(a => a.type === 'sell' && a.itemClass.includes('won'));
          else if (store.activityFilter === 'losses') filtered = filtered.filter(a => a.type === 'sell' && a.itemClass.includes('lost'));
        }
        const emptyMsg = !botRunning ? 'Start the bot to see trades' : (buyFills === 0 ? 'No buys yet — watching for opportunities' : 'No trades match filter');
        setHtml('activityFeed', filtered.length ? filtered.map((a, i) => '<div class="activity-item ' + a.itemClass + (i === 0 ? ' new' : '') + '"><span class="activity-time">' + a.t + '</span><span class="activity-msg ' + (a.itemClass.includes('won') ? 'won' : (a.itemClass.includes('lost') ? 'lost' : '')) + '">' + a.msg + '</span></div>').join('') : '<div class="activity-item"><span class="activity-time">—</span><span class="activity-msg" style="color:var(--text-muted)">' + emptyMsg + '</span></div>');

        updateWsIndicator();
      } catch (e) {
        console.warn('Dashboard poll error:', e);
        store.consecutivePollFailures++;
        if (store.consecutivePollFailures >= MAX_CONSECUTIVE_POLL_FAILURES) {
          if (store.consecutivePollFailures === MAX_CONSECUTIVE_POLL_FAILURES) addActivity('Poll error: ' + (e.message || String(e)), '');
          setText('tradeStatusText', 'Error — pausing 10s…');
          schedulePollPause();
        } else if (store.arbDataCache) {
          setText('tradeStatusText', 'Reconnecting…');
        }
      }
    }
    function startPolling() {
      if (pollIntervalId || pollWsIndicatorId) return;
      pollIntervalId = setInterval(pollBalance, BALANCE_POLL_MS);
      pollWsIndicatorId = setInterval(updateWsIndicator, 1000);
      pollBalance();
    }
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => setTimeout(startPolling, 500));
    } else {
      setTimeout(startPolling, 500);
    }