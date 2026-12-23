/* ==========================================================================
   Agent Bridge Internal UI Component Library (window.ABUI)
   Provides: Design System version, canonical SVG ICONS & brandLogo helpers,
   HTML component builders, and shared UI controllers (toast, tooltip,
   modal, sheet, lightbox, popover, theme).
   ========================================================================== */
(function () {
  'use strict';

  const VERSION = '7.26';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[c]));
  }

  /* ------------------------------------------------------------------------
     1. Canonical SVG Icon Registry
     ------------------------------------------------------------------------ */
  const ICONS = {
    sendUp: { sw: 2.2, body: '<line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/>' },
    stopSq: { fill: 'currentColor', sw: 0, body: '<rect x="4" y="4" width="16" height="16" rx="3.2"/>' },
    copy: { body: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>' },
    check: { sw: 2.4, body: '<polyline points="20 6 9 17 4 12"/>' },
    clock: { sw: 2.1, body: '<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/>' },
    chevRight: { sw: 2.3, body: '<polyline points="9 18 15 12 9 6"/>' },
    chevDown: { sw: 2.3, body: '<polyline points="6 9 12 15 18 9"/>' },
    chevUp: { sw: 2.3, body: '<polyline points="18 15 12 9 6 15"/>' },
    chevLeft: { sw: 2.2, body: '<polyline points="15 18 9 12 15 6"/>' },
    sliders: { body: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>' },
    split: { body: '<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="12" y1="3" x2="12" y2="21"/>' },
    target: { body: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/>' },
    moreH: { body: '<circle cx="5" cy="12" r="1.5" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.5" fill="currentColor" stroke="none"/>' },
    moreV: { body: '<circle cx="12" cy="12" r="1.5"/><circle cx="12" cy="5" r="1.5"/><circle cx="12" cy="19" r="1.5"/>' },
    arrowUp: { sw: 2.2, body: '<line x1="12" y1="19" x2="12" y2="5"/><polyline points="6 11 12 5 18 11"/>' },
    arrowDown: { sw: 2.2, body: '<line x1="12" y1="5" x2="12" y2="19"/><polyline points="6 13 12 19 18 13"/>' },
    sun: { body: '<circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/>' },
    moon: { body: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>' },
    grip: { fill: 'currentColor', sw: 0, body: '<circle cx="9" cy="6" r="1.5"/><circle cx="15" cy="6" r="1.5"/><circle cx="9" cy="12" r="1.5"/><circle cx="15" cy="12" r="1.5"/><circle cx="9" cy="18" r="1.5"/><circle cx="15" cy="18" r="1.5"/>' },
    edit: { body: '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/>' },
    trash: { body: '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>' },
    quote: { body: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>' },
    fullscreen: { body: '<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>' },
    download: { body: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>' },
    exec: { sw: 2.1, body: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>' },
    plan: { body: '<circle cx="12" cy="12" r="9"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>' },
    folder: { body: '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>' },
    folderClosed: { sw: 1.75, body: '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>' },
    folderOpen: { sw: 1.75, body: '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2"/>' },
    pin: { body: '<line x1="12" y1="17" x2="12" y2="22"/><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/>' },
    inboxGroup: { sw: 1.75, body: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>' },
    checkAll: { body: '<path d="M18 6 7 17l-5-5"/><path d="m22 10-7.5 7.5L13 16"/>' },
    plus: { sw: 2.2, body: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>' },
    close: { sw: 2.2, body: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>' },
    archive: { body: '<polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5" rx="1"/><line x1="10" y1="12" x2="14" y2="12"/>' },
    unarchive: { body: '<polyline points="17 11 12 6 7 11"/><line x1="12" y1="6" x2="12" y2="18"/><rect x="3" y="3" width="18" height="18" rx="2" opacity="0.35"/>' },
    clip: { body: '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>' },
    file: { body: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>' },
    image: { body: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/>' },
    video: { body: '<rect x="2" y="4" width="20" height="16" rx="2.5"/><polygon points="10 8.5 16 12 10 15.5 10 8.5" fill="currentColor" stroke="none"/>' },
    audio: { body: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>' },
    eye: { body: '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>' },
    camera: { body: '<path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/>' },
    cmd: { body: '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>' },
    tool: { body: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>' },
    thought: { body: '<path d="M12 2L14.8 8.2L21 11L14.8 13.8L12 20L9.2 13.8L3 11L9.2 8.2L12 2Z"/>' },
    code: { body: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>' },
    newChat: { sw: 1.85, body: '<path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.375 2.625a2.121 2.121 0 1 1 3 3L12 15l-4 1 1-4Z"/>' },
    bell: { body: '<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>' },
    refresh: { body: '<polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>' },
    grid: { body: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>' },
    search: { body: '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>' },
    minimize: { body: '<polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/>' },
    panelLeftOpen: { body: '<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/><polyline points="13 9 16 12 13 15"/>' },
    panelLeftClose: { body: '<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/><polyline points="15 15 12 12 15 9"/>' },
    info: { body: '<circle cx="12" cy="12" r="9"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>' },
    play: { fill: 'currentColor', sw: 0, body: '<polygon points="6 4 20 12 6 20 6 4"/>' },
    pause: { body: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>' },
    spin: { sw: 2.2, body: '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>' },
    external: { body: '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>' },
    shuffle: { body: '<polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/>' },
    warn: { body: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>' },
    list: { body: '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>' },
    help: { body: '<circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/>' },
    waitCircle: { body: '<circle cx="12" cy="12" r="8"/>' },
    skip: { body: '<polyline points="13 17 18 12 13 7"/><polyline points="6 17 11 12 6 7"/>' },
    home: { body: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h4v-6h4v6h4a1 1 0 0 0 1-1V9.5"/>' },
    push: { sw: 2.1, body: '<path d="M22 2L11 13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>' },
    cancelCircle: { sw: 2.1, body: '<circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>' },
    github: { fill: 'currentColor', sw: 0, body: '<path d="M12 2C6.48 2 2 6.58 2 12.23c0 4.52 2.87 8.35 6.84 9.7.5.1.68-.22.68-.49 0-.24-.01-.88-.01-1.73-2.78.62-3.37-1.37-3.37-1.37-.45-1.18-1.11-1.5-1.11-1.5-.91-.64.07-.62.07-.62 1 .07 1.53 1.06 1.53 1.06.89 1.57 2.34 1.12 2.91.85.09-.66.35-1.12.63-1.37-2.22-.26-4.56-1.14-4.56-5.07 0-1.12.39-2.04 1.03-2.76-.1-.26-.45-1.31.1-2.72 0 0 .84-.28 2.75 1.05A9.38 9.38 0 0 1 12 6.84c.85 0 1.71.12 2.51.35 1.91-1.33 2.75-1.05 2.75-1.05.55 1.41.2 2.46.1 2.72.64.72 1.03 1.64 1.03 2.76 0 3.94-2.34 4.81-4.57 5.06.36.32.68.94.68 1.9 0 1.37-.01 2.48-.01 2.81 0 .27.18.59.69.49A10.22 10.22 0 0 0 22 12.23C22 6.58 17.52 2 12 2z"/>' },
    at: { body: '<circle cx="12" cy="12" r="4"/><path d="M16 8v5a3 3 0 0 0 6 0v-1a10 10 0 1 0-3.92 7.94"/>' },
    pulse: { body: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>' },
    undo: { body: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>' },
    queueAdd: { body: '<path d="M3 6h10"/><path d="M3 12h7"/><path d="M3 18h7"/><path d="M14 15h7"/><path d="m18 12 3 3-3 3"/>' },
    badgeOffline: { vb: '0 0 12 12', sw: 2.2, body: '<line x1="2.5" y1="6" x2="9.5" y2="6"/>' },
    badgeAttn: { vb: '0 0 12 12', sw: 2.2, body: '<line x1="6" y1="2.5" x2="6" y2="6.6"/><circle cx="6" cy="9.4" r="0.6" fill="currentColor" stroke="none"/>' },
  };

  function icon(name, opts) {
    const def = ICONS[name];
    if (!def) return '';
    const o = opts || {};
    const size = o.size != null ? o.size : 14;
    const vb = o.vb || def.vb || '0 0 24 24';
    const fill = o.fill !== undefined ? o.fill : (def.fill || 'none');
    const sw = o.strokeWidth !== undefined ? o.strokeWidth : (def.sw !== undefined ? def.sw : 2);
    const strokeAttrs = sw > 0
      ? ` stroke="currentColor" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"`
      : '';
    const clsAttr = o.className ? ` class="${esc(o.className)}"` : '';
    const styleParts = [];
    if (o.color) styleParts.push(`color:${o.color}`);
    if (o.style) styleParts.push(o.style);
    const styleAttr = styleParts.length ? ` style="${esc(styleParts.join(';'))}"` : '';
    return `<svg viewBox="${vb}" width="${size}" height="${size}" fill="${fill}"${strokeAttrs}${clsAttr}${styleAttr}>${def.body}</svg>`;
  }

  function brandLogo(agent, opts) {
    const o = opts || {};
    const sizeCls = o.size === 'sm' ? 'brand-logo sm' : 'brand-logo';
    const file = agent === 'codex'
      ? `codex.png?v=${VERSION}`
      : (agent === 'workbuddy' ? `workbuddy.svg?v=${VERSION}` : `antigravity.svg?v=${VERSION}`);
    return `<img class="${sizeCls}" src="/static/brands/${file}" alt="" draggable="false">`;
  }

  /* ------------------------------------------------------------------------
     2. HTML Component Builders
     ------------------------------------------------------------------------ */
  function iconButton(opts) {
    const o = opts || {};
    const tag = o.tag === 'a' ? 'a' : 'button';
    const cls = ['icon-btn', o.size || '', o.variant || '', o.className || ''].filter(Boolean).join(' ');
    const icoHtml = o.iconHtml != null
      ? o.iconHtml
      : icon(o.icon, { size: o.iconSize != null ? o.iconSize : (o.size === 'sm' ? 14 : 15), strokeWidth: o.strokeWidth });
    const parts = [
      tag === 'button' ? 'type="button"' : `href="${esc(o.href || '#')}"`,
      `class="${esc(cls)}"`,
    ];
    if (o.id) parts.push(`id="${esc(o.id)}"`);
    if (o.title) parts.push(`title="${esc(o.title)}"`);
    if (o.ariaLabel || o.title) parts.push(`aria-label="${esc(o.ariaLabel || o.title)}"`);
    if (o.onclick) parts.push(`onclick="${esc(o.onclick)}"`);
    if (o.disabled && tag === 'button') parts.push('disabled');
    if (o.style) parts.push(`style="${esc(o.style)}"`);
    if (tag === 'a' && o.target) parts.push(`target="${esc(o.target)}"`);
    if (tag === 'a' && o.rel) parts.push(`rel="${esc(o.rel)}"`);
    if (o.attrs) parts.push(o.attrs);
    return `<${tag} ${parts.join(' ')}>${icoHtml}${o.badgeHtml || ''}</${tag}>`;
  }

  function button(opts) {
    const o = opts || {};
    const cls = ['ab-btn', o.variant || '', o.size || '', o.className || ''].filter(Boolean).join(' ');
    const parts = ['type="button"', `class="${esc(cls)}"`];
    if (o.id) parts.push(`id="${esc(o.id)}"`);
    if (o.title) parts.push(`title="${esc(o.title)}"`);
    if (o.ariaLabel) parts.push(`aria-label="${esc(o.ariaLabel)}"`);
    if (o.onclick) parts.push(`onclick="${esc(o.onclick)}"`);
    if (o.disabled) parts.push('disabled');
    if (o.style) parts.push(`style="${esc(o.style)}"`);
    if (o.attrs) parts.push(o.attrs);
    const icoHtml = o.icon ? icon(o.icon, { size: o.iconSize != null ? o.iconSize : 14 }) : (o.iconHtml || '');
    return `<button ${parts.join(' ')}>${icoHtml}${o.label ? `<span>${esc(o.label)}</span>` : ''}</button>`;
  }

  function menuItem(opts) {
    const o = opts || {};
    const variant = o.variant || 'opt';
    const baseCls = variant === 'more' ? 'hm-more-item' : (variant === 'pop' ? 'pop-item' : 'mp-opt');
    const cls = [baseCls, o.active ? 'active' : '', o.danger ? 'danger' : '', o.className || ''].filter(Boolean).join(' ');
    const parts = ['type="button"', `class="${esc(cls)}"`];
    if (o.id) parts.push(`id="${esc(o.id)}"`);
    if (o.title) parts.push(`title="${esc(o.title)}"`);
    if (o.onclick) parts.push(`onclick="${esc(o.onclick)}"`);
    if (o.disabled) parts.push('disabled');
    if (o.attrs) parts.push(o.attrs);

    const icoHtml = o.iconHtml != null ? o.iconHtml : (o.icon ? icon(o.icon, { size: o.iconSize != null ? o.iconSize : 14 }) : '');
    let leftHtml = '';
    if (icoHtml || variant === 'pop') {
      leftHtml = `<span class="dd-opt-row">${icoHtml}<span>${esc(o.label || '')}</span></span>`;
    } else if (variant === 'opt') {
      leftHtml = `<span class="mp-opt-name">${esc(o.label || '')}</span>`;
    } else {
      leftHtml = `<span>${esc(o.label || '')}</span>`;
    }

    let rightHtml = '';
    if (o.sub) {
      const subCls = variant === 'more' ? 'hm-more-sub' : 'pop-sub';
      rightHtml += `<span class="${subCls}">${esc(o.sub)}</span>`;
    }
    if (o.trailingHtml) rightHtml += o.trailingHtml;
    if (o.checkSlot || (variant === 'opt' && o.active && o.checkIcon !== false && !o.trailingHtml && !o.sub)) {
      rightHtml += `<span class="mp-check">${o.active ? icon('check', { size: 12, strokeWidth: 2.4 }) : ''}</span>`;
    }
    return `<button ${parts.join(' ')}>${leftHtml}${rightHtml}</button>`;
  }

  function menuSection(title, meta, variant) {
    if (variant === 'side') {
      return `<div class="sm-section-label">${esc(title || '')}</div>`;
    }
    const metaHtml = meta ? `<span>${esc(meta)}</span>` : '';
    return `<div class="mp-head">${esc(title || '')}${metaHtml}</div>`;
  }

  function menuDivider(variant) {
    return variant === 'side' ? '<div class="sm-divider"></div>' : '<div class="mp-div"></div>';
  }

  function menuList(itemsHtml, className) {
    const cls = ['mp-list', className || ''].filter(Boolean).join(' ');
    return `<div class="${esc(cls)}">${itemsHtml || ''}</div>`;
  }

  function listStack(itemsHtml, className) {
    const cls = ['ab-list-stack', className || ''].filter(Boolean).join(' ');
    return `<div class="${esc(cls)}">${itemsHtml || ''}</div>`;
  }

  function bottomNavItem({ id, label, icon: glyph, current = false, dialogId = '', indicatorId = '' }) {
    const state = current ? ' aria-current="page"' : '';
    const dialog = dialogId ? ` aria-haspopup="dialog" aria-controls="${esc(dialogId)}" aria-expanded="false"` : '';
    const indicator = indicatorId ? `<span class="ab-bottom-nav-dot" id="${esc(indicatorId)}" aria-hidden="true" hidden></span>` : '';
    return `<button type="button" class="ab-bottom-nav-item" data-nav-page="${esc(id)}"${state}${dialog}>` +
      `<span class="ab-bottom-nav-icon" aria-hidden="true">${icon(glyph, { size: 22, strokeWidth: 1.85 })}${indicator}</span>` +
      `<span class="ab-bottom-nav-label">${esc(label)}</span></button>`;
  }

  function sheetItem(opts) {
    const o = opts || {};
    const cls = ['ab-sheet-btn', o.danger ? 'danger' : '', o.className || ''].filter(Boolean).join(' ');
    const parts = ['type="button"', `class="${esc(cls)}"`];
    if (o.id) parts.push(`id="${esc(o.id)}"`);
    if (o.onclick) parts.push(`onclick="${esc(o.onclick)}"`);
    if (o.disabled) parts.push('disabled');
    if (o.attrs) parts.push(o.attrs);
    const icoHtml = o.iconHtml != null ? o.iconHtml : (o.icon ? icon(o.icon, { size: 14 }) : '');
    const leftHtml = `<span class="dd-opt-row">${icoHtml}<span>${esc(o.label || '')}</span></span>`;
    const chev = o.chevron !== false ? icon('chevRight', { size: 12, strokeWidth: 2.3 }) : '';
    let rightHtml = '';
    if (o.sub) {
      rightHtml = `<span class="dd-opt-row" style="font-size:12px;color:var(--ink-muted)"><span>${esc(o.sub)}</span>${chev}</span>`;
    } else if (o.trailingHtml) {
      rightHtml = o.trailingHtml;
    } else {
      rightHtml = chev;
    }
    return `<button ${parts.join(' ')}>${leftHtml}${rightHtml}</button>`;
  }

  function segmented(opts) {
    const o = opts || {};
    const v = o.variant || 'mp';
    const wrapCls = v === 'ev' ? 'ev-tabs' : (v === 'ws' ? 'ws-tabs' : 'mp-seg');
    const btnCls = v === 'ev' ? 'ev-tab' : (v === 'ws' ? 'ws-tab' : 'mp-seg-btn');
    const items = Array.isArray(o.items) ? o.items : [];
    const html = items.map((it) => {
      const cls = [btnCls, it.active ? 'active' : ''].filter(Boolean).join(' ');
      const parts = ['type="button"', `class="${esc(cls)}"`];
      if (it.onclick) parts.push(`onclick="${esc(it.onclick)}"`);
      if (it.attrs) parts.push(it.attrs);
      const ico = it.iconHtml != null ? it.iconHtml : (it.icon ? icon(it.icon, { size: 13 }) : '');
      const inner = ico ? `<span class="dd-opt-row">${ico}<span>${esc(it.label || '')}</span></span>` : esc(it.label || '');
      return `<button ${parts.join(' ')}>${inner}</button>`;
    }).join('');
    const fullWrapCls = [wrapCls, o.className || ''].filter(Boolean).join(' ');
    return `<div class="${esc(fullWrapCls)}">${html}</div>`;
  }

  function badge(opts) {
    const o = opts || {};
    const cls = [o.pill ? 'upd-pill' : 'tag', o.variant || '', o.className || ''].filter(Boolean).join(' ');
    return `<span class="${esc(cls)}">${esc(o.text || '')}</span>`;
  }

  function statusDot(status, title) {
    const cls = ['health-dot', status || ''].filter(Boolean).join(' ');
    const tAttr = title ? ` title="${esc(title)}"` : '';
    return `<span class="${esc(cls)}"${tAttr}></span>`;
  }

  function emptyState(opts) {
    const o = opts || {};
    if (o.compact !== false && !o.icon && !o.subtitle && !o.actionHtml) {
      return `<div class="side-empty">${esc(o.title || '')}</div>`;
    }
    const icoHtml = o.iconHtml != null ? o.iconHtml : (o.icon ? `<div class="web-empty-ico">${icon(o.icon, { size: 24, strokeWidth: 1.7 })}</div>` : '');
    const titleHtml = o.title ? `<div class="web-empty-title">${esc(o.title)}</div>` : '';
    const subHtml = o.subtitleHtml != null ? `<div class="web-empty-sub">${o.subtitleHtml}</div>` : (o.subtitle ? `<div class="web-empty-sub">${esc(o.subtitle)}</div>` : '');
    const noteHtml = o.note ? `<div class="web-empty-note">${esc(o.note)}</div>` : '';
    return `<div class="web-empty">${icoHtml}${titleHtml}${subHtml}${noteHtml}${o.actionHtml || ''}</div>`;
  }

  function switchRow(opts) {
    const o = opts || {};
    const inpParts = ['type="checkbox"'];
    if (o.id) inpParts.push(`id="${esc(o.id)}"`);
    if (o.checked) inpParts.push('checked');
    if (o.onchange) inpParts.push(`onchange="${esc(o.onchange)}"`);
    return (
      `<label class="upd-switch-row">` +
      `<span class="upd-switch-meta"><strong>${esc(o.title || '')}</strong>` +
      (o.desc ? `<small>${esc(o.desc)}</small>` : '') +
      `</span>` +
      `<span class="upd-toggle"><input ${inpParts.join(' ')}><span class="upd-slider"></span></span>` +
      `</label>`
    );
  }

  function checkbox(opts) {
    const o = opts || {};
    const isCard = !!o.card;
    const cls = ['ab-chk', isCard ? 'ab-chk-card' : '', o.checked ? 'is-checked' : '', o.disabled ? 'is-disabled' : '', o.className || ''].filter(Boolean).join(' ');
    const inpParts = ['type="checkbox"'];
    if (o.id) inpParts.push(`id="${esc(o.id)}"`);
    if (o.name) inpParts.push(`name="${esc(o.name)}"`);
    if (o.value != null) inpParts.push(`value="${esc(o.value)}"`);
    if (o.checked) inpParts.push('checked');
    if (o.disabled) inpParts.push('disabled');
    if (o.onchange) inpParts.push(`onchange="${esc(o.onchange)}"`);
    if (o.attrs) inpParts.push(o.attrs);
    const checkSvg = icon('check', { size: 12, strokeWidth: 2.8 });
    const textHtml = o.desc
      ? `<span class="ab-chk-text"><span class="ab-chk-label">${esc(o.label || '')}</span><span class="ab-chk-desc">${esc(o.desc)}</span></span>`
      : `<span class="ab-chk-label">${esc(o.label || '')}</span>`;
    return `<label class="${esc(cls)}"><input ${inpParts.join(' ')}><span class="ab-chk-box" aria-hidden="true">${checkSvg}</span>${textHtml}</label>`;
  }

  document.addEventListener('change', (ev) => {
    const inp = ev.target;
    if (inp && inp.type === 'checkbox') {
      const card = inp.closest('.ab-chk-card');
      if (card) card.classList.toggle('is-checked', !!inp.checked);
    }
  });

  function progressBar(pct) {
    const clamped = Math.max(0, Math.min(100, Math.round(Number(pct || 0))));
    return `<div class="ab-progress-track"><div class="ab-progress-fill" style="width:${clamped}%"></div></div>`;
  }

  function quotaRingInnerSvg(opts) {
    const o = opts || {};
    const usedPct = Math.max(0, Math.min(100, Number(o.usedPct != null ? o.usedPct : 0)));
    const remPct = Math.max(0, Math.min(100, 100 - usedPct));
    const cls = usedPct >= 90 ? 'crit' : (usedPct >= 70 ? 'warn' : '');
    const r = 11.75;
    const c = Math.round(2 * Math.PI * r * 1000) / 1000;
    const offset = Math.round((c * (1 - remPct / 100)) * 1000) / 1000;
    let tickSvg = '';
    if (o.pacePct != null && Number.isFinite(Number(o.pacePct))) {
      const ang = -Math.PI / 2 + (Number(o.pacePct) / 100) * Math.PI * 2;
      const x1 = (14 + Math.cos(ang) * 9.3).toFixed(2);
      const y1 = (14 + Math.sin(ang) * 9.3).toFixed(2);
      const x2 = (14 + Math.cos(ang) * 14.0).toFixed(2);
      const y2 = (14 + Math.sin(ang) * 14.0).toFixed(2);
      tickSvg = `<line class="qring-tick" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" />`;
    }
    return (
      `<circle class="qring-track" cx="14" cy="14" r="${r}" />` +
      `<circle class="qring-fill ${cls}" cx="14" cy="14" r="${r}" transform="rotate(-90 14 14)" stroke-dasharray="${c}" stroke-dashoffset="${offset}" />` +
      tickSvg
    );
  }

  function skeletonList(widths) {
    const ws = Array.isArray(widths) && widths.length ? widths : ['74%', '60%', '82%', '67%'];
    return (
      `<div class="side-skeleton" aria-busy="true" aria-label="加载会话列表">` +
      `<div class="sk-group-bar"></div>` +
      ws.map((w) => `<div class="sk-item"><span class="sk-line title" style="max-width:${esc(w)}"></span><span class="sk-line meta"></span></div>`).join('') +
      `</div>`
    );
  }

  function formatAgo(ts) {
    let n = Number(ts || 0);
    if (!Number.isFinite(n) || n <= 0) return '';
    if (n < 1e12) n *= 1000;
    const diff = Math.max(0, Date.now() - n);
    if (diff < 45000) return 'just now';
    const mins = Math.max(1, Math.floor(diff / 60000));
    if (mins < 60) return mins + 'm ago';
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + 'h ago';
    const days = Math.floor(hrs / 24);
    if (days < 30) return days + 'd ago';
    const mos = Math.floor(days / 30);
    if (mos < 12) return mos + 'mo ago';
    return Math.floor(days / 365) + 'y ago';
  }

  function sendButton(opts) {
    const o = opts || {};
    const isStop = o.mode === 'stop';
    const cls = ['send-btn', isStop ? 'is-stop' : '', o.className || ''].filter(Boolean).join(' ');
    const parts = ['type="button"', `class="${esc(cls)}"`, `data-mode="${isStop ? 'stop' : 'send'}"`];
    if (o.id) parts.push(`id="${esc(o.id)}"`);
    const lbl = o.title || (isStop ? '中断输出' : '发送');
    parts.push(`title="${esc(lbl)}"`, `aria-label="${esc(o.ariaLabel || lbl)}"`);
    if (o.onclick) parts.push(`onclick="${esc(o.onclick)}"`);
    if (o.disabled) parts.push('disabled');
    if (o.attrs) parts.push(o.attrs);
    const ico = isStop ? icon('stopSq', { size: 17 }) : icon('sendUp', { size: 16, strokeWidth: 2.2 });
    return `<button ${parts.join(' ')}>${ico}</button>`;
  }

  function contextChip(opts) {
    const o = opts || {};
    const kind = o.kind || 'quote';
    const icoName = kind === 'file' ? 'file' : (kind === 'code' ? 'code' : (kind === 'plan' ? 'plan' : 'quote'));
    const title = String(o.title || (kind === 'file' ? '文件' : (kind === 'code' ? '代码片段' : (kind === 'plan' ? '实施计划' : '引用内容'))));
    const preview = String(o.preview || '');
    const tip = o.tooltip || (preview ? `${title}: ${preview}` : title);
    const rmAttrs = o.onRemove ? ` onclick="${esc(o.onRemove)}"` : (o.idx != null ? ` onclick="removePendingContext(${Number(o.idx)})"` : '');
    return (
      `<div class="ctx-chip kind-${esc(kind)}" title="${esc(tip)}">` +
      `<span class="ctx-chip-ico">${icon(icoName, { size: 13 })}</span>` +
      `<span class="ctx-chip-body">` +
      `<span class="ctx-chip-title">${esc(title)}</span>` +
      (o.meta ? `<span class="ctx-chip-meta">${esc(o.meta)}</span>` : '') +
      `</span>` +
      `<button type="button" class="ctx-chip-del" title="移除引用" aria-label="移除引用"${rmAttrs}>${icon('close', { size: 11, strokeWidth: 2.4 })}</button>` +
      `</div>`
    );
  }

  function stepsDisclosure(opts) {
    const o = opts || {};
    const summary = String(o.summary || '');
    const latest = String(o.latest || '');
    const rowsHtml = String(o.rowsHtml || '');
    const isLive = Boolean(o.live);
    const collapsible = o.collapsible !== false;
    const openCls = (collapsible && o.open) ? ' open' : '';
    const liveCls = isLive ? ' is-live' : '';
    const phCls = collapsible ? '' : ' is-placeholder';
    const clickAttr = (collapsible && o.onclick) ? ` onclick="${esc(o.onclick)}"` : '';
    const tabAttr = collapsible ? '' : ' tabindex="-1"';
    const latestHtml = latest ? `<span class="steps-latest">· ${esc(latest)}</span>` : '';
    const chevHtml = collapsible ? `<span class="st-chev">${icon('chevDown', { size: 12, strokeWidth: 2.3 })}</span>` : '';
    const listHtml = collapsible ? `<div class="steps-list">${rowsHtml}</div>` : '';
    return (
      `<div class="steps-wrap${openCls}${liveCls}${phCls}">` +
      `<button type="button" class="steps-toggle"${tabAttr}${clickAttr}>` +
      `<span class="steps-summary">${icon('thought', { size: 13 })}<span>${esc(summary)}</span></span>` +
      `${latestHtml}` +
      `${chevHtml}` +
      `</button>` +
      `${listHtml}` +
      `</div>`
    );
  }

  function msgFooter(opts) {
    const o = opts || {};
    const rawTs = Number(o.ts || 0);
    const normTs = rawTs > 0 ? Math.round(rawTs < 1e12 ? rawTs * 1000 : rawTs) : 0;
    const ago = o.agoText != null ? String(o.agoText) : (normTs > 0 ? formatAgo(normTs) : '');
    const showCopy = o.showCopy !== false;
    const showQuote = o.showQuote !== false;
    const copyBtn = showCopy
      ? `<button type="button" class="msg-tool-btn" data-act="copy" title="复制全文" aria-label="复制"${o.onCopy ? ` onclick="${esc(o.onCopy)}"` : ''}>${icon('copy', { size: 13 })}</button>`
      : '';
    const quoteBtn = showQuote
      ? `<button type="button" class="msg-tool-btn" data-act="quote" title="引用回复" aria-label="引用"${o.onQuote ? ` onclick="${esc(o.onQuote)}"` : ''}>${icon('quote', { size: 13 })}</button>`
      : '';
    const statusHtml = o.statusHtml || '';
    const agoHtml = (ago || normTs > 0)
      ? `<span class="msg-ago" data-msg-ts="${normTs}">${esc(ago)}</span>`
      : '';
    return `<div class="msg-tools">${copyBtn}${quoteBtn}${statusHtml}${agoHtml}</div>`;
  }

  /* ------------------------------------------------------------------------
     3. Interactive UI Controllers
     ------------------------------------------------------------------------ */
  let toastTimer = null;
  function toast(msg, durationMs) {
    const t = document.getElementById('toast');
    if (!t) return;
    t.textContent = String(msg == null ? '' : msg);
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), durationMs || 2400);
  }

  let tipHideFn = null;
  function initTooltipController() {
    if (window.__abTooltipInit) return;
    window.__abTooltipInit = true;
    const fineHover = window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches;
    if (!fineHover) return;

    const TIP_SEL = [
      'button[title]',
      'a[title]',
      '[role="button"][title]',
      '[data-tip]',
      '.qt-grip[title]',
      '.udot[title]',
      '.s-run-dot[title]',
      '.s-int-dot[title]',
      '.tab-quota-ring[title]',
      '.mirror-act[title]',
      '.sm-upd-badge[title]',
      '.sm-launch-ico[title]',
      '.group-header[title]',
      '.session-item[title]',
      '.ctx-chip[title]',
      '[data-ab-orig-title]',
    ].join(',');

    const tip = document.createElement('div');
    tip.id = 'abTooltip';
    tip.className = 'ab-tooltip';
    tip.setAttribute('role', 'tooltip');
    document.body.appendChild(tip);

    let activeEl = null;
    let showTimer = null;
    let hideTimer = null;
    let lastHideTs = 0;

    function restoreNativeTitle(el) {
      if (!el || !el.dataset || el.dataset.abOrigTitle == null) return;
      if (!el.hasAttribute('title') && el.dataset.abOrigTitle) {
        el.setAttribute('title', el.dataset.abOrigTitle);
      }
      delete el.dataset.abOrigTitle;
    }

    function suppressNativeTitle(el) {
      if (!el || !el.getAttribute) return '';
      if (el.dataset && el.dataset.abOrigTitle) {
        if (el.hasAttribute('title')) {
          const fresh = el.getAttribute('title') || '';
          el.dataset.abOrigTitle = fresh;
          el.removeAttribute('title');
          return fresh;
        }
        return el.dataset.abOrigTitle;
      }
      const dataTip = el.getAttribute('data-tip');
      const nativeTitle = el.getAttribute('title');
      if (nativeTitle) {
        el.dataset.abOrigTitle = nativeTitle;
        el.removeAttribute('title');
        return dataTip || nativeTitle;
      }
      return dataTip || '';
    }

    function positionTip(target) {
      const r = target.getBoundingClientRect();
      if (!r || (r.width === 0 && r.height === 0)) return false;
      tip.style.left = '-9999px';
      tip.style.top = '-9999px';
      const tr = tip.getBoundingClientRect();
      const gap = 7;
      let top = r.bottom + gap;
      if (top + tr.height > window.innerHeight - 8 && r.top - tr.height - gap >= 8) {
        top = r.top - tr.height - gap;
      }
      let left = r.left + (r.width - tr.width) / 2;
      left = Math.max(8, Math.min(window.innerWidth - tr.width - 8, left));
      tip.style.left = Math.round(left) + 'px';
      tip.style.top = Math.round(top) + 'px';
      return true;
    }

    function hideNow() {
      if (showTimer) { clearTimeout(showTimer); showTimer = null; }
      if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
      if (tip.classList.contains('show')) {
        tip.classList.remove('show');
        lastHideTs = Date.now();
      }
      if (activeEl) {
        restoreNativeTitle(activeEl);
        activeEl = null;
      }
    }
    tipHideFn = hideNow;

    function showFor(target) {
      if (!target || !target.isConnected) { hideNow(); return; }
      if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
      if (activeEl && activeEl !== target) restoreNativeTitle(activeEl);
      activeEl = target;
      const text = suppressNativeTitle(target).trim();
      if (!text) { hideNow(); return; }
      if (showTimer) { clearTimeout(showTimer); showTimer = null; }
      const delay = (Date.now() - lastHideTs < 200 || tip.classList.contains('show')) ? 80 : 240;
      showTimer = setTimeout(() => {
        showTimer = null;
        if (!activeEl || activeEl !== target || !target.isConnected) return;
        tip.textContent = text;
        if (positionTip(target)) tip.classList.add('show');
      }, delay);
    }

    document.addEventListener('pointerover', (e) => {
      if (e.pointerType && e.pointerType !== 'mouse') { hideNow(); return; }
      const rawTarget = e.target && e.target.closest ? e.target.closest(TIP_SEL) : null;
      if (!rawTarget) {
        if (activeEl) hideNow();
        return;
      }
      if (activeEl === rawTarget) return;
      showFor(rawTarget);
    }, true);

    document.addEventListener('pointerout', (e) => {
      if (!activeEl) return;
      const rel = e.relatedTarget;
      if (rel && activeEl.contains(rel)) return;
      if (e.target === activeEl || (e.target && activeEl.contains(e.target))) {
        hideNow();
      }
    }, true);

    document.addEventListener('focusin', (e) => {
      const t = e.target && e.target.closest ? e.target.closest(TIP_SEL) : null;
      if (t && t.matches && t.matches(':focus-visible')) showFor(t);
    }, true);
    document.addEventListener('focusout', () => hideNow(), true);
    ['pointerdown', 'click', 'keydown'].forEach((ev) => document.addEventListener(ev, hideNow, true));
    window.addEventListener('scroll', hideNow, true);
    window.addEventListener('resize', hideNow, { passive: true });
    window.addEventListener('blur', hideNow);
  }

  const modal = {
    open(id) {
      const el = document.getElementById(id);
      if (el) el.classList.add('on');
    },
    close(id) {
      const el = document.getElementById(id);
      if (!el) return;
      el.classList.remove('on');
      el.querySelectorAll('video, audio').forEach((m) => {
        try {
          m.pause();
          m.removeAttribute('src');
          m.load();
        } catch (e) {}
      });
    },
  };

  const sheet = {
    open(id) {
      const el = document.getElementById(id);
      if (el) el.classList.add('on');
    },
    close(id) {
      const el = document.getElementById(id);
      if (el) el.classList.remove('on');
    },
  };

  // Local pointer capture keeps panning and pinch zoom inside the image viewer.
  function imageGestures(img) {
    const pointers = new Map();
    let scale = 1, x = 0, y = 0, moved = false, first = null, lastTap = null;
    const clamp = (n, limit) => Math.max(-limit, Math.min(limit, n));
    const paint = () => {
      scale = Math.max(1,Math.min(6,scale));
      x = clamp(x, (scale-1)*img.clientWidth/2);
      y = clamp(y, (scale-1)*img.clientHeight/2);
      img.style.transform = 'translate3d('+x+'px,'+y+'px,0) scale('+scale+')';
      img.style.cursor = scale === 1 ? 'zoom-in' : pointers.size ? 'grabbing' : 'grab';
    };
    function measure() {
      const [a,b=a] = [...pointers.values()];
      return {x:(a.x+b.x)/2,y:(a.y+b.y)/2,d:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y))};
    }
    const zoom = (factor, p, to=p) => {
      const rect = img.getBoundingClientRect();
      const ratio = Math.max(1, Math.min(6,scale*factor)) / scale;
      x += to.x - p.x + (1-ratio)*(p.x-rect.left-rect.width/2);
      y += to.y - p.y + (1-ratio)*(p.y-rect.top-rect.height/2);
      scale *= ratio; paint();
    };
    img.draggable = false;
    img.tabIndex = 0;
    img.style.touchAction = 'none';
    img.onclick = e => e.stopPropagation();
    img.onpointerdown = e => {
      if (e.button || pointers.size > 1) return;
      e.stopPropagation();
      img.setPointerCapture(e.pointerId);
      first = {x:e.clientX,y:e.clientY};
      moved = pointers.size > 0;
      pointers.set(e.pointerId,first);
    };
    img.onpointermove = e => {
      if (!pointers.has(e.pointerId)) return;
      const prev = measure();
      pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
      const next = measure();
      moved ||= Math.hypot(e.clientX-first.x,e.clientY-first.y)>5;
      if (moved) zoom(next.d/prev.d,prev,next);
    };
    img.onpointercancel = img.onlostpointercapture = e => pointers.delete(e.pointerId);
    img.onpointerup = e => {
      if (!pointers.delete(e.pointerId)) return;
      if (!moved && !pointers.size) {
        const now = performance.now();
        if (lastTap && now-lastTap.t < 350 && Math.hypot(first.x-lastTap.x,first.y-lastTap.y)<28) {
          zoom(scale > 1 ? 1/scale : 2.5,first); lastTap = null;
        } else lastTap = {...first,t:now};
      } else lastTap = null;
      paint();
    };
    img.onkeydown = e => {
      if (!['+','=','-','0','Enter','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)) return;
      e.preventDefault();
      if (e.key === '0') scale = 1;
      else if (e.key === 'Enter') scale = scale > 1 ? 1 : 2.5;
      else if (e.key.startsWith('Arrow')) {
        x += e.key === 'ArrowLeft' ? 40 : e.key === 'ArrowRight' ? -40 : 0;
        y += e.key === 'ArrowUp' ? 40 : e.key === 'ArrowDown' ? -40 : 0;
      } else scale *= e.key === '-' ? .8 : 1.25;
      paint();
    };
    paint();
  }

  const lightbox = {
    open(src, opts) {
      const box = document.getElementById('imgLightbox');
      const img = document.getElementById('imgLightboxEl');
      if (!box || !img || !src) return;
      const o = opts || {};
      const cap = document.getElementById('imgLightboxCaption');
      const acts = document.getElementById('imgLightboxActs');
      if (cap) {
        cap.textContent = String(o.name || '');
        if (o.rawPath || o.name) cap.title = String(o.rawPath || o.name || '');
      }
      if (acts) {
        const parts = [];
        if (typeof o.onRef === 'function') {
          parts.push(iconButton({ id: 'lbRefBtn', size: 'sm', icon: 'at', iconSize: 14, title: '添加为引用芯片' }));
        }
        if (typeof o.onCopy === 'function') {
          parts.push(iconButton({ id: 'lbCopyBtn', size: 'sm', icon: 'copy', iconSize: 14, title: '复制路径' }));
        }
        const dlHref = o.downloadUrl || src;
        if (dlHref) {
          parts.push(iconButton({
            tag: 'a',
            size: 'sm',
            icon: 'download',
            iconSize: 14,
            href: dlHref,
            target: '_blank',
            rel: 'noopener',
            title: '下载图片',
          }));
        }
        parts.push(iconButton({
          id: 'lbCloseBtn',
          size: 'sm',
          icon: 'close',
          iconSize: 14,
          title: '关闭',
          onclick: 'ABUI.lightbox.close()',
        }));
        acts.innerHTML = parts.join('');
        const refBtn = document.getElementById('lbRefBtn');
        if (refBtn && typeof o.onRef === 'function') {
          refBtn.onclick = (e) => { e.stopPropagation(); o.onRef(); };
        }
        const copyBtn = document.getElementById('lbCopyBtn');
        if (copyBtn && typeof o.onCopy === 'function') {
          copyBtn.onclick = (e) => { e.stopPropagation(); o.onCopy(); };
        }
      }
      box.querySelector('.lb-retry')?.remove();
      if (!box.classList.contains('on')) box._origin = document.activeElement;
      img.hidden = false;
      img.alt = String(o.name || '图片预览');
      img.setAttribute('aria-description','双击或按回车切换缩放，放大后可拖动或用方向键平移');
      img.onerror = () => {
        if (!box.classList.contains('on') || box.querySelector('.lb-retry')) return;
        img.hidden = true;
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'ab-btn tonal lb-retry';
        retry.textContent = '图片未加载，点击重试';
        retry.onclick = () => { retry.remove(); img.hidden = false; img.src = src; img.focus(); };
        box.appendChild(retry);
        retry.focus({preventScroll:true});
      };
      img.src = src;
      box.classList.add('on');
      imageGestures(img);
      img.focus({preventScroll:true});
    },
    close() {
      const box = document.getElementById('imgLightbox');
      const img = document.getElementById('imgLightboxEl');
      if (box) {
        box.classList.remove('on');
        box.querySelector('.lb-retry')?.remove();
        if (box._origin?.isConnected) box._origin.focus({preventScroll:true});
        box._origin = null;
      }
      if (img) { img.onerror = null; img.removeAttribute('src'); img.style.transform = ''; }
    },
    isOpen() {
      const box = document.getElementById('imgLightbox');
      return Boolean(box && box.classList.contains('on'));
    },
  };

  const popover = {
    closeAll(ids) {
      (Array.isArray(ids) ? ids : []).forEach((item) => {
        const popId = typeof item === 'string' ? item : (item && item.pop);
        const trigId = typeof item === 'string' ? '' : (item && item.trigger);
        if (popId) document.getElementById(popId)?.classList.remove('on');
        if (trigId) document.getElementById(trigId)?.classList.remove('open');
      });
    },
    toggle(popEl, triggerEl, renderFn, onBeforeOpen) {
      if (!popEl) return false;
      const willOpen = !popEl.classList.contains('on');
      if (typeof onBeforeOpen === 'function') onBeforeOpen();
      if (willOpen) {
        if (typeof renderFn === 'function') {
          const html = renderFn();
          if (html != null) popEl.innerHTML = html;
        }
        popEl.classList.add('on');
        if (triggerEl) triggerEl.classList.add('open');
      }
      return willOpen;
    },
  };

  const theme = {
    get() {
      return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    },
    set(next) {
      const val = next === 'dark' ? 'dark' : 'light';
      document.documentElement.setAttribute('data-theme', val);
      try { localStorage.setItem('bridge_theme', val); } catch (e) {}
      return val;
    },
    toggle() {
      return theme.set(theme.get() === 'dark' ? 'light' : 'dark');
    },
  };

  window.ABUI = {
    VERSION,
    esc,
    ICONS,
    icon,
    brandLogo,
    iconButton,
    button,
    menuItem,
    menuSection,
    menuDivider,
    menuList,
    listStack,
    sheetItem,
    bottomNavItem,
    segmented,
    badge,
    statusDot,
    emptyState,
    switchRow,
    checkbox,
    progressBar,
    quotaRingInnerSvg,
    skeletonList,
    formatAgo,
    sendButton,
    contextChip,
    stepsDisclosure,
    msgFooter,
    toast,
    tooltip: {
      init: initTooltipController,
      hide: () => { if (tipHideFn) tipHideFn(); },
    },
    modal,
    sheet,
    lightbox,
    popover,
    theme,
  };
})();
