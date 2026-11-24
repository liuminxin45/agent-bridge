(function () {
  'use strict';

  // ---------- 1. PWA Service Worker ----------
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  // ---------- 2. 通用小工具 ----------
  function fmtBytes(n) {
    n = Number(n || 0);
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / (1024 * 1024)).toFixed(1) + ' MB';
  }

  function relTime(ts, fallback) {
    ts = Number(ts || 0);
    if (!ts) return fallback || '';
    const diff = Math.max(0, Date.now() - ts);
    if (diff < 60000) return '刚刚';
    if (diff < 3600000) return Math.floor(diff / 60000) + '分前';
    if (diff < 86400000) return Math.floor(diff / 3600000) + '时前';
    if (diff < 7 * 86400000) return Math.floor(diff / 86400000) + '天前';
    return fallback || '';
  }

  function copyPlainText(text, okMsg) {
    const done = () => toast(okMsg || '已复制');
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else {
      fallbackCopy(text, done);
    }
  }

  function insertIntoComposer(snippet) {
    const ta = document.getElementById('inp');
    if (!ta) return;
    const v = ta.value || '';
    const sep = v && !v.endsWith(' ') && !v.endsWith('\n') ? ' ' : '';
    ta.value = v + sep + snippet;
    autoGrow(ta);
    saveDraft();
    ta.focus();
  }

  window.openModal = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.add('on');
  };
  window.closeModal = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove('on');
  };
  window.closeSheet = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove('on');
  };
  window.openLightbox = function (src) {
    const box = document.getElementById('imgLightbox');
    const img = document.getElementById('imgLightboxEl');
    if (box && img && src) {
      img.src = src;
      box.classList.add('on');
    }
  };

  // ---------- 3. 本地轻量代码高亮 & Diff 着色 ----------
  const KW_RE = /\b(const|let|var|function|return|if|else|for|while|switch|case|break|continue|class|extends|import|from|export|default|async|await|try|catch|finally|throw|new|typeof|in|of|def|elif|pass|with|as|lambda|yield|True|False|None|null|undefined|true|false|public|private|struct|func|package|select|from|where|order|by)\b/g;

  function highlightLineCode(escapedLine) {
    return escapedLine.replace(
      /(\/\/.*$|#.*$|&quot;(?:[^&]|&(?!quot;))*?&quot;|&#39;(?:[^&]|&(?!#39;))*?&#39;|`[^`]*`|\b\d+(?:\.\d+)?\b|\b(?:const|let|var|function|return|if|else|for|while|switch|case|break|continue|class|extends|import|from|export|default|async|await|try|catch|finally|throw|new|typeof|in|of|def|elif|pass|with|as|lambda|yield|True|False|None|null|undefined|true|false|select|from|where)\b)/g,
      (m) => {
        if (m.startsWith('//') || m.startsWith('#')) return `<span class="tok-cm">${m}</span>`;
        if (m.startsWith('&quot;') || m.startsWith('&#39;') || m.startsWith('`')) return `<span class="tok-str">${m}</span>`;
        if (/^\d/.test(m)) return `<span class="tok-num">${m}</span>`;
        return `<span class="tok-kw">${m}</span>`;
      }
    );
  }

  function highlightCode(raw, lang) {
    const l = String(lang || '').toLowerCase();
    const text = String(raw || '');
    const isDiff = l === 'diff' || l === 'patch' || (/^@@\s/m.test(text) && /^[+-]/m.test(text));
    const lines = text.split('\n');
    if (isDiff) {
      return lines.map((ln) => {
        const e = esc(ln);
        if (ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('diff ') || ln.startsWith('index ')) {
          return `<span class="diff-line diff-meta">${e}</span>`;
        }
        if (ln.startsWith('@@')) return `<span class="diff-line diff-hunk">${e}</span>`;
        if (ln.startsWith('+')) return `<span class="diff-line diff-add">${e}</span>`;
        if (ln.startsWith('-')) return `<span class="diff-line diff-del">${e}</span>`;
        return `<span class="diff-line">${e}</span>`;
      }).join('\n');
    }
    const hlLangs = new Set(['js', 'javascript', 'ts', 'typescript', 'jsx', 'tsx', 'py', 'python', 'json', 'bash', 'sh', 'zsh', 'ps1', 'powershell', 'css', 'sql', 'go', 'rs', 'rust', 'java', 'code']);
    if (!hlLangs.has(l) || lines.length > 400) return esc(text);
    return lines.map((ln) => highlightLineCode(esc(ln))).join('\n');
  }

  let activeFullCode = '';
  window.openCodeFull = function (cid) {
    const raw = codeStore.get(cid) || '';
    activeFullCode = raw;
    const pre = document.getElementById('codeFullPre');
    const ttl = document.getElementById('codeFullTitle');
    if (ttl) ttl.textContent = `代码预览（${raw.split('\n').length} 行）`;
    if (pre) pre.innerHTML = highlightCode(raw, 'code');
    openModal('codeFullModal');
  };
  window.copyFullCode = function () {
    if (activeFullCode) copyPlainText(activeFullCode, '代码已复制');
  };
  window.downloadCodeBlock = function (cid, lang) {
    const raw = codeStore.get(cid) || '';
    const ext = { python: 'py', py: 'py', javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts', json: 'json', bash: 'sh', sh: 'sh', diff: 'diff', html: 'html', css: 'css' }[String(lang || '').toLowerCase()] || 'txt';
    const blob = new Blob([raw], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `snippet-${cid}.${ext}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  };

  function decorateCodeBlocks(container) {
    container.querySelectorAll('.code-wrap').forEach((wrap) => {
      if (wrap.dataset.enhanced) return;
      wrap.dataset.enhanced = '1';
      const head = wrap.querySelector('.code-head');
      const copyBtn = wrap.querySelector('.copy-code-btn');
      const codeEl = wrap.querySelector('pre code');
      if (!head || !codeEl) return;
      const lang = (head.querySelector('span') && head.querySelector('span').textContent || '').trim();
      const onclickAttr = (copyBtn && copyBtn.getAttribute('onclick')) || '';
      const m = onclickAttr.match(/copyCode\('([^']+)'/);
      const cid = m ? m[1] : '';
      const raw = cid ? (codeStore.get(cid) || codeEl.textContent || '') : (codeEl.textContent || '');
      codeEl.innerHTML = highlightCode(raw, lang);

      if (copyBtn && cid) {
        const acts = document.createElement('div');
        acts.className = 'code-head-acts';
        const fullBtn = document.createElement('button');
        fullBtn.type = 'button';
        fullBtn.className = 'copy-code-btn';
        fullBtn.textContent = '全屏';
        fullBtn.onclick = () => openCodeFull(cid);
        const dlBtn = document.createElement('button');
        dlBtn.type = 'button';
        dlBtn.className = 'copy-code-btn';
        dlBtn.textContent = '下载';
        dlBtn.onclick = () => downloadCodeBlock(cid, lang);
        acts.appendChild(fullBtn);
        acts.appendChild(dlBtn);
        copyBtn.parentNode.insertBefore(acts, copyBtn);
        acts.appendChild(copyBtn);
      }

      const lineCount = raw.split('\n').length;
      if (lineCount > 18) {
        wrap.classList.add('collapsed');
        const bar = document.createElement('div');
        bar.className = 'code-more-bar';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = `展开全部（共 ${lineCount} 行）`;
        btn.onclick = () => {
          const col = wrap.classList.toggle('collapsed');
          btn.textContent = col ? `展开全部（共 ${lineCount} 行）` : '收起代码';
        };
        bar.appendChild(btn);
        wrap.appendChild(bar);
      }
    });
  }

  // ---------- 4. 执行轨迹折叠条 + 附件展示 + 消息操作 ----------
  function stepsHtml(steps) {
    if (!steps || !steps.length) return '';
    let files = 0, cmds = 0;
    steps.forEach((s) => {
      if (s.kind === 'file') files++;
      else if (s.kind === 'cmd') cmds++;
    });
    const summaryParts = [`已执行 ${steps.length} 步`];
    if (files) summaryParts.push(`文件 ${files}`);
    if (cmds) summaryParts.push(`命令 ${cmds}`);
    const icoMap = { thought: '💭', file: '📄', cmd: '💻', tool: '⚙' };
    const rows = steps.map((s) => (
      `<div class="step-row">` +
      `<span class="step-ico">${icoMap[s.kind] || '⚙'}</span>` +
      `<span class="step-name">${esc(s.name || '步骤')}</span>` +
      `<span class="step-sum">${esc(s.summary || '')}</span>` +
      `</div>`
    )).join('');
    return (
      `<div class="steps-wrap">` +
      `<button type="button" class="steps-toggle" onclick="this.parentElement.classList.toggle('open')">` +
      `<span class="st-chev">▸</span><span>⚙ ${esc(summaryParts.join(' · '))}</span>` +
      `</button>` +
      `<div class="steps-list">${rows}</div>` +
      `</div>`
    );
  }

  function msgAttsHtml(atts) {
    if (!atts || !atts.length) return '';
    const items = atts.map((a) => {
      const url = nodePath(a.url || ('/api/attachments/' + encodeURIComponent(a.id)));
      if (a.is_image) {
        const src = a.previewUrl || url;
        return `<img class="msg-att-img" src="${esc(src)}" alt="${esc(a.name)}" loading="lazy" onclick="openLightbox(this.src)">`;
      }
      const dlUrl = url + (url.includes('?') ? '&' : '?') + 'download=1';
      return `<a class="msg-att-chip" href="${esc(dlUrl)}" target="_blank" rel="noopener"><span>📎</span><span class="att-nm">${esc(a.name)}</span><span style="opacity:.6;font-size:11px">${fmtBytes(a.size)}</span></a>`;
    }).join('');
    return `<div class="msg-atts">${items}</div>`;
  }

  function openMsgActionSheet(text, codeText) {
    const body = document.getElementById('msgActionBody');
    if (!body) return;
    body.innerHTML =
      `<div class="ab-sheet-grip"></div>` +
      `<button type="button" class="ab-sheet-btn" id="maCopyAll"><span>📋 复制全文</span></button>` +
      (codeText ? `<button type="button" class="ab-sheet-btn" id="maCopyCode"><span>💻 复制代码块</span></button>` : '') +
      `<button type="button" class="ab-sheet-btn" id="maQuote"><span>💬 引用到输入框</span></button>` +
      `<button type="button" class="ab-sheet-btn" onclick="closeSheet('msgActionSheet')"><span>取消</span></button>`;
    document.getElementById('maCopyAll').onclick = () => { closeSheet('msgActionSheet'); copyPlainText(text, '消息已复制'); };
    if (codeText) {
      document.getElementById('maCopyCode').onclick = () => { closeSheet('msgActionSheet'); copyPlainText(codeText, '代码已复制'); };
    }
    document.getElementById('maQuote').onclick = () => {
      closeSheet('msgActionSheet');
      const q = '> ' + String(text || '').split('\n').slice(0, 6).join('\n> ') + '\n\n';
      insertIntoComposer(q);
    };
    document.getElementById('msgActionSheet').classList.add('on');
  }

  const origRenderMsgs = renderMsgs;
  window.renderMsgs = renderMsgs = function () {
    origRenderMsgs();
    const listEl = document.getElementById('msgList');
    if (!listEl) return;

    const start = Math.max(0, msgData.length - msgCount);
    const slice = msgData.slice(start);
    const domMsgs = Array.from(listEl.querySelectorAll('.msg:not(.pending)'));
    const pendSlice = pendingMsgs.filter((p) => p.cid === cur);
    const domPends = Array.from(listEl.querySelectorAll('.msg.pending'));

    slice.forEach((m, i) => {
      const el = domMsgs[i];
      if (!el) return;
      const bubble = el.querySelector('.bubble');
      if (m.steps && m.steps.length && bubble) {
        const tmp = document.createElement('div');
        tmp.innerHTML = stepsHtml(m.steps);
        if (tmp.firstChild) el.insertBefore(tmp.firstChild, bubble);
      }
      if (m.attachments && m.attachments.length && bubble) {
        const tmp = document.createElement('div');
        tmp.innerHTML = msgAttsHtml(m.attachments);
        if (tmp.firstChild) bubble.insertBefore(tmp.firstChild, bubble.firstChild);
      }
      if (bubble) {
        const rawText = (m.idx !== undefined && fullTextByKey.get(fullKey(cur, m.idx))) || m.text || '';
        const firstCode = bubble.querySelector('pre code') ? bubble.querySelector('pre code').textContent : '';
        const tools = document.createElement('div');
        tools.className = 'msg-tools';
        const btnCopy = document.createElement('button');
        btnCopy.type = 'button';
        btnCopy.className = 'msg-tool-btn';
        btnCopy.textContent = '复制';
        btnCopy.onclick = () => copyPlainText(rawText, '已复制');
        const btnQuote = document.createElement('button');
        btnQuote.type = 'button';
        btnQuote.className = 'msg-tool-btn';
        btnQuote.textContent = '引用';
        btnQuote.onclick = () => insertIntoComposer('> ' + rawText.split('\n').slice(0, 5).join('\n> ') + '\n\n');
        tools.appendChild(btnCopy);
        tools.appendChild(btnQuote);
        el.appendChild(tools);

        let lpTimer = null;
        bubble.addEventListener('touchstart', () => {
          lpTimer = setTimeout(() => openMsgActionSheet(rawText, firstCode), 480);
        }, { passive: true });
        ['touchend', 'touchmove', 'touchcancel'].forEach((ev) => {
          bubble.addEventListener(ev, () => clearTimeout(lpTimer), { passive: true });
        });
      }
    });

    pendSlice.forEach((p, i) => {
      const el = domPends[i];
      const bubble = el && el.querySelector('.bubble');
      if (p.attachments && p.attachments.length && bubble) {
        const tmp = document.createElement('div');
        tmp.innerHTML = msgAttsHtml(p.attachments);
        if (tmp.firstChild) bubble.insertBefore(tmp.firstChild, bubble.firstChild);
      }
    });

    decorateCodeBlocks(listEl);
  };

  // ---------- 5. 附件上传、图片压缩、粘贴、拖拽 ----------
  let pendingAtts = [];
  let attUploading = false;

  function renderAttPreview() {
    const box = document.getElementById('attPreview');
    if (!box) return;
    box.classList.toggle('on', pendingAtts.length > 0);
    if (!pendingAtts.length) {
      box.innerHTML = '';
      return;
    }
    box.innerHTML = pendingAtts.map((a, idx) => (
      `<div class="att-item">` +
      (a.is_image ? `<img src="${esc(a.previewUrl || nodePath(a.url))}" alt="${esc(a.name)}" onclick="openLightbox(this.src)">` : `<span style="font-size:18px;padding:0 4px">📎</span>`) +
      `<div class="att-info"><span class="att-name" title="${esc(a.name)}">${esc(a.name)}</span><span class="att-meta">${fmtBytes(a.size)}</span></div>` +
      `<button type="button" class="att-del" onclick="removePendingAtt(${idx})" title="移除">✕</button>` +
      `</div>`
    )).join('');
  }

  window.removePendingAtt = function (idx) {
    pendingAtts.splice(idx, 1);
    renderAttPreview();
    saveDraft();
  };

  function blobToDataUrl(blob) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result || ''));
      r.onerror = () => reject(new Error('读取文件失败'));
      r.readAsDataURL(blob);
    });
  }

  async function compressImageIfNeeded(file) {
    if (!file.type || !file.type.startsWith('image/') || file.type === 'image/gif' || file.size <= 400 * 1024) {
      return { blob: file, name: file.name || 'image.png', mime: file.type || 'image/png' };
    }
    try {
      const url = URL.createObjectURL(file);
      const img = await new Promise((res, rej) => {
        const im = new Image();
        im.onload = () => res(im);
        im.onerror = rej;
        im.src = url;
      });
      URL.revokeObjectURL(url);
      const maxEdge = 1600;
      let w = img.naturalWidth || img.width;
      let h = img.naturalHeight || img.height;
      if (w > maxEdge || h > maxEdge) {
        const ratio = maxEdge / Math.max(w, h);
        w = Math.round(w * ratio);
        h = Math.round(h * ratio);
      }
      const cvs = document.createElement('canvas');
      cvs.width = w;
      cvs.height = h;
      const ctx = cvs.getContext('2d');
      ctx.drawImage(img, 0, 0, w, h);
      const outMime = 'image/jpeg';
      const blob = await new Promise((res) => cvs.toBlob(res, outMime, 0.82));
      if (blob && blob.size < file.size) {
        const base = (file.name || 'photo').replace(/\.[^.]+$/, '');
        return { blob, name: base + '.jpg', mime: outMime };
      }
    } catch (e) {}
    return { blob: file, name: file.name || 'image.png', mime: file.type || 'image/png' };
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length || attUploading) return;
    attUploading = true;
    toast('正在处理并上传附件…');
    try {
      const payloadFiles = [];
      const previews = [];
      for (const f of files) {
        if (f.size > 25 * 1024 * 1024) {
          toast(`文件过大（最大 25 MB）：${f.name}`);
          continue;
        }
        const prep = await compressImageIfNeeded(f);
        const dataUrl = await blobToDataUrl(prep.blob);
        const b64 = dataUrl.includes(',') ? dataUrl.split(',', 2)[1] : dataUrl;
        payloadFiles.push({ name: prep.name, mime: prep.mime, data_b64: b64 });
        previews.push(prep.mime.startsWith('image/') ? dataUrl : '');
      }
      if (!payloadFiles.length) return;
      const j = await api('/api/attachments', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ files: payloadFiles })
      });
      if (j && j.ok && Array.isArray(j.files)) {
        j.files.forEach((meta, i) => {
          pendingAtts.push(Object.assign({}, meta, { previewUrl: previews[i] || '' }));
        });
        renderAttPreview();
        saveDraft();
        toast(`已添加 ${j.files.length} 个附件`);
      } else {
        toast('附件上传失败：' + ((j && j.error) || '未知错误'));
      }
    } catch (e) {
      toast('附件上传异常');
    } finally {
      attUploading = false;
    }
  }

  window.toggleAttMenu = function () {
    const m = document.getElementById('attMenu');
    const sp = document.getElementById('slashPop');
    if (sp) sp.classList.remove('on');
    if (m) m.classList.toggle('on');
  };
  window.closePopMenus = function () {
    ['attMenu', 'slashPop'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.classList.remove('on');
    });
  };
  window.pickAttachment = function (kind) {
    closePopMenus();
    const map = { img: 'fileInpImg', cam: 'fileInpCam', any: 'fileInpAny' };
    const el = document.getElementById(map[kind]);
    if (el) {
      el.value = '';
      el.click();
    }
  };

  // ---------- 6. 快捷指令 / 与 @文件 自动补全 ----------
  const SLASH_TEMPLATES = [
    { cmd: '/plan ', desc: '先探索并制定方案再修改' },
    { cmd: '/goal ', desc: '设定长期自主完成目标' },
    { cmd: '/compact', desc: '压缩总结当前会话上下文' },
    { cmd: '请运行相关测试并汇报完整结果（含命令和通过数）。', desc: '模板：运行测试并汇报' },
    { cmd: '总结当前工作区改动、验证结果与回退点，不要自行 commit/push。', desc: '模板：总结改动与回退点' },
    { cmd: '继续排查并修复根因，完成后做一次回归验证。', desc: '模板：继续排查修复' },
  ];

  let curWsPath = '';
  let popMode = ''; // 'slash' | 'file'
  let fileSearchTimer = null;

  function showSlashMenu(items, mode) {
    const pop = document.getElementById('slashPop');
    if (!pop) return;
    popMode = mode;
    if (!items.length) {
      pop.classList.remove('on');
      return;
    }
    pop.innerHTML = items.map((it, i) => (
      `<button type="button" class="pop-item" data-idx="${i}"><span>${esc(it.label)}</span><span class="pop-sub">${esc(it.sub || '')}</span></button>`
    )).join('');
    pop.querySelectorAll('.pop-item').forEach((btn, i) => {
      btn.onclick = () => {
        const it = items[i];
        if (it && it.onSelect) it.onSelect();
        pop.classList.remove('on');
      };
    });
    pop.classList.add('on');
  }

  window.openSlashMenu = function () {
    closePopMenus();
    showSlashMenu(SLASH_TEMPLATES.map((t) => ({
      label: t.cmd,
      sub: t.desc,
      onSelect: () => {
        const ta = document.getElementById('inp');
        if (ta) { ta.value = t.cmd; autoGrow(ta); saveDraft(); ta.focus(); }
      }
    })), 'slash');
  };

  function handleAutocompleteInput() {
    const ta = document.getElementById('inp');
    if (!ta) return;
    const val = ta.value || '';
    if (val.startsWith('/') && !val.includes('\n') && val.length < 30) {
      const q = val.toLowerCase();
      const matched = SLASH_TEMPLATES.filter((t) => t.cmd.toLowerCase().includes(q) || t.desc.toLowerCase().includes(q));
      showSlashMenu(matched.map((t) => ({
        label: t.cmd,
        sub: t.desc,
        onSelect: () => { ta.value = t.cmd; autoGrow(ta); saveDraft(); ta.focus(); }
      })), 'slash');
      return;
    }
    const cursor = ta.selectionStart || val.length;
    const before = val.slice(0, cursor);
    const m = before.match(/(?:^|\s)@([^\s@]{0,40})$/);
    if (m && curWsPath) {
      const fq = m[1] || '';
      clearTimeout(fileSearchTimer);
      fileSearchTimer = setTimeout(async () => {
        try {
          const j = await api('/api/fs/files?ws=' + encodeURIComponent(curWsPath) + '&q=' + encodeURIComponent(fq) + '&limit=20');
          if (j && j.ok) {
            showSlashMenu((j.files || []).map((fp) => ({
              label: '@' + fp,
              sub: '工作区文件',
              onSelect: () => {
                const startIdx = before.lastIndexOf('@');
                ta.value = val.slice(0, startIdx) + '@' + fp + ' ' + val.slice(cursor);
                autoGrow(ta);
                saveDraft();
                ta.focus();
              }
            })), 'file');
          }
        } catch (e) {}
      }, 150);
      return;
    }
    const sp = document.getElementById('slashPop');
    if (sp) sp.classList.remove('on');
  }

  // ---------- 7. 草稿持久化 & 历史指令回溯 (↑) ----------
  const HIST_KEY = 'ab_prompt_hist_v1';
  let histCursor = -1;

  function draftKey(id) {
    return 'ab_draft_' + curNode + '_' + curTab + '_' + (id || cur);
  }
  function saveDraft() {
    if (!cur) return;
    const ta = document.getElementById('inp');
    if (!ta) return;
    try {
      const txt = ta.value || '';
      if (!txt && !pendingAtts.length) {
        localStorage.removeItem(draftKey(cur));
      } else {
        localStorage.setItem(draftKey(cur), JSON.stringify({ text: txt, atts: pendingAtts }));
      }
    } catch (e) {}
  }
  function restoreDraft(id) {
    const ta = document.getElementById('inp');
    if (!ta || !id) return;
    try {
      const raw = localStorage.getItem(draftKey(id));
      if (raw) {
        const d = JSON.parse(raw);
        ta.value = d.text || '';
        pendingAtts = Array.isArray(d.atts) ? d.atts : [];
      } else {
        ta.value = '';
        pendingAtts = [];
      }
    } catch (e) {
      ta.value = '';
      pendingAtts = [];
    }
    autoGrow(ta);
    renderAttPreview();
  }
  function pushPromptHistory(text) {
    if (!text) return;
    try {
      let arr = JSON.parse(localStorage.getItem(HIST_KEY) || '[]');
      arr = [text].concat(arr.filter((x) => x !== text)).slice(0, 30);
      localStorage.setItem(HIST_KEY, JSON.stringify(arr));
      histCursor = -1;
    } catch (e) {}
  }

  // ---------- 8. 发送与离线队列增强（支持纯附件与附带附件发送） ----------
  function updateQueueBadge() {
    const q = loadSendQ();
    const bar = document.getElementById('queueBar');
    const cnt = document.getElementById('queueCnt');
    if (bar && cnt) {
      bar.classList.toggle('on', q.length > 0);
      cnt.textContent = String(q.length);
    }
  }

  window.openQueueModal = function () {
    const q = loadSendQ();
    const body = document.getElementById('queueBody');
    if (!body) return;
    if (!q.length) {
      body.innerHTML = '<div class="side-empty">待发送队列为空</div>';
    } else {
      body.innerHTML = `<div style="margin-bottom:10px;display:flex;justify-content:space-between;align-items:center"><span style="font-size:12px;color:var(--ink-muted)">共 ${q.length} 条待发</span><button type="button" class="ab-btn-primary" style="padding:5px 12px;font-size:12px" onclick="flushSendQueue().then(openQueueModal)">立即重发</button></div>` +
        q.map((it, idx) => (
          `<div class="ov-row" style="cursor:default"><div style="min-width:0;flex:1"><div style="font-weight:600;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(it.text || '（仅附件）')}</div><div style="font-size:11px;color:var(--ink-muted)">会话 ${esc(String(it.cid || '').slice(0, 8))} · 附件 ${(it.attachments || []).length} 个</div></div><button type="button" onclick="removeQueueItem(${idx})" style="padding:4px 9px;font-size:12px">移除</button></div>`
        )).join('');
    }
    openModal('queueModal');
  };
  window.removeQueueItem = function (idx) {
    const q = loadSendQ();
    const removed = q.splice(idx, 1)[0];
    saveSendQ(q);
    if (removed) pendingMsgs = pendingMsgs.filter((p) => p.mid !== removed.mid);
    updateQueueBadge();
    renderMsgs();
    openQueueModal();
  };

  window.send = send = async function () {
    if (!cur || sending) return;
    if (attUploading) { toast('附件仍在上传中，请稍候'); return; }
    const ta = document.getElementById('inp');
    const text = (ta.value || '').trim();
    const atts = pendingAtts.slice();
    const attIds = atts.map((a) => a.id);
    if (!text && !attIds.length) return;

    closePopMenus();
    sending = true;
    const btn = document.getElementById('sendBtn');
    btn.disabled = true;
    ta.value = '';
    pendingAtts = [];
    autoGrow(ta);
    renderAttPreview();
    saveDraft();
    if (text) pushPromptHistory(text);
    toast('发送中…');

    const mid = Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
    const sendCur = cur;
    const pend = { mid, cid: sendCur, text: text || '（已发送附件）', attachments: atts, ts: Date.now(), done: false };
    pendingMsgs.push(pend);
    renderMsgs();
    scrollToBottom(true);
    const dropPend = () => { pendingMsgs = pendingMsgs.filter((p) => p !== pend); if (cur === sendCur) renderMsgs(); };
    try {
      let j = null, lastErr = null;
      for (let attempt = 1; attempt <= 3; attempt++) {
        const ctl = new AbortController();
        const to = setTimeout(() => ctl.abort(), 40000);
        try {
          j = await api(apiBase().send, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: sendCur, content: text, mid, attachments: attIds }),
            signal: ctl.signal
          });
          lastErr = null;
          clearTimeout(to);
          break;
        } catch (e) {
          clearTimeout(to);
          lastErr = e;
          if (attempt < 3) toast(`网络不稳，重试发送（${attempt}/2）…`);
        }
      }
      if (lastErr) throw lastErr;
      if (j.ok) {
        const nextId = (j.id && j.id !== sendCur) ? j.id : sendCur;
        if (nextId !== sendCur) {
          pend.cid = nextId;
          try { localStorage.removeItem(draftKey(sendCur)); } catch (e) {}
          if (cur === sendCur) {
            cur = nextId;
            const a2aOn = document.getElementById('a2aPanel')?.classList.contains('on');
            history.replaceState(
              makeNavState(navDepth, a2aOn ? 'a2a' : '', !!(history.state && history.state.fromList)),
              '',
              buildHash(curTab, cur, curNode)
            );
          }
          loadList({ tab: curTab, expandActive: true, silent: true });
        }
        pend.done = true;
        pend.ts = Date.now();
        if (cur === nextId) renderMsgs();
        toast('已发送');
        const targetId = nextId;
        if (cur === targetId && (curTab === 'agy' || curTab === 'codex' || curTab === 'workbuddy')) {
          curLive = 'running';
          updateStopAndLiveUI();
          if (curTab === 'agy') syncSseStream();
        }
        setTimeout(() => { if (cur === targetId) loadConv(targetId, { silent: true }); }, 750);
        setTimeout(() => { if (cur === targetId) loadConv(targetId, { silent: true }); loadList({ silent: true }); }, 2400);
      } else {
        dropPend();
        toast('发送失败：' + (j.error || '未知错误'));
        ta.value = text;
        pendingAtts = atts;
        autoGrow(ta);
        renderAttPreview();
        saveDraft();
      }
    } catch (e) {
      const q = loadSendQ();
      q.push({ mid, cid: sendCur, text, attachments: attIds, url: nodePath(apiBase().send), ts: Date.now() });
      saveSendQ(q);
      updateQueueBadge();
      pend.queued = true;
      if (cur === sendCur) renderMsgs();
      toast('网络不佳，已加入发送队列，恢复后自动发送');
    } finally {
      sending = false;
      btn.disabled = false;
    }
  };

  window.flushSendQueue = flushSendQueue = async function () {
    if (flushingQ) return;
    flushingQ = true;
    try {
      let q = loadSendQ();
      while (q.length) {
        const it = q[0];
        let j;
        const ctl = new AbortController();
        const to = setTimeout(() => ctl.abort(), 40000);
        try {
          const r = await fetch(it.url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: it.cid, content: it.text, mid: it.mid, attachments: it.attachments || [] }),
            signal: ctl.signal
          });
          j = await r.json();
        } catch (e) {
          break;
        } finally {
          clearTimeout(to);
        }
        q.shift();
        saveSendQ(q);
        updateQueueBadge();
        const p = pendingMsgs.find((x) => x.mid === it.mid);
        if (j && j.ok) {
          const nextId = (j.id && j.id !== it.cid) ? j.id : it.cid;
          if (nextId !== it.cid && cur === it.cid) {
            cur = nextId;
            history.replaceState(
              makeNavState(navDepth, '', !!(history.state && history.state.fromList)),
              '',
              buildHash(curTab, cur, curNode)
            );
          }
          if (p) { p.cid = nextId; p.done = true; p.queued = false; p.ts = Date.now(); }
          if (cur === nextId) { renderMsgs(); setTimeout(() => loadConv(nextId, { silent: true }), 750); }
          loadList({ silent: true });
        } else {
          pendingMsgs = pendingMsgs.filter((x) => x.mid !== it.mid);
          if (cur === it.cid) renderMsgs();
          toast('排队消息发送失败：' + ((j && j.error) || '未知错误'));
        }
      }
    } finally {
      flushingQ = false;
      updateQueueBadge();
    }
  };

  // ---------- 9. Antigravity & WorkBuddy 模型 / 推理强度 / 模式切换 ----------
  let agyModelCache = null;
  let wbModelCache = null;
  window._resetModelCaches = function () {
    agyModelCache = null;
    wbModelCache = null;
  };

  const origLoadModelInfo = loadModelInfo;
  window.loadModelInfo = loadModelInfo = async function () {
    const modeSel = document.getElementById('modeSel');
    const ctl = document.getElementById('modelCtl');
    const selM = document.getElementById('modelSel');
    const selE = document.getElementById('effortSel');
    const ro = document.getElementById('modelRo');
    if (curTab === 'codex') {
      if (modeSel) modeSel.style.display = 'none';
      return origLoadModelInfo();
    }
    if (!ctl || !cur) return;

    if (curTab === 'workbuddy') {
      ctl.classList.add('on');
      if (selE) selE.style.display = 'none';
      try {
        if (!wbModelCache) {
          const d = await api('/api/workbuddy/models');
          if (d && d.ok) wbModelCache = d;
        }
      } catch (e) {}
      const models = (wbModelCache && wbModelCache.models) || [];
      const curInfo = await api('/api/workbuddy/model/current?id=' + encodeURIComponent(cur)).catch(() => ({}));
      const cm = curInfo.model || (window._wbModel && window._wbModel[cur]) || '';
      const cmd = curInfo.mode || '';
      if (models.length || cm) {
        if (ro) ro.style.display = 'none';
        selM.style.display = '';
        selM.innerHTML = models.map((m) => `<option value="${esc(m.id)}"${m.id === cm ? ' selected' : ''}>${esc(m.name || m.id)}</option>`).join('');
        if (cm && !models.some((m) => m.id === cm)) {
          selM.innerHTML = `<option value="${esc(cm)}" selected>${esc(cm)}</option>` + selM.innerHTML;
        }
        selM.disabled = !selM.options.length;
      } else {
        selM.style.display = 'none';
        if (ro) {
          ro.style.display = 'inline-flex';
          ro.textContent = '模型：' + (cm || '默认');
        }
      }
      if (modeSel) {
        const baseModes = [
          { id: 'craft', name: 'Craft' },
          { id: 'ask', name: 'Ask' },
          { id: 'plan', name: 'Plan' }
        ];
        if (cmd && !baseModes.some((x) => x.id === cmd)) baseModes.unshift({ id: cmd, name: cmd });
        modeSel.style.display = cmd || models.length ? '' : 'none';
        modeSel.innerHTML = baseModes.map((m) => `<option value="${esc(m.id)}"${m.id === cmd ? ' selected' : ''}>${esc(m.name)}</option>`).join('');
      }
      ctl.title = `WorkBuddy：${cm || '默认'}${cmd ? ' / ' + cmd : ''}`;
      return;
    }

    if (curTab !== 'agy') {
      if (modeSel) modeSel.style.display = 'none';
      return origLoadModelInfo();
    }
    ctl.classList.add('on');
    if (ro) ro.style.display = 'none';
    selM.style.display = '';
    selE.style.display = '';
    if (modeSel) modeSel.style.display = '';

    try {
      if (!agyModelCache) {
        const d = await api('/api/models');
        if (d && d.ok) agyModelCache = d;
      }
    } catch (e) {}
    const models = (agyModelCache && agyModelCache.models) || [];
    const modes = (agyModelCache && agyModelCache.modes) || [
      { id: 'default', name: '默认' }, { id: 'accept-edits', name: '自动改文件' },
      { id: 'auto', name: '全自动' }, { id: 'plan', name: '规划 (Plan)' }
    ];
    const curInfo = await api('/api/model/current?id=' + encodeURIComponent(cur)).catch(() => ({}));
    const cm = curInfo.model || '';
    const ce = curInfo.effort || '';
    const cmd = curInfo.mode || 'default';

    selM.innerHTML = models.map((m) => `<option value="${esc(m.id)}"${m.id === cm ? ' selected' : ''}>${esc(m.name || m.id)}</option>`).join('');
    if (cm && !models.some((m) => m.id === cm)) {
      selM.innerHTML = `<option value="${esc(cm)}" selected>${esc(cm)}</option>` + selM.innerHTML;
    }
    const chosen = models.find((m) => m.id === (selM.value || cm));
    const efforts = (chosen && chosen.efforts) || [];
    selE.innerHTML = efforts.map((e) => `<option value="${esc(e.value)}"${e.value === ce ? ' selected' : ''}>${esc(e.value)}</option>`).join('');
    if (ce && efforts.length && !efforts.some((e) => e.value === ce)) {
      selE.innerHTML = `<option value="${esc(ce)}" selected>${esc(ce)}</option>` + selE.innerHTML;
    }
    selM.disabled = !models.length;
    selE.disabled = !efforts.length;
    selE.style.display = efforts.length ? '' : 'none';

    if (modeSel) {
      modeSel.innerHTML = modes.map((m) => `<option value="${esc(m.id)}"${m.id === cmd ? ' selected' : ''}>${esc(m.name || m.id)}</option>`).join('');
    }
    ctl.title = `当前：${cm || '?'} / ${ce || '默认'} / ${cmd}`;
  };

  const origOnModelChange = onModelChange;
  window.onModelChange = onModelChange = function () {
    if (curTab === 'workbuddy') {
      applyModelUpdate();
      return;
    }
    if (curTab !== 'agy') return origOnModelChange();
    const selE = document.getElementById('effortSel');
    const models = (agyModelCache && agyModelCache.models) || [];
    const chosen = models.find((m) => m.id === document.getElementById('modelSel').value);
    const ce = selE.value;
    const efforts = (chosen && chosen.efforts) || [];
    selE.innerHTML = efforts.map((e) => `<option value="${esc(e.value)}"${e.value === ce ? ' selected' : ''}>${esc(e.value)}</option>`).join('');
    selE.style.display = efforts.length ? '' : 'none';
    selE.disabled = !efforts.length;
    applyModelUpdate();
  };

  window.onModeChange = function () {
    if (curTab === 'agy' || curTab === 'workbuddy') applyModelUpdate();
  };

  const origApplyModelUpdate = applyModelUpdate;
  window.applyModelUpdate = applyModelUpdate = async function () {
    if (curTab === 'workbuddy') {
      if (modelBusy || !cur) return;
      modelBusy = true;
      let revert = false;
      try {
        const selM = document.getElementById('modelSel');
        const modeSel = document.getElementById('modeSel');
        const model = selM && selM.style.display !== 'none' ? selM.value : '';
        const mode = modeSel && modeSel.style.display !== 'none' ? modeSel.value : '';
        const j = await api('/api/workbuddy/model/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: cur, model, mode })
        });
        if (j && j.ok) {
          toast(j.verified === false ? '已提交切换，将在下条消息生效' : 'WorkBuddy 设置已更新');
        } else {
          toast('切换失败：' + ((j && j.error) || '未知错误'));
          revert = true;
        }
      } catch (e) {
        toast('切换失败：网络异常');
        revert = true;
      } finally {
        modelBusy = false;
        if (revert) loadModelInfo();
      }
      return;
    }
    if (curTab !== 'agy') return origApplyModelUpdate();
    if (modelBusy || !cur) return;
    modelBusy = true;
    let revert = false;
    try {
      const selE = document.getElementById('effortSel');
      const model = document.getElementById('modelSel').value;
      const effort = (selE && selE.style.display !== 'none' && !selE.disabled) ? selE.value : '';
      const mode = document.getElementById('modeSel').value;
      const j = await api('/api/model/update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: cur, model, effort, mode })
      });
      if (j && j.ok) {
        toast(j.deferred ? (j.note || '已保存，将在下条消息生效') : '模型与模式已更新');
      } else {
        toast('切换失败：' + ((j && j.error) || '未知错误'));
        revert = true;
      }
    } catch (e) {
      toast('切换失败：网络异常');
      revert = true;
    } finally {
      modelBusy = false;
      if (revert) loadModelInfo();
    }
  };

  // ---------- 10. SSE 实时流式推送 ----------
  let sseSource = null;
  let sseCid = '';
  let sseState = { text: '', steps: [] };

  function closeSse() {
    if (sseSource) {
      try { sseSource.close(); } catch (e) {}
      sseSource = null;
    }
    sseCid = '';
    sseState = { text: '', steps: [] };
    const host = document.getElementById('sseStreamHost');
    if (host) host.innerHTML = '';
  }

  function renderSseStream() {
    const host = document.getElementById('sseStreamHost');
    if (!host) return;
    if (!sseState.text && !sseState.steps.length) {
      host.innerHTML = '';
      return;
    }
    const wasNear = isNearBottom();
    const stHtml = sseState.steps.length ? stepsHtml(sseState.steps) : '';
    const txtHtml = sseState.text ? `<div class="bubble">${md(sseState.text)}</div>` : '';
    host.innerHTML = `<div class="msg model"><div class="m-meta"><span class="m-role">${esc(apiBase().name)}</span><span>· 实时输出中…</span></div>${stHtml}${txtHtml}</div>`;
    decorateCodeBlocks(host);
    if (sseState.steps.length) {
      const last = sseState.steps[sseState.steps.length - 1];
      const lb = document.getElementById('liveBannerText');
      if (lb) lb.textContent = `运行中 · ${last.name}: ${last.summary || ''}`;
    }
    if (wasNear) scrollToBottom(false);
  }

  function syncSseStream() {
    if (!cur || curTab !== 'agy' || curLive !== 'running') {
      closeSse();
      return;
    }
    if (sseSource && sseCid === cur) return;
    closeSse();
    sseCid = cur;
    const targetId = cur;
    const es = new EventSource(nodePath('/api/stream/' + encodeURIComponent(targetId)));
    sseSource = es;
    es.onmessage = (ev) => {
      if (targetId !== cur) { closeSse(); return; }
      try {
        const d = JSON.parse(ev.data || '{}');
        if (d.type === 'snapshot') {
          sseState.text = d.text || '';
          sseState.steps = Array.isArray(d.steps) ? d.steps : [];
          renderSseStream();
        } else if (d.type === 'delta') {
          sseState.text += d.text || '';
          renderSseStream();
        } else if (d.type === 'step' && d.step) {
          const idx = d.step.id ? sseState.steps.findIndex((x) => x.id === d.step.id) : -1;
          if (idx >= 0) sseState.steps[idx] = Object.assign({}, sseState.steps[idx], d.step);
          else sseState.steps.push(d.step);
          sseState.steps = sseState.steps.slice(-40);
          renderSseStream();
        } else if (d.type === 'done' || d.type === 'error' || d.type === 'idle') {
          closeSse();
          if (d.type === 'error' && d.error) toast('执行错误：' + d.error);
          loadConv(targetId, { silent: true });
          loadList({ silent: true });
        }
      } catch (e) {}
    };
    es.onerror = () => {
      closeSse();
    };
  }

  // ---------- 11. 工作区抽屉 (Git Diff / 文件 / 产物) ----------
  let wsDrawerOpen = false;
  let wsTab = 'git';
  let wsFileFilter = '';

  window.toggleWsDrawer = function (force) {
    wsDrawerOpen = typeof force === 'boolean' ? force : !wsDrawerOpen;
    const dr = document.getElementById('wsDrawer');
    const btn = document.getElementById('wsBtn');
    if (dr) dr.classList.toggle('on', wsDrawerOpen);
    if (btn) btn.classList.toggle('active', wsDrawerOpen);
    if (wsDrawerOpen) refreshWsDrawer();
  };

  window.switchWsTab = function (t) {
    wsTab = t;
    document.querySelectorAll('.ws-tab').forEach((el) => el.classList.toggle('active', el.dataset.wtab === t));
    refreshWsDrawer();
  };

  window.refreshWsDrawer = async function () {
    const body = document.getElementById('wsDrawerBody');
    if (!body) return;
    if (!cur) { body.innerHTML = '<div class="side-empty">请先选择一个会话</div>'; return; }
    if (wsTab === 'git') {
      if (!curWsPath) { body.innerHTML = '<div class="side-empty">该会话未绑定本地工作区</div>'; return; }
      body.innerHTML = '<div class="side-empty">读取 Git 状态中…</div>';
      try {
        const j = await api('/api/fs/git-status?ws=' + encodeURIComponent(curWsPath));
        if (!j.ok) { body.innerHTML = `<div class="side-empty">${esc(j.error || '读取失败')}</div>`; return; }
        if (!j.is_git) { body.innerHTML = '<div class="side-empty">当前工作区不是 Git 仓库，请切换到「文件」查看。</div>'; return; }
        const files = j.files || [];
        let html = `<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px"><span class="ws-branch">🌿 ${esc(j.branch || 'HEAD')}</span><button type="button" class="hdr-pill-btn" onclick="loadWsDiff('')">查看全部 Diff</button></div>`;
        if (!files.length) {
          html += '<div class="side-empty">工作区干净，暂无未提交改动</div>';
        } else {
          html += files.map((f) => (
            `<div class="ws-file-row" onclick="loadWsDiff('${esc(f.path)}')">` +
            `<span class="ws-file-path" title="${esc(f.path)}">${esc(f.path)}</span>` +
            `<span style="font-size:11px;flex-shrink:0"><span class="ws-stat-add">+${f.added || 0}</span> <span class="ws-stat-del">-${f.deleted || 0}</span></span>` +
            `</div>`
          )).join('');
        }
        html += `<div id="wsDiffView"></div>`;
        body.innerHTML = html;
      } catch (e) { body.innerHTML = '<div class="side-empty">读取失败</div>'; }
    } else if (wsTab === 'files') {
      if (!curWsPath) { body.innerHTML = '<div class="side-empty">该会话未绑定本地工作区</div>'; return; }
      body.innerHTML = `<div style="margin-bottom:8px"><input id="wsFileSearch" type="search" value="${esc(wsFileFilter)}" placeholder="搜索工作区文件…" style="width:100%;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg-sidebar);color:var(--ink)" oninput="onWsFileSearch(this.value)"></div><div id="wsFilesList"><div class="side-empty">加载文件中…</div></div><div id="wsFilePreview"></div>`;
      loadWsFilesList();
    } else if (wsTab === 'artifacts') {
      if (curTab !== 'agy') { body.innerHTML = '<div class="side-empty">产物面板当前支持 Antigravity 会话</div>'; return; }
      body.innerHTML = '<div class="side-empty">扫描产物中…</div>';
      try {
        const j = await api('/api/artifacts/' + encodeURIComponent(cur));
        const items = (j && j.ok && j.items) || [];
        if (!items.length) { body.innerHTML = '<div class="side-empty">当前会话暂无产物文件</div>'; return; }
        body.innerHTML = items.map((it) => {
          const url = nodePath(it.url);
          const dl = url + (url.includes('?') ? '&' : '?') + 'download=1';
          return `<div class="ws-file-row" onclick="openArtifactItem('${esc(it.rel_path)}','${esc(it.kind)}','${esc(url)}')">` +
            `<span class="ws-file-path">${it.kind === 'image' ? '🖼 ' : (it.kind === 'markdown' ? '📝 ' : '📄 ')}${esc(it.rel_path)}</span>` +
            `<a href="${esc(dl)}" onclick="event.stopPropagation()" target="_blank" style="font-size:11px;color:var(--accent)">下载</a>` +
            `</div>`;
        }).join('') + `<div id="wsArtView"></div>`;
      } catch (e) { body.innerHTML = '<div class="side-empty">读取产物失败</div>'; }
    }
  };

  window.loadWsDiff = async function (file) {
    const box = document.getElementById('wsDiffView');
    if (!box) return;
    box.innerHTML = '<div class="side-empty">加载 Diff 中…</div>';
    try {
      const j = await api('/api/fs/git-diff?ws=' + encodeURIComponent(curWsPath) + '&file=' + encodeURIComponent(file || ''));
      if (!j.ok) { box.innerHTML = `<div class="side-empty">${esc(j.error || '')}</div>`; return; }
      if (!j.diff) { box.innerHTML = '<div class="side-empty">无 Diff 内容</div>'; return; }
      const insBtn = file ? `<button type="button" class="copy-code-btn" onclick="insertIntoComposer('@${esc(file)} ')">引用路径</button>` : '';
      box.innerHTML = `<div class="ws-preview-box"><div class="ws-preview-head"><span>${esc(file || '全量 Diff')}</span>${insBtn}</div><pre>${highlightCode(j.diff, 'diff')}</pre></div>`;
    } catch (e) { box.innerHTML = '<div class="side-empty">加载失败</div>'; }
  };

  let wsSearchDeb = null;
  window.onWsFileSearch = function (v) {
    wsFileFilter = v;
    clearTimeout(wsSearchDeb);
    wsSearchDeb = setTimeout(loadWsFilesList, 180);
  };
  async function loadWsFilesList() {
    const box = document.getElementById('wsFilesList');
    if (!box) return;
    try {
      const j = await api('/api/fs/files?ws=' + encodeURIComponent(curWsPath) + '&q=' + encodeURIComponent(wsFileFilter) + '&limit=50');
      const files = (j && j.ok && j.files) || [];
      box.innerHTML = files.map((fp) => (
        `<div class="ws-file-row" onclick="loadWsFilePreview('${esc(fp)}')">` +
        `<span class="ws-file-path">${esc(fp)}</span>` +
        `<button type="button" class="msg-tool-btn" onclick="event.stopPropagation();insertIntoComposer('@${esc(fp)} ')">@引用</button>` +
        `</div>`
      )).join('') || '<div class="side-empty">未匹配到文件</div>';
    } catch (e) { box.innerHTML = '<div class="side-empty">加载失败</div>'; }
  }
  window.loadWsFilePreview = async function (fp) {
    const box = document.getElementById('wsFilePreview');
    if (!box) return;
    box.innerHTML = '<div class="side-empty">读取文件中…</div>';
    try {
      const j = await api('/api/fs/read?ws=' + encodeURIComponent(curWsPath) + '&file=' + encodeURIComponent(fp));
      if (!j.ok) { box.innerHTML = `<div class="side-empty">${esc(j.error || '')}</div>`; return; }
      if (j.binary) { box.innerHTML = `<div class="side-empty">二进制文件（${fmtBytes(j.size)}），不支持纯文本预览</div>`; return; }
      const ext = (fp.split('.').pop() || '').toLowerCase();
      box.innerHTML = `<div class="ws-preview-box"><div class="ws-preview-head"><span>${esc(fp)} (${j.lines} 行)</span><button type="button" class="copy-code-btn" onclick="insertIntoComposer('@${esc(fp)} ')">@引用</button></div><pre>${highlightCode(j.content || '', ext)}</pre></div>`;
    } catch (e) { box.innerHTML = '<div class="side-empty">读取失败</div>'; }
  };
  window.openArtifactItem = async function (rel, kind, url) {
    if (kind === 'image') { openLightbox(url); return; }
    const box = document.getElementById('wsArtView');
    if (!box) return;
    if (kind === 'markdown' || rel.endsWith('.txt') || rel.endsWith('.json') || rel.endsWith('.log')) {
      try {
        const txt = await fetch(url).then((r) => r.text());
        if (kind === 'markdown') {
          box.innerHTML = `<div class="bubble" style="max-width:100%;margin-top:10px">${md(txt)}</div>`;
          decorateCodeBlocks(box);
        } else {
          box.innerHTML = `<div class="ws-preview-box"><div class="ws-preview-head"><span>${esc(rel)}</span></div><pre>${esc(txt)}</pre></div>`;
        }
      } catch (e) { toast('读取产物失败'); }
    } else {
      window.open(url, '_blank');
    }
  };

  // ---------- 12. 新建会话弹窗 ----------
  window.openNewChatModal = function () {
    const selA = document.getElementById('ncAgent');
    if (selA) selA.value = curTab;
    onNewChatAgentChange();
    openModal('newChatModal');
  };
  window.onNewChatAgentChange = async function () {
    const agent = document.getElementById('ncAgent').value;
    const agyOpts = document.getElementById('ncAgyOpts');
    const cwdWrap = document.getElementById('ncCwdWrap');
    if (agyOpts) agyOpts.style.display = agent === 'agy' ? '' : 'none';
    if (cwdWrap) cwdWrap.style.display = agent === 'workbuddy' ? 'none' : '';

    if (!tabCache[agent]) {
      await loadList({ tab: agent, silent: true }).catch(() => {});
    }
    const projs = (tabCache[agent] && tabCache[agent].projects) || [];
    const selP = document.getElementById('ncProj');
    const inp = document.getElementById('ncCwd');
    if (inp) inp.value = '';
    selP.innerHTML = (projs.length ? '' : '<option value="">（无已有项目，请填下方目录）</option>') +
      projs.map((p) => {
        let ws = cleanWsPath(p.workspace || p.path || '');
        if (!ws && p.roots && p.roots[0]) ws = cleanWsPath(p.roots[0].path || '');
        return `<option value="${esc(p.id)}" data-ws="${esc(ws)}">${esc(p.name || p.id)}</option>`;
      }).join('') +
      (agent !== 'workbuddy' ? '<option value="__custom__">自定义工作区路径…</option>' : '');
    onNewChatProjChange();
  };
  window.onNewChatProjChange = function () {
    const selP = document.getElementById('ncProj');
    const o = selP.options[selP.selectedIndex];
    const inp = document.getElementById('ncCwd');
    if (!inp) return;
    if (o && o.value === '__custom__') {
      inp.value = '';
      inp.focus();
      return;
    }
    const ws = (o && o.dataset && o.dataset.ws) || '';
    if (ws) inp.value = ws;
  };
  window.submitNewChat = async function () {
    const agent = document.getElementById('ncAgent').value;
    const proj = document.getElementById('ncProj').value;
    const cwd = (document.getElementById('ncCwd').value || '').trim();
    const mode = document.getElementById('ncMode').value;
    const btn = document.getElementById('ncSubmitBtn');
    btn.disabled = true;
    btn.textContent = '创建中…';
    try {
      const ep = AGENTS[agent] && AGENTS[agent].create;
      const body = agent === 'workbuddy' ? { project: proj } : { cwd, mode };
      const j = await api(ep, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (j && j.ok && j.id) {
        closeModal('newChatModal');
        toast('已创建新会话');
        if (curTab !== agent) {
          closeSse();
          curTab = agent;
          document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
          const tabEl = document.getElementById('tab-' + curTab);
          if (tabEl) tabEl.classList.add('active');
          loadQuota();
        }
        const wasEmpty = !cur;
        if (wasEmpty) {
          const sl = document.getElementById('sideList');
          if (sl) savedSideScroll = sl.scrollTop;
        }
        cur = j.id;
        curLive = 'idle';
        curSubagents = [];
        msgData = [];
        msgCount = 10;
        fetchLimit = 10;
        msgSignature = '';
        await loadList({ tab: agent, expandActive: true });
        ensureActiveGroupExpanded();
        renderGroups();
        pushNavState(buildHash(curTab, j.id, curNode), '', wasEmpty);
        syncLayoutState();
        await loadConv(j.id);
      } else {
        toast('创建失败：' + ((j && j.error) || '未知错误'));
      }
    } catch (e) {
      toast('创建异常');
    } finally {
      btn.disabled = false;
      btn.textContent = '创建并打开';
    }
  };

  // ---------- 13. 跨节点全局总览 & Ctrl+K 命令面板 ----------
  window.jumpToSession = async function (nodeId, tab, sid) {
    closeModal('overviewModal');
    closeModal('cmdPalette');
    if (nodeId && nodeId !== curNode) {
      curNode = nodeId;
      localStorage.setItem('bridge_node', curNode);
      const sel = document.getElementById('nodeSel');
      if (sel) sel.value = curNode;
      tabCache.agy = tabCache.codex = tabCache.workbuddy = null;
      checkAllHealth();
    }
    if (tab && AGENTS[tab] && tab !== curTab) {
      curTab = tab;
      document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
      document.getElementById('tab-' + curTab).classList.add('active');
      loadQuota();
    }
    await loadList({ tab: curTab });
    selectSession(sid);
    ensureActiveGroupExpanded();
    renderGroups();
  };

  window.openOverviewModal = function () {
    openModal('overviewModal');
    loadOverview();
  };
  window.loadOverview = async function () {
    const body = document.getElementById('overviewBody');
    if (!body) return;
    body.innerHTML = '<div class="side-empty">聚合跨节点会话状态中…</div>';
    try {
      const j = await fetch('/api/overview').then((r) => r.json());
      if (!j.ok) { body.innerHTML = `<div class="side-empty">${esc(j.error || '读取失败')}</div>`; return; }
      const nodesHtml = (j.nodes || []).map((n) => {
        const dot = (ok) => `<span class="health-dot ${ok ? 'ok' : 'bad'}" style="display:inline-block"></span>`;
        return `<div class="ov-node-card"><div style="font-weight:700;margin-bottom:6px">${esc(n.name)} <span style="font-size:11px;color:var(--ink-muted)">${n.remote ? '远端' : '本机'}</span></div>` +
          `<div style="font-size:12px;display:flex;gap:10px;flex-wrap:wrap">` +
          `<span>${dot(n.health.agy)} AGY (${n.counts.agy})</span>` +
          `<span>${dot(n.health.codex)} Codex (${n.counts.codex})</span>` +
          `<span>${dot(n.health.workbuddy)} WB (${n.counts.workbuddy})</span>` +
          `</div></div>`;
      }).join('');
      const rowHtml = (r) => `<div class="ov-row" onclick="jumpToSession('${esc(r.node)}','${esc(r.tab)}','${esc(r.id)}')"><div style="min-width:0;flex:1"><div style="font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.title)}</div><div style="font-size:11.5px;color:var(--ink-muted)">${esc(r.node_name)} · ${esc(r.tab.toUpperCase())}${r.project ? ' · ' + esc(r.project) : ''}</div></div><span style="font-size:11px;color:var(--ink-muted);flex-shrink:0">${esc(relTime(r.lastMsgTs, r.lm))}</span></div>`;
      body.innerHTML =
        `<div class="ov-nodes">${nodesHtml}</div>` +
        `<div style="font-weight:700;margin:8px 0 6px">🟢 进行中任务（${(j.running || []).length}）</div>` +
        ((j.running || []).map(rowHtml).join('') || '<div style="font-size:12px;color:var(--ink-muted);margin-bottom:10px">暂无运行中会话</div>') +
        ((j.blocked_goals || []).length ? `<div style="font-weight:700;margin:10px 0 6px;color:var(--warn-ink)">⚠ 目标/额度受限</div>` + j.blocked_goals.map(rowHtml).join('') : '') +
        `<div style="font-weight:700;margin:10px 0 6px">🕒 最近活跃</div>` +
        (j.recent || []).slice(0, 12).map(rowHtml).join('');
    } catch (e) { body.innerHTML = '<div class="side-empty">加载失败</div>'; }
  };

  window.openCmdPalette = function () {
    openModal('cmdPalette');
    const inp = document.getElementById('cmdInput');
    if (inp) { inp.value = ''; inp.focus(); }
    renderCmdPalette();
  };
  window.renderCmdPalette = function () {
    const q = ((document.getElementById('cmdInput') || {}).value || '').trim().toLowerCase();
    const list = document.getElementById('cmdList');
    if (!list) return;
    const cmds = [
      { label: '＋ 新建 Coding 会话', sub: 'Action', fn: () => { closeModal('cmdPalette'); openNewChatModal(); } },
      { label: '🌐 跨节点全局总览', sub: 'Action', fn: () => { closeModal('cmdPalette'); openOverviewModal(); } },
      { label: '📁 打开工作区变更 / 产物', sub: 'Action', fn: () => { closeModal('cmdPalette'); toggleWsDrawer(true); } },
      { label: '🔔 盯梢与 A2A 联调', sub: 'Action', fn: () => { closeModal('cmdPalette'); openA2A(); } },
      { label: '🌓 切换浅色/深色主题', sub: 'Action', fn: () => { closeModal('cmdPalette'); toggleTheme(); } },
    ];
    const items = [];
    cmds.forEach((c) => {
      if (!q || c.label.toLowerCase().includes(q)) items.push(c);
    });
    Object.keys(AGENTS).forEach((t) => {
      const d = tabCache[t];
      ((d && d.all) || []).forEach((s) => {
        const hay = `${s.title || ''} ${s.project || ''} ${t}`.toLowerCase();
        if (!q || hay.includes(q)) {
          items.push({
            label: s.title || s.id,
            sub: `${AGENTS[t].name}${s.project ? ' · ' + s.project : ''}`,
            fn: () => jumpToSession(curNode, t, s.id)
          });
        }
      });
    });
    list.innerHTML = items.slice(0, 30).map((it, i) => (
      `<button type="button" class="pop-item" data-ci="${i}"><span>${esc(it.label)}</span><span class="pop-sub">${esc(it.sub)}</span></button>`
    )).join('') || '<div class="side-empty">无匹配项</div>';
    list.querySelectorAll('.pop-item').forEach((btn, i) => { btn.onclick = items[i].fn; });
  };

  // ---------- 14. PC 宽屏分屏 + 侧栏拖拽调宽/折叠 + 桌面通知 ----------
  let splitTarget = null; // {node, tab, id, title}
  window.toggleSplitPane = function (force) {
    const pane = document.getElementById('splitPane');
    const btn = document.getElementById('splitBtn');
    if (!pane) return;
    const on = typeof force === 'boolean' ? force : !pane.classList.contains('on');
    pane.classList.toggle('on', on);
    if (btn) btn.classList.toggle('active', on);
    if (on && !splitTarget && cur) pinCurrentToSplit();
    else if (on && splitTarget) refreshSplitPane();
  };
  window.pinCurrentToSplit = function () {
    if (!cur) return;
    splitTarget = {
      node: curNode,
      tab: curTab,
      id: cur,
      title: (document.getElementById('chatTitle') || {}).textContent || cur.slice(0, 8)
    };
    const t = document.getElementById('splitTitle');
    const s = document.getElementById('splitSub');
    if (t) t.textContent = splitTarget.title;
    if (s) s.textContent = `${AGENTS[splitTarget.tab].name} · ${splitTarget.node}`;
    refreshSplitPane();
  };
  window.refreshSplitPane = async function () {
    if (!splitTarget) return;
    const box = document.getElementById('splitMsgs');
    if (!box) return;
    const base = splitTarget.node === 'local' ? '/api' : '/api/n/' + encodeURIComponent(splitTarget.node);
    const ep = splitTarget.tab === 'codex' ? `${base}/codex/transcript/${encodeURIComponent(splitTarget.id)}?limit=12`
      : splitTarget.tab === 'workbuddy' ? `${base}/workbuddy/transcript/${encodeURIComponent(splitTarget.id)}?limit=12`
      : `${base}/transcript/${encodeURIComponent(splitTarget.id)}?limit=12`;
    try {
      const j = await fetch(ep).then((r) => r.json());
      if (j && j.ok) {
        box.innerHTML = (j.messages || []).map((m) => (
          `<div class="msg ${m.role === 'user' ? 'user' : 'model'}"><div class="m-meta"><span class="m-role">${m.role === 'user' ? '你' : esc(AGENTS[splitTarget.tab].name)}</span></div><div class="bubble" style="max-width:96%">${md(m.text || '')}</div></div>`
        )).join('') || '<div class="side-empty">暂无记录</div>';
        decorateCodeBlocks(box);
        box.scrollTop = box.scrollHeight;
      }
    } catch (e) {}
  };
  window.sendSplit = async function () {
    if (!splitTarget) return;
    const inp = document.getElementById('splitInp');
    const text = (inp.value || '').trim();
    if (!text) return;
    inp.value = '';
    const base = splitTarget.node === 'local' ? '/api' : '/api/n/' + encodeURIComponent(splitTarget.node);
    const ep = splitTarget.tab === 'codex' ? `${base}/codex/send` : splitTarget.tab === 'workbuddy' ? `${base}/workbuddy/send` : `${base}/send`;
    try {
      const j = await fetch(ep, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: splitTarget.id, content: text, mid: 'sp_' + Date.now().toString(36) })
      }).then((r) => r.json());
      toast(j && j.ok ? '分屏指令已发送' : ('发送失败：' + ((j && j.error) || '')));
      setTimeout(refreshSplitPane, 900);
    } catch (e) { toast('分屏发送异常'); }
  };

  window.toggleSidebarCollapsed = function (force) {
    const sb = document.getElementById('sidebar');
    if (!sb) return;
    const col = typeof force === 'boolean' ? force : !sb.classList.contains('collapsed');
    sb.classList.toggle('collapsed', col);
    document.body.classList.toggle('side-collapsed', col);
    try { localStorage.setItem('ab_side_collapsed', col ? '1' : '0'); } catch (e) {}
  };

  const NOTIFY_KEY = 'ab_desktop_notify';
  window.toggleDesktopNotify = async function () {
    if (!('Notification' in window)) { toast('当前浏览器不支持桌面通知'); return; }
    const curOn = localStorage.getItem(NOTIFY_KEY) === '1';
    if (!curOn && Notification.permission !== 'granted') {
      const p = await Notification.requestPermission();
      if (p !== 'granted') { toast('未授予通知权限'); return; }
    }
    localStorage.setItem(NOTIFY_KEY, curOn ? '0' : '1');
    updateNotifyBtn();
    toast(curOn ? '已关闭桌面通知' : '已开启桌面通知');
  };
  function updateNotifyBtn() {
    const btn = document.getElementById('notifToggleBtn');
    if (!btn) return;
    const on = localStorage.getItem(NOTIFY_KEY) === '1' && ('Notification' in window) && Notification.permission === 'granted';
    btn.textContent = on ? '已开启 ✓' : '开启通知';
  }
  const prevRunningMap = new Map();
  function checkFinishNotifications(tab, sessions) {
    if (localStorage.getItem(NOTIFY_KEY) !== '1' || !('Notification' in window) || Notification.permission !== 'granted') return;
    (sessions || []).forEach((s) => {
      const k = curNode + '|' + tab + '|' + s.id;
      const isRun = s.live === 'running' || s.live === 'inProgress';
      if (prevRunningMap.get(k) === true && !isRun && document.hidden) {
        const n = new Notification(`${AGENTS[tab].name} 任务已完成`, { body: s.title || s.id });
        n.onclick = () => { window.focus(); jumpToSession(curNode, tab, s.id); };
      }
      prevRunningMap.set(k, isRun);
    });
  }

  // ---------- 15. 移动端专项：Bottom Sheet、键盘适配、左滑返回、搜索切换 ----------
  window.toggleMobileSearch = function () {
    const box = document.getElementById('sideSearchBox');
    if (!box) return;
    const open = box.classList.toggle('mobile-open');
    if (open) {
      const inp = document.getElementById('searchInput');
      if (inp) inp.focus();
    } else {
      clearSearch();
    }
  };

  window.openMobileSheet = function () {
    const body = document.getElementById('mobileSheetBody');
    if (!body) return;
    const selM = document.getElementById('modelSel');
    const selE = document.getElementById('effortSel');
    const selMd = document.getElementById('modeSel');
    let modelHtml = '';
    if (curTab === 'agy' || curTab === 'codex' || curTab === 'workbuddy') {
      const hasM = selM && selM.style.display !== 'none' && selM.options.length;
      const hasE = selE && selE.style.display !== 'none' && selE.options.length;
      const hasMd = (curTab === 'agy' || curTab === 'workbuddy') && selMd && selMd.style.display !== 'none' && selMd.options.length;
      if (hasM || hasMd) {
        modelHtml = `<div style="margin:8px 0 12px;padding:10px;border:1px solid var(--line);border-radius:10px;background:var(--bg-sidebar)">` +
          `<div style="font-size:12px;font-weight:700;margin-bottom:6px;color:var(--ink-muted)">模型与模式</div>` +
          (hasM ? `<select id="msModel" style="width:100%;height:38px;margin-bottom:6px;border-radius:8px;border:1px solid var(--line);background:var(--bg-surface);color:var(--ink);padding:0 8px">${selM.innerHTML}</select>` : '') +
          (hasE ? `<select id="msEffort" style="width:100%;height:38px;margin-bottom:6px;border-radius:8px;border:1px solid var(--line);background:var(--bg-surface);color:var(--ink);padding:0 8px">${selE.innerHTML}</select>` : '') +
          (hasMd ? `<select id="msMode" style="width:100%;height:38px;border-radius:8px;border:1px solid var(--line);background:var(--bg-surface);color:var(--ink);padding:0 8px">${selMd.innerHTML}</select>` : '') +
          `<button type="button" class="ab-btn-primary" style="width:100%;margin-top:8px" onclick="applyMobileModelSheet()">应用设置</button></div>`;
      }
    }
    body.innerHTML =
      `<div class="ab-sheet-grip"></div>` +
      modelHtml +
      `<button type="button" class="ab-sheet-btn" onclick="closeSheet('mobileSheet');switchWsTab('git');toggleWsDrawer(true)"><span>📁 查看工作区 Git 变更</span><span>›</span></button>` +
      `<button type="button" class="ab-sheet-btn" onclick="closeSheet('mobileSheet');switchWsTab('files');toggleWsDrawer(true)"><span>📄 浏览工作区文件</span><span>›</span></button>` +
      `<button type="button" class="ab-sheet-btn" onclick="closeSheet('mobileSheet');switchWsTab('artifacts');toggleWsDrawer(true)"><span>✨ 查看会话产物</span><span>›</span></button>` +
      `<button type="button" class="ab-sheet-btn" onclick="closeSheet('mobileSheet');manualRefresh()"><span>🔄 刷新当前对话</span><span>›</span></button>` +
      (curWsPath ? `<button type="button" class="ab-sheet-btn" onclick="closeSheet('mobileSheet');copyPlainText('${esc(curWsPath)}','工作区路径已复制')"><span>📋 复制工作区路径</span><span style="font-size:11px;color:var(--ink-muted)">${esc(curWsPath.slice(-24))}</span></button>` : '') +
      `<button type="button" class="ab-sheet-btn" onclick="closeSheet('mobileSheet')"><span>关闭</span></button>`;
    document.getElementById('mobileSheet').classList.add('on');
  };

  window.applyMobileModelSheet = function () {
    const mm = document.getElementById('msModel');
    const me = document.getElementById('msEffort');
    const mmd = document.getElementById('msMode');
    if (mm) document.getElementById('modelSel').value = mm.value;
    if (me) document.getElementById('effortSel').value = me.value;
    if (mmd && document.getElementById('modeSel')) document.getElementById('modeSel').value = mmd.value;
    closeSheet('mobileSheet');
    applyModelUpdate();
  };

  // ---------- 16. 包装原有关键生命周期函数 ----------
  const origSessionItemHtml = sessionItemHtml;
  window.sessionItemHtml = sessionItemHtml = function (s) {
    let h = origSessionItemHtml(s);
    const rt = relTime(s.lastMsgTs, s.lm);
    if (rt) {
      h = h.replace('<span class="s-arrow">', `<span class="s-time">${esc(rt)}</span><span class="s-arrow">`);
    }
    return h;
  };

  const origUpdateHeaderMeta = updateHeaderMeta;
  window.updateHeaderMeta = updateHeaderMeta = function (j) {
    curWsPath = cleanWsPath((j && j.ws) || '');
    origUpdateHeaderMeta(j);
  };

  const origLoadConv = loadConv;
  window.loadConv = loadConv = async function (id, opt = {}) {
    if (!opt.silent) restoreDraft(id);
    await origLoadConv(id, opt);
    if (id === cur) syncSseStream();
  };

  const origLoadList = loadList;
  window.loadList = loadList = async function (opt = {}) {
    await origLoadList(opt);
    const t = opt.tab || curTab;
    if (tabCache[t] && tabCache[t].all) {
      checkFinishNotifications(t, tabCache[t].all);
    }
  };

  const origApi = api;
  window.api = api = async function (path, opt) {
    const j = await origApi(path, opt);
    try {
      if (typeof path === 'string' && path.includes('/transcript/') && !path.includes('&idx=') && j && j.ok) {
        const lb = document.getElementById('liveBannerText');
        if (lb && !sseSource) {
          if (Array.isArray(j.liveSteps) && j.liveSteps.length) {
            const last = j.liveSteps[j.liveSteps.length - 1];
            lb.textContent = `运行中 · ${last.name || '步骤'}${last.summary ? ': ' + last.summary : ''}`;
          } else {
            lb.textContent = '会话运行中，自动拉取最新回复…';
          }
        }
      }
    } catch (e) {}
    return j;
  };

  const origSwitchTab = switchTab;
  window.switchTab = switchTab = function (t) {
    closeSse();
    origSwitchTab(t);
  };

  const origBackToList = backToList;
  window.backToList = backToList = function () {
    closeSse();
    if (wsDrawerOpen) toggleWsDrawer(false);
    origBackToList();
  };

  const origLoadA2ALinks = loadA2ALinks;
  window.loadA2ALinks = loadA2ALinks = async function () {
    await origLoadA2ALinks();
    const box = document.getElementById('a2aLinks');
    if (!box) return;
    // 为每条联调链路补充一键查看两端原始会话按钮
    fetch('/api/a2a/links').then((r) => r.json()).then((j) => {
      const links = (j && j.links) || [];
      const cards = box.querySelectorAll('.a2a-node');
      links.forEach((l, i) => {
        const card = cards[i];
        if (!card || card.dataset.jumpAdded) return;
        card.dataset.jumpAdded = '1';
        const row = document.createElement('div');
        row.style.cssText = 'margin-top:6px;display:flex;gap:6px;flex-wrap:wrap';
        ['a', 'b'].forEach((side) => {
          const ref = l[side];
          if (!ref) return;
          const b = document.createElement('button');
          b.type = 'button';
          b.textContent = `查看 ${side.toUpperCase()} 端 (${ref.name})`;
          b.style.fontSize = '11.5px';
          b.onclick = () => { closeA2A(); jumpToSession(ref.node, ref.tab, ref.id); };
          row.appendChild(b);
        });
        card.appendChild(row);
      });
    }).catch(() => {});
  };

  // ---------- 17. DOM 事件绑定与初始化 ----------
  window.addEventListener('DOMContentLoaded', () => {
    updateQueueBadge();
    updateNotifyBtn();

    // 恢复侧栏宽度与折叠状态
    const sb = document.getElementById('sidebar');
    try {
      const savedW = Number(localStorage.getItem('ab_side_w') || 0);
      if (sb && savedW >= 240 && savedW <= 560 && !isMobile()) {
        sb.style.width = savedW + 'px';
        sb.style.flex = `0 0 ${savedW}px`;
      }
      if (localStorage.getItem('ab_side_collapsed') === '1' && !isMobile()) {
        toggleSidebarCollapsed(true);
      }
    } catch (e) {}

    // 侧栏拖拽调宽
    const handle = document.getElementById('sideResize');
    if (handle && sb) {
      handle.addEventListener('mousedown', (e) => {
        e.preventDefault();
        sb.classList.add('resizing');
        handle.classList.add('active');
        const onMove = (ev) => {
          const w = Math.max(240, Math.min(540, ev.clientX));
          sb.style.width = w + 'px';
          sb.style.flex = `0 0 ${w}px`;
        };
        const onUp = () => {
          sb.classList.remove('resizing');
          handle.classList.remove('active');
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onUp);
          try { localStorage.setItem('ab_side_w', String(sb.getBoundingClientRect().width)); } catch (err) {}
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
      });
    }

    // 文件选择监听
    ['fileInpImg', 'fileInpCam', 'fileInpAny'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('change', () => uploadFiles(el.files));
    });

    // 输入框草稿保存、自动补全、剪贴板粘贴图片、↑ 回溯历史
    const inp = document.getElementById('inp');
    if (inp) {
      inp.addEventListener('input', () => { saveDraft(); handleAutocompleteInput(); });
      inp.addEventListener('paste', (e) => {
        const dt = e.clipboardData;
        if (!dt) return;
        const files = [];
        for (const it of (dt.items || [])) {
          if (it.kind === 'file') {
            const f = it.getAsFile();
            if (f) files.push(f);
          }
        }
        if (files.length) {
          e.preventDefault();
          uploadFiles(files);
        }
      });
      inp.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowUp' && !inp.value && !isCoarsePointer()) {
          try {
            const arr = JSON.parse(localStorage.getItem(HIST_KEY) || '[]');
            if (arr.length) {
              e.preventDefault();
              histCursor = Math.min(arr.length - 1, histCursor + 1);
              inp.value = arr[histCursor];
              autoGrow(inp);
            }
          } catch (err) {}
        }
      });
    }

    // 拖拽文件上传
    let dragDepth = 0;
    const ov = document.getElementById('dropOverlay');
    document.addEventListener('dragenter', (e) => {
      if (!cur) return;
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
        dragDepth++;
        if (ov) ov.classList.add('on');
      }
    });
    document.addEventListener('dragover', (e) => {
      if (cur && e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) e.preventDefault();
    });
    document.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth && ov) ov.classList.remove('on');
    });
    document.addEventListener('drop', (e) => {
      dragDepth = 0;
      if (ov) ov.classList.remove('on');
      if (cur && e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        e.preventDefault();
        uploadFiles(e.dataTransfer.files);
      }
    });

    // 点击外部关闭浮层菜单
    document.addEventListener('click', (e) => {
      if (!e.target.closest || (!e.target.closest('#composerWrap'))) closePopMenus();
    });

    // Ctrl+K 打开全局命令面板 / Esc 关闭弹窗
    window.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        e.stopImmediatePropagation();
        openCmdPalette();
      } else if (e.key === 'Escape') {
        closePopMenus();
        ['cmdPalette', 'overviewModal', 'newChatModal', 'queueModal', 'codeFullModal'].forEach(closeModal);
        const lb = document.getElementById('imgLightbox');
        if (lb) lb.classList.remove('on');
      }
    }, true);

    // 移动端软键盘高度跟随
    if (window.visualViewport) {
      const syncKb = () => {
        if (!isMobile()) {
          document.documentElement.style.setProperty('--kb-offset', '0px');
          return;
        }
        const vv = window.visualViewport;
        const kb = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
        document.documentElement.style.setProperty('--kb-offset', kb + 'px');
      };
      window.visualViewport.addEventListener('resize', syncKb);
      window.visualViewport.addEventListener('scroll', syncKb);
    }

    // 移动端左边缘右滑返回列表
    const chatPane = document.getElementById('chatPane');
    if (chatPane) {
      let sx = 0, sy = 0, edge = false;
      chatPane.addEventListener('touchstart', (e) => {
        const t = e.touches && e.touches[0];
        if (!t || !isMobile()) { edge = false; return; }
        edge = t.clientX < 28;
        sx = t.clientX;
        sy = t.clientY;
      }, { passive: true });
      chatPane.addEventListener('touchend', (e) => {
        if (!edge || !isMobile()) return;
        const t = e.changedTouches && e.changedTouches[0];
        if (!t) return;
        const dx = t.clientX - sx;
        const dy = Math.abs(t.clientY - sy);
        if (dx > 75 && dy < 48) backToList();
        edge = false;
      }, { passive: true });
    }
  });
})();
