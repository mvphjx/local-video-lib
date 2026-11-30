/* 视界 · 前端逻辑（原生 JS，无构建） */
(() => {
  const $ = s => document.querySelector(s);
  const $$ = s => Array.from(document.querySelectorAll(s));
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const S = {
    view: 'cards', filters: {}, q: '', page: 1, size: 48, sort: 'mtime',
    order: 'desc', total: 0, items: [], loading: false,
    filtersData: { folders: [], dirs: [], actors: [], tags: [], years: [] },
    counts: {}, statsLoaded: false, scanTimer: null, enrichTimer: null, reloaded: false,
    subModels: [], subTimer: null, subRunning: false, subVideoId: 0, subProgress: 0,
    subMsg: '', subError: '', subFlash: null, openId: 0,
    codeQ: '', codeFilter: '', codePage: 1, codeSize: 50, codeItems: [], codeStats: {},
    actorQ: '', actorFilter: '', actorPage: 1, actorSize: 60, actorItems: [], actorTotal: 0,
  };

  const api = {
    async get(url) {
      const r = await fetch(url);
      if (!r.ok) throw new Error(r.status + ' ' + r.statusText);
      return r.json();
    },
    async post(url, body) {
      const r = await fetch(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || r.status);
      return j;
    },
  };

  /* ---------------------------------------------------------------- 格式化 */
  const fmtDur = s => {
    if (!s) return '—';
    s = Math.round(s);
    const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
    return h ? `${h}:${String(m).padStart(2, '0')}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  };
  const fmtDurLong = s => {
    if (!s) return '—';
    const m = Math.round(s / 60);
    return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分钟`;
  };
  const fmtSize = b => {
    if (!b) return '—';
    if (b >= 1073741824) return (b / 1073741824).toFixed(b >= 10737418240 ? 0 : 2) + ' GB';
    return (b / 1048576).toFixed(0) + ' MB';
  };
  const fmtDate = t => {
    if (!t) return '—';
    const d = new Date(t * 1000);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  };
  const toThousands = n => String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');

  /* ---------------------------------------------------------------- 更新记录渲染（轻量 Markdown） */
  function mdInline(s) {
    return esc(s)
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`]+)`/g, '<code>$1</code>');
  }

  function mdToHtml(text) {
    const lines = String(text || '').replace(/\r/g, '').split('\n');
    const out = [];
    let listType = '';
    const closeList = () => {
      if (listType) { out.push(`</${listType}>`); listType = ''; }
    };
    const cells = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());

    for (let i = 0; i < lines.length; i++) {
      const t = lines[i].trim();
      if (!t) { closeList(); continue; }
      if (/^---+$/.test(t)) { closeList(); out.push('<hr>'); continue; }

      const h = t.match(/^(#{1,4})\s+(.*)$/);
      if (h) {
        closeList();
        const lv = h[1].length;
        out.push(`<h${lv}>${mdInline(h[2])}</h${lv}>`);
        continue;
      }
      if (t.startsWith('> ')) {
        closeList();
        out.push(`<blockquote>${mdInline(t.slice(2))}</blockquote>`);
        continue;
      }

      // 表格：表头行 + |---|---| 分隔行 + 数据行
      if (t.startsWith('|') && i + 1 < lines.length &&
          /^\|[\s:\-|]+\|$/.test(lines[i + 1].trim())) {
        closeList();
        const head = cells(t);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim().startsWith('|')) {
          rows.push(cells(lines[i]));
          i++;
        }
        i--;
        out.push('<table class="doc-table"><thead><tr>' +
          head.map(c => `<th>${mdInline(c)}</th>`).join('') +
          '</tr></thead><tbody>' +
          rows.map(r => '<tr>' + r.map(c => `<td>${mdInline(c)}</td>`).join('') + '</tr>').join('') +
          '</tbody></table>');
        continue;
      }

      const ul = t.match(/^[-*]\s+(.*)$/);
      const ol = t.match(/^\d+\.\s+(.*)$/);
      if (ul || ol) {
        const want = ul ? 'ul' : 'ol';
        if (listType !== want) { closeList(); out.push(`<${want}>`); listType = want; }
        out.push(`<li>${mdInline((ul || ol)[1])}</li>`);
        continue;
      }

      closeList();
      out.push(`<p>${mdInline(t)}</p>`);
    }
    closeList();
    return out.join('');
  }

  async function renderUpdates() {
    const box = $('#doc-updates');
    box.innerHTML = '<p>加载中…</p>';
    try {
      const r = await api.get('/api/updates');
      box.innerHTML = mdToHtml(r.text || '暂无更新记录。');
    } catch (e) {
      box.innerHTML = `<p>读取更新记录失败：${esc(e.message)}</p>`;
    }
  }

  function toast(msg, ms = 2000) {
    const t = $('#toast');
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(t._t);
    t._t = setTimeout(() => { t.hidden = true; }, ms);
  }

  /* ---------------------------------------------------------------- 演员 */
  const fmtBody = a => {
    const parts = [];
    if (a.height) parts.push(`${a.height}cm`);
    const bw = [a.bust, a.waist, a.hip].filter(x => x);
    if (bw.length === 3) parts.push(`${a.bust}-${a.waist}-${a.hip}`);
    if (a.cup) parts.push(`${a.cup} 罩杯`);
    return parts.join(' · ');
  };

  /* 星标组件：1-5 整星，点击第 n 颗即打 n 分，点当前分再点则清除 */
  const starsHTML = (rating, prefix) => {
    let s = `<span class="stars" data-stars="${prefix}">`;
    for (let i = 1; i <= 5; i++) {
      s += `<button class="star${i <= rating ? ' on' : ''}" data-v="${i}" title="${i} 星">★</button>`;
    }
    return s + '</span>';
  };

  const bindStars = (host, onChange) => {
    host.querySelectorAll('.stars').forEach(grp => {
      grp.querySelectorAll('.star').forEach(b => {
        b.addEventListener('click', e => {
          e.stopPropagation();
          const prefix = grp.dataset.stars;
          const v = +b.dataset.v;
          const cur = +grp.dataset.cur || 0;
          onChange(prefix, v === cur ? 0 : v);
        });
      });
    });
  };

  function renderActors() {
    const grid = $('#actor-grid');
    grid.innerHTML = '<div class="empty">加载中…</div>';
    const p = new URLSearchParams();
    if (S.actorQ) p.set('q', S.actorQ);
    if (S.actorFilter === 'fav') p.set('fav', '1');
    else if (S.actorFilter === 'rated') p.set('rated', '1');
    p.set('page', S.actorPage); p.set('size', S.actorSize);
    api.get('/api/actors?' + p.toString()).then(d => {
      S.actorItems = d.items || [];
      S.actorTotal = d.total || 0;
      const total = d.total || 0;
      $('#actor-stats').innerHTML = `共 <b>${toThousands(total)}</b> 位演员`;
      if (!S.actorItems.length) {
        grid.innerHTML = `<div class="empty">${S.actorQ ? '没有匹配的演员' : S.actorFilter === 'fav' ? '还没有喜欢的演员' : S.actorFilter === 'rated' ? '还没有评分的演员' : '还没有演员数据，可在视频详情里编辑演员，或点右上「新增演员」'}</div>`;
        $('#actor-pager').innerHTML = '';
        return;
      }
      grid.innerHTML = S.actorItems.map(a => `
        <article class="actor-card" data-id="${a.id}">
          <div class="ac-avatar">
            ${a.avatar ? `<img loading="lazy" src="${esc(a.avatar)}" alt="">`
              : `<div class="ph">${esc(a.name.slice(0, 1))}</div>`}
            <button class="fav-btn${a.fav ? ' on' : ''}" data-fav="${a.id}" title="${a.fav ? '取消喜欢' : '喜欢'}">${a.fav ? '♥' : '♡'}</button>
          </div>
          <div class="ac-name">${esc(a.name)}</div>
          <div class="ac-stars">${starsHTML(a.rating || 0, 'a' + a.id).replace('data-stars=', 'data-cur="' + (a.rating || 0) + '" data-stars=')}</div>
          <div class="ac-body">${esc(fmtBody(a) || '—')}</div>
          <div class="ac-count">${a.n_videos} 部作品 · ${fmtSize(a.bytes)}</div>
        </article>`).join('');
      grid.querySelectorAll('.actor-card').forEach(c =>
        c.addEventListener('click', () => openActor(+c.dataset.id)));
      bindStars(grid, async (prefix, v) => {
        const aid = +prefix.slice(1);
        try {
          await api.post(`/api/actor/${aid}/rate`, { rating: v });
          const it = S.actorItems.find(x => x.id === aid);
          if (it) it.rating = v;
          renderActors();
        } catch (e) { toast('打分失败：' + e.message); }
      });
      grid.querySelectorAll('.fav-btn').forEach(b =>
        b.addEventListener('click', async e => {
          e.stopPropagation();
          const aid = +b.dataset.fav;
          const it = S.actorItems.find(x => x.id === aid);
          const next = !(it && it.fav);
          try {
            await api.post(`/api/actor/${aid}/rate`, { fav: next });
            if (it) it.fav = next;
            renderActors();
            loadFilters();
            toast(next ? '已喜欢' : '已取消喜欢');
          } catch (err) { toast('操作失败：' + err.message); }
        }));
      renderActorPager();
    }).catch(e => {
      grid.innerHTML = `<div class="empty">读取失败：${esc(e.message)}</div>`;
    });
  }

  function renderActorPager() {
    const pages = Math.max(1, Math.ceil(S.actorTotal / S.actorSize));
    const cur = Math.min(S.actorPage, pages);
    $('#actor-pager').innerHTML = `
      <button data-ap="${cur - 1}" ${cur <= 1 ? 'disabled' : ''}>‹</button>
      <span>第 ${cur} / ${pages} 页 · 共 ${toThousands(S.actorTotal)} 位</span>
      <button data-ap="${cur + 1}" ${cur >= pages ? 'disabled' : ''}>›</button>`;
    $('#actor-pager').querySelectorAll('button[data-ap]').forEach(b =>
      b.addEventListener('click', () => {
        const p = +b.dataset.ap;
        if (p >= 1 && p <= pages && p !== S.actorPage) { S.actorPage = p; renderActors(); }
      }));
  }

  /* 演员详情：编辑资料 + 上传照片 + 勾选关联视频 */
  async function openActor(aid) {
    let d;
    try { d = await api.get('/api/actor/' + aid); }
    catch (e) { return toast('读取失败：' + e.message); }
    if (d.error) return toast('演员不存在');

    const m = document.createElement('div');
    m.className = 'modal';
    m.innerHTML = `<div class="modal-box wide actor-modal">
      <h3>演员资料</h3>
      <div class="actor-rate-bar">
        ${starsHTML(d.rating || 0, 'a' + aid).replace('data-stars=', 'data-cur="' + (d.rating || 0) + '" data-stars=')}
        <button class="fav-btn${d.fav ? ' on' : ''}" id="am-fav">${d.fav ? '♥ 已喜欢' : '♡ 喜欢'}</button>
      </div>
      <div class="actor-head">
        <div class="ac-avatar lg" id="am-avatar">
          ${d.avatar ? `<img src="${esc(d.avatar)}" alt="">` : `<div class="ph">${esc(d.name.slice(0, 1))}</div>`}
          <label class="avatar-edit" for="am-file">换图</label>
          <input type="file" id="am-file" accept="image/*" hidden>
        </div>
        <div class="actor-fields">
          <label class="f-row"><span>姓名</span><input id="am-name" value="${esc(d.name)}"></label>
          <label class="f-row"><span>别名</span><input id="am-alias" value="${esc(d.alias || '')}" placeholder="多个别名用 / 分隔"></label>
          <label class="f-row"><span>片假名</span><input id="am-kana" value="${esc(d.kana || '')}"></label>
          <label class="f-row"><span>身高(cm)</span><input id="am-height" type="number" value="${d.height || ''}"></label>
          <div class="f-row triple">
            <label><span>胸围</span><input id="am-bust" type="number" value="${d.bust || ''}"></label>
            <label><span>腰围</span><input id="am-waist" type="number" value="${d.waist || ''}"></label>
            <label><span>臀围</span><input id="am-hip" type="number" value="${d.hip || ''}"></label>
          </div>
          <label class="f-row"><span>罩杯</span><input id="am-cup" value="${esc(d.cup || '')}" placeholder="如 E"></label>
        </div>
      </div>
      <label class="f-full" style="margin-top:10px"><span>简介 <i>身材/外貌特征简述</i></span>
        <textarea id="am-bio" rows="2" placeholder="例如：高挑御姐，冷白皮，长腿">${esc(d.bio || '')}</textarea></label>

      <div class="actor-videos">
        <div class="av-head">
          <h5>关联视频 <b>${d.videos.length}</b></h5>
          <button class="btn ghost sm" id="am-addv">+ 关联视频</button>
        </div>
        <div class="av-list" id="am-list">
          ${d.videos.map(v => `
            <div class="av-row" data-vid="${v.id}">
              <span class="t-code">${esc(v.code || '—')}</span>
              <span class="av-name">${esc(v.name)}</span>
              <span class="av-size">${fmtSize(v.size)}</span>
              <button class="mini-btn danger" data-rm="${v.id}">移除</button>
            </div>`).join('') || '<div class="sub">暂无关联视频</div>'}
        </div>
      </div>

      <div class="modal-actions" style="margin-top:14px">
        <div><button class="btn ghost sm danger" id="am-del">删除演员</button></div>
        <div style="display:flex;gap:8px">
          <button class="btn ghost" id="am-cancel">关闭</button>
          <button class="btn primary" id="am-save">保存</button>
        </div>
      </div>
    </div>`;
    document.body.appendChild(m);
    const close = () => m.remove();
    m.querySelector('#am-cancel').onclick = close;
    m.addEventListener('click', ev => { if (ev.target === m) close(); });

    // 评分 + 喜欢
    const rateBar = m.querySelector('.actor-rate-bar');
    rateBar.querySelectorAll('.star').forEach(b => {
      b.addEventListener('click', async () => {
        const v = +b.dataset.v;
        const cur = +rateBar.querySelector('.stars').dataset.cur || 0;
        const next = v === cur ? 0 : v;
        try {
          await api.post(`/api/actor/${aid}/rate`, { rating: next });
          openActor(aid);
        } catch (e) { toast('打分失败：' + e.message); }
      });
    });
    m.querySelector('#am-fav').addEventListener('click', async () => {
      try {
        await api.post(`/api/actor/${aid}/rate`, { fav: !d.fav });
        openActor(aid);
        loadFilters();
      } catch (e) { toast('操作失败：' + e.message); }
    });

    let avatarData = '';   // 用户新选的图片（base64 data URL）
    m.querySelector('#am-file').addEventListener('change', e => {
      const f = e.target.files[0];
      if (!f) return;
      if (f.size > 4 * 1024 * 1024) { toast('图片不能超过 4MB'); return; }
      const rd = new FileReader();
      rd.onload = () => {
        avatarData = rd.result;
        m.querySelector('#am-avatar img').src = avatarData;
        if (!m.querySelector('#am-avatar img')) {
          m.querySelector('#am-avatar').innerHTML =
            `<img src="${avatarData}" alt=""><label class="avatar-edit" for="am-file">换图</label>`;
        }
      };
      rd.readAsDataURL(f);
    });

    m.querySelector('#am-addv').onclick = () => videoPicker(ids => {
      if (!ids.length) return;
      api.post(`/api/actor/${aid}/videos`, { add: ids }).then(() => {
        toast(`已关联 ${ids.length} 个视频`);
        openActor(aid);
      }).catch(err => toast('关联失败：' + err.message));
    });

    m.querySelector('#am-list').addEventListener('click', async ev => {
      const b = ev.target.closest('button[data-rm]');
      if (!b) return;
      await api.post(`/api/actor/${aid}/videos`, { remove: [+b.dataset.rm] });
      openActor(aid);
    });

    const save = async () => {
      const body = {
        name: m.querySelector('#am-name').value.trim(),
        alias: m.querySelector('#am-alias').value.trim(),
        kana: m.querySelector('#am-kana').value.trim(),
        height: m.querySelector('#am-height').value,
        bust: m.querySelector('#am-bust').value,
        waist: m.querySelector('#am-waist').value,
        hip: m.querySelector('#am-hip').value,
        cup: m.querySelector('#am-cup').value.trim(),
        bio: m.querySelector('#am-bio').value.trim(),
      };
      if (avatarData) body.avatar = avatarData;
      try {
        const r = await api.post('/api/actor/' + aid, body);
        if (r.error) return toast(r.error);
        toast('已保存');
        close();
        renderActors();
        loadFilters();
      } catch (err) { toast('保存失败：' + err.message); }
    };
    m.querySelector('#am-save').onclick = save;

    const del = m.querySelector('#am-del');
    if (del) del.onclick = async () => {
      if (!confirm(`删除演员「${d.name}」？只会解除关联，不会删除视频文件。`)) return;
      try {
        await fetch('/api/actor/' + aid, { method: 'DELETE' });
        toast('已删除');
        close();
        renderActors();
        loadFilters();
      } catch (err) { toast('删除失败：' + err.message); }
    };
  }

  /* 视频选择器：搜索勾选视频，用于关联演员 */
  function videoPicker(onPick) {
    const m = document.createElement('div');
    m.className = 'modal';
    m.innerHTML = `<div class="modal-box">
      <h3>关联视频</h3>
      <input id="vp-q" placeholder="搜索番号 / 标题 / 路径…">
      <div class="vp-list" id="vp-list"><div class="sub">输入关键词搜索</div></div>
      <div class="modal-actions">
        <button class="btn ghost" id="vp-cancel">取消</button>
        <button class="btn primary" id="vp-ok">关联所选</button>
      </div></div>`;
    document.body.appendChild(m);
    const close = () => m.remove();
    m.querySelector('#vp-cancel').onclick = close;
    m.addEventListener('click', e => { if (e.target === m) close(); });
    const picked = new Set();
    let t;
    const search = () => {
      const q = m.querySelector('#vp-q').value.trim();
      m.querySelector('#vp-list').innerHTML = '<div class="sub">搜索中…</div>';
      api.get('/api/videos?' + new URLSearchParams({ q, size: 40 }).toString()).then(d => {
        const items = d.items || [];
        if (!items.length) {
          m.querySelector('#vp-list').innerHTML = '<div class="sub">没有匹配的视频</div>';
          return;
        }
        m.querySelector('#vp-list').innerHTML = items.map(v => `
          <label class="vp-row">
            <input type="checkbox" value="${v.id}" ${picked.has(v.id) ? 'checked' : ''}>
            <span class="t-code">${esc(v.code || '—')}</span>
            <span class="vp-name">${esc(v.title || v.name)}</span>
          </label>`).join('');
        m.querySelector('#vp-list').querySelectorAll('input').forEach(b =>
          b.addEventListener('change', () => b.checked ? picked.add(+b.value) : picked.delete(+b.value)));
      });
    };
    m.querySelector('#vp-q').addEventListener('input', () => { clearTimeout(t); t = setTimeout(search, 260); });
    m.querySelector('#vp-q').focus();
    m.querySelector('#vp-ok').onclick = () => { onPick(Array.from(picked)); close(); };
  }

  /* 新增演员 */
  function newActorModal() {
    const m = document.createElement('div');
    m.className = 'modal';
    m.innerHTML = `<div class="modal-box">
      <h3>新增演员</h3>
      <p>输入姓名后创建，进入详情页可再补充照片、三围等。</p>
      <input id="nm-name" placeholder="演员姓名">
      <div class="modal-actions">
        <button class="btn ghost" id="nm-cancel">取消</button>
        <button class="btn primary" id="nm-ok">创建</button>
      </div></div>`;
    document.body.appendChild(m);
    const close = () => m.remove();
    m.querySelector('#nm-cancel').onclick = close;
    m.addEventListener('click', e => { if (e.target === m) close(); });
    const input = m.querySelector('#nm-name'); input.focus();
    const submit = async () => {
      const name = input.value.trim();
      if (!name) return toast('请输入姓名');
      try {
        const r = await api.post('/api/actors', { name });
        if (r.error) return toast(r.error);
        toast('已创建');
        close();
        renderActors();
        loadFilters();
        openActor(r.entry.id);
      } catch (err) { toast('创建失败：' + err.message); }
    };
    m.querySelector('#nm-ok').onclick = submit;
    input.addEventListener('keydown', e => { if (e.key === 'Enter') submit(); });
  }

  /* ---------------------------------------------------------------- 侧栏 */
  function renderRail() {
    const f = S.filtersData;
    const n = (sel) => $(sel).textContent = toThousands(S.counts[sel.replace('#n-', '').replace('-', '')] ?? 0);
    $('#n-all').textContent = toThousands(S.counts.total || 0);
    $('#n-code').textContent = toThousands(S.counts.with_code || 0);
    $('#n-nocode').textContent = toThousands((S.counts.total || 0) - (S.counts.with_code || 0));
    $('#n-nothumb').textContent = toThousands((S.counts.total || 0) - (S.counts.with_thumb || 0));
    $('#n-series').textContent = toThousands(S.counts.series || 0);
    $('#n-sub').textContent = toThousands(S.counts.sub || 0);
    $('#n-sub-ai').textContent = toThousands(S.counts.sub_ai || 0);
    const runN = S.counts.sub_running || 0;
    $('#n-sub-run').textContent = runN;
    $('#qi-sub-run').hidden = !runN;
    $('#n-cached').textContent = toThousands(S.counts.cached_codes || 0);
    $('#n-fav').textContent = toThousands((S.counts.fav_codes || 0) + (S.counts.fav_actors || 0));

    $('#folder-list').innerHTML = f.folders.map(x => `
      <button class="rail-item" data-folder="${x.id}">
        <i></i><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(x.label)}</span>
        <b>${x.n}</b>
      </button>`).join('') || '<div style="padding:4px 9px;font-size:12px;color:#8D8A81">尚未添加目录</div>';

    const maxDir = Math.max(1, ...f.dirs.map(d => d.bytes));
    $('#dir-list').innerHTML = f.dirs.slice(0, 7).map(d => `
      <button class="rail-item" data-dir="${esc(d.name)}">
        <i></i><span>${esc(d.name)}</span><b>${d.n}</b>
      </button>`).join('');

    $('#actor-list').innerHTML = (f.actors || []).slice(0, 8).map(a => `
      <button class="rail-item" data-actor="${esc(a.name)}"><i></i><span>${esc(a.name)}</span><b>${a.n}</b></button>`
    ).join('') || '<div style="padding:4px 9px;font-size:12px;color:#8D8A81">暂无演员数据</div>';

    $$('.rail-item').forEach(b => {
      const active =
        (b.dataset.dir && S.filters.dir === b.dataset.dir) ||
        (b.dataset.actor && S.filters.actor === b.dataset.actor) ||
        (b.dataset.folder && String(S.filters.folder) === b.dataset.folder) ||
        (b.dataset.quick && currentQuick() === b.dataset.quick);
      b.classList.toggle('active', !!active);
    });
  }

  function currentQuick() {
    const f = S.filters;
    if (S.view === 'codes' && S.codeFilter === 'fav') return 'fav';
    if (!f.code && !f.thumb && !f.series && !f.sub && !f.sub_ai && !f.sub_state && !f.dir && !f.actor && !f.folder && !f.cached && !S.q) return 'all';
    if (f.code === '1') return 'code';
    if (f.code === '0') return 'nocode';
    if (f.thumb === '0') return 'nothumb';
    if (f.series === '1') return 'series';
    if (f.sub === '1') return 'sub';
    if (f.sub_ai === '1') return 'sub_ai';
    if (f.sub_state === 'running') return 'sub_run';
    if (f.cached === '1') return 'cached';
    return '';
  }

  /* ---------------------------------------------------------------- 数据 */
  function query() {
    const p = new URLSearchParams();
    if (S.q) p.set('q', S.q);
    for (const [k, v] of Object.entries(S.filters)) if (v !== '' && v != null) p.set(k, v);
    p.set('sort', S.sort); p.set('order', S.order);
    p.set('page', S.page); p.set('size', S.size);
    return p.toString();
  }

  async function loadFilters() {
    const d = await api.get('/api/filters');
    S.filtersData = d;
    S.counts = d.counts || {};
    renderRail();
  }

  async function loadVideos(reset) {
    if (S.loading) return;
    S.loading = true;
    if (reset) { S.page = 1; S.items = []; }
    try {
      const d = await api.get('/api/videos?' + query());
      S.total = d.total;
      S.items = reset ? d.items : S.items.concat(d.items);
      S.page = d.page;
      if (S.view === 'cards') renderCards(); else if (S.view === 'table') renderTable();
      renderFilterBar();
    } catch (e) {
      toast('读取失败：' + e.message, 3000);
    } finally {
      S.loading = false;
    }
  }

  /* ---------------------------------------------------------------- 卡片 */
  function cardHtml(v) {
    const act = v.actors.slice(0, 2).join(' / ');
    return `
      <article class="card" data-id="${v.id}">
        <div class="thumb">
          ${v.thumb ? `<img loading="lazy" src="/api/thumb/${v.id}" alt="">` :
            `<div class="ph">${esc(v.code || '无缩略图')}</div>`}
          <span class="badge res">${esc(v.res)}</span>
          <span class="badge dur">${fmtDur(v.duration)}</span>
          ${v.part > 1 ? `<span class="badge part">P${v.part}</span>` : ''}
          ${v.sub ? '<span class="badge sub">字幕</span>' : ''}
          ${v.sub_state === 'running'
            ? '<span class="badge aizh run">生成中</span>'
            : v.sub_ai ? '<span class="badge aizh">已生成</span>' : ''}
        </div>
        <div class="card-body">
          <div class="card-code">${esc(v.code || '未识别番号')}</div>
          <div class="card-title">${esc(v.title)}</div>
          <div class="card-meta">
            <span class="act">${esc(act || v.dir || fmtDate(v.mtime))}</span>
            <span>${fmtSize(v.size)}</span>
          </div>
        </div>
      </article>`;
  }

  function renderCards() {
    const g = $('#grid');
    if (!S.items.length) {
      g.innerHTML = '<div class="empty">没有符合条件的影片</div>';
      $('#more').hidden = true;
      return;
    }
    g.innerHTML = S.items.map(cardHtml).join('');
    $('#more').hidden = S.items.length >= S.total;
    $('#btn-more').textContent = `加载更多（${S.items.length}/${S.total}）`;
    g.querySelectorAll('.card').forEach(c => c.addEventListener('click', () => openDrawer(+c.dataset.id)));
  }

  /* ---------------------------------------------------------------- 表格 */
  const subCell = v => v.sub_state === 'running'
    ? '<span class="st run">生成中</span>'
    : v.sub_ai ? '<span class="st done">已生成</span>'
      : '<span class="st none">未生成</span>';

  function renderTable() {
    const tb = $('#tbody');
    tb.innerHTML = S.items.map(v => `
      <tr data-id="${v.id}">
        <td class="c-thumb">${v.thumb ? `<img class="mini" loading="lazy" src="/api/thumb/${v.id}">` : '<div class="mini"></div>'}</td>
        <td class="t-code">${esc(v.code || '—')}</td>
        <td class="c-title">${esc(v.title)}${v.part > 1 ? ` <span class="tag-s">P${v.part}</span>` : ''}</td>
        <td class="t-muted">${esc(v.actors.join(' / ') || '—')}</td>
        <td>${subCell(v)}</td>
        <td class="t-num">${fmtDur(v.duration)}</td>
        <td class="t-muted">${v.res}</td>
        <td class="t-num">${fmtSize(v.size)}</td>
        <td class="t-muted">${fmtDate(v.mtime)}</td>
        <td class="t-muted">${esc(v.dir || '—')}</td>
      </tr>`).join('');
    tb.querySelectorAll('tr').forEach(tr => tr.addEventListener('click', () => openDrawer(+tr.dataset.id)));
    renderPager();
  }

  function renderPager() {
    const pages = Math.max(1, Math.ceil(S.total / S.size));
    const cur = S.page;
    const out = [];
    out.push(`<button data-p="${cur - 1}" ${cur <= 1 ? 'disabled' : ''}>‹</button>`);
    const nums = new Set([1, pages, cur, cur - 1, cur + 1, cur - 2, cur + 2]);
    let last = 0;
    Array.from(nums).filter(n => n >= 1 && n <= pages).sort((a, b) => a - b).forEach(n => {
      if (n - last > 1) out.push('<span>…</span>');
      out.push(`<button data-p="${n}" class="${n === cur ? 'active' : ''}">${n}</button>`);
      last = n;
    });
    out.push(`<button data-p="${cur + 1}" ${cur >= pages ? 'disabled' : ''}>›</button>`);
    out.push(`<span>共 ${toThousands(S.total)} 部</span>`);
    $('#pager').innerHTML = out.join('');
    $('#pager').querySelectorAll('button[data-p]').forEach(b => b.addEventListener('click', () => {
      const p = +b.dataset.p;
      if (p >= 1 && p <= pages && p !== S.page) { S.page = p; loadVideos(false); }
    }));
  }

  /* ---------------------------------------------------------------- 筛选条 */
  function renderFilterBar() {
    const bar = $('#filters');
    const chips = [];
    const add = (label, val, key) => chips.push(
      `<span class="chip">${label} <b>${esc(val)}</b><button data-k="${key}">×</button></span>`);
    if (S.q) add('搜索', S.q, 'q');
    if (S.filters.code === '1') add('状态', '有番号', 'code');
    if (S.filters.code === '0') add('状态', '无番号', 'code');
    if (S.filters.thumb === '0') add('状态', '缺缩略图', 'thumb');
    if (S.filters.sub === '1') add('状态', '含字幕', 'sub');
    if (S.filters.sub_ai === '1') add('状态', '中文字幕', 'sub_ai');
    if (S.filters.sub_state === 'running') add('状态', '字幕生成中', 'sub_state');
    if (S.filters.cached === '1') add('状态', '已缓存资料', 'cached');
    if (S.filters.series === '1') add('状态', '多版本', 'series');
    if (S.filters.dir) add('分类', S.filters.dir, 'dir');
    if (S.filters.actor) add('演员', S.filters.actor, 'actor');
    if (S.filters.folder) {
      const f = S.filtersData.folders.find(x => String(x.id) === String(S.filters.folder));
      add('资料源', f ? f.label : S.filters.folder, 'folder');
    }
    bar.hidden = !chips.length;
    bar.innerHTML = chips.join('') +
      (chips.length ? '<span class="count"></span>' : '') ;
    const c = bar.querySelector('.count');
    if (c) c.textContent = `筛选出 ${toThousands(S.total)} 部`;
    bar.querySelectorAll('button[data-k]').forEach(b => b.addEventListener('click', () => {
      const k = b.dataset.k;
      if (k === 'q') { S.q = ''; $('#q').value = ''; } else delete S.filters[k];
      loadVideos(true); loadFilters();
    }));
  }

  /* ---------------------------------------------------------------- 统计 */
  async function renderStats() {
    const host = $('#view-stats');
    host.innerHTML = '<div class="empty">统计中…</div>';
    const d = await api.get('/api/stats');
    S.counts = {
      total: d.files, with_code: d.with_code, with_thumb: d.with_thumb,
      series: d.dups, sub: 0, sub_ai: d.with_sub_ai || 0,
    };
    const gb = b => (b / 1073741824);
    const kpi = (k, v, unit, s) => `<div class="kpi"><div class="k">${k}</div>
      <div class="v">${v}<small>${unit || ''}</small></div><div class="s">${s || ''}</div></div>`;

    host.innerHTML = `
      <div class="kpis">
        ${kpi('影片总数', toThousands(d.files), '部', `${toThousands(d.actors)} 位演员`)}
        ${kpi('总容量', gb(d.bytes).toFixed(1), 'GB', `平均 ${fmtSize(d.bytes / Math.max(1, d.files))}`)}
        ${kpi('总时长', (d.seconds / 3600).toFixed(1), '小时', `平均 ${Math.round(d.seconds / 60 / Math.max(1, d.files))} 分钟`)}
        ${kpi('有番号', d.files ? Math.round(d.with_code / d.files * 100) : 0, '%', `${toThousands(d.with_code)} 部已识别`)}
        ${kpi('同番号多份', gb(d.dup_wasted).toFixed(1), 'GB', `${toThousands(d.dups)} 个番号含分段/多版本`)}
        ${kpi('平均码率', Math.round(d.avg_bitrate / 1000), 'Mbps', `${d.broken} 个文件无法解析`)}
      </div>
      <div class="charts">
        <div class="panel"><h3>容量分布</h3><div class="sub">按分类，点击可筛选</div><div id="c-dir"></div></div>
        <div class="panel"><h3>分辨率</h3><div class="sub">按短边判定</div><div id="c-res"></div></div>
        <div class="panel"><h3>演员 Top 20</h3><div class="sub">作品数量</div><div id="c-actor"></div></div>
        <div class="panel"><h3>厂牌 / 番号前缀</h3><div class="sub">作品数量</div><div id="c-prefix"></div></div>
        <div class="panel"><h3>时长分布</h3><div class="sub">识别短片与长片结构</div><div id="c-hist"></div></div>
        <div class="panel"><h3>体积 × 时长</h3><div class="sub">偏离主群的即码率异常</div><div id="c-scatter"></div></div>
        <div class="panel wide"><h3>入库趋势</h3><div class="sub">按文件修改月份</div><div id="c-trend"></div></div>
        <div class="panel"><h3>数据完整度</h3><div class="sub">番号 / 缩略图 / 演员</div>
          <div class="ring-wrap" id="c-rings"></div></div>
        <div class="panel"><h3>标签分布</h3><div class="sub">来自文件名与目录</div><div id="c-tags"></div></div>
      </div>`;

    const pick = (key) => (d2) => {
      S.filters = { [key]: d2.label };
      setView('cards');
      loadVideos(true); loadFilters();
    };

    const draw = (sel, fn, len, msg) => {
      if (!len) { $(sel).innerHTML = `<div class="chart-empty">${msg || '暂无数据'}</div>`; return; }
      fn();
    };
    draw('#c-dir', () => Chart.barH($('#c-dir'), d.by_dir.map(x => ({ label: x.name, value: x.bytes })),
      { fmtVal: x => Chart.fmt.gb(x.value), onClick: pick('dir') }), d.by_dir.length);
    draw('#c-res', () => Chart.donut($('#c-res'), d.by_res.map(x => ({ label: x.name, value: x.n }))),
      d.by_res.length);
    draw('#c-actor', () => Chart.barH($('#c-actor'), d.by_actor.map(x => ({ label: x.name, value: x.n })),
      { limit: 10, onClick: pick('actor') }), d.by_actor.length, '尚未补充演员 · 点右上角「自动补全」');
    draw('#c-prefix', () => Chart.barH($('#c-prefix'), d.by_prefix.map(x => ({ label: x.name, value: x.n })),
      { limit: 10 }), d.by_prefix.length);
    draw('#c-hist', () => Chart.hist($('#c-hist'), d.hist.map(x => ({ label: x.name, value: x.n }))),
      d.files);
    draw('#c-scatter', () => Chart.scatter($('#c-scatter'), d.scatter.map(x => ({ x: x.m, y: x.mb, code: x.code }))),
      d.scatter.length);
    draw('#c-trend', () => Chart.line($('#c-trend'), d.by_month.map(x => ({ label: x.name.slice(2), value: x.n }))),
      d.by_month.length);

    const pct = (a, b) => b ? Math.round(a / b * 100) : 0;
    const rings = $('#c-rings');
    rings.appendChild(Chart.ring(pct(d.with_code, d.files), '有番号', `${d.with_code}/${d.files}`));
    rings.appendChild(Chart.ring(pct(d.with_thumb, d.files), '有缩略图', `${d.with_thumb}/${d.files}`));
    rings.appendChild(Chart.ring(pct(d.with_actor, d.files), '有演员', `${d.with_actor}/${d.files}`));
    rings.appendChild(Chart.ring(pct(d.with_sub_ai, d.files), '中文字幕', `${d.with_sub_ai}/${d.files}`));
    rings.appendChild(Chart.ring(pct(d.codes_cached || 0, d.codes_total || 0), '番号缓存',
      `${d.codes_cached || 0}/${d.codes_total || 0}`));

    $('#c-tags').innerHTML = d.by_tags.length
      ? `<div class="d-tags" style="margin:0">${d.by_tags.map(t =>
          `<span class="tag">${esc(t.name)} <b style="color:#1F6B58;font-weight:500">${t.n}</b></span>`).join('')}</div>`
      : '<div class="sub">暂无标签</div>';
  }

  /* ---------------------------------------------------------------- 字幕 */
  function subBlockHTML(d) {
    const run = S.subRunning && S.subVideoId === d.id;
    if (run) {
      return `<div class="d-section sub">
        <h5>中文字幕 · 生成中</h5>
        <div class="sub-bar"><i id="sub-fill" style="width:${S.subProgress}%"></i></div>
        <div class="sub-msg"><span id="sub-text">${esc(S.subMsg || '准备中…')}</span>
          <b id="sub-pct">${Math.round(S.subProgress)}%</b></div>
        <div class="d-actions" style="margin-top:10px">
          <button class="btn ghost sm" id="d-sub-cancel">取消</button>
        </div>
      </div>`;
    }
    const s = d.subtitle;
    if (s && s.exists) {
      return `<div class="d-section sub">
        <h5>中文字幕 · 已生成</h5>
        <div class="sub-meta">
          <span>${s.n_cues} 条</span><span>${esc(s.model)}</span>
          <span>${esc((s.src_lang || '').toUpperCase())} → 中文</span>
          <span>${esc((s.created_at || '').slice(5, 16))}</span>
        </div>
        <div class="d-actions">
          <button class="btn primary sm" id="d-sub-view">预览字幕</button>
          <a class="btn ghost sm" href="/api/subtitle/${d.id}/srt" download>下载 SRT</a>
          <button class="btn ghost sm" id="d-sub-side">${s.sidecar ? '已放到视频目录' : '放到视频目录'}</button>
          <button class="btn ghost sm" id="d-sub-again">重新生成</button>
        </div>
        <div class="sub-cues" id="d-sub-cues" hidden></div>
      </div>`;
    }
    const opts = S.subModels.map(m =>
      `<option value="${m.key}"${m.default ? ' selected' : ''}>${esc(m.label)} · ${esc(m.note)}${m.installed ? '' : `（需下载 ${esc(m.size_hint || '')}）`}</option>`).join('');
    return `<div class="d-section sub">
      <h5>中文字幕</h5>
      <div class="sub-meta"><span>语音识别 + 本地翻译，全程离线</span></div>
      <div class="sub-form">
        <select id="d-sub-model">${opts || '<option value="turbo">large-v3-turbo</option>'}</select>
        <select id="d-sub-lang" style="max-width:112px">
          <option value="auto">语种：自动</option>
          <option value="ja">日语</option>
          <option value="en">英语</option>
          <option value="zh">中文</option>
        </select>
      </div>
      <div class="sub-form">
        <label class="chk"><input type="checkbox" id="d-sub-bi" checked> 中日双语</label>
      </div>
      <div class="d-actions">
        <button class="btn primary sm" id="d-sub-go">生成中文字幕</button>
      </div>
      <div class="sub-note">未下载的模型会在首次使用时自动拉取（turbo 约 1.6GB）。1 小时视频识别约 8 分钟；音频是人声少的纯音乐时会自动跳过。</div>
    </div>`;
  }

  function bindSub(d) {
    const go = $('#d-sub-go');
    if (go) go.onclick = () => startSubtitle(d);
    const cancel = $('#d-sub-cancel');
    if (cancel) cancel.onclick = () => api.post('/api/subtitle/cancel', {});
    const again = $('#d-sub-again');
    if (again) again.onclick = () => startSubtitle(d);
    const view = $('#d-sub-view');
    if (view) view.onclick = () => toggleCues(d);
    const side = $('#d-sub-side');
    if (side) side.onclick = async () => {
      try {
        const r = await api.post(`/api/subtitle/${d.id}/sidecar`, {});
        toast('已放到视频目录：' + r.path.split(/[\\/]/).pop(), 3200);
        openDrawer(d.id);
      } catch (e) { toast('失败：' + e.message); }
    };
  }

  async function toggleCues(d) {
    const host = $('#d-sub-cues');
    if (!host) return;
    if (!host.hidden) { host.hidden = true; return; }
    host.hidden = false;
    host.innerHTML = '<div class="sub-loading">读取…</div>';
    const sub = await api.get('/api/subtitle/' + d.id);
    const cues = (sub && sub.cues) || [];
    host.innerHTML = cues.slice(0, 400).map(c => `
      <div class="cue"><span class="cue-t">${fmtCue(c.s)}</span>
        <span class="cue-x"><i>${esc(c.src)}</i>${c.dst ? `<b>${esc(c.dst)}</b>` : ''}</span></div>`).join('')
      || '<div class="sub-loading">没有字幕内容</div>';
  }

  const fmtCue = s => {
    const m = Math.floor(s / 60), sec = Math.floor(s % 60);
    return `${m}:${String(sec).padStart(2, '0')}`;
  };

  /* ---------------------------------------------------------- 生成状态 */
  function renderSubTask(s) {
    const pill = $('#sub-task');
    if (!pill) return;
    if (s && s.running) {
      clearTimeout(S.subFlash);
      pill.hidden = false;
      pill.className = 'task-pill';
      pill.innerHTML = `字幕生成中 <b>${Math.round(s.progress || 0)}%</b>`;
      pill.title = [s.name, s.message].filter(Boolean).join(' · ');
      pill.onclick = () => { if (S.subVideoId) openDrawer(S.subVideoId); };
      return;
    }
    pill.hidden = true;
    pill.className = 'task-pill';
  }

  function flashSubTask(text) {
    const pill = $('#sub-task');
    if (!pill) return;
    clearTimeout(S.subFlash);
    pill.hidden = false;
    pill.className = 'task-pill done';
    pill.innerHTML = text;
    pill.onclick = () => { if (S.subVideoId) openDrawer(S.subVideoId); };
    S.subFlash = setTimeout(() => { pill.hidden = true; pill.className = 'task-pill'; }, 7000);
  }

  /* 就地更新列表里的字幕状态，不打断当前滚动位置 */
  function applySubState(id, state) {
    const it = S.items.find(x => x.id === id);
    if (it) {
      it.sub_state = state;
      if (state === 'done') it.sub_ai = true;
      if (S.view === 'cards') renderCards();
      else if (S.view === 'table') renderTable();
    }
    loadFilters();
  }

  async function startSubtitle(d) {
    const model = ($('#d-sub-model') || {}).value || 'medium';
    const bilingual = $('#d-sub-bi') ? $('#d-sub-bi').checked : true;
    const lang = ($('#d-sub-lang') || {}).value || 'auto';
    try {
      await api.post('/api/subtitle', { video_id: d.id, model, bilingual, lang });
      S.subRunning = true; S.subVideoId = d.id; S.subProgress = 0; S.subMsg = '准备中…';
      applySubState(d.id, 'running');
      renderSubTask({ running: true, progress: 0, name: d.name || d.title });
      await openDrawer(d.id);
      pollSubtitle(d.id);
    } catch (e) { toast('启动失败：' + e.message, 3500); }
  }

  async function pollSubtitle(vid) {
    clearTimeout(S.subTimer);
    let s;
    try { s = await api.get('/api/subtitle/status'); }
    catch (e) { S.subTimer = setTimeout(() => pollSubtitle(vid), 1500); return; }
    S.subRunning = s.running; S.subProgress = s.progress || 0; S.subMsg = s.message || '';
    if (s.video_id) S.subVideoId = s.video_id;
    renderSubTask(s);
    const fill = $('#sub-fill');
    if (fill) {
      fill.style.width = S.subProgress + '%';
      $('#sub-pct').textContent = Math.round(S.subProgress) + '%';
      $('#sub-text').textContent = s.message || '处理中…';
    }
    if (s.running) {
      if (S.openId === vid && !$('#sub-fill')) await openDrawer(vid);
      S.subTimer = setTimeout(() => pollSubtitle(vid), 900);
      return;
    }
    if (s.phase === 'done' && s.result) {
      const r = s.result;
      applySubState(vid, 'done');
      flashSubTask(`字幕已生成 · ${r.cues} 条`);
      toast(`字幕完成：${r.cues} 条${r.translate_ok ? '' : '（部分句子翻译失败）'}`, 3600);
    } else if (s.phase === 'error') {
      applySubState(vid, (S.items.find(x => x.id === vid) || {}).sub_ai ? 'done' : '');
      toast('生成失败：' + (s.error || '未知错误'), 5000);
    } else if (s.phase === 'canceled') {
      applySubState(vid, (S.items.find(x => x.id === vid) || {}).sub_ai ? 'done' : '');
      toast('已取消');
    }
    if ($('#drawer') && !$('#drawer').hidden) await openDrawer(vid);
  }

  /* ---------------------------------------------------------------- 详情 */
  async function openDrawer(id) {
    S.openId = id;
    const d = await api.get('/api/video/' + id);
    if (d.error) return toast('读取失败');
    const dr = $('#drawer');
    dr.innerHTML = `
      <div class="d-hero">
        ${d.thumb ? `<img src="/api/thumb/${d.id}" alt="">` : `<div class="ph" style="position:absolute;inset:0;display:grid;place-items:center;color:#B3AFA4">${esc(d.code || '无缩略图')}</div>`}
        <button class="d-close" id="d-close">×</button>
      </div>
      <div class="d-body">
        <div class="d-code">${esc(d.code || '未识别番号')}${d.version ? ' · ' + esc(d.version) : ''}</div>
        <div class="d-title">${esc(d.meta_title || d.title)}</div>
        <div class="d-actors" id="d-actors">
          ${d.actors.length ? d.actors.map((a, i) =>
            `<span class="actor-pill" data-aid="${d.actor_ids[i] || ''}">${esc(a)}</span>`).join('')
            : '<span style="font-size:12px;color:#A5A29A">暂无演员信息</span>'}
          <button class="actor-pill" style="background:#F6EAE2;color:#8B4A28" id="d-edit-actor">+ 编辑</button>
        </div>
        <div class="d-tags">${d.tags.map(t => `<span class="tag">${esc(t)}</span>`).join('')}
          ${d.sub ? '<span class="tag">内嵌字幕</span>' : ''}</div>

        <div class="d-actions">
          <button class="btn primary" id="d-play">播放</button>
          <button class="btn ghost" id="d-reveal">定位文件</button>
          <button class="btn ghost" id="d-enrich">补全信息</button>
        </div>

        ${codeBlockHTML(d)}

        ${subBlockHTML(d)}

        <dl class="dl">
          <dt>时长</dt><dd>${fmtDurLong(d.duration)}</dd>
          <dt>分辨率</dt><dd>${d.width}×${d.height} · ${d.res}${d.fps ? ' · ' + d.fps.toFixed(2) + ' fps' : ''}</dd>
          <dt>编码</dt><dd>${esc(d.vcodec || '—')}${d.acodec ? ' / ' + esc(d.acodec) : ''}</dd>
          <dt>码率</dt><dd>${d.bitrate ? Math.round(d.bitrate / 1000) + ' Mbps' : '—'}</dd>
          <dt>大小</dt><dd>${fmtSize(d.size)}</dd>
          <dt>厂牌</dt><dd>${esc(d.studio || '—')}</dd>
          <dt>分类</dt><dd>${esc(d.dir || '—')}</dd>
          <dt>修改时间</dt><dd>${fmtDate(d.mtime)}</dd>
          <dt>路径</dt><dd style="font-size:11.5px;color:#78756C">${esc(d.path)}</dd>
        </dl>

        ${d.siblings.length ? `
        <div class="d-section">
          <h5>同系列 · 共 ${d.siblings.length + 1} 个文件</h5>
          ${d.siblings.map(s => `
            <div class="sib" data-id="${s.id}">
              <span class="t-code">P${s.part_no}</span>
              <span class="sib-name">${esc(s.name)}</span>
              <span class="sib-size">${fmtSize(s.size)}</span>
            </div>`).join('')}
        </div>` : ''}
      </div>`;
    dr.hidden = false;
    $('#mask').hidden = false;
    $('#d-close').onclick = closeDrawer;
    $('#d-play').onclick = () => api.post('/api/open', { id: d.id, mode: 'play' });
    $('#d-reveal').onclick = () => api.post('/api/open', { id: d.id, mode: 'reveal' });
    $('#d-enrich').onclick = () => startEnrich([d.id]);
    $('#d-edit-actor').onclick = () => editActors(d);
    dr.querySelectorAll('.actor-pill[data-aid]').forEach(p => {
      if (!p.dataset.aid) return;
      p.style.cursor = 'pointer';
      p.title = '查看演员资料';
      p.addEventListener('click', () => openActor(+p.dataset.aid));
    });
    const ce = $('#d-code-edit');
    if (ce) ce.onclick = () => openCodeModal(d.code, () => openDrawer(d.id));
    const rateRow = document.querySelector('#drawer .d-rate-row');
    if (rateRow && d.code) {
      rateRow.querySelectorAll('.star').forEach(b => {
        b.addEventListener('click', async () => {
          const v = +b.dataset.v;
          const cur = +rateRow.querySelector('.stars').dataset.cur || 0;
          const next = v === cur ? 0 : v;
          try {
            await api.post('/api/code/' + encodeURIComponent(d.code) + '/rate', { rating: next });
            openDrawer(d.id);
          } catch (e) { toast('打分失败：' + e.message); }
        });
      });
      const favBtn = $('#d-code-fav');
      if (favBtn) favBtn.onclick = async () => {
        const c = d.code_cache;
        try {
          await api.post('/api/code/' + encodeURIComponent(d.code) + '/rate', { fav: !(c && c.fav) });
          openDrawer(d.id);
          loadFilters();
        } catch (e) { toast('操作失败：' + e.message); }
      };
    }
    const ca = $('#d-code-apply');
    if (ca) ca.onclick = async () => {
      try {
        const r = await api.post('/api/code/' + encodeURIComponent(d.code) + '/apply', {});
        toast(`已同步到 ${r.applied} 个文件`, 2600);
        openDrawer(d.id);
      } catch (e) { toast('同步失败：' + e.message); }
    };
    bindSub(d);
    dr.querySelectorAll('.sib').forEach(s => s.addEventListener('click', () => openDrawer(+s.dataset.id)));
  }

  function editActors(d) {
    const host = $('#d-actors');
    host.innerHTML = `<div class="edit-row" style="width:100%">
        <input id="act-input" value="${esc(d.actors.join('/'))}" placeholder="用 / 分隔多位演员，或从下方已有演员中点选">
        <button class="btn primary" id="act-save">保存</button></div>
        <div class="act-suggest" id="act-suggest"></div>`;
    $('#act-input').focus();
    const save = async () => {
      const val = $('#act-input').value.trim();
      await api.post('/api/video/' + d.id, { actors: val });
      toast('已保存');
      await openDrawer(d.id);
      loadVideos(true); loadFilters();
    };
    $('#act-save').onclick = save;
    $('#act-input').onkeydown = e => { if (e.key === 'Enter') save(); };

    // 已有演员搜索建议（点选追加到输入框）
    let t;
    $('#act-input').addEventListener('input', () => {
      clearTimeout(t);
      t = setTimeout(() => {
        const q = $('#act-input').value.trim();
        api.get('/api/actor/search?' + new URLSearchParams({ q }).toString()).then(r => {
          const sg = $('#act-suggest');
          if (!sg) return;
          const items = (r.items || []).filter(a => !d.actors.includes(a.name));
          sg.innerHTML = items.slice(0, 8).map(a =>
            `<button class="sug" data-name="${esc(a.name)}">${esc(a.name)} <i>${a.n} 部</i></button>`).join('');
          sg.querySelectorAll('.sug').forEach(b => b.addEventListener('click', () => {
            const cur = $('#act-input').value.trim();
            const parts = cur ? cur.split('/').map(x => x.trim()).filter(Boolean) : [];
            if (!parts.includes(b.dataset.name)) parts.push(b.dataset.name);
            $('#act-input').value = parts.join('/');
            sg.innerHTML = '';
          }));
        });
      }, 260);
    });
  }

  function closeDrawer() {
    S.openId = 0;
    $('#drawer').hidden = true;
    $('#mask').hidden = true;
    $('#drawer').innerHTML = '';
  }

  /* ---------------------------------------------------------------- 番号缓存 */
  const srcName = s => (s || '').replace(/^javcode:/, '').replace(/^csv-studio$/, '核对表') || '—';

  function srcChip(e) {
    if (e.manual) return '<span class="src manual">人工</span>';
    if (e.status === 'miss') return '<span class="src miss">未命中</span>';
    if (e.status === 'partial') return '<span class="src miss">仅厂牌</span>';
    return `<span class="src auto">${esc(srcName(e.source))}</span>`;
  }

  async function renderCodes() {
    const tb = $('#code-body');
    tb.innerHTML = '<tr><td colspan="9" class="t-lazy">读取中…</td></tr>';
    const p = new URLSearchParams();
    if (S.codeQ) p.set('q', S.codeQ);
    if (S.codeFilter === 'manual') p.set('manual', '1');
    else if (S.codeFilter === 'fav') p.set('fav', '1');
    else if (S.codeFilter === 'rated') p.set('rated', '1');
    else if (S.codeFilter) p.set('status', S.codeFilter);
    p.set('page', S.codePage); p.set('size', S.codeSize);
    let d;
    try { d = await api.get('/api/codes?' + p.toString()); }
    catch (e) {
      tb.innerHTML = `<tr><td colspan="9" class="t-lazy">读取失败：${esc(e.message)}</td></tr>`;
      return;
    }
    S.codeItems = d.items || [];
    S.codeStats = d.stats || {};
    const st = S.codeStats;
    $('#code-stats').innerHTML = `
      <b>${toThousands(st.cached || 0)}</b> / ${toThousands(st.total_codes || 0)} 个番号有完整资料
      <i>·</i> 仅厂牌 <b>${st.partial || 0}</b>
      <i>·</i> 未命中 <b>${st.miss || 0}</b>
      <i>·</i> 人工维护 <b>${st.manual || 0}</b>
      <i>·</i> 累计命中 ${toThousands(st.hits || 0)} 次`;
    if (!S.codeItems.length) {
      tb.innerHTML = `<tr><td colspan="9" class="t-lazy">${S.codeQ ? '没有匹配的番号' : '还没有缓存，点右上「自动补全」或下面的「补齐未缓存番号」'}</td></tr>`;
      $('#code-pager').innerHTML = '';
      return;
    }
    tb.innerHTML = S.codeItems.map(e => `
      <tr data-code="${esc(e.code)}">
        <td class="t-code">${esc(e.code)}</td>
        <td class="c-title">
          <div class="code-t">${esc(e.title || '—')}</div>
          ${e.summary ? `<div class="code-s">${esc(e.summary)}</div>` : ''}
        </td>
        <td class="t-muted">${esc(e.actresses.join(' / ') || '—')}</td>
        <td class="t-muted">${esc(e.studio || '—')}</td>
        <td>${srcChip(e)}</td>
        <td class="t-num" title="${e.videos || 0} 个文件 · 命中 ${e.hits || 0} 次">${e.videos || 0} 部${e.hits ? ` · ${e.hits} 次` : ''}</td>
        <td class="t-muted">${esc((e.updated_at || '').slice(5, 16) || '—')}</td>
        <td class="t-rate">${starsHTML(e.rating || 0, 'c' + esc(e.code)).replace('data-stars=', 'data-cur="' + (e.rating || 0) + '" data-stars=')}
          <button class="fav-btn sm${e.fav ? ' on' : ''}" data-fav="${esc(e.code)}" title="${e.fav ? '取消喜欢' : '喜欢'}">${e.fav ? '♥' : '♡'}</button></td>
        <td class="c-act">
          <button class="mini-btn" data-act="edit">编辑</button>
          <button class="mini-btn" data-act="fetch"${e.manual ? ' disabled title="人工维护，不会被覆盖"' : ''}>抓取</button>
          <button class="mini-btn" data-act="apply"${e.status !== 'ok' ? ' disabled' : ''}>同步</button>
        </td>
      </tr>`).join('');
    tb.querySelectorAll('tr[data-code]').forEach(tr => {
      tr.addEventListener('click', ev => {
        const b = ev.target.closest('button[data-act]');
        if (b) { ev.stopPropagation(); codeAct(tr.dataset.code, b.dataset.act); }
        else openCodeModal(tr.dataset.code, renderCodes);
      });
    });
    bindStars(tb, async (prefix, v) => {
      const code = prefix.slice(1);
      try {
        await api.post('/api/code/' + encodeURIComponent(code) + '/rate', { rating: v });
        const it = S.codeItems.find(x => x.code === code);
        if (it) it.rating = v;
        renderCodes();
      } catch (e) { toast('打分失败：' + e.message); }
    });
    tb.querySelectorAll('.fav-btn').forEach(b =>
      b.addEventListener('click', async e => {
        e.stopPropagation();
        const code = b.dataset.fav;
        const it = S.codeItems.find(x => x.code === code);
        const next = !(it && it.fav);
        try {
          await api.post('/api/code/' + encodeURIComponent(code) + '/rate', { fav: next });
          if (it) it.fav = next;
          renderCodes();
          loadFilters();
          toast(next ? '已喜欢' : '已取消喜欢');
        } catch (err) { toast('操作失败：' + err.message); }
      }));
    renderCodePager(d.total || 0);
  }

  function renderCodePager(total) {
    const pages = Math.max(1, Math.ceil(total / S.codeSize));
    const cur = Math.min(S.codePage, pages);
    $('#code-pager').innerHTML = `
      <button data-cp="${cur - 1}" ${cur <= 1 ? 'disabled' : ''}>‹</button>
      <span>第 ${cur} / ${pages} 页 · 共 ${toThousands(total)} 条</span>
      <button data-cp="${cur + 1}" ${cur >= pages ? 'disabled' : ''}>›</button>`;
    $('#code-pager').querySelectorAll('button[data-cp]').forEach(b => b.addEventListener('click', () => {
      const p = +b.dataset.cp;
      if (p >= 1 && p <= pages && p !== S.codePage) { S.codePage = p; renderCodes(); }
    }));
  }

  async function codeAct(code, act) {
    const u = '/api/code/' + encodeURIComponent(code);
    try {
      if (act === 'fetch') {
        toast('正在联网抓取 ' + code + '，最多约 20 秒…', 4200);
        const r = await api.post(u + '/fetch', {});
        if (r.ok) toast(`${code} 已更新 · ${srcName((r.entry || {}).source)} · 同步 ${r.applied} 个文件`, 3600);
        else toast(r.error || '抓取失败', 4500);
      } else if (act === 'apply') {
        const r = await api.post(u + '/apply', {});
        toast(`已把 ${code} 的资料同步到 ${r.applied} 个文件`, 3000);
      }
    } catch (e) { toast('操作失败：' + e.message, 4000); }
    await renderCodes();
    loadFilters();
  }

  function openCodeModal(code, onDone) {
    api.get('/api/code/' + encodeURIComponent(code)).then(e => {
      e = e || {};
      const empty = !e.status;
      const m = document.createElement('div');
      m.className = 'modal';
      m.innerHTML = `<div class="modal-box wide">
        <h3>${e.status ? '编辑番号资料' : '录入番号资料'} · <span class="mono">${esc(code)}</span></h3>
        <p>资料按番号缓存，${e.videos ? e.videos.length : 0} 个文件共用这一份。人工保存后不会再被自动抓取覆盖。</p>
        <div class="f-grid">
          <label class="f-full"><span>标题</span>
            <input id="cm-title" value="${esc(e.title || '')}" placeholder="番号标题"></label>
          <label class="f-full"><span>演员 <i>多个用 / 分隔</i></span>
            <input id="cm-act" value="${esc((e.actresses || []).join('/'))}" placeholder="演员甲/演员乙"></label>
          <label><span>厂牌</span>
            <input id="cm-studio" value="${esc(e.studio || '')}"></label>
          <label><span>发行日期</span>
            <input id="cm-date" value="${esc(e.release_date || '')}" placeholder="2024-05-01"></label>
          <label class="f-full"><span>标签 <i>多个用 / 分隔</i></span>
            <input id="cm-tags" value="${esc((e.tags || []).join('/'))}"></label>
          <label class="f-full"><span>摘要</span>
            <textarea id="cm-summary" rows="3" placeholder="剧情/主题简述">${esc(e.summary || '')}</textarea></label>
          <label class="f-full"><span>海报 <i>本机图片绝对路径，留空则保留现有</i></span>
            <input id="cm-cover" placeholder="D:\\posters\\ABC-123.jpg"></label>
        </div>
        ${e.has_cover ? `<div class="cm-cover"><img src="/api/code/${encodeURIComponent(code)}/cover" alt="">
          <span>当前海报</span></div>` : ''}
        <label class="chk" style="margin-top:10px"><input type="checkbox" id="cm-apply" checked> 保存后同步到该番号下所有视频</label>
        <div class="modal-actions" style="margin-top:14px">
          <div>${e.status ? '<button class="btn ghost sm danger" id="cm-del">删除缓存</button>' : ''}</div>
          <div style="display:flex;gap:8px">
            <button class="btn ghost" id="cm-cancel">取消</button>
            <button class="btn primary" id="cm-save">保存</button>
          </div>
        </div>
      </div>`;
      document.body.appendChild(m);
      const close = () => m.remove();
      const val = id => (m.querySelector('#' + id) || {}).value || '';
      m.querySelector('#cm-cancel').onclick = close;
      m.addEventListener('click', ev => { if (ev.target === m) close(); });
      m.querySelector('#cm-title').focus();

      m.querySelector('#cm-save').onclick = async () => {
        const body = {
          title: val('cm-title'), actresses: val('cm-act'), studio: val('cm-studio'),
          release_date: val('cm-date'), tags: val('cm-tags'), summary: val('cm-summary'),
          apply: m.querySelector('#cm-apply').checked,
        };
        const cv = val('cm-cover').trim();
        if (cv) body.cover = cv;
        try {
          const r = await api.post('/api/code/' + encodeURIComponent(code), body);
          toast(`已保存 ${code}${body.apply ? ' · 同步 ' + r.applied + ' 个文件' : ''}`, 3200);
          close();
          if (onDone) onDone();
          loadFilters();
        } catch (err) { toast('保存失败：' + err.message, 4200); }
      };
      const del = m.querySelector('#cm-del');
      if (del) del.onclick = async () => {
        if (!confirm(`删除 ${code} 的缓存？库里的资料不会回滚，下次补全时会重新抓取。`)) return;
        try {
          await fetch('/api/code/' + encodeURIComponent(code), { method: 'DELETE' });
          toast('已删除缓存');
          close();
          if (onDone) onDone();
          loadFilters();
        } catch (err) { toast('删除失败：' + err.message); }
      };
    });
  }

  function codeBlockHTML(d) {
    if (!d.code) return '';
    const c = d.code_cache;
    const rating = (c && c.rating) || 0;
    const fav = c && c.fav;
    const badge = !c || !c.status ? '<span class="tag-s">未缓存</span>'
      : c.manual ? '<span class="tag-s manual">人工维护</span>'
        : c.status === 'miss' ? '<span class="tag-s">未命中</span>'
          : c.status === 'partial' ? '<span class="tag-s">仅厂牌</span>'
            : `<span class="tag-s">已缓存 · ${esc(srcName(c.source))}</span>`;
    return `<div class="d-section">
      <h5>番号资料 ${badge}</h5>
      ${c && c.summary ? `<div class="d-sum">${esc(c.summary)}</div>` : ''}
      <div class="sub-meta">
        <span>${esc(d.code)}</span>
        ${c && c.release_date ? `<span>${esc(c.release_date)}</span>` : ''}
        ${c ? `<span>命中 ${c.hits || 0} 次</span>` : ''}
      </div>
      <div class="d-rate-row">
        ${starsHTML(rating, 'd').replace('data-stars=', 'data-cur="' + rating + '" data-stars=')}
        <button class="fav-btn sm${fav ? ' on' : ''}" id="d-code-fav">${fav ? '♥ 已喜欢' : '♡ 喜欢'}</button>
      </div>
      <div class="d-actions">
        <button class="btn ghost sm" id="d-code-edit">${c && c.status ? '编辑资料' : '录入资料'}</button>
        ${c && c.status === 'ok' ? '<button class="btn ghost sm" id="d-code-apply">同步到本片</button>' : ''}
      </div>
      <div class="sub-note">按番号缓存，同番号的文件共用一份；抓过一次下次直接读缓存，不再联网。</div>
    </div>`;
  }

  /* ---------------------------------------------------------------- 扫描 */
  async function startScan(opts = {}) {
    try {
      await api.post('/api/scan', {
        thumbs: true, workers: 6,
        folder_ids: opts.folderIds || null,
        sync_delete: opts.syncDelete !== false,
      });
      S.reloaded = false;
      $('#btn-scan').disabled = true;
      pollScan();
    } catch (e) { toast('启动失败：' + e.message); }
  }

  async function pollScan() {
    const s = await api.get('/api/scan/status');
    const p = $('#progress');
    if (!s.running) {
      p.hidden = true;
      $('#btn-scan').disabled = false;
      if (S.reloaded) return;
      S.reloaded = true;
      if (s.added || s.updated || s.removed) {
        toast(`扫描完成：新增 ${s.added}，更新 ${s.updated}，移除失效 ${s.removed}，失败 ${s.failed}`, 3500);
      }
      S.statsLoaded = false;
      await loadFilters();
      await loadVideos(true);
      return;
    }
    p.hidden = false;
    const total = s.total || 1;
    const pct = Math.min(100, Math.round((s.done || 0) / total * 100));
    $('#progress-fill').style.width = pct + '%';
    $('#progress-text').textContent =
      s.phase === 'enumerate' ? `正在遍历目录… ${s.current || ''}` :
      `扫描中 ${s.done}/${s.total} · 新增 ${s.added} · 跳过 ${s.skipped} · 移除失效 ${s.removed || 0} · ${pct}%`;
    clearTimeout(S.scanTimer);
    S.scanTimer = setTimeout(pollScan, 700);
  }

  async function startEnrich(ids) {
    try {
      await api.post('/api/enrich', {
        scope: ids ? 'ids' : 'codes', ids, only_missing: true,
      });
      toast('已开始自动补全');
      pollEnrich();
    } catch (e) { toast('启动失败：' + e.message); }
  }

  async function pollEnrich() {
    const s = await api.get('/api/enrich/status');
    const p = $('#progress');
    if (s.running) {
      p.hidden = false;
      const pct = s.total ? Math.round(s.processed / s.total * 100) : 0;
      $('#progress-fill').style.width = pct + '%';
      $('#progress-text').textContent = `补全中 ${s.processed}/${s.total} · 命中 ${s.hit} · 失败 ${s.failed}`;
      S.enrichTimer = setTimeout(pollEnrich, 800);
    } else {
      p.hidden = true;
      if (s.processed) toast(`补全完成：命中 ${s.hit}，失败 ${s.failed}`, 3500);
      await loadFilters();
      if (S.view === 'codes') await renderCodes(); else await loadVideos(true);
    }
  }

  /* ---------------------------------------------------------------- 视图 */
  function setView(v) {
    S.view = v;
    $$('#views button').forEach(b => b.classList.toggle('active', b.dataset.view === v));
    $('#view-cards').hidden = v !== 'cards';
    $('#view-table').hidden = v !== 'table';
    $('#view-stats').hidden = v !== 'stats';
    $('#view-codes').hidden = v !== 'codes';
    $('#view-actors').hidden = v !== 'actors';
    $('#view-updates').hidden = v !== 'updates';
    $('#more').hidden = v !== 'cards';
    if (location.hash.slice(1) !== v) history.replaceState(null, '', '#' + v);
    if (v === 'stats') { renderStats(); return; }
    if (v === 'codes') { $('#q').value = S.codeQ; renderCodes(); return; }
    if (v === 'actors') { $('#q').value = S.actorQ; renderActors(); return; }
    if (v === 'updates') { renderUpdates(); return; }
    if (S.codeQ) { S.codeQ = ''; }
    $('#q').value = S.q;
    if (v === 'table') { S.size = 60; } else { S.size = 48; }
    loadVideos(true);
  }

  /* ---------------------------------------------------------------- 事件 */
  function bind() {
    let t;
    $('#q').addEventListener('input', e => {
      clearTimeout(t);
      t = setTimeout(() => {
        const val = e.target.value.trim();
        if (S.view === 'codes') { S.codeQ = val; S.codePage = 1; renderCodes(); return; }
        if (S.view === 'actors') { S.actorQ = val; S.actorPage = 1; renderActors(); return; }
        S.q = val; loadVideos(true);
      }, 260);
    });

    $$('#views button').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));

    $('#btn-more').addEventListener('click', () => { S.page += 1; loadVideos(false); });

    $('#content').addEventListener('scroll', () => {
      if (S.view !== 'cards' || S.loading) return;
      const c = $('#content');
      if (c.scrollTop + c.clientHeight > c.scrollHeight - 400 && S.items.length < S.total) {
        S.page += 1; loadVideos(false);
      }
    });

    $('#btn-scan').addEventListener('click', () => scanModal());
    $('#btn-enrich').addEventListener('click', () => startEnrich(null));

    $('#code-tabs').addEventListener('click', e => {
      const b = e.target.closest('button[data-f]');
      if (!b) return;
      $$('#code-tabs button').forEach(x => x.classList.toggle('active', x === b));
      S.codeFilter = b.dataset.f; S.codePage = 1; renderCodes();
    });
    $('#actor-tabs').addEventListener('click', e => {
      const b = e.target.closest('button[data-af]');
      if (!b) return;
      $$('#actor-tabs button').forEach(x => x.classList.toggle('active', x === b));
      S.actorFilter = b.dataset.af; S.actorPage = 1; renderActors();
    });
    $('#btn-code-fetch').addEventListener('click', async () => {
      try {
        const r = await api.post('/api/codes/fetch-missing', {});
        if (!r.started) return toast(r.note || '没有需要补的番号', 3200);
        toast(`已开始补 ${r.started} 个文件对应的番号`, 3000);
        pollEnrich();
      } catch (e) { toast('启动失败：' + e.message); }
    });

    $('#btn-actor-new').addEventListener('click', newActorModal);

    $('#rail').addEventListener('click', e => {
      const b = e.target.closest('.rail-item');
      if (!b) return;
      if (b.dataset.quick !== undefined) {
        if (b.dataset.quick === 'fav') {
          // 我的喜欢 → 跳到番号缓存视图的「喜欢」标签
          S.codeFilter = 'fav'; S.codePage = 1;
          setView('codes');
          $$('#code-tabs button').forEach(x => x.classList.toggle('active', x.dataset.f === 'fav'));
          return;
        }
        const map = {
          all: {}, code: { code: '1' }, nocode: { code: '0' },
          nothumb: { thumb: '0' }, series: { series: '1' }, sub: { sub: '1' },
          sub_ai: { sub_ai: '1' }, sub_run: { sub_state: 'running' },
          cached: { cached: '1' },
        };
        S.filters = { ...(map[b.dataset.quick] || {}) };
        S.q = ''; $('#q').value = '';
      } else if (b.dataset.dir) {
        S.filters = { dir: b.dataset.dir };
      } else if (b.dataset.actor) {
        S.filters = { actor: b.dataset.actor };
      } else if (b.dataset.folder) {
        S.filters = { folder: b.dataset.folder };
      }
      loadVideos(true); loadFilters();
    });

    $('#mask').addEventListener('click', closeDrawer);
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape') closeDrawer();
      if (e.key === '/' && document.activeElement !== $('#q')) { e.preventDefault(); $('#q').focus(); }
    });

    $('#btn-add-folder').addEventListener('click', addFolderModal);

    $$('.tbl thead th[data-sort]').forEach(th => th.addEventListener('click', () => {
      const k = th.dataset.sort;
      if (S.sort === k) S.order = S.order === 'desc' ? 'asc' : 'desc';
      else { S.sort = k; S.order = 'desc'; }
      $$('.tbl thead th').forEach(x => x.classList.remove('sorted'));
      th.classList.add('sorted');
      loadVideos(true);
    }));
  }

  const SCAN_KEY = 'vlib.scan.folders';

  function scanModal(onlyIds = null) {
    const folders = S.filtersData.folders || [];
    if (!folders.length) { toast('请先添加资料源'); addFolderModal(); return; }

    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(SCAN_KEY)); } catch (_) { /* 忽略坏数据 */ }
    const valid = new Set(folders.map(x => String(x.id)));
    const picked = new Set((Array.isArray(saved) ? saved : [])
      .map(String).filter(id => valid.has(id)));
    if (!Array.isArray(saved)) folders.forEach(x => picked.add(String(x.id)));
    if (onlyIds) {
      picked.clear();
      onlyIds.forEach(id => picked.add(String(id)));
    }

    const m = document.createElement('div');
    m.className = 'modal';
    m.innerHTML = `<div class="modal-box">
      <h3>选择要扫描的资料源</h3>
      <p>只扫描勾选的目录；未勾选的目录不会更新，也不会清理其中的失效记录。</p>
      <div class="scan-pick">
        <div class="scan-pick-bar">
          <button class="btn ghost sm" type="button" id="sp-all">全选</button>
          <button class="btn ghost sm" type="button" id="sp-none">清空</button>
          <span class="scan-count" id="sp-count"></span>
        </div>
        <div class="scan-list">${folders.map(x => `
          <label class="scan-row">
            <input type="checkbox" value="${x.id}" ${picked.has(String(x.id)) ? 'checked' : ''}>
            <span class="scan-label"><b>${esc(x.label)}</b><small>${esc(x.path)}</small></span>
            <em>${x.n || 0} 个</em>
          </label>`).join('')}</div>
      </div>
      <label class="scan-sync"><input type="checkbox" id="sp-sync" checked>
        同步删除磁盘上已不存在的视频记录</label>
      <div class="modal-actions">
        <button class="btn ghost" type="button" id="m-cancel">取消</button>
        <button class="btn primary" type="button" id="m-ok">开始扫描</button>
      </div></div>`;
    document.body.appendChild(m);

    const boxes = () => Array.from(m.querySelectorAll('.scan-row input'));
    const count = () => {
      const n = boxes().filter(b => b.checked).length;
      m.querySelector('#sp-count').textContent = `已选 ${n} / ${folders.length}`;
    };
    count();
    const close = () => m.remove();
    m.querySelector('#m-cancel').onclick = close;
    m.addEventListener('click', e => { if (e.target === m) close(); });
    m.querySelector('#sp-all').onclick = () => { boxes().forEach(b => { b.checked = true; }); count(); };
    m.querySelector('#sp-none').onclick = () => { boxes().forEach(b => { b.checked = false; }); count(); };
    m.querySelector('.scan-list').addEventListener('change', count);

    m.querySelector('#m-ok').onclick = async () => {
      const ids = boxes().filter(b => b.checked).map(b => Number(b.value));
      if (!ids.length) { toast('请至少选择一个资料源'); return; }
      try { localStorage.setItem(SCAN_KEY, JSON.stringify(ids)); } catch (_) { /* 隐私模式 */ }
      const syncDelete = m.querySelector('#sp-sync').checked;
      close();
      await startScan({ folderIds: ids, syncDelete });
    };
  }

  function addFolderModal() {
    const m = document.createElement('div');
    m.className = 'modal';
    m.innerHTML = `<div class="modal-box">
      <h3>添加资料源</h3>
      <p>填入本机绝对路径，例如 D:\\片库 或 Z:\\sata11。支持一次添加多个，用换行分隔。</p>
      <input id="m-path" placeholder="D:\\片库">
      <div class="modal-actions">
        <button class="btn ghost" id="m-cancel">取消</button>
        <button class="btn primary" id="m-ok">添加并扫描</button>
      </div></div>`;
    document.body.appendChild(m);
    const close = () => m.remove();
    m.querySelector('#m-cancel').onclick = close;
    m.addEventListener('click', e => { if (e.target === m) close(); });
    const input = m.querySelector('#m-path');
    input.focus();
    const submit = async () => {
      const paths = input.value.split('\n').map(s => s.trim()).filter(Boolean);
      if (!paths.length) return;
      const ids = [];
      for (const p of paths) {
        try {
          const r = await api.post('/api/folders', { path: p });
          if (r.id) ids.push(r.id);
        } catch (e) { toast('添加失败：' + p); }
      }
      close();
      await loadFilters();
      scanModal(ids.length ? ids : null);
    };
    m.querySelector('#m-ok').onclick = submit;
    input.addEventListener('keydown', e => { if (e.key === 'Enter') submit(); });
  }

  /* ---------------------------------------------------------------- 启动 */
  async function boot() {
    bind();
    const h0 = location.hash.slice(1);
    if (['cards', 'table', 'stats', 'codes', 'actors', 'updates'].includes(h0)) S.view = h0;
    $$('#views button').forEach(b => b.classList.toggle('active', b.dataset.view === S.view));
    $('#view-cards').hidden = S.view !== 'cards';
    $('#view-table').hidden = S.view !== 'table';
    $('#view-stats').hidden = S.view !== 'stats';
    $('#view-codes').hidden = S.view !== 'codes';
    $('#view-actors').hidden = S.view !== 'actors';
    $('#view-updates').hidden = S.view !== 'updates';
    const qs0 = new URLSearchParams(location.search);
    ['code', 'thumb', 'series', 'sub', 'sub_ai', 'sub_state', 'dir', 'actor', 'folder',
      'tag', 'res', 'year', 'cached'].forEach(k => {
      const v = qs0.get(k);
      if (v !== null && v !== '') S.filters[k] = v;
    });
    if (qs0.get('q')) { S.q = qs0.get('q'); $('#q').value = S.q; }
    try {
      await loadFilters();
      if (S.view === 'stats') await renderStats();
      else if (S.view === 'codes') await renderCodes();
      else if (S.view === 'actors') await renderActors();
      else if (S.view === 'updates') await renderUpdates();
      else await loadVideos(true);
      try {
        const m = await api.get('/api/subtitle/models');
        S.subModels = m.models || [];
        const st = await api.get('/api/subtitle/status');
        renderSubTask(st);
        if (st.running) {
          S.subRunning = true; S.subVideoId = st.video_id;
          S.subProgress = st.progress || 0; S.subMsg = st.message || '';
        }
      } catch (e) { /* 忽略 */ }
      const qs = new URLSearchParams(location.search);
      if (qs.get('open')) await openDrawer(+qs.get('open'));
      if (qs.get('code_edit')) openCodeModal(qs.get('code_edit'), () => { if (S.view === 'codes') renderCodes(); });
      if (qs.get('cues')) await toggleCues({ id: +qs.get('open') });
      if (qs.get('debug')) setTimeout(() => {
        const d = $('#drawer'), r = d.getBoundingClientRect(), cs = getComputedStyle(d);
        const pre = document.createElement('pre'); pre.id = 'dbg';
        pre.textContent = JSON.stringify({ rect: [r.x, r.y, r.width, r.height], bg: cs.backgroundColor,
          op: cs.opacity, tf: cs.transform, pos: cs.position, bottom: cs.bottom, display: cs.display,
          vh: window.innerHeight, vw: window.innerWidth,
          hit: (() => { const e = document.elementFromPoint(innerWidth - 60, innerHeight - 60);
                        return e ? (e.id || '') + '.' + (e.className || '') : 'null'; })(),
          bodyH: document.querySelector('.d-body') ? document.querySelector('.d-body').getBoundingClientRect().height : 0 });
        document.body.appendChild(pre);
      }, 800);
      const h = await api.get('/api/health');
      $('#health').innerHTML = h.ffmpeg ? '引擎就绪 · <b>ffmpeg 已连接</b>' : '引擎就绪 · <b>缺少 ffmpeg</b>';
      if (S.subRunning) pollSubtitle(S.subVideoId);
    } catch (e) {
      toast('无法连接后端：' + e.message, 5000);
    }
    pollScan();
  }

  boot();
})();
