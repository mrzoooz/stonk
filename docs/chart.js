/* Candle + volume + moving-average chart on a plain canvas.
   No library: the whole app has to work offline from the service-worker cache,
   and a phone renders a few hundred rects far faster than it parses a charting
   bundle. */
(function (global) {
  'use strict';

  var COLORS = {
    up: '#22c55e', down: '#ef4444',
    ma50: '#38bdf8', ma150: '#f59e0b', ma200: '#a78bfa',
    pivot: '#ef4444', support: '#22c55e',
    rsUp: '#3b82f6', rsDown: '#a855f7', rsMa: '#f59e0b',
    grid: '#24303d', text: '#8b9bb0', volUp: '#1f6f3f', volDown: '#7f2b2b',
    warn: '#f59e0b', depth: '#ffffff', now: '#f0abfc'
  };

  function niceTicks(min, max, count) {
    var span = max - min;
    if (!isFinite(span) || span <= 0) return [min];
    var raw = span / count;
    var mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var norm = raw / mag;
    var step = (norm >= 5 ? 5 : norm >= 2 ? 2 : 1) * mag;
    var out = [], v = Math.ceil(min / step) * step;
    for (; v <= max + 1e-9; v += step) out.push(v);
    return out;
  }

  /* Group daily bars into weekly candles.

     The moving averages stay the *daily* 50/150/200 SMAs sampled at each
     week's close, not 50/150/200-week averages: they are the same lines the
     Stage 2 template is judged on, just drawn at weekly resolution. Switching
     them to week counts would show something the screen never tested. */
  function aggregateWeekly(series) {
    var n = series.c.length;
    var out = { d: [], o: [], h: [], l: [], c: [], v: [] };
    var maKeys = ['ma50', 'ma150', 'ma200', 'rs', 'rsma']
      .filter(function (k) { return series[k]; });
    maKeys.forEach(function (k) { out[k] = []; });
    // Lets caller remap daily bar indices (contraction markers) onto weeks.
    var dayToWeek = new Array(n);

    var key = null;
    for (var i = 0; i < n; i++) {
      var k = mondayOf(series.d[i]);
      if (k !== key) {
        key = k;
        out.d.push(series.d[i]);
        out.o.push(series.o[i]);
        out.h.push(series.h[i]);
        out.l.push(series.l[i]);
        out.c.push(series.c[i]);
        out.v.push(series.v[i] || 0);
        maKeys.forEach(function (mk) { out[mk].push(series[mk][i]); });
      } else {
        var j = out.d.length - 1;
        out.d[j] = series.d[i];                                  // label on the week's last session
        if (series.h[i] > out.h[j]) out.h[j] = series.h[i];
        if (series.l[i] < out.l[j]) out.l[j] = series.l[i];
        out.c[j] = series.c[i];
        out.v[j] += series.v[i] || 0;
        maKeys.forEach(function (mk) { out[mk][j] = series[mk][i]; });
      }
      dayToWeek[i] = out.d.length - 1;
    }
    out.dayToWeek = dayToWeek;
    return out;
  }

  /* ISO date of the Monday starting the week that contains `iso`. */
  function mondayOf(iso) {
    var d = new Date(iso + 'T00:00:00Z');
    var dow = (d.getUTCDay() + 6) % 7;        // Monday = 0
    d.setUTCDate(d.getUTCDate() - dow);
    return d.toISOString().slice(0, 10);
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function fmtPrice(v) {
    if (v >= 1000) return v.toFixed(0);
    if (v >= 100) return v.toFixed(1);
    return v.toFixed(2);
  }

  /**
   * @param canvas  target canvas element
   * @param series  {d,o,h,l,c,v,ma50,ma150,ma200} arrays, oldest first
   * @param opts    {bars, pivot, support, contractions}, and when interactive:
   *                view   {from, count} in bars, fractional while dragging
   *                ease   object remembering the price scale between frames
   *                cursor {i, y} bar index and height to read off
   * @return geometry of what was drawn, and whether the scale has settled
   */
  function draw(canvas, series, opts) {
    opts = opts || {};
    var dpr = Math.min(global.devicePixelRatio || 1, 2);
    var cssW = canvas.clientWidth || 320;
    var cssH = canvas.clientHeight || 300;
    var pxW = Math.round(cssW * dpr), pxH = Math.round(cssH * dpr);
    // Reassigning the size reallocates the bitmap, too slow for every frame.
    if (canvas.width !== pxW || canvas.height !== pxH) { canvas.width = pxW; canvas.height = pxH; }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    var total = series.c.length;
    var count = Math.min(opts.view ? opts.view.count : (opts.bars || total), total);
    var start = opts.view ? opts.view.from : total - count;
    // Whole bars touching the window; `shift` is how far the first is cut off.
    var from = Math.max(0, Math.floor(start + 1e-6));
    var end = Math.min(total, Math.ceil(start + count - 1e-6));
    var n = end - from, shift = start - from;

    // Layout: RS pane on top (when there is an RS line), then price, then
    // volume. The RS line sits in its own pane rather than over the candles -
    // its units are the stock priced in benchmarks, nothing to do with the
    // price scale, so overlaying it would be meaningless.
    var padL = 6, padR = 46, padT = 10, padB = 18;
    var hasRS = !!(series.rs && series.rs.length);
    // A quarter of the canvas: at 15% the line was a few pixels of wiggle and
    // you could not tell a trend from noise. Volume gives up a little room to
    // pay for it, and the canvas itself is taller.
    var rsH = hasRS ? Math.round(cssH * 0.26) : 0;
    var rsGap = hasRS ? 10 : 0;
    var volH = Math.round(cssH * 0.15);
    var priceTop = padT + rsH + rsGap;
    var priceH = cssH - priceTop - padB - volH - 6;
    var plotW = cssW - padL - padR;

    var slice = function (arr) { return arr.slice(from, end); };
    var highs = slice(series.h), lows = slice(series.l),
        opens = slice(series.o), closes = slice(series.c), vols = slice(series.v);

    var maKeys = ['ma50', 'ma150', 'ma200'].filter(function (k) { return series[k]; });
    var mas = {};
    maKeys.forEach(function (k) { mas[k] = slice(series[k]); });

    var lo = Infinity, hi = -Infinity;
    for (var i = 0; i < n; i++) {
      if (lows[i] != null && lows[i] < lo) lo = lows[i];
      if (highs[i] != null && highs[i] > hi) hi = highs[i];
    }
    // Including the long averages in the scale is right for a wide view, but
    // ruins a zoomed one: with price at 190 and the 200MA at 150, the base
    // gets squashed into the top eighth of the pane. When fitting to the base,
    // scale to the candles and the levels, and let the averages run off.
    if (!opts.fitPriceOnly) {
      maKeys.forEach(function (k) {
        for (var j = 0; j < n; j++) {
          var v = mas[k][j];
          if (v == null) continue;
          if (v < lo) lo = v; if (v > hi) hi = v;
        }
      });
    }
    // Once the chart has been moved, a level only counts if it is near the
    // candles on screen: last year's prices should not be squashed flat to
    // keep today's pivot in view.
    var near = opts.view ? (hi - lo) * 0.5 : Infinity;
    var candleLo = lo, candleHi = hi;
    [opts.pivot, opts.support].forEach(function (v) {
      if (v == null || v < candleLo - near || v > candleHi + near) return;
      if (v < lo) lo = v; if (v > hi) hi = v;
    });
    if (!isFinite(lo) || !isFinite(hi) || hi <= lo) { lo = 0; hi = 1; }
    var pad = (hi - lo) * 0.06;
    lo -= pad; hi += pad;

    // Glide to a new price scale rather than jumping each time a high or low
    // enters or leaves the window.
    var settled = true, ease = opts.ease;
    if (ease) {
      if (ease.lo != null) {
        var tol = (hi - lo) * 0.004;
        var nlo = ease.lo + (lo - ease.lo) * 0.3, nhi = ease.hi + (hi - ease.hi) * 0.3;
        settled = Math.abs(nlo - lo) < tol && Math.abs(nhi - hi) < tol;
        if (!settled) { lo = nlo; hi = nhi; }
      }
      ease.lo = lo; ease.hi = hi;
    }

    var y = function (p) { return priceTop + priceH - (p - lo) / (hi - lo) * priceH; };
    var slot = plotW / count;
    var bw = Math.max(1, Math.min(22, slot * 0.68));
    var x = function (i) { return padL + slot * (i + 0.5 - shift); };
    // Everything plotted stays inside its pane: a bar half off the side, or a
    // candle briefly beyond a gliding scale, must not run into the axis.
    var clipTo = function (top, height) {
      ctx.save(); ctx.beginPath(); ctx.rect(padL, top, plotW, height); ctx.clip();
    };

    // --- RS pane: the stock priced in benchmarks, over its own average.
    //
    // Blue above the average means the stock is beating the market and the
    // strength is holding; purple below means it is lagging. The level of the
    // line means nothing on its own - only its direction and which side of
    // the average it sits - so the pane scales to the window.
    if (hasRS) {
      var rs = slice(series.rs), rsma = slice(series.rsma || []);
      var rlo = Infinity, rhi = -Infinity;
      for (var r = 0; r < n; r++) {
        var vals = [rs[r], rsma[r]];
        for (var q = 0; q < 2; q++) {
          var vv = vals[q];
          if (vv == null || !isFinite(vv)) continue;
          if (vv < rlo) rlo = vv; if (vv > rhi) rhi = vv;
        }
      }
      if (isFinite(rlo) && isFinite(rhi) && rhi > rlo) {
        var rpad = (rhi - rlo) * 0.12;
        rlo -= rpad; rhi += rpad;
        var ry = function (p) { return padT + rsH - (p - rlo) / (rhi - rlo) * rsH; };

        clipTo(padT, rsH);
        // The 21-day average first, so the RS line reads on top of it.
        ctx.strokeStyle = COLORS.rsMa; ctx.lineWidth = 1;
        ctx.beginPath();
        var startedMa = false;
        for (var m2 = 0; m2 < n; m2++) {
          var mv = rsma[m2];
          if (mv == null || !isFinite(mv)) { startedMa = false; continue; }
          if (!startedMa) { ctx.moveTo(x(m2), ry(mv)); startedMa = true; }
          else ctx.lineTo(x(m2), ry(mv));
        }
        ctx.stroke();

        // The RS line, drawn segment by segment so it can change colour where
        // it crosses its average.
        ctx.lineWidth = 1.5;
        for (var t2 = 1; t2 < n; t2++) {
          var a1 = rs[t2 - 1], b1 = rs[t2];
          if (a1 == null || b1 == null || !isFinite(a1) || !isFinite(b1)) continue;
          var ref = rsma[t2];
          var above = ref == null || !isFinite(ref) ? true : b1 >= ref;
          ctx.strokeStyle = above ? COLORS.rsUp : COLORS.rsDown;
          ctx.beginPath();
          ctx.moveTo(x(t2 - 1), ry(a1));
          ctx.lineTo(x(t2), ry(b1));
          ctx.stroke();
        }
        ctx.restore();
      }
      // Separator, so the pane reads as its own panel.
      var sepY = Math.round(padT + rsH + rsGap / 2) + 0.5;
      ctx.strokeStyle = COLORS.grid; ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, sepY); ctx.lineTo(padL + plotW, sepY); ctx.stroke();
    }

    // --- grid + price axis
    ctx.font = '10px -apple-system, sans-serif';
    ctx.textBaseline = 'middle';
    niceTicks(lo, hi, 4).forEach(function (t) {
      var yy = Math.round(y(t)) + 0.5;
      ctx.strokeStyle = COLORS.grid; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(padL + plotW, yy); ctx.stroke();
      ctx.fillStyle = COLORS.text; ctx.textAlign = 'left';
      ctx.fillText(fmtPrice(t), padL + plotW + 5, yy);
    });

    // --- shade each contraction so the tightening is visible at a glance
    var labels = [];
    (opts.contractions || []).forEach(function (c, idx) {
      // The whole T: from its high until price next traded above it.
      var a = c.high_idx - from, b = (c.end_idx == null ? c.low_idx : c.end_idx) - from;
      if (b < 0 || a >= n) return;
      var x0 = Math.max(padL + slot * (a - shift), padL);
      var x1 = Math.min(padL + slot * (b + 1 - shift), padL + plotW);
      if (x1 <= x0) return;
      // Amber for a consolidation wider than the one before it: the base
      // loosened there, which is what stops it being a textbook VCP.
      var shade = Math.min(0.05 + idx * 0.025, 0.16);
      ctx.fillStyle = c.widened ? 'rgba(245,158,11,' + (shade + 0.06) + ')'
                                : 'rgba(56,189,248,' + shade + ')';
      ctx.fillRect(x0, priceTop, Math.max(x1 - x0, 1), priceH);
      labels.push({ mid: (x0 + x1) / 2, c: c });
    });

    // --- the T in progress: boxed from its high to its low, through today
    var now = opts.now, nowBox = null;
    if (now && now.low != null && now.end_idx >= from && now.high_idx < end) {
      var bx0 = Math.max(padL + slot * (now.high_idx - from - shift), padL + 1);
      var bx1 = Math.min(padL + slot * (now.end_idx + 1 - from - shift), padL + plotW - 1);
      if (bx1 > bx0) nowBox = { x: bx0, w: Math.max(bx1 - bx0, 2), top: y(now.high), bottom: y(now.low) };
    }
    if (nowBox) {
      clipTo(priceTop, priceH);
      ctx.fillStyle = 'rgba(240,171,252,.10)';
      ctx.fillRect(nowBox.x, nowBox.top, nowBox.w, Math.max(nowBox.bottom - nowBox.top, 1));
      ctx.restore();
    }

    // --- volume pane
    var vMax = 0;
    for (var k = 0; k < n; k++) if (vols[k] > vMax) vMax = vols[k];
    var volTop = priceTop + priceH + 6;
    clipTo(volTop, volH);
    for (var m = 0; m < n; m++) {
      var vh = vMax ? (vols[m] / vMax) * volH : 0;
      ctx.fillStyle = closes[m] >= opens[m] ? COLORS.volUp : COLORS.volDown;
      ctx.fillRect(x(m) - bw / 2, volTop + volH - vh, bw, Math.max(vh, 0.5));
    }
    ctx.restore();

    // --- candles
    clipTo(priceTop, priceH);
    for (var q = 0; q < n; q++) {
      var up = closes[q] >= opens[q];
      ctx.strokeStyle = ctx.fillStyle = up ? COLORS.up : COLORS.down;
      var cx = Math.round(x(q)) + 0.5;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(cx, y(highs[q])); ctx.lineTo(cx, y(lows[q])); ctx.stroke();
      var yo = y(opens[q]), yc = y(closes[q]);
      var top = Math.min(yo, yc), h = Math.max(Math.abs(yc - yo), 1);
      ctx.fillRect(cx - bw / 2, top, bw, h);
    }

    // --- moving averages
    maKeys.forEach(function (key) {
      ctx.strokeStyle = COLORS[key]; ctx.lineWidth = 1.4;
      ctx.beginPath();
      var started = false;
      for (var i2 = 0; i2 < n; i2++) {
        var v2 = mas[key][i2];
        if (v2 == null) { started = false; continue; }
        var px = x(i2), py = y(v2);
        if (started) ctx.lineTo(px, py); else { ctx.moveTo(px, py); started = true; }
      }
      ctx.stroke();
    });
    ctx.restore();

    // --- pivot and support lines
    function level(value, color, label) {
      if (value == null || value < lo || value > hi) return;
      var yy = Math.round(y(value)) + 0.5;
      ctx.save();
      ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(padL + plotW, yy); ctx.stroke();
      ctx.restore();
      // Chip behind the label so it stays readable over candles.
      ctx.font = '9px -apple-system, sans-serif';
      var tw = ctx.measureText(label).width;
      ctx.fillStyle = 'rgba(11,15,20,.82)';
      ctx.fillRect(padL + 1, yy - 12, tw + 8, 11);
      ctx.fillStyle = color; ctx.textAlign = 'left';
      ctx.fillText(label, padL + 5, yy - 6.5);
      ctx.font = '10px -apple-system, sans-serif';
    }
    level(opts.pivot, COLORS.pivot, 'PIVOT ' + fmtPrice(opts.pivot || 0));
    level(opts.support, COLORS.support, 'SUPPORT ' + fmtPrice(opts.support || 0));

    if (nowBox) {
      clipTo(priceTop, priceH);
      ctx.strokeStyle = COLORS.now; ctx.lineWidth = 1.25;
      ctx.strokeRect(nowBox.x, nowBox.top, nowBox.w, Math.max(nowBox.bottom - nowBox.top, 1));
      ctx.restore();
      ctx.font = 'bold 10px -apple-system, sans-serif';
      var nowText = 'Now ' + now.depth_pct.toFixed(1) + '%';
      var nw = ctx.measureText(nowText).width + 10;
      var nx = Math.min(Math.max(nowBox.x + nowBox.w / 2 - nw / 2, padL), padL + plotW - nw);
      // Just under the box, or just inside it when the box reaches the floor.
      var ny = nowBox.bottom + 4;
      if (ny + 15 > priceTop + priceH) ny = Math.min(nowBox.bottom, priceTop + priceH) - 18;
      if (nowBox.bottom > priceTop && nowBox.top < priceTop + priceH) {
        ctx.fillStyle = 'rgba(11,15,20,.92)';
        roundRect(ctx, nx, ny, nw, 15, 4); ctx.fill();
        ctx.fillStyle = COLORS.now; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText(nowText, nx + nw / 2, ny + 8);
      }
    }

    // --- contraction labels, painted last so nothing crosses them
    var lastLabelRight = -Infinity, labelRow = 0;
    labels.forEach(function (item) {
      var c = item.c;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.font = 'bold 10px -apple-system, sans-serif';
      var label = c.depth_pct != null ? c.depth_pct.toFixed(1) + '%' : '';
      var tName = 'T' + c.index;
      var width = Math.max(ctx.measureText(label).width,
                           ctx.measureText(tName).width, 16);
      var chipW = width + 10;
      // Keep the chip inside the plot: a first or last consolidation sitting
      // at the edge would otherwise print half its label off-canvas.
      var mid = Math.min(Math.max(item.mid, padL + chipW / 2),
                         padL + plotW - chipW / 2);
      // Narrow neighbouring bands would stack their labels, so alternate rows.
      labelRow = (mid - chipW / 2 < lastLabelRight + 3) ? (labelRow + 1) % 2 : 0;
      lastLabelRight = mid + chipW / 2;
      var top = priceTop + 6 + labelRow * 26;
      var chipH = label ? 25 : 14;
      // Nearly opaque: the pivot and support rules run right through here.
      ctx.fillStyle = 'rgba(11,15,20,.92)';
      roundRect(ctx, mid - chipW / 2, top, chipW, chipH, 4);
      ctx.fill();
      ctx.fillStyle = COLORS.text;
      ctx.fillText(tName, mid, top + 7);
      if (label) {
        // White, not green: the support line is green now and the depth
        // reading has to stand apart from every line on the chart.
        ctx.fillStyle = c.widened ? COLORS.warn : COLORS.depth;
        ctx.fillText(label, mid, top + 18);
      }
    });
    ctx.font = '10px -apple-system, sans-serif';

    var cur = opts.cursor, cxx = null, tagX = null;
    if (cur && cur.i >= from && cur.i < end) {
      cxx = Math.round(Math.min(Math.max(x(cur.i - from), padL), padL + plotW)) + 0.5;
      tagX = Math.min(Math.max(cxx - 25, padL), padL + plotW - 50);
    }

    // --- date axis: first, middle, last
    ctx.fillStyle = COLORS.text; ctx.font = '9px -apple-system, sans-serif';
    var dates = slice(series.d);
    [[0, 'left'], [Math.min(n - 1, Math.floor(shift + count / 2)), 'center'], [n - 1, 'right']].forEach(function (p) {
      var i3 = p[0];
      if (!dates[i3]) return;
      ctx.textAlign = p[1];
      var xx = p[1] === 'left' ? padL : p[1] === 'right' ? padL + plotW : padL + plotW / 2;
      // Make way for the cursor's own date rather than showing half of this one.
      var left = p[1] === 'left' ? xx : p[1] === 'right' ? xx - 44 : xx - 22;
      if (tagX != null && left < tagX + 52 && left + 44 > tagX - 2) return;
      ctx.fillText(dates[i3].slice(2), xx, cssH - 7);
    });

    // --- cursor: a line on the chosen bar, tagged with its date and the price
    // at the height being pointed to
    if (cxx != null) {
      ctx.save();
      ctx.strokeStyle = COLORS.text; ctx.lineWidth = 1; ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(cxx, padT); ctx.lineTo(cxx, volTop + volH);
      var onPrice = cur.y >= priceTop && cur.y <= priceTop + priceH;
      if (onPrice) { ctx.moveTo(padL, cur.y); ctx.lineTo(padL + plotW, cur.y); }
      ctx.stroke();
      ctx.restore();
      var tag = function (text, left, top, w) {
        ctx.fillStyle = '#e6edf3'; roundRect(ctx, left, top, w, 14, 3); ctx.fill();
        ctx.fillStyle = '#0b0f14'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText(text, left + w / 2, top + 7.5);
      };
      ctx.font = 'bold 9px -apple-system, sans-serif';
      if (onPrice) {
        tag(fmtPrice(lo + (priceTop + priceH - cur.y) / priceH * (hi - lo)),
            padL + plotW + 2, cur.y - 7, padR - 3);
      }
      tag(series.d[cur.i].slice(2), tagX, cssH - 15, 50);
    }

    return { settled: settled, start: start, count: count, total: total, padL: padL, plotW: plotW };
  }

  // -------------------------------------------------------------- gestures
  var MIN_BARS = 12;           // closer than this there is no chart left to read
  var HOLD_MS = 280, SLOP = 8;

  function clampView(from, count, total) {
    count = Math.min(Math.max(count, Math.min(MIN_BARS, total)), total);
    return { from: Math.min(Math.max(from, 0), total - count), count: count };
  }

  /* Drag to move, pinch or wheel to zoom, tap or hover to read a bar, hold and
     slide to read along, double-tap to reset.

     An up-and-down drag is left alone: on a phone that is the page scrolling,
     and the chart fills most of the screen.

     @param h  geometry() of the last draw, move(view), cursor(point|null),
               hasCursor() and reset(). */
  function interact(canvas, h) {
    var g = null, hold = 0, fling = 0, lastTap = null, lastTouch = 0;

    function barAt(geo, px) { return geo.start + (px - geo.padL) / geo.plotW * geo.count; }
    function spot(p) {
      var r = canvas.getBoundingClientRect();
      return { x: p.clientX - r.left, y: p.clientY - r.top };
    }
    function point(p) {
      var geo = h.geometry();
      if (!geo) return;
      var i = Math.floor(barAt(geo, Math.min(Math.max(p.x, geo.padL), geo.padL + geo.plotW - 1)));
      h.cursor({ i: Math.min(Math.max(i, 0), geo.total - 1), y: p.y });
    }
    function moveTo(geo, bar, px, count) {
      // Keep `bar` under the pixel `px` at the new zoom.
      count = clampView(0, count, geo.total).count;
      h.move(clampView(bar - (px - geo.padL) / geo.plotW * count, count, geo.total));
    }
    function stop() { clearTimeout(hold); cancelAnimationFrame(fling); }

    function startPan(p) {
      var geo = h.geometry();
      g = { mode: 'pan', geo: geo, bar: barAt(geo, p.x), x: p.x, t: Date.now(), v: 0 };
    }
    function pan(p) {
      var now = Date.now(), dt = Math.max(now - g.t, 1);
      g.v = g.v * 0.6 + (p.x - g.x) / dt * 0.4;
      g.x = p.x; g.t = now;
      moveTo(g.geo, g.bar, p.x, g.geo.count);
    }
    function coast(v) {
      // Carry on after a flick, slowing to a stop.
      var last = Date.now();
      (function step() {
        var geo = h.geometry(), now = Date.now(), dt = Math.min(now - last, 40);
        last = now;
        if (!geo || Math.abs(v) < 0.02) return;
        var view = clampView(geo.start - v * dt / geo.plotW * geo.count, geo.count, geo.total);
        if (view.from === geo.start && dt) return;            // reached the end
        h.move(view);
        v *= Math.pow(0.995, dt);
        fling = requestAnimationFrame(step);
      })();
    }
    function startPinch(e) {
      var a = spot(e.touches[0]), b = spot(e.touches[1]), geo = h.geometry();
      var mid = (a.x + b.x) / 2;
      g = { mode: 'pinch', geo: geo, bar: barAt(geo, mid),
            gap: Math.max(Math.hypot(a.x - b.x, a.y - b.y), 1) };
    }

    canvas.addEventListener('touchstart', function (e) {
      lastTouch = Date.now();
      stop();
      if (!h.geometry()) return;
      if (e.touches.length === 2) { startPinch(e); return; }
      if (e.touches.length > 2) { g = null; return; }
      var p = spot(e.touches[0]);
      g = { mode: 'wait', at: p, from: p };
      hold = setTimeout(function () { g = { mode: 'read' }; point(p); }, HOLD_MS);
    }, { passive: true });

    canvas.addEventListener('touchmove', function (e) {
      if (!g) return;
      var p = spot(e.touches[0]);
      if (g.mode === 'wait') {
        var dx = Math.abs(p.x - g.at.x), dy = Math.abs(p.y - g.at.y);
        if (dx < SLOP && dy < SLOP) return;
        clearTimeout(hold);
        if (dx <= dy) { g = null; return; }
        startPan(p);
      }
      if (e.cancelable) e.preventDefault();
      if (g.mode === 'pan') pan(p);
      else if (g.mode === 'read') point(p);
      else if (g.mode === 'pinch' && e.touches.length === 2) {
        var q = spot(e.touches[1]);
        var gap = Math.max(Math.hypot(p.x - q.x, p.y - q.y), 1);
        moveTo(g.geo, g.bar, (p.x + q.x) / 2, g.geo.count * g.gap / gap);
      }
    }, { passive: false });

    canvas.addEventListener('touchend', function (e) {
      lastTouch = Date.now();
      clearTimeout(hold);
      if (!g) return;
      // One finger lifted from a pinch: the other carries on dragging.
      if (e.touches.length === 1) { startPan(spot(e.touches[0])); return; }
      if (g.mode === 'pan' && Date.now() - g.t < 60 && Math.abs(g.v) > 0.25) coast(g.v);
      if (g.mode === 'wait') {
        if (e.cancelable) e.preventDefault();
        var now = Date.now(), at = g.at;
        if (lastTap && now - lastTap.t < 320 && Math.hypot(at.x - lastTap.x, at.y - lastTap.y) < 32) {
          lastTap = null;
          h.reset();
        } else {
          lastTap = { t: now, x: at.x, y: at.y };
          if (h.hasCursor()) h.cursor(null); else point(at);
        }
      }
      g = null;
    }, { passive: false });
    canvas.addEventListener('touchcancel', function () { stop(); g = null; });
    // iOS zooms the page on a pinch unless told not to.
    canvas.addEventListener('gesturestart', function (e) { e.preventDefault(); });

    // --- mouse. Browsers replay taps as mouse events; those are not a mouse.
    function ghost() { return Date.now() - lastTouch < 800; }
    canvas.addEventListener('mousedown', function (e) {
      if (ghost() || e.button || !h.geometry()) return;
      e.preventDefault();
      stop();
      h.cursor(null);
      startPan(spot(e));
    });
    window.addEventListener('mousemove', function (e) {
      if (g && g.mode === 'pan' && !ghost()) pan(spot(e));
      else if (e.target === canvas && !ghost()) point(spot(e));
    });
    window.addEventListener('mouseup', function () { if (!ghost()) g = null; });
    canvas.addEventListener('mouseleave', function () { if (!ghost()) h.cursor(null); });
    canvas.addEventListener('dblclick', function () { if (!ghost()) h.reset(); });
    canvas.addEventListener('wheel', function (e) {
      var geo = h.geometry();
      if (!geo) return;
      e.preventDefault();
      stop();
      var px = spot(e).x;
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        moveTo(geo, barAt(geo, px + e.deltaX), px, geo.count);
      } else {
        var by = Math.max(-80, Math.min(80, e.deltaY));
        moveTo(geo, barAt(geo, px), px, geo.count * Math.exp(by * (e.ctrlKey ? 0.01 : 0.003)));
      }
    }, { passive: false });
  }

  /* The T price is in right now: from the highest high down to the lowest price
     since. Only a new high ends it, the same "must exceed" rule the scan uses,
     but with no minimum size or length, so it shows a T the scan skipped or has
     not counted yet. `price` is the hourly quote, which can stretch or end it. */
  function currentT(series, contractions, price) {
    var h = series.h, l = series.l, last = h.length - 1;
    var fin = contractions && contractions.length ? contractions[contractions.length - 1] : null;
    if (last < 1) return null;
    var hi = fin ? Math.min(Math.max(fin.high_idx, 0), last) : Math.max(0, last - 129);
    for (var i = hi + 1; i <= last; i++) if (h[i] > h[hi]) hi = i;
    var out = { high_idx: hi, high: h[hi], end_idx: last };
    if (price != null && price > h[hi]) { out.over = 'live'; return out; }
    if (hi === last) { out.over = 'high'; return out; }
    var lo = hi + 1;
    for (var j = lo + 1; j <= last; j++) if (l[j] < l[lo]) lo = j;
    out.low_idx = lo; out.low = l[lo];
    if (price != null && price < out.low) { out.low = price; out.low_idx = last; out.live_low = true; }
    out.depth_pct = (out.high - out.low) / out.high * 100;
    out.days = last - hi;
    out.index = fin && hi === fin.high_idx ? fin.index : null;
    return out;
  }

  global.VCPChart = { draw: draw, currentT: currentT, interact: interact, clampView: clampView, fmtPrice: fmtPrice, COLORS: COLORS, aggregateWeekly: aggregateWeekly };
})(window);
