/* 极简 SVG 图表库：无外部依赖，服务端渲染坐标，前端只做插入。 */
(function (global) {
  const NS = 'http://www.w3.org/2000/svg';
  const PALETTE = ['#1F6B58', '#2E8570', '#57A18D', '#B4643C', '#C98A62',
                   '#8C8980', '#6B7F76', '#A9A499', '#D2A24C', '#7A6E8F'];

  function el(tag, attrs, text) {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs) if (attrs[k] !== undefined && attrs[k] !== null) n.setAttribute(k, attrs[k]);
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function box(host, w, h) {
    host.innerHTML = '';
    const svg = el('svg', { viewBox: `0 0 ${w} ${h}`, preserveAspectRatio: 'xMidYMid meet' });
    host.appendChild(svg);
    return svg;
  }

  const fmt = {
    num: n => (n >= 10000 ? (n / 10000).toFixed(1) + '万' : String(Math.round(n))),
    gb: b => (b / 1073741824 >= 100 ? (b / 1073741824).toFixed(0)
            : (b / 1073741824).toFixed(1)) + 'G',
    mb: b => (b / 1048576).toFixed(0) + 'M',
    pct: (a, b) => (b ? Math.round(a / b * 100) : 0) + '%',
  };

  /* 横向条形：适合目录/演员/厂牌排行 */
  function barH(host, data, opt) {
    opt = opt || {};
    const W = 420, rowH = 24, gap = 6, padT = 4;
    const rows = data.slice(0, opt.limit || 9);
    const H = padT + rows.length * (rowH + gap);
    const svg = box(host, W, H);
    const max = Math.max(1, ...rows.map(d => d.value));
    const labelW = opt.labelW || 104;
    const barX = labelW + 6, barW = W - barX - 46;

    rows.forEach((d, i) => {
      const y = padT + i * (rowH + gap);
      const t = el('text', { x: 0, y: y + rowH / 2 + 4, 'font-size': 11.5, fill: '#4A4842' },
        String(d.label).slice(0, 10));
      svg.appendChild(t);
      svg.appendChild(el('rect', { x: barX, y: y + 5, width: barW, height: 13, rx: 3, fill: '#F1EFE9' }));
      const w = Math.max(2, barW * d.value / max);
      const r = el('rect', { x: barX, y: y + 5, width: w, height: 13, rx: 3,
                             fill: opt.color || PALETTE[i % PALETTE.length], opacity: 0.92 });
      r.style.cursor = opt.onClick ? 'pointer' : 'default';
      if (opt.onClick) r.addEventListener('click', () => opt.onClick(d));
      const ttl = el('title', {}, `${d.label}：${opt.fmtVal ? opt.fmtVal(d) : d.value}`);
      r.appendChild(ttl); svg.appendChild(r);
      svg.appendChild(el('text', { x: W, y: y + rowH / 2 + 4, 'font-size': 11,
                                   fill: '#78756C', 'text-anchor': 'end' },
        opt.fmtVal ? opt.fmtVal(d) : fmt.num(d.value)));
    });
    return svg;
  }

  /* 环形：分类占比 */
  function donut(host, data, opt) {
    opt = opt || {};
    const W = 420, H = 168, cx = 92, cy = H / 2, R = 62, r0 = 40;
    const svg = box(host, W, H);
    const total = data.reduce((s, d) => s + d.value, 0) || 1;
    let a0 = -Math.PI / 2;
    data.forEach((d, i) => {
      const a1 = a0 + Math.PI * 2 * d.value / total;
      const large = a1 - a0 > Math.PI ? 1 : 0;
      const p = (a, r) => [cx + r * Math.cos(a), cy + r * Math.sin(a)];
      const [x1, y1] = p(a0, R), [x2, y2] = p(a1, R);
      const [x3, y3] = p(a1, r0), [x4, y4] = p(a0, r0);
      const path = el('path', {
        d: `M${x1} ${y1}A${R} ${R} 0 ${large} 1 ${x2} ${y2}L${x3} ${y3}A${r0} ${r0} 0 ${large} 0 ${x4} ${y4}Z`,
        fill: PALETTE[i % PALETTE.length], opacity: 0.92,
      });
      const ttl = el('title', {}, `${d.label}：${d.value}`);
      path.appendChild(ttl); svg.appendChild(path);
      a0 = a1;
    });
    svg.appendChild(el('text', { x: cx, y: cy - 4, 'text-anchor': 'middle',
                                 'font-size': 18, fill: '#1B1A17' }, fmt.num(total)));
    svg.appendChild(el('text', { x: cx, y: cy + 14, 'text-anchor': 'middle',
                                 'font-size': 10.5, fill: '#A5A29A' }, '总计'));

    data.slice(0, 7).forEach((d, i) => {
      const y = 22 + i * 20;
      svg.appendChild(el('rect', { x: 190, y: y - 7, width: 8, height: 8, rx: 2,
                                   fill: PALETTE[i % PALETTE.length] }));
      svg.appendChild(el('text', { x: 204, y, 'font-size': 11.5, fill: '#4A4842' },
        String(d.label).slice(0, 8)));
      svg.appendChild(el('text', { x: W, y, 'font-size': 11, fill: '#78756C', 'text-anchor': 'end' },
        `${d.value}  ${fmt.pct(d.value, total)}`));
    });
    return svg;
  }

  /* 直方图：时长分布 */
  function hist(host, data, opt) {
    opt = opt || {};
    const W = 420, H = 170, padB = 26, padT = 10;
    const svg = box(host, W, H);
    const max = Math.max(1, ...data.map(d => d.value));
    const bw = (W - 10) / data.length;
    data.forEach((d, i) => {
      const h = (H - padB - padT) * d.value / max;
      const x = 5 + i * bw;
      const rect = el('rect', { x: x + 2, y: H - padB - h, width: bw - 4, height: Math.max(1, h),
                                rx: 2, fill: i % 2 ? '#57A18D' : '#2E8570', opacity: .9 });
      rect.appendChild(el('title', {}, `${d.label}：${d.value} 部`));
      svg.appendChild(rect);
      if (i % 3 === 0) {
        svg.appendChild(el('text', { x: x + bw / 2, y: H - 8, 'text-anchor': 'middle',
                                     'font-size': 9.5, fill: '#A5A29A' }, d.label));
      }
    });
    svg.appendChild(el('line', { x1: 4, y1: H - padB, x2: W, y2: H - padB, stroke: '#E4E1D8' }));
    return svg;
  }

  /* 折线面积：时间趋势 */
  function line(host, data, opt) {
    opt = opt || {};
    const W = 420, H = 170, padB = 24, padT = 12, padL = 6;
    const svg = box(host, W, H);
    if (!data.length) return svg;
    const max = Math.max(1, ...data.map(d => d.value));
    const stepX = (W - padL * 2) / Math.max(1, data.length - 1);
    const yOf = v => H - padB - (H - padB - padT) * v / max;
    const pts = data.map((d, i) => [padL + i * stepX, yOf(d.value)]);
    const dPath = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    svg.appendChild(el('path', {
      d: `${dPath}L${pts[pts.length - 1][0]} ${H - padB}L${pts[0][0]} ${H - padB}Z`,
      fill: opt.fill || 'rgba(31,107,88,.10)', stroke: 'none',
    }));
    svg.appendChild(el('path', { d: dPath, fill: 'none',
                                 stroke: opt.color || '#1F6B58', 'stroke-width': 1.6 }));
    pts.forEach((p, i) => {
      const c = el('circle', { cx: p[0], cy: p[1], r: 2.4, fill: '#1F6B58' });
      c.appendChild(el('title', {}, `${data[i].label}：${data[i].value}`));
      svg.appendChild(c);
      if (i % Math.ceil(data.length / 6) === 0 || i === data.length - 1) {
        svg.appendChild(el('text', { x: p[0], y: H - 8, 'text-anchor': 'middle',
                                     'font-size': 9.5, fill: '#A5A29A' }, data[i].label));
      }
    });
    return svg;
  }

  /* 散点：时长 vs 体积 */
  function scatter(host, data) {
    const W = 420, H = 180, padB = 26, padT = 10, padL = 44;
    const svg = box(host, W, H);
    const maxX = Math.max(60, Math.min(300, ...data.map(d => d.x)));
    const sorted = data.map(d => d.y).sort((a, b) => a - b);
    const p95 = sorted.length ? sorted[Math.floor(sorted.length * 0.95)] : 100;
    const maxY = Math.max(100, p95 * 1.1);
    for (let i = 0; i <= 2; i++) {
      const y = padT + (H - padB - padT) * i / 2;
      svg.appendChild(el('line', { x1: padL, y1: y, x2: W, y2: y, stroke: '#F1EFE9' }));
      svg.appendChild(el('text', { x: padL - 6, y: y + 3, 'text-anchor': 'end',
                                   'font-size': 9.5, fill: '#B5B2A8' },
        Math.round(maxY * (2 - i) / 2) + 'M'));
    }
    data.forEach(d => {
      const x = padL + (W - padL - 4) * Math.min(1, d.x / maxX);
      const y = H - padB - (H - padB - padT) * Math.min(1, d.y / maxY);
      const c = el('circle', { cx: x, cy: y, r: 2.6, fill: '#B4643C', opacity: .45 });
      c.appendChild(el('title', {}, `${d.code || ''} ${d.x.toFixed(0)}分 / ${d.y.toFixed(0)}MB`));
      svg.appendChild(c);
    });
    svg.appendChild(el('text', { x: W, y: H - 8, 'text-anchor': 'end',
                                 'font-size': 9.5, fill: '#A5A29A' }, `时长 0–${maxX.toFixed(0)} 分`));
    return svg;
  }

  /* 完成度圆环 */
  function ring(pct, label, sub) {
    const size = 92, r = 36, c = 2 * Math.PI * r;
    const div = document.createElement('div');
    div.style.cssText = 'text-align:center;flex:1';
    const svg = el('svg', { viewBox: `0 0 ${size} ${size}`, width: size, height: size });
    svg.appendChild(el('circle', { cx: 46, cy: 46, r: r, fill: 'none', stroke: '#EFEDE6', 'stroke-width': 7 }));
    svg.appendChild(el('circle', {
      cx: 46, cy: 46, r: r, fill: 'none', stroke: '#1F6B58', 'stroke-width': 7,
      'stroke-dasharray': `${c * pct / 100} ${c}`, 'stroke-linecap': 'round',
      transform: 'rotate(-90 46 46)',
    }));
    svg.appendChild(el('text', { x: 46, y: 50, 'text-anchor': 'middle', 'font-size': 17,
                                 fill: '#1B1A17' }, pct + '%'));
    div.appendChild(svg);
    const l = document.createElement('div');
    l.style.cssText = 'font-size:11.5px;color:#4A4842;margin-top:2px';
    l.textContent = label;
    const s = document.createElement('div');
    s.style.cssText = 'font-size:10.5px;color:#A5A29A';
    s.textContent = sub;
    div.appendChild(l); div.appendChild(s);
    return div;
  }

  global.Chart = { barH, donut, hist, line, scatter, ring, fmt, PALETTE };
})(window);
