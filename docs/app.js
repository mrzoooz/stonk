/* VCP Screener - list, filtering and the detail sheet.
   Data is a static JSON bundle produced by the nightly GitHub Actions run. */
(function () {
  'use strict';

  var DATA_URL = 'data/screen.json';
  var STAR_KEY = 'vcp.starred';
  var CALC_KEY = 'vcp.calc';
  var CHART_KEY = 'vcp.chart';
  var MISSED_KEY = 'vcp.hideMissed';
  var EARLY_KEY = 'vcp.earlyOnly';
  // The intraday feed is refreshed by a workflow about once an hour;
  // polling it faster than that only burns battery.
  var QUOTE_POLL_MS = 600000;
  // Past this a price is history, not a quote, and the close is shown instead.
  var QUOTE_MAX_AGE_MS = 24 * 3600 * 1000;

  var state = {
    data: null,
    tab: 'ready',
    sort: 'score',
    query: '',
    starred: loadStars(),
    current: null,
    months: 6,
    interval: 'daily',
    expanded: false,
    hideMissed: true,
    earlyOnly: false,
    quotes: null,
    quotesAt: null
  };

  // Roughly how many bars make up a month at each interval.
  var BARS_PER_MONTH = { daily: 21.7, weekly: 4.35 };

  var el = {};
  ['status', 'chart-read', 't-now', 'sheet-body', 'list', 'empty', 'tabs', 'search', 'sort', 'refresh', 'detail', 'back',
   'd-symbol', 'd-name', 'd-sector', 'd-cap', 'd-star', 'chart', 'chart-legend', 'plan', 'd-contractions',
   'd-vcp', 'd-stage2', 'acct', 'riskpct', 'calc-out', 'foot-note', 'range-row',
   'chart-wrap', 'calc-card', 'interval-row', 'chart-controls',
   'chart-panel', 'chart-expand', 'chart-body',
   'd-price', 'd-change', 'chart-price', 'chart-title',
   'hide-missed', 'hide-missed-wrap', 'early-only', 'early-only-wrap',
   'rs-head', 'rs-title', 'rs-state', 'rs-rating', 'rs-explain', 'rs-explain-body'
  ].forEach(function (id) { el[id] = document.getElementById(id); });

  // ------------------------------------------------------------- storage
  function loadStars() {
    try { return JSON.parse(localStorage.getItem(STAR_KEY)) || []; }
    catch (e) { return []; }
  }
  function saveStars() {
    try { localStorage.setItem(STAR_KEY, JSON.stringify(state.starred)); } catch (e) {}
  }
  function isStarred(sym) { return state.starred.indexOf(sym) !== -1; }
  function toggleStar(sym) {
    var i = state.starred.indexOf(sym);
    if (i === -1) state.starred.push(sym); else state.starred.splice(i, 1);
    saveStars();
    updateCounts();
  }

  // ------------------------------------------------------------ formatting
  function num(v, nd) {
    if (v == null || isNaN(v)) return '--';
    return Number(v).toFixed(nd == null ? 2 : nd);
  }
  function pct(v, nd) { return v == null || isNaN(v) ? '--' : Number(v).toFixed(nd == null ? 1 : nd) + '%'; }
  function money(v) {
    if (v == null || isNaN(v)) return '--';
    var a = Math.abs(v);
    if (a >= 1e12) return '$' + (v / 1e12).toFixed(1) + 'T';
    if (a >= 1e9) return '$' + (v / 1e9).toFixed(1) + 'B';
    if (a >= 1e6) return '$' + (v / 1e6).toFixed(0) + 'M';
    return '$' + v.toFixed(0);
  }
  // Thresholds come from the scan's config, so the colours can never drift
  // from the rules that produced the numbers.
  function limits() {
    var c = (state.data && state.data.config) || {};
    return {
      maxRisk: c.max_risk_pct == null ? 8 : c.max_risk_pct,
      okRisk: c.preferred_max_risk_pct == null ? 5 : c.preferred_max_risk_pct,
      minRR: c.min_reward_risk == null ? 2 : c.min_reward_risk,
      okRR: c.preferred_reward_risk == null ? 3 : c.preferred_reward_risk
    };
  }

  /* Green at or better than preferred, amber inside the accepted band.

     Classified on the rounded value that is actually displayed: a reward:risk
     of 2.97 shows as "3.0", and colouring that amber against a "3+ is green"
     rule reads as a bug rather than a borderline number. */
  function riskClass(v) {
    var L = limits();
    if (v == null || isNaN(v)) return '';
    var shown = Number(Number(v).toFixed(1));
    if (shown <= L.okRisk) return 'good';
    return shown <= L.maxRisk ? 'warn' : 'bad';
  }
  /* RS Rating bands: 70+ is the level worth owning, 50-70 is middling, and
     under 50 means the market is actively preferring other stocks. */
  function rsClass(v) {
    if (v == null) return '';
    if (v >= 70) return 'good';
    return v >= 50 ? 'warn' : 'bad';
  }

  function rrClass(v) {
    var L = limits();
    if (v == null || isNaN(v)) return '';
    var shown = Number(Number(v).toFixed(1));
    if (shown >= L.okRR) return 'good';
    return shown >= L.minRR ? 'warn' : 'bad';
  }

  // The stop sits under the support line; fall back to the line itself for a
  // bundle published before the buffer existed.
  function stopOf(v) { return v.stop != null ? v.stop : v.support; }

  var STATUS_LABEL = {
    actionable: 'In buy zone',
    broke_out: 'Missed - pivot already broken',
    extended: 'Extended',
    forming: 'Still forming',
    none: 'No base'
  };

  // ------------------------------------------------------------- rows
  function allRows(d) { return d.ready.concat(d.almost || [], d.watch, d.stage2); }

  function rowsFor(tab) {
    var d = state.data;
    if (!d) return [];
    if (tab === 'starred') {
      return allRows(d).filter(function (r) { return isStarred(r.symbol); });
    }
    return d[tab] || [];
  }

  /* Sessions the 50 > 150 > 200 stack has held. Full rows carry it under
     stage2.metrics, thinned Stage 2-only rows under a flat `metrics`. */
  function stackAge(row) {
    var m = (row.stage2 && row.stage2.metrics) || row.metrics || {};
    return m.stack_age_bars == null ? null : m.stack_age_bars;
  }

  function metricsOf(row) {
    // Full rows carry vcp+stage2; thinned Stage 2 rows carry a flat `metrics`.
    var vcp = (row.vcp && row.vcp.metrics) || {};
    var s2 = (row.stage2 && row.stage2.metrics) || row.metrics || {};
    return { vcp: vcp, s2: s2 };
  }

  function sortRows(rows) {
    var by = state.sort;
    var copy = rows.slice();
    copy.sort(function (a, b) {
      var ma = metricsOf(a), mb = metricsOf(b);
      function g(m, path) {
        var v = path === 'rs' ? m.s2.rs_126d : m.vcp[path];
        return v == null || isNaN(v) ? null : Number(v);
      }
      switch (by) {
        case 'risk': return cmpAsc(g(ma, 'risk_pct'), g(mb, 'risk_pct'));
        case 'rr': return cmpDesc(g(ma, 'reward_risk'), g(mb, 'reward_risk'));
        case 'tight': return cmpAsc(g(ma, 'final_depth_pct'), g(mb, 'final_depth_pct'));
        case 'near': return cmpDesc(g(ma, 'distance_to_pivot_pct'), g(mb, 'distance_to_pivot_pct'));
        case 'rs': return cmpDesc(g(ma, 'rs'), g(mb, 'rs'));
        case 'symbol': return a.symbol.localeCompare(b.symbol);
        default: return (b.score || 0) - (a.score || 0);
      }
    });
    return copy;
  }
  function cmpAsc(a, b) { if (a == null) return 1; if (b == null) return -1; return a - b; }
  function cmpDesc(a, b) { if (a == null) return 1; if (b == null) return -1; return b - a; }

  function filterRows(rows) {
    // A name trading above its pivot is a trade that already went; hiding them
    // keeps the list to what is still entrable.
    if (state.hideMissed) {
      rows = rows.filter(function (r) {
        return !(r.vcp && r.vcp.status === 'broke_out');
      });
    }
    // Early in Stage 2: the stack has only just formed, so the advance is
    // young and the base has not blossomed yet.
    if (state.earlyOnly) {
      var maxAge = (state.data && state.data.config &&
                    state.data.config.early_stage2_max_bars) || 60;
      rows = rows.filter(function (r) {
        var age = stackAge(r);
        return age != null && age > 0 && age <= maxAge;
      });
    }
    var q = state.query.trim().toUpperCase();
    if (!q) return rows;
    return rows.filter(function (r) {
      return r.symbol.indexOf(q) !== -1 || (r.name || '').toUpperCase().indexOf(q) !== -1;
    });
  }

  // ------------------------------------------------------------- rendering
  function ladder(contractions) {
    if (!contractions || !contractions.length) return '';
    var max = Math.max.apply(null, contractions.map(function (c) { return c.depth_pct; }));
    return '<div class="ladder">' + contractions.map(function (c) {
      var w = Math.max(4, (c.depth_pct / max) * 100);
      return '<div class="rung"><span class="lbl">T' + c.index + '</span>' +
             '<span class="bar" style="width:' + w.toFixed(0) + '%"></span>' +
             '<span class="val">' + c.depth_pct.toFixed(1) + '%</span></div>';
    }).join('') + '</div>';
  }

  function cardHTML(row) {
    var liveQ = quoteFor(row.symbol);
    var m = metricsOf(row);
    var v = m.vcp, s = m.s2;
    var status = (row.vcp && row.vcp.status) || 'none';
    var hasVcp = v.pivot != null;
    var cardChg = liveQ && liveQ.change_pct != null ? liveQ.change_pct : row.change_pct;
    // A name that was actionable at the close but has traded through its pivot
    // since is a missed entry now, whatever last night's scan concluded.
    if (liveQ && liveQ.through_pivot && status === 'actionable') status = 'broke_out';

    var metrics = hasVcp ? [
      ['Pivot', num(v.pivot), ''],
      ['Stop', num(stopOf(v)), ''],
      ['Risk', pct(v.risk_pct), riskClass(v.risk_pct)],
      ['R:R', v.reward_risk == null ? '--' : v.reward_risk.toFixed(1), rrClass(v.reward_risk)]
    ] : [
      ['50MA', num(s.ma50), ''],
      ['150MA', num(s.ma150), ''],
      ['Beta', num(s.beta), ''],
      ['RS', row.rs_rating == null ? '--' : row.rs_rating, rsClass(row.rs_rating)]
    ];

    return '' +
      '<article class="card" data-sym="' + row.symbol + '">' +
        '<div class="card-top">' +
          '<span class="sym">' + row.symbol + '</span>' +
          '<span class="pill ' + status + '">' + (STATUS_LABEL[status] || status) + '</span>' +
          '<span class="price' + (liveQ ? ' is-live' : '') + '">' +
            num(liveQ ? liveQ.price : row.price) +
            (cardChg != null && !isNaN(cardChg)
              ? ' <span class="chg ' + (cardChg >= 0 ? 'up' : 'down') + '">' +
                (cardChg >= 0 ? '+' : '') + cardChg.toFixed(1) + '%</span>'
              : '') +
          '</span>' +
          '<button class="star ' + (isStarred(row.symbol) ? 'on' : '') + '" data-star="' + row.symbol +
            '" aria-label="Star">' + (isStarred(row.symbol) ? '★' : '☆') + '</button>' +
        '</div>' +
        '<p class="name">' + escapeHTML(row.name || '') +
          (row.sector ? '<br>Sector: ' + escapeHTML(row.sector) : '') + '</p>' +
        '<div class="metrics">' + metrics.map(function (x) {
          return '<div class="metric"><div class="k">' + x[0] + '</div>' +
                 '<div class="v ' + x[2] + '">' + x[1] + '</div></div>';
        }).join('') + '</div>' +
        ladder(row.vcp && row.vcp.contractions) +
        (row.bucket === 'almost'
          ? '<p class="reason missing"><b>Missing:</b> ' + escapeHTML(missedText(row)) + '</p>' :
         row.bucket !== 'ready' && (row.vcp_reason || (row.vcp && row.vcp.reason))
          ? '<p class="reason">' + escapeHTML(row.vcp_reason || row.vcp.reason) + '</p>' : '') +
      '</article>';
  }

  /* What an Almost stock is short of, with its own numbers. */
  function missedText(row) {
    var v = row.vcp.metrics || {}, cfg = (state.data && state.data.config) || {};
    return (row.vcp.missed || []).map(function (k) {
      if (k === 'dry_up') return 'volume has not dried up (' + pct(v.volume_dryup_ratio * 100, 0) +
        ' of normal, want ' + pct((cfg.dryup_ratio || 0.85) * 100, 0) + ' or less)';
      if (k === 'low_held') return 'the last T is still forming (its low is ' +
        (v.bars_since_support ? v.bars_since_support + ' day' + (v.bars_since_support === 1 ? '' : 's') + ' old' : 'brand new') + ')';
      if (k === 'base_length') return 'base is only ' + v.base_length_bars + ' trading days long';
      if (k === 'first_depth') return 'first T is ' + pct(v.first_depth_pct, 0) + ' deep';
      return k.replace(/_/g, ' ');
    }).join('; ');
  }

  function bigMoney(x) {
    var unit = x >= 999.5e9 ? [1e12, 'T'] : x >= 999.5e6 ? [1e9, 'B'] : [1e6, 'M'];
    var v = x / unit[0];
    return '$' + v.toFixed(unit[1] === 'T' ? 2 : v >= 99.95 || unit[1] === 'M' ? 0 : 1) + unit[1];
  }

  function escapeHTML(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function render() {
    if (!state.data) return;
    var all = rowsFor(state.tab);
    var rows = sortRows(filterRows(all));
    var missed = all.filter(function (r) {
      return r.vcp && r.vcp.status === 'broke_out';
    }).length;
    el['hide-missed-wrap'].hidden = missed === 0 && !state.hideMissed;
    el['hide-missed-wrap'].title = missed + ' name(s) here have already broken their pivot';
    var maxAge = (state.data && state.data.config &&
                  state.data.config.early_stage2_max_bars) || 60;
    var early = all.filter(function (r) {
      var a = stackAge(r);
      return a != null && a > 0 && a <= maxAge;
    }).length;
    el['early-only-wrap'].title = early + ' name(s) here formed their 50 > 150 > 200 stack ' +
      'within the last ' + maxAge + ' sessions';
    el.list.innerHTML = rows.map(cardHTML).join('');
    el.empty.hidden = rows.length > 0;
    if (!rows.length) {
      el.empty.textContent = state.query
        ? 'Nothing matches "' + state.query + '".'
        : emptyMessage(state.tab);
    }
  }

  function emptyMessage(tab) {
    if (tab === 'starred') return 'No starred names yet. Tap the star on a card to keep it here.';
    if (tab === 'ready') return 'No stock passed every rule in last night’s scan. That is normal - check Almost.';
    if (tab === 'almost') return 'No stock is one or two rules short of Ready right now. Check Watch.';
    if (tab === 'watch') return 'Nothing is close enough to a valid pivot right now.';
    return 'No names passed the Stage 2 template.';
  }

  function updateCounts() {
    var d = state.data;
    if (!d) return;
    document.getElementById('count-ready').textContent = d.ready.length;
    document.getElementById('count-almost').textContent = (d.almost || []).length;
    document.getElementById('count-watch').textContent = d.watch.length;
    document.getElementById('count-stage2').textContent = d.stage2.length;
    document.getElementById('count-starred').textContent = rowsFor('starred').length;
  }

  // ------------------------------------------------------------- detail
  function findRow(sym) {
    var d = state.data;
    var all = allRows(d);
    for (var i = 0; i < all.length; i++) if (all[i].symbol === sym) return all[i];
    return null;
  }

  function openDetail(sym) {
    var row = findRow(sym);
    if (!row) return;
    // Another stock starts from the usual view; a refresh of this one keeps it.
    if (!state.current || state.current.symbol !== sym) {
      chart.view = chart.cursor = chart.now = chart.geo = null;
      chart.ease = {};
    }
    state.current = row;
    el['d-symbol'].textContent = row.symbol;
    el['d-name'].textContent = row.name || row.exchange || '';
    el['d-sector'].textContent = row.sector ? 'Sector: ' + row.sector : '';

    // Price stays in the header so it is still on screen once you scroll down
    // to the plan and the checklists.
    var q = quoteFor(sym);
    var shown = q ? q.price : row.price;
    var chg = q && q.change_pct != null ? q.change_pct : row.change_pct;
    el['d-price'].textContent = num(shown);
    // Saved at the last close; moves with the price between scans.
    el['d-cap'].textContent = row.market_cap
      ? 'Mkt cap ' + bigMoney(row.market_cap * (row.price ? shown / row.price : 1)) : '';
    var v0 = (row.vcp && row.vcp.metrics) || {};
    var parts = [];
    if (chg != null && !isNaN(chg)) parts.push((chg >= 0 ? '+' : '') + chg.toFixed(2) + '%');
    // Never let an intraday price pass for a close, or the reverse.
    parts.push(q ? ('intraday · ' + (quoteAge() || 'recent'))
                 : ((row.date || '').slice(5) + ' close'));
    el['d-change'].textContent = parts.join(' \u00b7 ');
    el['d-change'].className = chg == null || isNaN(chg) ? '' : (chg >= 0 ? 'up' : 'down');

    // Expanding the chart covers the sheet header, so the same figures are
    // repeated in the chart's own bar, where they stay visible.
    el['chart-title'].textContent = row.symbol;
    el['chart-price'].innerHTML =
      '<b>' + num(shown) + '</b>' +
      '<span class="' + (chg == null || isNaN(chg) ? '' : (chg >= 0 ? 'up' : 'down')) + '">' +
      escapeHTML(parts.join(' \u00b7 ')) + '</span>';
    el['d-star'].textContent = isStarred(sym) ? '★' : '☆';
    el['d-star'].classList.toggle('on', isStarred(sym));
    el.detail.hidden = false;
    document.body.style.overflow = 'hidden';

    renderPlan(row);
    renderContractions(row);
    renderVcpRules(row);
    renderStage2(row);
    updateCalc();

    // A Stage 2 name has a chart but no pivot, so nothing to size against.
    var hasPivot = !!(row.vcp && row.vcp.metrics && row.vcp.metrics.pivot != null);
    el['chart-panel'].hidden = !row.has_series;
    el['calc-card'].hidden = !hasPivot;

    if (row.has_series) {
      // Blank until the new stock arrives; a refresh leaves the chart up.
      if (!chart.now) el.chart.getContext('2d').clearRect(0, 0, el.chart.width, el.chart.height);
      fetch('data/series/' + encodeURIComponent(sym) + '.json')
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (series) {
          if (!series || state.current !== row) return;
          row._series = series;
          drawChart();
        })
        .catch(function () {});
    }
  }

  /* What the chart is showing. `view` is null until it is dragged or zoomed,
     and then holds the window in bars; the range buttons set it back to null.
     `now` is what the last full draw worked out, reused for each frame. */
  var chart = { view: null, cursor: null, ease: {}, now: null, geo: null, frame: 0 };

  function paintChart() {
    chart.frame = 0;
    var c = chart.now;
    if (!c || !state.current) return;
    var total = c.series.c.length;
    if (chart.view) chart.view = VCPChart.clampView(chart.view.from, chart.view.count, total);
    c.opts.view = chart.view;
    c.opts.ease = chart.ease;
    c.opts.cursor = chart.cursor;
    // Zoomed in, the candles need the height more than the long averages do.
    c.opts.fitPriceOnly = chart.view
      ? chart.view.count < 5.5 * BARS_PER_MONTH[state.interval] : c.fitPriceOnly;
    chart.geo = VCPChart.draw(el.chart, c.series, c.opts);
    renderReadout();
    if (!chart.geo.settled) queuePaint();
  }
  function queuePaint() {
    if (!chart.frame) chart.frame = requestAnimationFrame(paintChart);
  }

  var CAN_HOVER = !!(window.matchMedia && matchMedia('(hover: hover)').matches);
  function renderReadout() {
    var s = chart.now.series, i = chart.cursor && chart.cursor.i;
    if (i == null || i >= s.c.length) {
      el['chart-read'].textContent = chart.view
        ? 'Double-' + (CAN_HOVER ? 'click' : 'tap') + ' to reset'
        : CAN_HOVER ? 'Drag to move · scroll to zoom · hover for prices'
                    : 'Drag to move · pinch to zoom · tap for prices';
      return;
    }
    var f = VCPChart.fmtPrice, prev = s.c[i - 1];
    var chg = prev ? (s.c[i] / prev - 1) * 100 : null;
    var vol = s.v[i] >= 1e6 ? (s.v[i] / 1e6).toFixed(1) + 'M' : Math.round(s.v[i] / 1e3) + 'K';
    // Coloured like the candle itself: green closed at or above its open. The
    // % is against the day before, so after a gap the two can differ.
    var side = s.c[i] >= s.o[i] ? 'up' : 'down';
    el['chart-read'].innerHTML = '<b>' + s.d[i].slice(2) + '</b>' +
      [['O', s.o[i]], ['H', s.h[i]], ['L', s.l[i]], ['C', s.c[i]]].map(function (p) {
        return '<span>' + p[0] + ' <b class="' + side + '">' + f(p[1]) + '</b></span>';
      }).join('') +
      (chg == null ? '' : '<b class="' + (chg >= 0 ? 'up' : 'down') + '">' +
        (chg >= 0 ? '+' : '') + chg.toFixed(1) + '%</b>') +
      '<span>Vol <b>' + vol + '</b></span>';
  }

  VCPChart.interact(el.chart, {
    geometry: function () { return state.current && chart.geo; },
    move: function (view) {
      var first = !chart.view;
      chart.view = view;
      if (first) drawChart(); else queuePaint();      // the first one frees the range buttons
    },
    cursor: function (c) { chart.cursor = c; queuePaint(); },
    hasCursor: function () { return !!chart.cursor; },
    reset: function () { chart.view = chart.cursor = null; drawChart(); }
  });

  function drawChart() {
    var row = state.current;
    if (!row || !row._series) return;
    var v = (row.vcp && row.vcp.metrics) || {};
    // Indices in the payload are already rebased onto the daily series.
    var contractions = (row.vcp && row.vcp.contractions) || [];
    var series = row._series;
    var liveQ = quoteFor(row.symbol);
    var now = VCPChart.currentT(series, contractions, liveQ ? liveQ.price : null);
    renderNow(now, series, liveQ ? liveQ.price : row.price);

    if (state.interval === 'weekly') {
      if (!row._weekly) row._weekly = VCPChart.aggregateWeekly(row._series);
      var map = row._weekly.dayToWeek;
      var lastDay = map.length - 1;
      // Contraction markers are daily indices; move them onto their weeks.
      contractions = contractions.map(function (c) {
        return {
          index: c.index,
          depth_pct: c.depth_pct,
          widened: c.widened,
          high_idx: map[Math.min(Math.max(c.high_idx, 0), lastDay)],
          low_idx: map[Math.min(Math.max(c.low_idx, 0), lastDay)],
          end_idx: map[Math.min(Math.max(c.end_idx == null ? c.low_idx : c.end_idx, 0), lastDay)]
        };
      });
      if (now) {
        now.high_idx = map[now.high_idx];
        now.end_idx = map[now.end_idx];
      }
      series = row._weekly;
    }

    // "Base" frames the consolidations themselves. On a chart covering a long
    // advance the base is a sliver at the right-hand edge, which is exactly
    // the part you need to read.
    var total = series.c.length;
    var bars, fitPriceOnly = false;
    // Without consolidations there is no base to frame: drop that button and
    // show six months, without touching the saved choice for other stocks.
    var hasBase = contractions.length > 0;
    var range = state.months === 'base' && !hasBase ? 6 : state.months;
    el['range-row'].querySelector('[data-months="base"]').hidden = !hasBase;
    markActive('range-row', 'months', chart.view ? '' : String(range));
    if (range === 'base') {
      var firstBar = Math.max(0, contractions[0].high_idx);
      bars = Math.min(total, Math.round((total - firstBar) * 1.4) + 4);
      bars = Math.max(bars, 24);          // never so tight it is unreadable
      fitPriceOnly = true;
    } else {
      bars = Math.round(range * BARS_PER_MONTH[state.interval]);
    }

    chart.now = {
      series: series,
      fitPriceOnly: fitPriceOnly,
      opts: { bars: bars, pivot: v.pivot, support: v.support,
              contractions: contractions, now: now }
    };
    paintChart();
    renderRSHead(series, bars);
    el['chart-legend'].innerHTML =
      (range === 'base' && !chart.view
        ? '<span>Base view - scaled to the consolidations, so the longer averages sit off-chart</span>'
        : '') +
      legendItem(VCPChart.COLORS.ma50, '50MA') +
      legendItem(VCPChart.COLORS.ma150, '150MA') +
      legendItem(VCPChart.COLORS.ma200, '200MA') +
      (v.pivot != null
        ? legendItem(VCPChart.COLORS.pivot, 'Pivot') +
          legendItem(VCPChart.COLORS.support, 'Support')
        : '') +
      (now && now.low != null ? legendItem(VCPChart.COLORS.now, 'Current T') : '') +
      (series.rs
        ? legendItem(VCPChart.COLORS.rsUp, 'RS beating') +
          legendItem(VCPChart.COLORS.rsDown, 'RS lagging') +
          legendItem(VCPChart.COLORS.rsMa, 'RS 21d avg')
        : '');
  }
  /* The RS heading and the explainer beneath the chart.

     Both describe the stock today over the range picked with the buttons.
     Dragging the chart back in time does not change what is true now. */
  function renderRSHead(series, bars) {
    var rating = state.current && state.current.rs_rating;
    var bench = (state.data && state.data.config && state.data.config.benchmark) || 'SPY';
    var rs = series.rs, rsma = series.rsma;
    if (!rs || !rs.length) { el['rs-head'].hidden = true; el['rs-explain'].hidden = true; return; }
    el['rs-head'].hidden = false;
    el['rs-explain'].hidden = false;

    var n = Math.min(bars || rs.length, rs.length);
    var from = rs.length - n;
    var last = null, lastMa = null;
    for (var i = rs.length - 1; i >= from; i--) {
      if (last == null && rs[i] != null) last = rs[i];
      if (lastMa == null && rsma && rsma[i] != null) lastMa = rsma[i];
      if (last != null && lastMa != null) break;
    }
    // Is the line making new ground against the market, or rolling over?
    var windowMax = -Infinity;
    for (var j = from; j < rs.length; j++) {
      if (rs[j] != null && rs[j] > windowMax) windowMax = rs[j];
    }
    var beating = last != null && lastMa != null && last >= lastMa;
    var atHigh = last != null && isFinite(windowMax) && last >= windowMax * 0.999;

    el['rs-title'].textContent = 'RS Line vs ' + bench;
    var state_txt = beating ? 'Beating the market' : 'Lagging the market';
    if (beating && atHigh) state_txt = 'Beating the market · at a new high for this window';
    el['rs-state'].textContent = state_txt;
    el['rs-state'].className = 'rs-state ' + (beating ? 'good' : 'bad');

    el['rs-rating'].innerHTML = rating == null
      ? '<span class="rs-num">--</span><span class="rs-cap">RS RATING</span>'
      : '<span class="rs-num ' + rsClass(rating) + '">' + rating +
        '</span><span class="rs-cap">RS RATING</span>';

    el['rs-explain-body'].innerHTML = chartExplainer(rating, bench, beating, atHigh);
  }

  /* What every mark on the chart indicates - a legend in sentences, not a
     set of instructions. It reads off this stock's own numbers so the
     description is of the chart in front of you rather than of VCPs in
     general. */
  /* The current T in words, above the chart that boxes it. */
  function renderNow(t, series, price) {
    var f = VCPChart.fmtPrice, box = el['t-now'];
    box.hidden = !t;
    if (!t) return;
    var day = function (i) { return series.d[i].slice(5).replace('-', '/'); };
    if (t.over) {
      box.innerHTML = '<b>Not in a T right now.</b> ' +
        (t.over === 'live' ? 'Price is above the last high of ' + f(t.high) + ' (' + day(t.high_idx) + ').'
                           : 'It made a new high of ' + f(t.high) + ' on ' + day(t.high_idx) + '.') +
        ' The next T starts when price pulls back.';
      return;
    }
    var below = (t.high - price) / t.high * 100;
    box.innerHTML = '<b class="t-tag">Current T' + (t.index ? ' (T' + t.index + ')' : '') + ': ' +
      pct(t.depth_pct) + '</b> High ' + f(t.high) + ' (' + day(t.high_idx) + ') to low ' + f(t.low) +
      ' (' + (t.live_low ? 'latest price' : day(t.low_idx)) + '). ' +
      (below < 0.05 ? 'Price is at the high.' : 'Price is ' + pct(below) + ' under the high.') +
      (t.index ? '' : ' Not marked as a T by the screener.');
  }

  function chartExplainer(rating, bench, beating, atHigh) {
    var v = (state.current && state.current.vcp && state.current.vcp.metrics) || {};
    var cs = (state.current && state.current.vcp && state.current.vcp.contractions) || [];
    var out = [];

    // --- the shaded bands
    var depths = cs.map(function (c) { return c.depth_pct.toFixed(1) + '%'; });
    var widened = cs.filter(function (c) { return c.widened; }).length;
    var seq = depths.length ? ' Here they run ' + depths.join(' → ') + '.' : '';
    if (!cs.length) {
      out.push('<p><strong>No T bands, pivot or support</strong> are drawn because this ' +
        'stock is in a Stage 2 uptrend with no base to buy from: either none has formed ' +
        'yet, or price has already run well past it.</p>');
    } else out.push('<p><strong>The shaded T bands</strong> are consolidations: each one runs ' +
      'from its high until price trades above that high again. The low in between is one ' +
      'price never traded below again. Their depths ' +
      'indicate how much supply is still coming to market. A sequence that narrows ' +
      'indicates sellers being used up - each dip finds buyers sooner than the last.' +
      seq + '</p>');
    if (widened) {
      out.push('<p><strong>An amber band</strong> is deeper than the one before it, ' +
        'indicating the base loosened at that point instead of tightening. ' +
        (widened === 1 ? 'One step here does that.' : widened + ' steps here do that.') +
        ' The reference calls that "not a perfect VCP" - the pattern still stands, it is ' +
        'just a weaker one.</p>');
    }

    out.push('<p><strong>The pink box</strong> is the T price is in right now, from its ' +
      'highest price to its lowest. The % is the gap between the two. It ends when price ' +
      'trades above the high. It shows even when the screener has not marked a T, which ' +
      'happens when the pullback is too short or too small to count.</p>');

    // --- the two levels
    if (v.pivot != null) out.push('<p><strong>The red pivot line</strong> is the final consolidation\u2019s high' +
      (v.pivot != null ? ' (' + num(v.pivot) + ')' : '') + ' - the level sellers have ' +
      'repeatedly defended. <strong>The green support line</strong> is that same ' +
      'consolidation\u2019s low' + (v.support != null ? ' (' + num(v.support) + ')' : '') +
      ', the price the pattern says should not be revisited. The distance between them ' +
      'is what the risk figure measures.</p>');

    // --- RS rating
    out.push(rating == null
      ? '<p><strong>RS Rating</strong> indicates where a stock\u2019s 12-month performance ' +
        'ranks against every stock in the scan. This one has no rating - it lacks the full ' +
        'year of history the ranking needs.</p>'
      : '<p><strong>RS Rating ' + rating + '</strong> indicates this stock outperformed ' +
        rating + '% of every stock in the scan over the past year, with the most recent ' +
        'quarter weighted double - so it reflects current leadership rather than gains made ' +
        'months ago. It is a snapshot rank, not a trend.</p>');

    // --- RS line
    out.push('<p><strong>The RS line</strong> is this stock priced in units of ' + bench +
      '. Its level carries no meaning; only its direction does. Rising indicates the stock ' +
      'is gaining ground on the market, falling indicates it is losing ground - and it can ' +
      'rise while the price falls, which indicates the stock is falling less than everything ' +
      'else. <strong>Blue</strong> is the line above its 21-day average, indicating the ' +
      'outperformance is holding; <strong>purple</strong> is below it, indicating the edge ' +
      'is fading; <strong>orange</strong> is that average.</p>');

    // --- what the two together indicate, keyed to this stock
    var combo = 'Together they answer different questions: the rating is how strong this ' +
      'stock is right now against the field, the line is whether that strength has been ' +
      'consistent or was a single spike.';
    if (rating != null && rating >= 70 && !beating) {
      combo += ' Here the rating is high while the line sits below its average, which ' +
        'indicates the ranking is being carried by past performance while the current edge ' +
        'is fading.';
    } else if (atHigh) {
      combo += ' Here the line is at a new high for this window, indicating the stock is ' +
        'outperforming by a widening margin.';
    } else if (rating != null && rating < 50 && beating) {
      combo += ' Here the line is above its average while the rating is weak, indicating ' +
        'strength that is building but has not yet shown up in the 12-month ranking.';
    }
    out.push('<p>' + combo + '</p>');

    return out.join('');
  }

  /* Intraday prices for the published names.

     The pattern cannot move during the session - base, pivot, support and
     targets all come from completed daily bars - so this updates the price
     against the pivot and nothing else. Failure is silent and harmless: the
     app simply keeps showing the close it was built with. */
  function loadQuotes() {
    var url = state.data && state.data.config && state.data.config.quotes_url;
    if (!url) return Promise.resolve();
    // raw.githubusercontent caches for ~5 minutes; the buster gets the file
    // that the last workflow run actually wrote.
    return fetch(url + '?t=' + Date.now(), { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.quotes) return;
        // A feed that stopped updating must not cover a newer close.
        var stale = Date.now() - new Date(d.generated_at).getTime() > QUOTE_MAX_AGE_MS ||
          (d.session && state.data.as_of && d.session < state.data.as_of) ||
          !Object.keys(d.quotes).length;
        state.quotes = stale ? null : d.quotes;
        state.quotesAt = stale ? null : d.generated_at;
        render();
        renderStatus();
        // Re-open the sheet in place so its header price updates too. Cheap,
        // and it keeps one code path for rendering the detail view.
        if (state.current && !el.detail.hidden) openDetail(state.current.symbol);
      })
      .catch(function () {});
  }

  function quoteFor(sym) {
    return (state.quotes && state.quotes[sym]) || null;
  }

  /* How stale the intraday price is, in plain words. Shown rather than hidden:
     a number that looks live but is twenty minutes old is worse than one
     labelled twenty minutes old. */
  function quoteAge() {
    if (!state.quotesAt) return null;
    var mins = Math.round((Date.now() - new Date(state.quotesAt).getTime()) / 60000);
    if (!isFinite(mins) || mins < 0) return null;
    if (mins < 1) return 'just now';
    return mins < 90 ? mins + ' min ago' : Math.round(mins / 60) + 'h ago';
  }

  function renderStatus() {
    var d = state.data, age = quoteAge();
    el.status.textContent = 'Data through ' + (d.as_of || '?') + ' · ' +
      d.universe_size.toLocaleString() + ' symbols scanned' +
      (age ? ' · prices ' + age : '');
  }

  function setExpanded(on) {
    var hasBase = !!(state.current && state.current.vcp &&
                     (state.current.vcp.contractions || []).length);
    if (on && hasBase && !chart.view && state.months !== 'base') {
      state.months = 'base';
      markActive('range-row', 'months', 'base');
      saveChartPrefs();
    }
    state.expanded = on;
    el['chart-panel'].classList.toggle('is-expanded', on);
    // Stop the page behind the overlay from scrolling under a finger.
    document.body.style.overflow = on || state.current ? 'hidden' : '';
    el['chart-expand'].innerHTML = on ? '&times;' : '&#9974;';
    el['chart-expand'].setAttribute('aria-label', on ? 'Close expanded chart' : 'Expand chart');
    // The canvas is sized from its box, so it has to be redrawn after the
    // layout changes rather than scaled.
    requestAnimationFrame(drawChart);
  }

  function saveChartPrefs() {
    try {
      localStorage.setItem(CHART_KEY, JSON.stringify({
        months: state.months, interval: state.interval
      }));
    } catch (e) {}
  }

  function legendItem(color, label) {
    return '<span><i style="background:' + color + '"></i>' + label + '</span>';
  }

  /* Which order to use at each step, at this stock's own prices, and why. */
  function orderNotes(row, v, bePct) {
    var q = quoteFor(row.symbol);
    var missed = v.pivot_broken || (q && q.through_pivot);
    var cents = function (x) { return Math.round(x * 100) / 100; };
    var trigger = num(cents(v.pivot) + 0.01), cap = num(v.max_entry), stop = num(stopOf(v));
    var worst = v.max_entry > 0 ? (v.max_entry - stopOf(v)) / v.max_entry * 100 : null;
    var goals = (v.profit_targets || []).map(function (t) { return num(t.price); }).join(' / ');

    function step(title, type, prices, why) {
      return '<div class="order"><div class="order-top"><b>' + title + '</b><span>' + type +
        '</span></div>' + (prices ? '<p class="order-set">' + prices + '</p>' : '') +
        why.map(function (w) { return '<p>' + w + '</p>'; }).join('') + '</div>';
    }

    return '<h4 class="sub">How to place the orders</h4>' +
      (missed
        ? '<p class="caveat">This pivot has already been broken, so the buy step below is for ' +
          'reference. A new buy would need a new pivot.</p>' : '') +
      step('1. Buy', 'Buy stop-limit',
        'Stop <b>' + trigger + '</b> · Limit <b>' + cap + '</b>', [
          '<b>Why:</b> it waits until price breaks the pivot, then buys, but never above ' + cap +
          '. If the stock jumps past your limit, you don’t buy unless it comes back.',
          '<b>Not a plain limit:</b> while price is under the pivot, a limit at the pivot buys ' +
          'right away, before any breakout. <b>Not a market order:</b> it has no price cap, so ' +
          'a fast breakout can fill well above what you planned.',
          '<b>The catch:</b> it can’t check volume. To confirm heavy volume first, watch the ' +
          'breakout yourself, then use a limit order at ' + cap + ' or lower.' +
          (worst != null ? ' Paying the full ' + cap + ' makes the risk ' + pct(worst) +
            ' instead of ' + pct(v.risk_pct) + '.' : '')
        ]) +
      step('2. Protect it', 'Sell stop (stop-market)',
        'Stop <b>' + stop + '</b> · Good till canceled', [
          '<b>Why:</b> once price hits ' + stop + ' it sells at the next available price. When ' +
          'the pattern fails, getting out matters more than the exact price. Place it as soon ' +
          'as the buy fills.',
          '<b>Not a stop-limit:</b> if price drops straight past your limit, it doesn’t sell and ' +
          'you still own a falling stock.',
          '<b>The catch:</b> ' + stop + ' is a trigger, not a guaranteed price. A bad overnight ' +
          'gap, such as after earnings, can sell well below it.'
        ]) +
      step('3. Move the stop up', 'Change the sell stop',
        'When price reaches <b>' + cap + '</b> · Stop to <b>your buy price</b>', [
          '<b>Why:</b> at +' + pct(bePct, 0) + ' from the pivot, moving the stop to what you paid ' +
          'aims to turn a loss into roughly break-even. A gap can still fill lower. If you ' +
          'paid close to ' + cap + ', give it more room first, or normal movement can sell you out.'
        ]) +
      step('4. Take profit', 'Sell limit',
        goals ? 'Limit <b>' + goals + '</b>' : '', [
          '<b>Why:</b> it sells at your target or better, even if price only touches it briefly. ' +
          'You can split the shares across the targets.',
          '<b>The catch:</b> it may never fill, so it doesn’t replace the stop. To have both on ' +
          'the same shares, use a bracket or OCO (“one cancels the other”) order if your broker ' +
          'has it: when one fills, the other is canceled.'
        ]) +
      '<details class="rs-explain"><summary>Order types compared</summary>' +
      '<div class="rs-explain-body">' +
      '<p><strong>Market:</strong> fills right away at the best price available. You get speed, ' +
      'not a set price. Best for getting out now.</p>' +
      '<p><strong>Limit:</strong> fills only at your price or better. You get the price, but it ' +
      'may not fill.</p>' +
      '<p><strong>Stop:</strong> waits for a trigger price, then becomes a market order. Very ' +
      'likely to fill, but not at a set price.</p>' +
      '<p><strong>Stop-limit:</strong> waits for a trigger price, then becomes a limit order. ' +
      'You control the price, but it may not fill.</p>' +
      '<p><strong>Day or good till canceled:</strong> a day order ends at the close. Good till ' +
      'canceled stays in place, though most brokers end it after a set number of days.</p>' +
      '<p>Stop orders usually only trigger during regular market hours. Names and rules differ ' +
      'by broker, so check yours.</p></div></details>';
  }

  function renderPlan(row) {
    var v = (row.vcp && row.vcp.metrics) || {};
    if (v.pivot == null) {
      el.plan.innerHTML = '<h3>Trade plan</h3><p class="plan-note">' +
        'This name passes the Stage 2 template but has no valid VCP base yet, so there is no pivot to buy through.' +
        (row.vcp_reason ? ' ' + escapeHTML(row.vcp_reason) + '.' : '') + '</p>';
      return;
    }
    var L = limits();
    // The entry ceiling and the break-even trigger are the same arithmetic -
    // a fixed step above the pivot - so they share one box rather than
    // printing the same number twice.
    var bePct = v.breakeven_pct == null ? 5 : v.breakeven_pct;
    var cells = [
      ['Buy above', num(v.pivot), ''],
      ['Up to · B/E at +' + pct(bePct, 0), num(v.max_entry), ''],
      ['Stop', num(stopOf(v)), ''],
      ['Risk', pct(v.risk_pct), riskClass(v.risk_pct)],
      ['Reward:risk', v.reward_risk == null ? '--' : '1 : ' + v.reward_risk.toFixed(1),
       rrClass(v.reward_risk)],
      ['From pivot', pct(v.distance_to_pivot_pct), '']
    ];

    // Spell out anything inside the accepted band but short of preferred, so a
    // wider stop or a thinner payoff is a decision rather than an oversight.
    var caveats = [];
    if (row.bucket === 'almost') {
      var misses = function (k) { return (row.vcp.missed || []).indexOf(k) >= 0; };
      caveats.push('Not a full Ready setup: ' + missedText(row) + '.' +
        (misses('dry_up')
          ? (misses('low_held') ? '' : ' In a test on past prices, setups missing only this did ' +
              'worse than Ready ones, so be pickier.') +
            ' Wait to see heavy volume on the breakout before buying.' : '') +
        (misses('low_held')
          ? ' If price drops under ' + num(v.support) + ', the T gets deeper and the stop moves ' +
            'lower, so check the stop and risk again before you buy.' : ''));
    }
    if (v.risk_pct != null && Number(v.risk_pct.toFixed(1)) > L.okRisk) {
      caveats.push('Risk of ' + pct(v.risk_pct) + ' is above the ' + pct(L.okRisk, 0) +
        ' you want. The stop is wider than ideal, so size the position down or wait' +
        ' for a tighter pivot.');
    }
    if (v.perfect_vcp === false) {
      caveats.push('The base widens at ' + (v.widening_pauses || []).length +
        ' step(s) instead of tightening all the way in, so the contraction is not ' +
        'clean. The reference calls that "not a perfect VCP" rather than not a VCP - ' +
        'the pattern stands, but it is a weaker one.');
    }
    if (v.reward_risk != null && Number(v.reward_risk.toFixed(1)) < L.okRR) {
      caveats.push('Reward:risk of 1 : ' + v.reward_risk.toFixed(1) + ' is below the 1 : ' +
        L.okRR + ' you want. It clears the 1 : ' + L.minRR + ' minimum, but the payoff is thin.');
    }

    // Fixed percentage levels alongside the measured move, because the
    // projection is the softest number here and should not stand alone.
    var targets = (v.profit_targets || []).map(function (t) {
      return ['+' + pct(t.pct, 0), num(t.price), ''];
    });
    targets.push(['Calculated', num(v.target), 'muted']);

    function grid(list, cls) {
      return '<div class="plan-grid' + (cls ? ' ' + cls : '') + '">' + list.map(function (c) {
        return '<div class="metric"><div class="k">' + c[0] + '</div><div class="v ' + c[2] +
               '">' + c[1] + '</div></div>';
      }).join('') + '</div>';
    }

    el.plan.innerHTML = '<h3>Trade plan</h3>' + grid(cells) +
      '<h4 class="sub">Targets</h4>' + grid(targets, 'targets') +
      (caveats.length
        ? '<p class="caveat">' + caveats.map(escapeHTML).join(' ') + '</p>' : '') +
      '<p class="plan-note">The support line is the last consolidation low (' + num(v.support) +
      '), the low the pattern says should not be broken. Targets are fixed percentages ' +
      'from the pivot; “Calculated” is the measured move, pivot plus the base’s own depth (' +
      pct(v.base_depth_pct) + '), which is a projection rather than a level the pattern ' +
      'promises.</p>' +
      orderNotes(row, v, bePct);
  }

  function renderContractions(row) {
    var cs = (row.vcp && row.vcp.contractions) || [];
    if (!cs.length) { el['d-contractions'].innerHTML = '<p class="plan-note">No consolidation cycles detected.</p>'; return; }
    el['d-contractions'].innerHTML =
      '<table class="t"><thead><tr><th>T</th><th>High</th><th>Low</th><th>Depth</th><th>Days</th><th>Avg vol</th></tr></thead><tbody>' +
      cs.map(function (c) {
        // A T deeper than the one before it loosened the base; flag it in the
        // table as well as on the chart so the sequence reads honestly.
        return '<tr' + (c.widened ? ' class="widened"' : '') + '><td>T' + c.index +
               (c.widened ? ' &#9650;' : '') + '</td><td>' + num(c.high) + '</td><td>' + num(c.low) +
               '</td><td>' + c.depth_pct.toFixed(1) + '%</td><td>' + c.bars + '</td><td>' +
               (c.avg_volume >= 1e6 ? (c.avg_volume / 1e6).toFixed(1) + 'M' : Math.round(c.avg_volume / 1e3) + 'K') +
               '</td></tr>';
      }).join('') + '</tbody></table>';
  }

  function renderVcpRules(row) {
    var vcp = row.vcp;
    if (!vcp) { el['d-vcp'].innerHTML = '<p class="plan-note">Not evaluated.</p>'; return; }
    var v = vcp.metrics || {};
    var cfg = state.data.config || {};
    var rules = [
      ['At least ' + (cfg.min_contractions || 2) + ' contractions',
       (v.contraction_count || 0) >= (cfg.min_contractions || 2), (v.contraction_count || 0) + ' found'],
      ['Each T tighter than the last',
       v.perfect_vcp === true,
       !v.widening_pauses || !v.widening_pauses.length
         ? pct(v.first_depth_pct) + ' → ' + pct(v.final_depth_pct) + ', every step narrower'
         : v.widening_pauses.length + ' step(s) widen, e.g. T' +
           v.widening_pauses[0].index + ' at ' + pct(v.widening_pauses[0].depth_pct)],
      ['Final T within ' + (cfg.final_depth_pct ? cfg.final_depth_pct.join('-') : '2-12') + '%',
       v.final_depth_pct != null && cfg.final_depth_pct &&
       v.final_depth_pct >= cfg.final_depth_pct[0] && v.final_depth_pct <= cfg.final_depth_pct[1],
       pct(v.final_depth_pct)],
      ['Final T volume dried up',
       v.volume_dryup_ratio != null && v.volume_dryup_ratio <= (cfg.dryup_ratio || 0.85),
       v.volume_dryup_ratio == null ? '--'
         : v.volume_dryup_ratio.toFixed(2) + '× its 50d avg'
           + (v.recent_volume_vs_50d != null
              ? ' (last 5d ' + v.recent_volume_vs_50d.toFixed(2) + '×)' : '')],
      ['Support has held', v.bars_since_support != null && v.bars_since_support >= 3,
       (v.bars_since_support || 0) + ' days since the low'],
      ['Risk at or under ' + pct(cfg.max_risk_pct, 0),
       v.risk_pct != null && v.risk_pct <= (cfg.max_risk_pct || 8),
       pct(v.risk_pct) + (v.risk_pct != null && v.risk_pct > limits().okRisk
         ? ' - over the ' + pct(limits().okRisk, 0) + ' you prefer' : '')],
      ['Reward:risk at least ' + (cfg.min_reward_risk || 2),
       v.reward_risk != null && v.reward_risk >= (cfg.min_reward_risk || 2),
       (v.reward_risk == null ? '--' : '1 : ' + v.reward_risk.toFixed(1)) +
       (v.reward_risk != null && v.reward_risk < limits().okRR
         ? ' - under the 1 : ' + limits().okRR + ' you prefer' : '')],
      ['Pivot not broken yet', v.pivot_broken === false,
       v.high_since_support == null ? '--'
         : 'high since low ' + num(v.high_since_support) + ' vs pivot ' + num(v.pivot)],
      ['Price still near the pivot', vcp.status === 'actionable',
       pct(v.distance_to_pivot_pct) + ' from pivot'],
      ['Base has run long enough',
       v.base_length_bars != null &&
         v.base_length_bars >= (cfg.preferred_base_bars || 63),
       v.base_length_bars == null ? '--'
         : v.base_length_bars + ' sessions (~' + (v.base_length_bars / 21).toFixed(1) +
           ' months), want ' + Math.round((cfg.preferred_base_bars || 63) / 21) + '+'],
      ['Each T at most half the last',
       !!(v.preferred && v.preferred.shrink),
       v.worst_shrink_ratio == null ? '--'
         : 'worst step ' + v.worst_shrink_ratio.toFixed(2) + ' of the previous'],
      // Only meaningful once the scan publishes the field. A bundle from
      // before it existed says nothing about volume, so the row is dropped
      // below rather than shown as a tick nobody earned.
      ['Volume fell across the base',
       v.volume_rose_pauses != null && !v.volume_rose_pauses.length,
       v.volume_rose_pauses == null ? '--'
         : !v.volume_rose_pauses.length ? 'declining'
         : v.volume_rose_pauses.length + ' pause(s) traded heavier than the next'],
      ['First T within ' + pct(cfg.preferred_first_depth_pct || 30, 0),
       !!(v.preferred && v.preferred.first_depth),
       pct(v.first_depth_pct)]
    ];
    if (v.volume_rose_pauses == null) {
      rules = rules.filter(function (r) { return r[0].indexOf('Volume fell') !== 0; });
    }
    el['d-vcp'].innerHTML = rules.map(checkRow).join('');
  }

  function renderStage2(row) {
    var s2 = row.stage2;
    if (!s2 || !s2.checks) {
      var m = row.metrics || {};
      el['d-stage2'].innerHTML =
        '<p class="plan-note">Passed every Stage 2 rule. 150MA slope ' + pct(m.ma150_slope_pct) +
        ', 200MA slope ' + pct(m.ma200_slope_pct) + ', ' + (m.up_weeks || 0) + ' up weeks vs ' +
        (m.down_weeks || 0) + ' down, beta ' + num(m.beta) + ', ' + money(m.dollar_volume) + ' traded.</p>';
      return;
    }
    var cfg = (state.data && state.data.config) || {};
    var minRS = cfg.min_rs_rating || 70, okRS = cfg.preferred_rs_rating || 80;
    var rs = row.rs_rating;
    // Shown alongside the Stage 2 rules but not one of them: the rating is
    // reported, not yet a gate, so it never silently drops a name.
    var age = stackAge(row);
    var maxAge = cfg.early_stage2_max_bars || 60;
    var ageRow = checkRow([
      'Stack formed within ' + maxAge + ' sessions',
      age != null && age > 0 && age <= maxAge,
      age == null ? 'unknown'
        : age === 0 ? 'not stacked today'
        : age + ' sessions (~' + (age / 21).toFixed(1) + ' months) since 50 > 150 > 200 ' +
          'became true' + (age > maxAge ? ' - the advance is already well under way' : '')
    ]);
    var rsRow = checkRow([
      'RS Rating ' + okRS + '+ (min ' + minRS + ')',
      rs != null && rs >= minRS,
      rs == null ? 'not ranked'
        : rs + ' - beats ' + rs + '% of the market' +
          (rs >= okRS ? '' : rs >= minRS ? ', short of ' + okRS : ', below the floor')
    ]);
    el['d-stage2'].innerHTML = s2.checks.map(function (c) {
      return checkRow([c.label, c.passed, c.detail]);
    }).join('') + rsRow + ageRow;
  }

  function checkRow(r) {
    return '<div class="check ' + (r[1] ? 'pass' : 'fail') + '">' +
           '<span class="mark">' + (r[1] ? '✓' : '✕') + '</span>' +
           '<span class="lbl">' + escapeHTML(r[0]) + '</span>' +
           '<span class="det">' + escapeHTML(r[2] == null ? '' : r[2]) + '</span></div>';
  }

  // ------------------------------------------------------------- calculator
  function updateCalc() {
    var row = state.current;
    if (!row) return;
    var v = (row.vcp && row.vcp.metrics) || {};
    var acct = parseFloat(el.acct.value), riskPct = parseFloat(el.riskpct.value);
    try { localStorage.setItem(CALC_KEY, JSON.stringify({ acct: acct, riskPct: riskPct })); } catch (e) {}
    if (v.pivot == null || !isFinite(acct) || !isFinite(riskPct) || acct <= 0 || riskPct <= 0) {
      el['calc-out'].textContent = 'Enter an account size and the percent of it you are willing to lose on this trade.';
      return;
    }
    var perShare = v.pivot - stopOf(v);
    if (perShare <= 0) { el['calc-out'].textContent = '--'; return; }
    var dollarsAtRisk = acct * riskPct / 100;
    var shares = Math.floor(dollarsAtRisk / perShare);
    var cost = shares * v.pivot;
    el['calc-out'].innerHTML =
      '<strong>' + shares.toLocaleString() + ' shares</strong> at the pivot (' + money(cost) +
      ', ' + (acct ? (cost / acct * 100).toFixed(0) : 0) + '% of the account).<br>' +
      'Loss if stopped out: ' + money(shares * perShare) + '. ' +
      'Gain at the target: ' + money(shares * (v.target - v.pivot)) + '.';
  }

  function closeDetail() {
    if (state.expanded) setExpanded(false);
    el.detail.hidden = true;
    state.current = null;
    document.body.style.overflow = '';
  }

  // ------------------------------------------------------------- data load
  /* Resolves to whether the results could be loaded. */
  function load(force) {
    el.status.classList.remove('err');
    if (!state.data) el.status.textContent = 'Loading…';
    return fetch(DATA_URL + (force ? '?t=' + Date.now() : ''), force ? { cache: 'reload' } : {})
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (data) {
        state.data = data;
        updateCounts();
        render();
        renderStatus();
        el['foot-note'].textContent = 'Scan ran ' + (data.generated_at || '').replace('T', ' ').replace('+00:00', ' UTC') +
          '. The pattern - base, pivot, stop, targets - comes from completed daily bars and is ' +
          'fixed until tonight. Prices refresh about hourly during market hours ' +
          'and may be delayed at source, so treat them as roughly current, not live. ' +
          'Not investment advice.';
        // An open stock keeps showing, with whatever is new about it.
        if (state.current && findRow(state.current.symbol)) openDetail(state.current.symbol);
        return loadQuotes();
      })
      .then(function () { return true; })
      .catch(function (err) {
        el.status.classList.add('err');
        if (state.data) {
          el.status.textContent = 'Could not refresh. Showing data through ' +
            (state.data.as_of || '?') + '.';
          return false;
        }
        el.status.textContent = 'Could not load results (' + err.message + '). ' +
          'If the nightly scan has not run yet, there is nothing to show.';
        el.empty.hidden = false;
        el.empty.textContent = 'No data yet.';
        return false;
      });
  }

  // ------------------------------------------------------------- refresh
  var swReg = null, reloadOnUpdate = false, refreshing = false;

  function refresh() {
    if (refreshing) return;
    refreshing = true;
    el.refresh.classList.add('is-busy');
    el.status.textContent = 'Refreshing…';
    // Pick up a new version of the app as well as new data: from the home
    // screen it can otherwise stay on an old one for days.
    reloadOnUpdate = true;
    if (swReg) swReg.update().catch(function () {});
    // Long enough to see it happened, even when nothing had changed.
    var shown = new Promise(function (done) { setTimeout(done, 500); });
    Promise.all([load(true), shown]).then(function (r) {
      el.refresh.classList.remove('is-busy');
      el.refresh.classList.add(r[0] ? 'is-done' : 'is-failed');
      el.refresh.textContent = r[0] ? '✓' : '!';
      setTimeout(function () {
        el.refresh.classList.remove('is-done', 'is-failed');
        el.refresh.textContent = '↻';
        refreshing = false;
      }, 1200);
    });
  }

  // ------------------------------------------------------------- events
  el.tabs.addEventListener('click', function (e) {
    var btn = e.target.closest('.tab');
    if (!btn) return;
    state.tab = btn.dataset.tab;
    Array.prototype.forEach.call(el.tabs.children, function (b) {
      b.classList.toggle('is-active', b === btn);
    });
    window.scrollTo(0, 0);
    render();
  });

  el.list.addEventListener('click', function (e) {
    var star = e.target.closest('[data-star]');
    if (star) {
      e.stopPropagation();
      toggleStar(star.dataset.star);
      render();
      return;
    }
    var card = e.target.closest('.card');
    if (card) openDetail(card.dataset.sym);
  });

  el.search.addEventListener('input', function () { state.query = el.search.value; render(); });
  el['hide-missed'].addEventListener('change', function () {
    state.hideMissed = el['hide-missed'].checked;
    try { localStorage.setItem(MISSED_KEY, state.hideMissed ? '1' : '0'); } catch (e) {}
    render();
  });
  el['early-only'].addEventListener('change', function () {
    state.earlyOnly = el['early-only'].checked;
    try { localStorage.setItem(EARLY_KEY, state.earlyOnly ? '1' : '0'); } catch (e) {}
    render();
  });
  el.sort.addEventListener('change', function () { state.sort = el.sort.value; render(); });
  el.refresh.addEventListener('click', refresh);
  el.back.addEventListener('click', closeDetail);
  el['d-star'].addEventListener('click', function () {
    if (!state.current) return;
    toggleStar(state.current.symbol);
    el['d-star'].textContent = isStarred(state.current.symbol) ? '★' : '☆';
    el['d-star'].classList.toggle('on', isStarred(state.current.symbol));
    render();
  });
  function wireChartControls(row, key, parse) {
    el[row].addEventListener('click', function (e) {
      var b = e.target.closest('.range');
      if (!b) return;
      if (key === 'interval' && chart.view && b.dataset.interval !== state.interval && chart.geo) {
        // Same stretch of time, counted in the other size of candle.
        var r = state.current;
        if (!r._weekly) r._weekly = VCPChart.aggregateWeekly(r._series);
        var k = r._weekly.c.length / r._series.c.length;
        if (b.dataset.interval === 'daily') k = 1 / k;
        chart.view = { from: chart.view.from * k, count: chart.view.count * k };
      } else if (key === 'months') chart.view = null;
      chart.cursor = null;
      chart.ease = {};
      state[key] = parse(b);
      Array.prototype.forEach.call(el[row].children, function (x) {
        x.classList.toggle('is-active', x === b);
      });
      saveChartPrefs();
      drawChart();
    });
  }
  wireChartControls('range-row', 'months', function (b) {
    return b.dataset.months === 'base' ? 'base' : parseFloat(b.dataset.months);
  });
  wireChartControls('interval-row', 'interval', function (b) { return b.dataset.interval; });
  el['chart-expand'].addEventListener('click', function () { setExpanded(!state.expanded); });

  [el.acct, el.riskpct].forEach(function (input) {
    input.addEventListener('input', updateCalc);
  });
  window.addEventListener('resize', function () { if (state.current) drawChart(); });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    if (state.expanded) setExpanded(false);
    else if (!el.detail.hidden) closeDetail();
  });

  try {
    var saved = JSON.parse(localStorage.getItem(CALC_KEY) || 'null');
    if (saved) { el.acct.value = saved.acct; el.riskpct.value = saved.riskPct; }
  } catch (e) {}

  try {
    var chartPref = JSON.parse(localStorage.getItem(CHART_KEY) || 'null');
    if (chartPref) {
      // Only a range that still has a button.
      if (el['range-row'].querySelector('[data-months="' + chartPref.months + '"]')) {
        state.months = chartPref.months;
      }
      if (chartPref.interval) state.interval = chartPref.interval;
      markActive('range-row', 'months', String(state.months));
      markActive('interval-row', 'interval', state.interval);
    }
  } catch (e) {}

  function markActive(rowId, attr, value) {
    Array.prototype.forEach.call(el[rowId].children, function (b) {
      b.classList.toggle('is-active', b.dataset[attr] === value);
    });
  }

  try {
    var savedMissed = localStorage.getItem(MISSED_KEY);
    if (savedMissed !== null) state.hideMissed = savedMissed === '1';
  } catch (e) {}
  el['hide-missed'].checked = state.hideMissed;

  try {
    var savedEarly = localStorage.getItem(EARLY_KEY);
    if (savedEarly !== null) state.earlyOnly = savedEarly === '1';
  } catch (e) {}
  el['early-only'].checked = state.earlyOnly;

  // Only while the tab is visible: a backgrounded phone should not be
  // fetching, and coming back to the app refreshes immediately anyway.
  setInterval(function () {
    if (!document.hidden) loadQuotes();
  }, QUOTE_POLL_MS);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) loadQuotes();
  });

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('sw.js')
        .then(function (reg) { swReg = reg; }).catch(function () {});
    });
    navigator.serviceWorker.addEventListener('controllerchange', function () {
      if (reloadOnUpdate) location.reload();
    });
  }

  load(false);
})();
