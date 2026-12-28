import * as pdfjsLib from '/static/vendor/pdfjs/pdf.min.mjs';
import markdownit from '/static/vendor/markdown-it/markdown-it.mjs';

pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/pdf.worker.min.mjs';

const $ = (id) => document.getElementById(id);
const HDR_JSON = { 'Content-Type': 'application/json', 'X-Paper-Reader': '1' };
const HDR_WRITE = { 'X-Paper-Reader': '1' };

/** 将 HTML 特殊字符转义为实体。 */
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* ============================== markdown renderer ============================== */
function mathPlugin(md) {
  /** 行内公式：$...$ 与 \(...\)。 */
  function mathInline(state, silent) {
    const src = state.src;
    const start = state.pos;
    const max = state.posMax;
    let openLen = 0;
    let closeMode = '';
    if (src[start] === '$' && src[start + 1] !== '$') {
      if (start + 1 >= max || /\s/.test(src[start + 1])) return false;
      openLen = 1;
      closeMode = 'dollar';
    } else if (src[start] === '\\' && src[start + 1] === '(') {
      openLen = 2;
      closeMode = 'paren';
    } else {
      return false;
    }
    let end = start + openLen;
    let found = -1;
    while (end < max) {
      const ch = src[end];
      if (ch === '\n') return false;
      if (closeMode === 'dollar') {
        if (ch === '$' && src[end - 1] !== '\\') { found = end; break; }
      } else if (ch === '\\' && src[end + 1] === ')') {
        found = end;
        break;
      }
      end++;
    }
    if (found < 0) return false;
    const content = src.slice(start + openLen, found);
    if (!content.trim()) return false;
    if (closeMode === 'dollar' && /\s$/.test(content)) return false;
    if (!silent) {
      const token = state.push('math_inline', 'math', 0);
      token.content = content.trim();
    }
    state.pos = found + (closeMode === 'dollar' ? 1 : 2);
    return true;
  }

  /** 块级公式：$$...$$ 与 \[...\]，支持单行与多行。 */
  function mathBlock(state, startLine, endLine, silent) {
    const pos = state.bMarks[startLine] + state.tShift[startLine];
    const max = state.eMarks[startLine];
    if (state.sCount[startLine] - state.blkIndent > 3) return false;
    const firstLine = state.src.slice(pos, max);
    let open = '';
    let close = '';
    if (firstLine.startsWith('$$')) { open = '$$'; close = '$$'; }
    else if (firstLine.startsWith('\\[')) { open = '\\['; close = '\\]'; }
    else return false;
    const rest = firstLine.slice(open.length).trim();
    if (rest && rest.endsWith(close) && rest.length > close.length) {
      if (silent) return true;
      const token = state.push('math_block', 'math', 0);
      token.content = rest.slice(0, -close.length).trim();
      token.map = [startLine, startLine + 1];
      state.line = startLine + 1;
      return true;
    }
    const lines = rest ? [rest] : [];
    let next = startLine + 1;
    while (next < endLine) {
      const p = state.bMarks[next] + state.tShift[next];
      const m = state.eMarks[next];
      const raw = state.src.slice(p, m);
      const line = raw.trim();
      if (line === close) {
        if (silent) return true;
        const token = state.push('math_block', 'math', 0);
        token.content = lines.join('\n').trim();
        token.map = [startLine, next + 1];
        state.line = next + 1;
        return true;
      }
      if (line.endsWith(close)) {
        const inner = line.slice(0, -close.length).trim();
        if (inner) lines.push(inner);
        if (silent) return true;
        const token = state.push('math_block', 'math', 0);
        token.content = lines.join('\n').trim();
        token.map = [startLine, next + 1];
        state.line = next + 1;
        return true;
      }
      lines.push(raw);
      next++;
    }
    return false;
  }

  md.inline.ruler.before('escape', 'math_inline', mathInline);
  md.block.ruler.before('fence', 'math_block', mathBlock, { alt: ['paragraph', 'reference', 'blockquote', 'list'] });
  md.renderer.rules.math_inline = (tokens, idx) => {
    const tex = tokens[idx].content;
    try {
      const html = window.katex.renderToString(tex, { throwOnError: false, strict: 'ignore' });
      return `<span class="math-inline" data-tex="${escapeHtml(tex)}">${html}</span>`;
    } catch (e) {
      return `<code>${escapeHtml(tex)}</code>`;
    }
  };
  md.renderer.rules.math_block = (tokens, idx) => {
    const tex = tokens[idx].content;
    try {
      const html = window.katex.renderToString(tex, { displayMode: true, throwOnError: false, strict: 'ignore' });
      return `<div class="math-block" data-tex="${escapeHtml(tex)}">${html}</div>\n`;
    } catch (e) {
      return `<pre>${escapeHtml(tex)}</pre>\n`;
    }
  };
}

const ALERT_META = {
  note: { label: '注意', svg: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>' },
  tip: { label: '提示', svg: '<svg viewBox="0 0 24 24"><path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.7.6 1 1.4 1 2.5h6c0-1.1.3-1.9 1-2.5A6 6 0 0 0 12 3z"/></svg>' },
  important: { label: '重要', svg: '<svg viewBox="0 0 24 24"><path d="M12 3l2.6 5.5 6 .8-4.4 4.2 1.1 6-5.3-3-5.3 3 1.1-6L3.4 9.3l6-.8z"/></svg>' },
  warning: { label: '警告', svg: '<svg viewBox="0 0 24 24"><path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17h.01"/></svg>' },
  caution: { label: '谨慎', svg: '<svg viewBox="0 0 24 24"><path d="M8 4h8l4 4v8l-4 4H8l-4-4V8z"/><path d="M12 8v5M12 16h.01"/></svg>' },
  quote: { label: '摘录', svg: '<svg viewBox="0 0 24 24"><path d="M10 7H6a2 2 0 0 0-2 2v3h4v5H4M20 7h-4a2 2 0 0 0-2 2v3h4v5h-4"/></svg>' },
};

/** GitHub 风格 alerts、任务列表、标题锚点与目录收集。 */
function noteBlocksPlugin(md) {
  md.core.ruler.after('inline', 'github_alerts', (state) => {
    const tokens = state.tokens;
    for (let i = 0; i < tokens.length; i++) {
      if (tokens[i].type !== 'blockquote_open') continue;
      const pOpen = tokens[i + 1];
      const inline = tokens[i + 2];
      if (!pOpen || pOpen.type !== 'paragraph_open' || !inline || inline.type !== 'inline') continue;
      const m = inline.content.match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION|QUOTE)\][ \t]*(?:\n)?/i);
      if (!m) continue;
      const type = m[1].toLowerCase();
      const meta = ALERT_META[type];
      tokens[i].attrJoin('class', 'alert alert-' + type);
      const first = inline.children && inline.children[0];
      if (first && first.type === 'text') {
        first.content = first.content.replace(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION|QUOTE)\][ \t]*/, '');
        if (!first.content) {
          inline.children.shift();
          if (inline.children[0] && inline.children[0].type === 'softbreak') inline.children.shift();
        }
      }
      const title = new state.Token('html_block', '', 0);
      title.content = `<div class="alert-title">${meta.svg}<span>${meta.label}</span></div>`;
      tokens.splice(i + 1, 0, title);
      i++;
    }
  });

  md.core.ruler.after('inline', 'task_lists', (state) => {
    const tokens = state.tokens;
    for (let i = 0; i < tokens.length; i++) {
      if (tokens[i].type !== 'list_item_open') continue;
      let j = i + 1;
      if (tokens[j] && tokens[j].type === 'paragraph_open') j++;
      const inline = tokens[j];
      if (!inline || inline.type !== 'inline' || !inline.children) continue;
      const first = inline.children[0];
      if (!first || first.type !== 'text') continue;
      const m = first.content.match(/^\[([ xX])\]\s+/);
      if (!m) continue;
      const checked = m[1].toLowerCase() === 'x';
      first.content = first.content.slice(m[0].length);
      const cb = new state.Token('html_inline', '', 0);
      cb.content = `<input type="checkbox" class="task-checkbox"${checked ? ' checked' : ''}>`;
      inline.children.unshift(cb);
      tokens[i].attrJoin('class', 'task-item');
      for (let k = i - 1; k >= 0; k--) {
        if (tokens[k].type === 'bullet_list_open' || tokens[k].type === 'ordered_list_open') {
          tokens[k].attrJoin('class', 'task-list');
          break;
        }
      }
    }
  });

  md.core.ruler.push('note_headings', (state) => {
    const toc = state.env.toc = state.env.toc || [];
    const tokens = state.tokens;
    let seq = 0;
    for (let i = 0; i < tokens.length; i++) {
      const t = tokens[i];
      if (t.type !== 'heading_open' || !/^h[1-4]$/.test(t.tag)) continue;
      const inline = tokens[i + 1];
      if (!inline || inline.type !== 'inline') continue;
      const id = 'sec-' + (++seq);
      t.attrSet('id', id);
      const text = inline.content
        .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
        .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
        .replace(/[*_`~$\\]/g, '')
        .trim();
      if (t.tag === 'h2' || t.tag === 'h3') toc.push({ level: Number(t.tag[1]), text, id });
      if (inline.children) {
        const anchor = new state.Token('html_inline', '', 0);
        anchor.content = `<a class="heading-anchor" href="#${id}" aria-label="本节链接">#</a>`;
        inline.children.push(anchor);
      }
    }
  });
}

const md = markdownit({ html: true, linkify: true, breaks: false, typographer: false });
md.use(mathPlugin);
md.use(noteBlocksPlugin);

const defaultImageRule = md.renderer.rules.image;
md.renderer.rules.image = (tokens, idx, options, env, self) => {
  const token = tokens[idx];
  let src = token.attrGet('src') || '';
  const rawSrc = src;
  if (env.paperId && src && !/^(https?:|data:|\/)/i.test(src)) {
    try { src = decodeURI(src); } catch (e) { /* keep */ }
    const parts = src.split('/').map((p) => encodeURIComponent(p));
    token.attrSet('src', `/api/paper/${encodeURIComponent(env.paperId)}/asset/${parts.join('/')}`);
  }
  token.attrSet('data-md-src', rawSrc);
  token.attrSet('loading', 'lazy');
  const alt = (token.content || '').trim();
  const imgHtml = defaultImageRule(tokens, idx, options, env, self);
  if (!alt) return imgHtml;
  return `<span class="note-fig">${imgHtml}<span class="figcaption">${escapeHtml(alt)}</span></span>`;
};

const defaultLinkOpen = md.renderer.rules.link_open || ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options));
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const href = tokens[idx].attrGet('href') || '';
  if (/^https?:/i.test(href)) {
    tokens[idx].attrSet('target', '_blank');
    tokens[idx].attrSet('rel', 'noopener noreferrer');
  }
  return defaultLinkOpen(tokens, idx, options, env, self);
};

md.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx];
  const info = token.info ? md.utils.unescapeAll(token.info).trim() : '';
  const lang = info.split(/\s+/)[0] || '';
  let body;
  try {
    if (window.hljs && lang && window.hljs.getLanguage(lang)) {
      body = window.hljs.highlight(token.content, { language: lang, ignoreIllegals: true }).value;
    } else {
      body = escapeHtml(token.content);
    }
  } catch (e) {
    body = escapeHtml(token.content);
  }
  const langLabel = lang || 'text';
  const langClass = lang ? ' language-' + escapeHtml(lang) : '';
  return `<div class="code-block"><div class="code-bar"><span class="code-lang">${escapeHtml(langLabel)}</span>` +
    `<button type="button" class="code-copy">复制</button></div>` +
    `<pre><code class="hljs${langClass}">${body}</code></pre></div>\n`;
};

/** AI 回答专用渲染器：禁止原始 HTML，保留公式与代码高亮。 */
const aiMd = markdownit({ html: false, linkify: true, breaks: false, typographer: false });
aiMd.use(mathPlugin);
aiMd.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx];
  const info = token.info ? aiMd.utils.unescapeAll(token.info).trim() : '';
  const lang = info.split(/\s+/)[0] || '';
  let body;
  try {
    if (window.hljs && lang && window.hljs.getLanguage(lang)) {
      body = window.hljs.highlight(token.content, { language: lang, ignoreIllegals: true }).value;
    } else {
      body = escapeHtml(token.content);
    }
  } catch (e) {
    body = escapeHtml(token.content);
  }
  const langClass = lang ? ' language-' + escapeHtml(lang) : '';
  const langLabel = lang || 'text';
  return `<div class="ai-code"><div class="ai-code-bar"><span class="ai-code-lang">${escapeHtml(langLabel)}</span>` +
    `<button type="button" class="ai-code-copy">复制</button></div>` +
    `<pre><code class="hljs${langClass}">${body}</code></pre></div>\n`;
};
const aiDefaultLinkOpen = aiMd.renderer.rules.link_open || ((tokens, idx, options, env, self) => self.renderToken(tokens, idx, options));
aiMd.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const href = tokens[idx].attrGet('href') || '';
  if (/^https?:/i.test(href)) {
    tokens[idx].attrSet('target', '_blank');
    tokens[idx].attrSet('rel', 'noopener noreferrer');
  }
  return aiDefaultLinkOpen(tokens, idx, options, env, self);
};

/* ============================== state ============================== */
function loadCollapsed() {
  try { return new Set(JSON.parse(localStorage.getItem('paperReader.collapsed') || '[]')); } catch (e) { return new Set(); }
}

const state = {
  library: [],
  byId: new Map(),
  current: null,
  filter: '',
  openSeq: 0,
  note: freshNote(),
  collapsed: loadCollapsed(),
  tocOpen: localStorage.getItem('paperReader.tocOpen') === '1',
  translate: { text: '', controller: null, streaming: false, original: '', result: '', page: 0 },
  config: null,
  configInfo: null,
  setupRequired: false,
  notionEnabled: false,
  health: null,
  lastLibraryLoad: 0,
  settings: { open: false, draft: null },
  wizard: { open: false, step: 0, draft: null },
  binding: { open: false, itemId: null, dir: '' },
  importDialog: { open: false, tab: 'local', rootId: null, dir: '', busy: false, results: [] },
  annotations: { items: [], etag: null, loading: false, saving: false, dirty: false, needSave: false, timer: null },
  ann: { popoverId: null, anchor: null, noteTimer: null },
  crop: { active: false, page: null, dragging: false, start: null, pageEl: null, box: null, suppressClick: false },
  cropPreview: null,
  noteTab: localStorage.getItem('paperReader.noteTab') === 'ai' ? 'ai' : 'notes',
  ai: freshAiState(),
};

const HIGHLIGHT_COLORS = ['yellow', 'green', 'blue', 'pink'];

let activeBlock = null;

function freshNote() {
  return { exists: false, content: '', etag: null, mode: 'view', dirty: false, saving: false, pending: false, savedAt: null, conflict: null, viewScroll: 0, path: '', blankContent: '' };
}

function freshAiState() {
  return {
    loaded: false, loading: false, loadingPid: null, loadingPromise: null, messages: [], etag: null,
    streaming: false, controller: null, seq: 0, pendingSelection: null, renderTimer: null,
    model: '', effort: null, dirty: false, context: null, lastUsage: null, notice: null,
    compacting: false, bundleProgress: null,
  };
}

const pdfState = {
  doc: null, loadingTask: null, pages: [], scale: 1.2, maxW: 612, numPages: 0,
  observer: null, token: 0, currentPage: 1, zoomMode: 'fit', zoomGen: 0, settleTimer: null,
  search: { open: false, query: '', pageTexts: null, building: null, matches: [], index: -1, token: 0, inputTimer: null },
  textCache: new Map(),
  figureStats: new Map(),
};

/* ============================== small ui helpers ============================== */
let toastTimer = null;
function toast(msg, ms = 2600) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add('hidden'), ms);
}

function setNoteStatus(text, cls = '') {
  const el = $('notes-status');
  el.textContent = text;
  el.className = 'notes-status ' + cls;
}

async function readNdjson(res, onObj) {
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, idx).trim();
      buf = buf.slice(idx + 1);
      if (!line) continue;
      try { onObj(JSON.parse(line)); } catch (e) { /* ignore */ }
    }
  }
  if (buf.trim()) {
    try { onObj(JSON.parse(buf.trim())); } catch (e) { /* ignore */ }
  }
}

/* ============================== library ============================== */
function rootCfgById(id) {
  const roots = state.config && Array.isArray(state.config.roots) ? state.config.roots : [];
  return roots.find((r) => r.id === id) || null;
}

async function loadLibrary() {
  try {
    const res = await fetch('/api/library');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.library = data.items || [];
    state.byId = new Map(state.library.map((x) => [x.id, x]));
    state.lastLibraryLoad = Date.now();
    renderSidebar();
    updateRescanInfo();
  } catch (e) {
    console.warn('[library] load failed', e);
    toast('读取论文库失败：' + e.message);
  }
}

function updateRescanInfo() {
  const el = $('sidebar-foot-info');
  if (!el) return;
  if (!state.lastLibraryLoad) { el.textContent = ''; return; }
  el.textContent = '上次扫描 ' + new Date(state.lastLibraryLoad).toTimeString().slice(0, 8);
}

function renderNoteTemplate(title) {
  const tpl = state.config && typeof state.config.note_template === 'string' ? state.config.note_template : '# {title} 阅读笔记\n\n';
  return tpl.replaceAll('{title}', title);
}

function displayTitle(item) {
  return (item.title || '').replace(/ 论文阅读笔记$/, '');
}

const KIND_LABEL = { survey: '调研报告', web_report: '网页报告' };

/** 拆分分类的 emoji 与名称。 */
function parseCategory(cat, source) {
  const raw = String(cat || '').trim() || '未分类';
  const m = raw.match(/^(\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic}|\p{Emoji_Modifier})*)\s*(.+)$/u);
  if (m) return { emoji: m[1], name: m[2] };
  if (source === 'loose' || raw === '未归档 PDF') return { emoji: '📎', name: '未归档 PDF' };
  return { emoji: '📄', name: raw };
}

function categoryKey(item) {
  if (item.source === 'loose') return '__loose';
  return 'cat:' + (String(item.category || '').trim() || '未分类');
}

/** 按文件夹层级构建 folder 根的子目录树。 */
function buildDirTree(items, rootId) {
  const root = { key: '', name: '', items: [], children: new Map(), count: 0 };
  for (const item of items) {
    const parts = (item.dir_rel || '').split('/').filter(Boolean);
    let node = root;
    node.count++;
    let acc = '';
    for (const part of parts) {
      acc = acc ? acc + '/' + part : part;
      if (!node.children.has(acc)) node.children.set(acc, { key: acc, name: part, items: [], children: new Map(), count: 0 });
      node = node.children.get(acc);
      node.count++;
    }
    node.items.push(item);
  }
  const freeze = (n) => ({
    key: n.key, name: n.name, items: n.items, count: n.count,
    children: [...n.children.values()].sort((a, b) => a.name.localeCompare(b.name)).map(freeze),
  });
  return freeze(root);
}

/** 按根类型整理当前过滤后的库：archive 按分类/section，folder 按文件夹树，loose 保持单组。 */
function buildSidebarModel() {
  const q = state.filter.trim().toLowerCase();
  const match = (item) => !q || [item.title, item.method, item.category, item.section || '', item.arxiv_id || '',
    item.rel_path || '', item.root_name || '', item.dir_rel || '']
    .join(' ').toLowerCase().includes(q);
  const cats = [];
  const catMap = new Map();
  const rootGroups = new Map();
  for (const item of state.library) {
    if (!match(item)) continue;
    if (item.source === 'folder') {
      let cat = rootGroups.get(item.root_id);
      if (!cat) {
        cat = { key: 'root:' + item.root_id, emoji: '📁', name: item.root_name || item.root_id, items: [], sections: null, folderRoot: true, rootId: item.root_id };
        rootGroups.set(item.root_id, cat);
        cats.push(cat);
      }
      cat.items.push(item);
      continue;
    }
    const key = categoryKey(item);
    let cat = catMap.get(key);
    if (!cat) {
      const pc = parseCategory(item.category, item.source);
      cat = { key, emoji: pc.emoji, name: pc.name, items: [], sections: null };
      catMap.set(key, cat);
      cats.push(cat);
    }
    cat.items.push(item);
  }
  for (const cat of cats) {
    if (cat.folderRoot) {
      const rcfg = rootCfgById(cat.rootId);
      cat.flat = !!(rcfg && rcfg.group_by === 'flat');
      if (!cat.flat) cat.tree = buildDirTree(cat.items, cat.rootId);
      continue;
    }
    const secNames = new Set(cat.items.map((i) => (i.section || '').trim()).filter(Boolean));
    if (secNames.size >= 2) {
      const list = [];
      const map = new Map();
      for (const item of cat.items) {
        const sname = (item.section || '').trim() || '其他';
        let sec = map.get(sname);
        if (!sec) {
          sec = { key: cat.key + '/sec:' + sname, name: sname, items: [] };
          map.set(sname, sec);
          list.push(sec);
        }
        sec.items.push(item);
      }
      cat.sections = list;
    }
  }
  return cats;
}

function saveCollapsed() {
  localStorage.setItem('paperReader.collapsed', JSON.stringify([...state.collapsed]));
}

function ensureGroupExpanded(item) {
  if (!item) return;
  if (item.source === 'folder') {
    let changed = state.collapsed.delete('root:' + item.root_id);
    let acc = '';
    for (const part of (item.dir_rel || '').split('/').filter(Boolean)) {
      acc = acc ? acc + '/' + part : part;
      if (state.collapsed.delete('rootfolder:' + item.root_id + ':' + acc)) changed = true;
    }
    if (changed) saveCollapsed();
    return;
  }
  const key = categoryKey(item);
  let changed = state.collapsed.delete(key);
  if (item.section) changed = state.collapsed.delete(key + '/sec:' + item.section.trim()) || changed;
  if (changed) saveCollapsed();
}

function chevronHtml() {
  return '<svg viewBox="0 0 24 24" class="ico lib-cat-chev"><path d="M6 9l6 6 6-6"/></svg>';
}

function makeLibMeta(item) {
  const meta = document.createElement('div');
  meta.className = 'lib-meta';
  if (item.has_note && item.sync) {
    const dot = document.createElement('span');
    dot.className = 'lib-dot ' + item.sync.state;
    dot.title = item.sync.state === 'synced' ? 'Notion 已同步' : '有未同步到 Notion 的修改';
    meta.appendChild(dot);
  } else if (item.has_note) {
    const dot = document.createElement('span');
    dot.className = 'lib-dot';
    dot.title = '本地笔记';
    meta.appendChild(dot);
  }
  if (!item.has_note) {
    const badge = document.createElement('span');
    badge.className = 'lib-badge';
    badge.textContent = '无笔记';
    meta.appendChild(badge);
  }
  return meta;
}

function buildLibItem(item) {
  const row = document.createElement('div');
  row.className = 'lib-item' + (state.current && state.current.id === item.id ? ' active' : '');
  row.dataset.id = item.id;
  row.title = displayTitle(item) + (item.dir_rel ? `\n${item.root_name || ''} / ${item.dir_rel}` : (item.category ? `\n${item.category}` : ''));
  const area = document.createElement('div');
  area.className = 'lib-area';
  const t = document.createElement('div');
  t.className = 'lib-title';
  t.textContent = displayTitle(item);
  area.appendChild(t);
  const bits = [];
  const kindLabel = KIND_LABEL[item.kind];
  if (kindLabel) bits.push(kindLabel);
  if (!item.has_pdf && !item.has_html) bits.push('无 PDF');
  if (bits.length) {
    const sub = document.createElement('div');
    sub.className = 'lib-sub';
    sub.textContent = bits.join(' · ');
    area.appendChild(sub);
  }
  row.appendChild(area);
  row.appendChild(makeLibMeta(item));
  row.addEventListener('click', () => openPaper(item.id));
  return row;
}

function buildDirGroup(node, rootId, q) {
  const key = 'rootfolder:' + rootId + ':' + node.key;
  const fold = document.createElement('div');
  fold.className = 'lib-sub-group lib-folder' + (!q && state.collapsed.has(key) ? ' collapsed' : '');
  const head = document.createElement('div');
  head.className = 'lib-sub-head';
  head.title = node.key;
  head.innerHTML = chevronHtml();
  const nm = document.createElement('span');
  nm.className = 'lib-cat-name';
  nm.style.fontWeight = '500';
  nm.textContent = node.name;
  const cnt = document.createElement('span');
  cnt.className = 'lib-cat-count';
  cnt.textContent = String(node.count);
  head.append(nm, cnt);
  head.addEventListener('click', () => {
    if (q) return;
    if (state.collapsed.has(key)) state.collapsed.delete(key); else state.collapsed.add(key);
    saveCollapsed();
    fold.classList.toggle('collapsed');
  });
  const body = document.createElement('div');
  body.className = 'lib-sub-body';
  for (const item of node.items) body.appendChild(buildLibItem(item));
  for (const child of node.children) body.appendChild(buildDirGroup(child, rootId, q));
  fold.append(head, body);
  return fold;
}

function renderSidebar() {
  const list = $('library-list');
  const q = state.filter.trim().toLowerCase();
  const cats = buildSidebarModel();
  const frag = document.createDocumentFragment();

  for (const cat of cats) {
    const catEl = document.createElement('div');
    catEl.className = 'lib-cat' + (!q && state.collapsed.has(cat.key) ? ' collapsed' : '');

    const head = document.createElement('div');
    head.className = 'lib-cat-head';
    head.title = cat.name;
    head.innerHTML = chevronHtml();
    const emoji = document.createElement('span');
    emoji.className = 'lib-cat-emoji';
    emoji.textContent = cat.emoji;
    const name = document.createElement('span');
    name.className = 'lib-cat-name';
    name.textContent = cat.name;
    const count = document.createElement('span');
    count.className = 'lib-cat-count';
    count.textContent = String(cat.items.length);
    head.append(emoji, name, count);
    head.addEventListener('click', () => {
      if (q) return;
      if (state.collapsed.has(cat.key)) state.collapsed.delete(cat.key); else state.collapsed.add(cat.key);
      saveCollapsed();
      catEl.classList.toggle('collapsed');
    });

    const body = document.createElement('div');
    body.className = 'lib-cat-body';
    if (cat.folderRoot && cat.tree) {
      for (const item of cat.tree.items) body.appendChild(buildLibItem(item));
      for (const child of cat.tree.children) body.appendChild(buildDirGroup(child, cat.rootId, q));
    } else if (cat.sections) {
      for (const sec of cat.sections) {
        const sg = document.createElement('div');
        sg.className = 'lib-sub-group' + (!q && state.collapsed.has(sec.key) ? ' collapsed' : '');
        const sh = document.createElement('div');
        sh.className = 'lib-sub-head';
        sh.title = sec.name;
        sh.innerHTML = chevronHtml();
        const sn = document.createElement('span');
        sn.className = 'lib-cat-name';
        sn.style.fontWeight = '500';
        sn.textContent = sec.name;
        const cnt = document.createElement('span');
        cnt.className = 'lib-cat-count';
        cnt.textContent = String(sec.items.length);
        sh.append(sn, cnt);
        sh.addEventListener('click', () => {
          if (q) return;
          if (state.collapsed.has(sec.key)) state.collapsed.delete(sec.key); else state.collapsed.add(sec.key);
          saveCollapsed();
          sg.classList.toggle('collapsed');
        });
        const sb = document.createElement('div');
        sb.className = 'lib-sub-body';
        for (const item of sec.items) sb.appendChild(buildLibItem(item));
        sg.append(sh, sb);
        body.appendChild(sg);
      }
    } else {
      for (const item of cat.items) body.appendChild(buildLibItem(item));
    }

    catEl.append(head, body);
    frag.appendChild(catEl);
  }

  if (!cats.length) {
    const empty = document.createElement('div');
    empty.className = 'lib-empty';
    empty.textContent = q ? '没有匹配的论文' : '没有找到论文';
    frag.appendChild(empty);
  }
  list.innerHTML = '';
  list.appendChild(frag);
  const activeRow = list.querySelector('.lib-item.active');
  if (activeRow) activeRow.scrollIntoView({ block: 'nearest' });
}

function refreshSidebarItem(item) {
  const row = document.querySelector(`.lib-item[data-id="${CSS.escape(item.id)}"]`);
  if (!row) return;
  const oldMeta = row.querySelector('.lib-meta');
  if (oldMeta) oldMeta.replaceWith(makeLibMeta(item));
  else renderSidebar();
}

/* ============================== open paper ============================== */
async function openPaper(id) {
  if (state.current && state.current.id === id) return;
  if (activeBlock) commitActiveBlock();
  if (state.note.dirty) {
    const ok = await saveNote();
    if (!ok) return;
  }
  const item = state.byId.get(id);
  if (!item) return;
  if (state.current && state.current.id !== id) await leaveAiForPaper(state.current);
  const seq = ++state.openSeq;
  state.current = item;
  localStorage.setItem('paperReader.last', id);
  if (location.hash !== '#id=' + encodeURIComponent(id)) {
    history.replaceState(null, '', '#id=' + encodeURIComponent(id));
  }
  $('doc-title').textContent = displayTitle(item);
  ensureGroupExpanded(item);
  renderSidebar();
  resetTranslateUI();
  hideConflict();
  closeLightbox();
  resetAnnotations();
  resetAiForPaper();
  applyNoteTabVisibility();
  updateNoteToolbar();
  await loadNote(item, seq);
  if (seq !== state.openSeq) return;
  loadAnnotations(item);
  if (seq !== state.openSeq) return;
  openPdf(item);
  if (state.noteTab === 'ai') loadAiHistory(item);
}

function updateNoteToolbar() {
  const item = state.current;
  const note = state.note;
  const showEdit = !!item && note.exists;
  $('btn-toggle-edit').classList.toggle('hidden', !showEdit);
  $('btn-toggle-edit-text').textContent = note.mode === 'edit' ? '完成' : '源码';
  $('btn-toggle-edit').title = note.mode === 'edit' ? '返回阅读视图 (⌘E)' : '切换 Markdown 源码模式 (⌘E)';
  $('btn-new-note').classList.toggle('hidden', !(item && !note.exists));
  $('btn-bind-note').classList.toggle('hidden', !canBindNote(item));
  const canSync = item && item.source === 'archive' && item.notion_page_id && note.exists && state.notionEnabled;
  $('btn-sync').classList.toggle('hidden', !canSync);
  const link = $('link-notion');
  if (item && item.notion_url) {
    link.classList.remove('hidden');
    link.href = item.notion_url;
  } else {
    link.classList.add('hidden');
  }
  applyNoteTabVisibility();
}

/* ============================== notes ============================== */
async function loadNote(item, seq) {
  state.note = freshNote();
  hideConflict();
  let data;
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/note`);
    data = await res.json();
  } catch (e) {
    if (seq === state.openSeq) setNoteStatus('读取笔记失败', 'err');
    return;
  }
  if (seq !== state.openSeq) return;
  state.note.exists = !!data.exists;
  state.note.content = data.content || '';
  state.note.etag = data.etag;
  state.note.path = data.path || '';
  state.note.blankContent = data.blank_content || '';
  renderNoteArea();
  $('note-view').scrollTop = 0;
  updateNoteProgress();
  updateTocActive();
}

/** 渲染笔记 Markdown 并同步目录与阅读进度。 */
function renderNoteHtml(content, item) {
  const view = $('note-view');
  activeBlock = null;
  const env = { paperId: item.id };
  view.innerHTML = md.render(content, env);
  prepareRenderedNote(view, content, item);
  renderToc(env.toc || []);
  updateNoteProgress();
  updateTocActive();
}

/* ============================== rendered in-place editing ============================== */
/** 计算顶层渲染块对应的源码行范围（0 起始，半开区间）。 */
function computeBlockRanges(content, item) {
  const lines = content.split('\n');
  const tokens = md.parse(content, { paperId: item.id });
  const ranges = [];
  let depth = 0;
  let cur = null;
  const finish = () => {
    if (!cur) return;
    let end = cur.end;
    while (end > cur.start && (lines[end - 1] ?? '').trim() === '') end--;
    if (end > cur.start && !cur.skip) ranges.push({ start: cur.start, end, type: cur.type });
    cur = null;
  };
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (depth === 0 && !cur && t.map && t.nesting !== -1) {
      cur = { start: t.map[0], end: t.map[1], type: t.type };
      if (t.type === 'html_block' && /^\s*<!--[\s\S]*-->\s*$/.test(t.content)) {
        cur.skip = true;
        finish();
        continue;
      }
      if (t.type === 'html_block' && /^\s*<details\b/i.test(t.content)) {
        let j = i + 1;
        while (j < tokens.length) {
          const tj = tokens[j];
          if (tj.map) cur.end = Math.max(cur.end, tj.map[1]);
          if (tj.type === 'html_block' && /<\/details>/i.test(tj.content)) { j++; break; }
          j++;
        }
        cur.type = 'details';
        finish();
        i = j - 1;
        continue;
      }
      if (t.nesting === 0) { finish(); continue; }
    } else if (cur && t.map) {
      cur.end = Math.max(cur.end, t.map[1]);
    }
    if (t.nesting === 1) depth++;
    else if (t.nesting === -1) {
      depth = Math.max(0, depth - 1);
      if (depth === 0) finish();
    } else if (depth === 0 && cur) {
      finish();
    }
  }
  finish();
  return ranges;
}

/** 给顶层渲染块写入源码范围并启用原地编辑。 */
function prepareRenderedNote(view, content, item) {
  const ranges = computeBlockRanges(content, item);
  const kids = [...view.children];
  if (kids.length !== ranges.length) {
    // 结构无法可靠对齐时保持只读，避免把编辑写回错误的源码行
    console.warn('[note-edit] block/range mismatch', kids.length, ranges.length);
    return;
  }
  for (let i = 0; i < kids.length; i++) {
    const el = kids[i];
    const r = ranges[i];
    el.dataset.srcStart = String(r.start);
    el.dataset.srcEnd = String(r.end);
    el.dataset.blockType = r.type;
    setupEditableTop(el);
  }
}

/** 让某个叶子块可原地编辑，并把公式/图片/锚点/复选框设为原子节点。 */
function makeEditable(el) {
  if (!el || el.dataset.editableReady === '1') return;
  el.dataset.editableReady = '1';
  el.setAttribute('contenteditable', 'true');
  el.setAttribute('spellcheck', 'false');
  el.querySelectorAll('.math-inline, .heading-anchor, img, input.task-checkbox').forEach((n) => {
    n.setAttribute('contenteditable', 'false');
  });
}

function setupListEditable(list) {
  for (const li of list.children) {
    if (li.tagName !== 'LI') continue;
    makeEditable(li);
    for (const nested of li.children) {
      if (nested.tagName === 'UL' || nested.tagName === 'OL') setupListEditable(nested);
      else if (nested.tagName === 'P') nested.querySelectorAll(':scope > ul, :scope > ol').forEach(setupListEditable);
    }
  }
}

function setupBlockquoteEditable(bq) {
  for (const child of bq.children) {
    if (child.classList.contains('alert-title')) continue;
    if (child.matches('p, h1, h2, h3, h4')) makeEditable(child);
    else if (child.matches('ul, ol')) setupListEditable(child);
    else if (child.matches('blockquote')) setupBlockquoteEditable(child);
  }
}

function setupNestedEditable(el) {
  if (!el || el.nodeType !== 1) return;
  if (el.matches('p, h1, h2, h3, h4')) {
    if (el.querySelector('.note-fig')) {
      const cap = el.querySelector('.figcaption');
      if (cap) makeEditable(cap);
      return;
    }
    makeEditable(el);
  } else if (el.matches('ul, ol')) setupListEditable(el);
  else if (el.matches('table')) el.querySelectorAll('th, td').forEach(makeEditable);
  else if (el.matches('blockquote')) setupBlockquoteEditable(el);
  else if (el.matches('details')) setupEditableTop(el);
  else el.querySelectorAll('p, li').forEach((n) => makeEditable(n));
}

function setupEditableTop(el) {
  if (!el || el.nodeType !== 1) return;
  if (el.matches('.math-block, .code-block, hr')) { el.dataset.sourceOnly = '1'; return; }
  if (el.tagName === 'DETAILS') {
    const summary = el.querySelector(':scope > summary');
    if (summary && !summary.querySelector('.summary-text')) {
      const span = document.createElement('span');
      span.className = 'summary-text';
      while (summary.firstChild) span.appendChild(summary.firstChild);
      summary.appendChild(span);
    }
    const st = el.querySelector(':scope > summary .summary-text');
    if (st) makeEditable(st);
    for (const child of el.children) {
      if (child === summary) continue;
      setupNestedEditable(child);
    }
    return;
  }
  setupNestedEditable(el);
}

function topBlockOf(node) {
  const view = $('note-view');
  let n = node;
  while (n && n !== view) {
    if (n.parentElement === view) return n;
    n = n.parentElement;
  }
  return null;
}

function getBlockRange(el) {
  return [Number(el.dataset.srcStart), Number(el.dataset.srcEnd)];
}

function mdInlineEscape(text) {
  return String(text)
    .replace(/\\/g, '\\\\')
    .replace(/([`$])/g, '\\$1')
    .replace(/<(?=[A-Za-z/!])/g, '\\<');
}

function mdCodeSpan(text) {
  const s = String(text);
  const runs = s.match(/`+/g) || [];
  const fence = '`'.repeat(Math.max(1, ...runs.map((r) => r.length + 1)));
  const pad = s.startsWith('`') || s.endsWith('`') ? ' ' : '';
  return fence + pad + s + pad + fence;
}

function serializeNodes(nodes, ctx) {
  let out = '';
  for (const child of nodes) {
    if (child.nodeType === 3) { out += mdInlineEscape(child.nodeValue.replace(/\u00a0/g, ' ')); continue; }
    if (child.nodeType !== 1) continue;
    const tag = child.tagName;
    const cls = child.classList;
    if (cls.contains('heading-anchor')) continue;
    if (cls.contains('math-inline')) {
      const tex = child.dataset.tex || '';
      out += '$' + tex + '$';
      continue;
    }
    if (cls.contains('figcaption')) continue;
    if (cls.contains('note-fig')) { out += figureMarkdown(child); continue; }
    if (tag === 'STRONG' || tag === 'B') out += '**' + serializeNodes(child.childNodes, ctx) + '**';
    else if (tag === 'EM' || tag === 'I') out += '*' + serializeNodes(child.childNodes, ctx) + '*';
    else if (tag === 'DEL' || tag === 'S') out += '~~' + serializeNodes(child.childNodes, ctx) + '~~';
    else if (tag === 'CODE') out += mdCodeSpan(child.textContent || '');
    else if (tag === 'A') {
      const href = child.getAttribute('href') || '';
      const label = serializeNodes(child.childNodes, ctx).trim().replace(/\]/g, '\\]');
      if (/^https?:\/\//i.test(href) && (label === href || !label)) out += href;
      else out += '[' + label + '](' + href + ')';
    } else if (tag === 'IMG') {
      const src = child.dataset.mdSrc || child.getAttribute('src') || '';
      const alt = (child.getAttribute('alt') || '').replace(/\]/g, '\\]');
      out += '![' + alt + '](' + src + ')';
    } else if (tag === 'BR') out += '<br>';
    else if (tag === 'INPUT') continue;
    else if (tag === 'SUP' || tag === 'SUB' || tag === 'KBD' || tag === 'MARK') {
      out += '<' + tag.toLowerCase() + '>' + serializeNodes(child.childNodes, ctx) + '</' + tag.toLowerCase() + '>';
    } else if (child.hasAttribute('data-tex')) {
      out += '$' + child.dataset.tex + '$';
    } else {
      out += serializeNodes(child.childNodes, ctx);
    }
  }
  return out;
}

function serializeInlineEl(el) {
  return serializeNodes(el.childNodes, {}).replace(/[ \t]+\n/g, '\n').trim();
}

function escapeLineStart(mdText) {
  return mdText.split('\n').map((line) => {
    if (/^\s*(#{1,6}\s|>|[-+*]\s|\d+[.)]\s|```|---\s*$|\$\$)/.test(line)) {
      return line.replace(/^(\s*)/, '$1\\');
    }
    return line;
  }).join('\n');
}

function figureMarkdown(fig) {
  const img = fig.querySelector('img');
  if (!img) return '';
  const cap = fig.querySelector('.figcaption');
  const alt = (cap ? cap.textContent : img.getAttribute('alt') || '').trim().replace(/\n+/g, ' ').replace(/\]/g, '\\]');
  const src = img.dataset.mdSrc || img.getAttribute('src') || '';
  return '![' + alt + '](' + src + ')';
}

function serializeFigureParagraph(p) {
  return escapeLineStart(serializeInlineEl(p));
}

function serializeList(list) {
  const ordered = list.tagName === 'OL';
  const start = ordered ? (parseInt(list.getAttribute('start') || '1', 10) || 1) : 1;
  const loose = [...list.children].some((li) => li.querySelector(':scope > p'));
  const out = [];
  let idx = 0;
  for (const li of list.children) {
    if (li.tagName !== 'LI') continue;
    const marker = ordered ? `${start + idx}.` : '-';
    idx++;
    const cb = li.querySelector(':scope > input.task-checkbox, :scope > p > input.task-checkbox');
    const task = cb ? (cb.checked ? '[x] ' : '[ ] ') : '';
    let first = '';
    let seen = false;
    const rest = [];
    for (const c of li.childNodes) {
      if (c.nodeType === 3) {
        const txt = serializeNodes([c], {});
        if (!seen && !txt.trim()) continue;
        first += txt;
        if (txt.trim()) seen = true;
        continue;
      }
      if (c.nodeType !== 1) continue;
      if (c.tagName === 'INPUT') continue;
      if (c.tagName === 'UL' || c.tagName === 'OL') { rest.push({ kind: 'list', text: serializeList(c) }); continue; }
      if (c.tagName === 'P') {
        const ptxt = serializeNodes(c.childNodes, {});
        if (!seen && !first.trim()) { first = ptxt; if (ptxt.trim()) seen = true; }
        else rest.push({ kind: 'p', text: serializeInlineEl(c) });
        continue;
      }
      const t = serializeNodes([c], {});
      first += t;
      if (t.trim()) seen = true;
    }
    first = first.replace(/\s+/g, ' ').trim();
    const head = `${marker} ${task}${escapeLineStart(first)}`.replace(/\s+$/, '');
    if (!rest.length) { out.push(head); continue; }
    const indent = '  ';
    const lines = [head];
    rest.forEach((block) => {
      if (block.kind === 'p') lines.push('');
      for (const line of block.text.split('\n')) lines.push(line ? indent + line : '');
    });
    out.push(lines.join('\n'));
  }
  return out.join(loose ? '\n\n' : '\n');
}

function serializeBlockquote(bq) {
  const isAlert = bq.classList.contains('alert');
  let alertType = '';
  if (isAlert) {
    const m = [...bq.classList].find((c) => c.startsWith('alert-') && ALERT_META[c.slice(6)]);
    alertType = m ? m.slice(6) : 'note';
  }
  const parts = [];
  for (const c of bq.children) {
    if (c.classList.contains('alert-title')) continue;
    if (c.matches('p, h1, h2, h3, h4')) parts.push(serializeInlineEl(c));
    else if (c.matches('ul, ol')) parts.push(serializeList(c));
    else if (c.matches('blockquote')) parts.push(serializeBlockquote(c));
    else parts.push(serializeInlineEl(c));
  }
  let body = parts.join('\n\n');
  if (isAlert) body = '[!' + alertType.toUpperCase() + ']\n' + body;
  return body.split('\n').map((line) => (line ? '> ' + line : '>')).join('\n');
}

function serializeTable(table) {
  const rows = [...table.querySelectorAll('tr')];
  if (!rows.length) return '';
  const cellText = (c) => serializeNodes(c.childNodes, {}).replace(/\s+/g, ' ').trim().replace(/\|/g, '\\|');
  const header = rows[0];
  const aligns = [...header.children].map((c) => {
    const a = c.style.textAlign || '';
    if (a === 'center') return ':---:';
    if (a === 'right') return '---:';
    if (a === 'left') return ':---';
    return '---';
  });
  const lines = [];
  lines.push('| ' + [...header.children].map(cellText).join(' | ') + ' |');
  lines.push('|' + aligns.join('|') + '|');
  for (let i = 1; i < rows.length; i++) {
    const cells = [...rows[i].children];
    if (!cells.length) continue;
    lines.push('| ' + cells.map(cellText).join(' | ') + ' |');
  }
  return lines.join('\n');
}

function serializeDetails(el) {
  const summary = el.querySelector(':scope > summary');
  let summaryText = '';
  if (summary) {
    const st = summary.querySelector('.summary-text') || summary;
    summaryText = serializeNodes(st.childNodes, {}).trim();
  }
  const inner = [];
  for (const c of el.children) {
    if (c === summary) continue;
    const s = serializeTopElement(c);
    if (s.trim()) inner.push(s);
  }
  return '<details>\n<summary>' + summaryText + '</summary>\n\n' + inner.join('\n\n') + '\n\n</details>';
}

function serializeTopElement(el) {
  if (el.tagName === 'DETAILS') return serializeDetails(el);
  if (/^H[1-6]$/.test(el.tagName)) return '#'.repeat(Number(el.tagName[1])) + ' ' + serializeInlineEl(el);
  if (el.tagName === 'P') {
    if (el.querySelector('.note-fig')) return serializeFigureParagraph(el);
    return escapeLineStart(serializeInlineEl(el));
  }
  if (el.tagName === 'UL' || el.tagName === 'OL') return serializeList(el);
  if (el.tagName === 'BLOCKQUOTE') return serializeBlockquote(el);
  if (el.tagName === 'TABLE') return serializeTable(el);
  if (el.tagName === 'HR') return '---';
  if (el.classList.contains('math-block')) {
    const tex = (el.dataset.tex || '').trim();
    return '$$\n' + tex + '\n$$';
  }
  if (el.classList.contains('code-block')) {
    const lang = (el.querySelector('.code-lang')?.textContent || '').trim();
    const code = (el.querySelector('pre code')?.textContent || '').replace(/\n$/, '');
    const runs = code.match(/`+/g) || [];
    const fence = '`'.repeat(Math.max(3, ...runs.map((r) => r.length + 1)));
    const info = lang && lang !== 'text' ? lang : '';
    return fence + info + '\n' + code + '\n' + fence;
  }
  if (el.tagName === 'DIV' || el.tagName === 'SECTION') {
    return [...el.children].map(serializeTopElement).join('\n\n');
  }
  return escapeLineStart(serializeInlineEl(el));
}

function serializeTopBlock(el) {
  return serializeTopElement(el).replace(/\s+$/, '');
}

/** 用新渲染文本替换某个顶层块对应的源码行，并平移后续块的行号范围。 */
function spliceTopBlock(el, text) {
  spliceBlockSource({ el, start: Number(el.dataset.srcStart), end: Number(el.dataset.srcEnd) }, text);
}

function spliceBlockSource(b, text) {
  const lines = state.note.content.split('\n');
  const oldEnd = b.end;
  const parts = text.split('\n');
  lines.splice(b.start, oldEnd - b.start, ...parts);
  state.note.content = lines.join('\n');
  const newEnd = b.start + parts.length;
  const delta = newEnd - oldEnd;
  b.end = newEnd;
  b.el.dataset.srcEnd = String(newEnd);
  if (delta !== 0) {
    for (const el of $('note-view').children) {
      if (el === b.el) continue;
      const s = Number(el.dataset.srcStart);
      if (!Number.isNaN(s) && s >= oldEnd) {
        el.dataset.srcStart = String(s + delta);
        el.dataset.srcEnd = String(Number(el.dataset.srcEnd) + delta);
      }
    }
  }
  state.note.dirty = true;
  refreshNoteStatus();
  scheduleSave(700);
}

function syncActiveBlock() {
  if (!activeBlock) return;
  const b = activeBlock;
  clearTimeout(b.syncTimer);
  b.syncTimer = null;
  spliceBlockSource(b, serializeTopBlock(b.el));
}

function commitActiveBlock() {
  if (!activeBlock) return;
  const b = activeBlock;
  clearTimeout(b.syncTimer);
  syncActiveBlock();
  b.el.classList.remove('is-editing');
  activeBlock = null;
  refreshNoteStatus();
}

function dropActiveBlock() {
  if (!activeBlock) return;
  clearTimeout(activeBlock.syncTimer);
  activeBlock.el.classList.remove('is-editing');
  activeBlock = null;
  document.querySelectorAll('.block-src-edit').forEach((n) => { n.previousElementSibling && (n.previousElementSibling.style.display = ''); n.remove(); });
}

function cancelActiveBlock() {
  if (!activeBlock) return;
  const b = activeBlock;
  clearTimeout(b.syncTimer);
  const before = state.note.content;
  const parts = b.origSource.split('\n');
  const lines = state.note.content.split('\n');
  const oldEnd = b.end;
  lines.splice(b.start, oldEnd - b.start, ...parts);
  state.note.content = lines.join('\n');
  const newEnd = b.start + parts.length;
  const delta = newEnd - oldEnd;
  b.el.dataset.srcEnd = String(newEnd);
  if (delta !== 0) {
    for (const el of $('note-view').children) {
      if (el === b.el) continue;
      const s = Number(el.dataset.srcStart);
      if (!Number.isNaN(s) && s >= oldEnd) {
        el.dataset.srcStart = String(s + delta);
        el.dataset.srcEnd = String(Number(el.dataset.srcEnd) + delta);
      }
    }
  }
  b.el.innerHTML = b.snapshot;
  b.el.classList.remove('is-editing');
  activeBlock = null;
  if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  if (state.note.content !== before) {
    state.note.dirty = true;
    refreshNoteStatus();
    scheduleSave(300);
  }
}

/** 公式块 / 代码块：双击就地打开源码编辑框。 */
function openBlockSourceEditor(top) {
  if (activeBlock) commitActiveBlock();
  if (document.querySelector('.block-src-edit')) return;
  const [start, end] = getBlockRange(top);
  if (Number.isNaN(start) || Number.isNaN(end)) return;
  const source = state.note.content.split('\n').slice(start, end).join('\n');
  const ta = document.createElement('textarea');
  ta.className = 'block-src-edit';
  ta.value = source;
  ta.spellcheck = false;
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true;
    ta.removeEventListener('blur', onBlur);
    if (!save) { ta.remove(); top.style.display = ''; return; }
    const next = ta.value.replace(/\s+$/, '');
    if (next !== source) {
      const lines = state.note.content.split('\n');
      lines.splice(start, end - start, ...next.split('\n'));
      state.note.content = lines.join('\n');
      state.note.dirty = true;
      refreshNoteStatus();
    }
    ta.remove();
    top.style.display = '';
    const keepTop = $('note-view').scrollTop;
    renderNoteHtml(state.note.content, state.current);
    $('note-view').scrollTop = keepTop;
    if (next !== source) scheduleSave(300);
  };
  const onBlur = () => finish(true);
  top.style.display = 'none';
  top.insertAdjacentElement('afterend', ta);
  ta.addEventListener('blur', onBlur);
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
    else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); finish(true); }
  });
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);
}

function renderNoteArea() {
  const item = state.current;
  if (!item) return;
  const note = state.note;
  const view = $('note-view');
  const edit = $('note-edit');
  const empty = $('note-empty');

  if (!note.exists) {
    view.classList.add('hidden');
    edit.classList.add('hidden');
    empty.classList.remove('hidden');
    empty.innerHTML = '';
    const isFolder = item.source === 'folder';
    const big = document.createElement('div');
    big.className = 'big';
    big.textContent = isFolder ? '这篇 PDF 还没有对应的阅读笔记' : '这篇论文还没有阅读笔记';
    const sub = document.createElement('div');
    sub.className = 'sub';
    sub.textContent = isFolder
      ? '为这篇论文新建一篇 Markdown 笔记，保存在本地笔记目录；也可以关联已有的笔记文件。'
      : '可以新建一份空白笔记开始记录，或关联已有的 Markdown 笔记文件。';
    empty.appendChild(big);
    empty.appendChild(sub);
    if (isFolder && note.path) {
      const p = document.createElement('div');
      p.className = 'empty-path';
      p.textContent = '笔记路径：' + note.path;
      empty.appendChild(p);
    }
    const actions = document.createElement('div');
    actions.className = 'empty-actions';
    const btn = document.createElement('button');
    btn.className = 'text-btn primary';
    btn.textContent = '新建空白笔记';
    btn.addEventListener('click', createBlankNote);
    actions.appendChild(btn);
    if (canBindNote(item)) {
      const bindBtn = document.createElement('button');
      bindBtn.className = 'text-btn';
      bindBtn.textContent = '关联已有笔记…';
      bindBtn.addEventListener('click', openBindNoteModal);
      actions.appendChild(bindBtn);
    }
    empty.appendChild(actions);
    $('btn-toc').classList.add('hidden');
    $('note-toc').classList.add('hidden');
    updateNoteToolbar();
    refreshNoteStatus();
    updateNoteProgress();
    applyNoteTabVisibility();
    return;
  }

  empty.classList.add('hidden');
  if (note.mode === 'edit') {
    if (activeBlock) commitActiveBlock();
    view.classList.add('hidden');
    edit.classList.remove('hidden');
    edit.value = note.content;
    $('note-toc').classList.add('hidden');
    updateNoteToolbar();
    refreshNoteStatus();
    updateNoteProgress();
    applyNoteTabVisibility();
    return;
  }

  edit.classList.add('hidden');
  view.classList.remove('hidden');
  renderNoteHtml(note.content, item);
  updateNoteToolbar();
  refreshNoteStatus();
  applyNoteTabVisibility();
}

function refreshNoteStatus() {
  const item = state.current;
  const note = state.note;
  if (!item) { setNoteStatus(''); return; }
  const parts = [];
  let cls = '';
  if (note.exists) {
    if (note.saving) parts.push('保存中…');
    else if (note.dirty) { parts.push('未保存'); cls = 'warn'; }
    else if (note.savedAt) { parts.push('已保存 ' + note.savedAt); cls = 'ok'; }
    if (state.notionEnabled && item.source === 'archive' && item.notion_page_id) {
      if (item.sync && item.sync.state === 'synced') parts.push('Notion 已同步');
      else if (item.sync && item.sync.state === 'modified') parts.push('Notion 有未同步修改');
      else parts.push('尚未同步到 Notion');
      if (item.sync && item.sync.state === 'modified') cls = 'warn';
    }
  } else {
    parts.push('没有阅读笔记');
  }
  setNoteStatus(parts.join(' · '), cls);
}

function scheduleSave(delay = 900) {
  clearTimeout(state.note.saveTimer);
  state.note.saveTimer = setTimeout(() => { saveNote(); }, delay);
}

async function saveNote() {
  const item = state.current;
  const note = state.note;
  if (!item || !note.exists) return true;
  if (!note.dirty && !note.pending) return true;
  if (note.saving) { note.pending = true; return true; }
  const content = note.content;
  note.saving = true;
  note.pending = false;
  refreshNoteStatus();
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/note`, {
      method: 'PUT',
      headers: HDR_JSON,
      body: JSON.stringify({ content, base_etag: note.etag }),
    });
    if (res.status === 409) {
      const j = await res.json();
      note.saving = false;
      note.conflict = j;
      showConflict();
      refreshNoteStatus();
      return false;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = await res.json();
    note.etag = j.etag;
    if (note.content === content) note.dirty = false;
    note.saving = false;
    note.savedAt = new Date().toTimeString().slice(0, 8);
    item.has_note = true;
    item.note_etag = j.etag;
    if (item.sync && item.sync.state === 'synced') item.sync = { ...item.sync, state: 'modified' };
    refreshSidebarItem(item);
    refreshNoteStatus();
    if (note.pending || note.dirty) scheduleSave(300);
    return true;
  } catch (e) {
    note.saving = false;
    setNoteStatus('保存失败：' + e.message, 'err');
    return false;
  }
}

function showConflict() {
  $('conflict-banner').classList.remove('hidden');
}
function hideConflict() {
  $('conflict-banner').classList.add('hidden');
  if (state.note) state.note.conflict = null;
}

async function toggleEdit() {
  const note = state.note;
  if (!note.exists) return;
  if (note.mode === 'view') {
    if (activeBlock) commitActiveBlock();
    note.viewScroll = $('note-view').scrollTop;
    note.mode = 'edit';
    renderNoteArea();
    $('note-edit').focus();
  } else {
    note.content = $('note-edit').value;
    const ok = await saveNote();
    if (!ok) return;
    note.mode = 'view';
    renderNoteArea();
    $('note-view').scrollTop = note.viewScroll || 0;
    updateNoteProgress();
    updateTocActive();
  }
}

async function createBlankNote() {
  const item = state.current;
  if (!item) return;
  const title = displayTitle(item);
  const content = state.note.blankContent || renderNoteTemplate(title);
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/note`, {
      method: 'PUT',
      headers: HDR_JSON,
      body: JSON.stringify({ content, base_etag: null }),
    });
    if (res.status === 409) { toast('笔记已被其他地方创建，正在重新加载'); await loadNote(item, state.openSeq); return; }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = await res.json();
    item.has_note = true;
    item.note_etag = j.etag;
    state.note = { ...freshNote(), exists: true, content, etag: j.etag, mode: 'view', dirty: false, savedAt: new Date().toTimeString().slice(0, 8), path: state.note.path, blankContent: state.note.blankContent };
    refreshSidebarItem(item);
    renderNoteArea();
  } catch (e) {
    toast('新建笔记失败：' + e.message);
  }
}

/** 确保当前论文已有笔记文件（没有则按模板新建）；返回是否可继续写入。 */
async function ensureNoteExists() {
  const item = state.current;
  if (!item) return false;
  if (state.note.exists) return true;
  const content = state.note.blankContent || renderNoteTemplate(displayTitle(item));
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/note`, {
      method: 'PUT', headers: HDR_JSON, body: JSON.stringify({ content, base_etag: null }),
    });
    if (res.status === 409) { await loadNote(item, state.openSeq); return state.note.exists; }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = await res.json();
    item.has_note = true;
    item.note_etag = j.etag;
    state.note = { ...freshNote(), exists: true, content, etag: j.etag, savedAt: new Date().toTimeString().slice(0, 8), path: state.note.path, blankContent: state.note.blankContent };
    refreshSidebarItem(item);
    renderNoteArea();
    return true;
  } catch (e) {
    toast('新建笔记失败：' + e.message);
    return false;
  }
}

/** 把一段 Markdown 追加到当前笔记末尾并保存（无笔记时先按模板新建）。 */
async function appendToNote(markdown) {
  const item = state.current;
  if (!item) { toast('请先打开一篇论文'); return false; }
  if (!(await ensureNoteExists())) return false;
  if (!state.note.exists) return false;
  if (activeBlock) commitActiveBlock();
  const base = state.note.content.replace(/\s+$/, '');
  state.note.content = base + '\n' + markdown;
  state.note.dirty = true;
  state.note.mode = 'view';
  refreshNoteStatus();
  const keepTop = $('note-view').scrollTop;
  renderNoteArea();
  $('note-view').scrollTop = keepTop;
  return saveNote();
}

async function onConflictReload() {
  const conflict = state.note.conflict;
  if (!conflict) return;
  clearTimeout(state.note.saveTimer);
  dropActiveBlock();
  state.note.content = conflict.content || '';
  state.note.etag = conflict.etag;
  state.note.dirty = false;
  hideConflict();
  renderNoteArea();
  $('note-view').scrollTop = 0;
  toast('已载入磁盘版本');
}

async function onConflictOverwrite() {
  const conflict = state.note.conflict;
  if (!conflict) return;
  clearTimeout(state.note.saveTimer);
  state.note.etag = conflict.etag;
  hideConflict();
  state.note.dirty = true;
  await saveNote();
}

async function refreshNoteFromDisk() {
  const item = state.current;
  const note = state.note;
  if (!item || !note.exists || note.mode !== 'view' || note.dirty || note.saving) return;
  if (activeBlock || document.querySelector('.block-src-edit')) return;
  const ae = document.activeElement;
  if (ae && ae.isContentEditable && $('note-view').contains(ae)) return;
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/note`);
    if (!res.ok) return;
    const j = await res.json();
    if (!j.exists) return;
    if (j.etag && j.etag !== note.etag) {
      note.content = j.content;
      note.etag = j.etag;
      const keepTop = $('note-view').scrollTop;
      renderNoteHtml(note.content, item);
      $('note-view').scrollTop = keepTop;
      toast('笔记已从磁盘更新');
    }
  } catch (e) { /* ignore */ }
}

/* ============================== TOC / progress ============================== */
function renderToc(toc) {
  const btn = $('btn-toc');
  const box = $('note-toc');
  const list = $('toc-list');
  list.innerHTML = '';
  const has = Array.isArray(toc) && toc.length > 0;
  btn.classList.toggle('hidden', !has);
  if (!has) { box.classList.add('hidden'); return; }
  for (const h of toc) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'toc-item toc-l' + Math.min(3, h.level);
    b.textContent = h.text || '(无标题)';
    b.title = h.text || '';
    b.dataset.id = h.id;
    b.addEventListener('click', () => {
      const el = document.getElementById(h.id);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    list.appendChild(b);
  }
  box.classList.toggle('hidden', !state.tocOpen);
  btn.classList.toggle('is-on', state.tocOpen);
}

function toggleToc(force) {
  state.tocOpen = typeof force === 'boolean' ? force : !state.tocOpen;
  localStorage.setItem('paperReader.tocOpen', state.tocOpen ? '1' : '0');
  $('note-toc').classList.toggle('hidden', !state.tocOpen || $('btn-toc').classList.contains('hidden'));
  $('btn-toc').classList.toggle('is-on', state.tocOpen);
  if (state.tocOpen) updateTocActive();
}

function updateNoteProgress() {
  const view = $('note-view');
  const bar = $('note-progress-bar');
  if (!view || view.classList.contains('hidden')) { bar.style.width = '0%'; return; }
  const max = view.scrollHeight - view.clientHeight;
  const pct = max > 4 ? Math.min(100, Math.max(0, (view.scrollTop / max) * 100)) : 0;
  bar.style.width = pct.toFixed(1) + '%';
}

function updateTocActive() {
  const view = $('note-view');
  const items = document.querySelectorAll('#toc-list .toc-item');
  if (!view || !items.length) return;
  const heads = view.querySelectorAll('h1, h2, h3');
  const vTop = view.getBoundingClientRect().top;
  let activeId = null;
  for (const h of heads) {
    const top = h.getBoundingClientRect().top - vTop;
    if (top <= 84) activeId = h.id; else break;
  }
  if (!activeId && heads.length) activeId = heads[0].id;
  for (const it of items) it.classList.toggle('active', it.dataset.id === activeId);
}

/* ============================== lightbox ============================== */
function openLightbox(src, caption) {
  if (!src) return;
  $('lightbox-img').src = src;
  $('lightbox-img').alt = caption || '';
  $('lightbox-cap').textContent = caption || '';
  $('lightbox').classList.remove('hidden');
}
function closeLightbox() {
  const box = $('lightbox');
  if (box.classList.contains('hidden')) return;
  box.classList.add('hidden');
  $('lightbox-img').removeAttribute('src');
}

/* ============================== Notion sync ============================== */
async function runNotionSync() {
  const item = state.current;
  if (!item || !item.notion_page_id) return;
  if (activeBlock) commitActiveBlock();
  if (state.note.dirty) {
    const ok = await saveNote();
    if (!ok) { toast('笔记有冲突未解决，先处理冲突再同步'); return; }
  }
  const ok = window.confirm(`将用本地笔记覆盖 Notion 页面「${item.title}」的全部内容（页面链接和位置不变），确定继续？`);
  if (!ok) return;
  const modal = $('sync-modal');
  const log = $('sync-log');
  const result = $('sync-result');
  log.textContent = '';
  result.textContent = '同步中…';
  modal.classList.remove('hidden');
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/sync`, { method: 'POST', headers: HDR_WRITE });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      log.textContent = j.message || `HTTP ${res.status}`;
      result.textContent = '同步失败';
      return;
    }
    let exitCode = null;
    await readNdjson(res, (obj) => {
      if (obj.type === 'log') {
        log.textContent += obj.text + '\n';
        log.scrollTop = log.scrollHeight;
      } else if (obj.type === 'exit') {
        exitCode = obj.code;
      }
    });
    if (exitCode === 0) {
      result.textContent = '同步成功 ✓';
      item.sync = { state: 'synced', synced_at: new Date().toISOString().slice(0, 19) };
      refreshSidebarItem(item);
      refreshNoteStatus();
    } else if (exitCode === 6) {
      result.textContent = '同步被拦截（退出码 6）：笔记里有内部内容词表命中的词，请改写或包进 <!-- internal --> 块';
    } else if (exitCode === 4) {
      result.textContent = '同步完成但读回验收失败（退出码 4），可稍后重试或检查 Notion 页面';
    } else {
      result.textContent = `同步失败（退出码 ${exitCode}）`;
    }
  } catch (e) {
    log.textContent += '\n' + String(e);
    result.textContent = '同步失败';
  }
}

/* ============================== PDF viewer ============================== */
function destroyPdf() {
  pdfState.token++;
  pdfState.zoomGen++;
  clearTimeout(pdfState.settleTimer);
  if (pdfState.observer) { pdfState.observer.disconnect(); pdfState.observer = null; }
  if (pdfState.loadingTask) { try { pdfState.loadingTask.destroy(); } catch (e) { /* */ } pdfState.loadingTask = null; }
  pdfState.doc = null;
  pdfState.pages = [];
  pdfState.numPages = 0;
  pdfState.currentPage = 1;
  pdfState.figureStats.clear();
  $('pdf-pages').innerHTML = '';
  $('page-total').textContent = '0';
  $('page-input').value = '1';
  resetPdfSearch();
}

function showPdfEmpty(html) {
  const el = $('pdf-empty');
  el.innerHTML = html;
  el.classList.remove('hidden');
  $('pdf-toolbar').classList.add('hidden');
  const tip = $('pdf-tip');
  if (tip) tip.classList.add('hidden');
}

async function openPdf(item) {
  destroyPdf();
  hideWebViewer();
  $('pdf-empty').classList.add('hidden');
  const pdfTip = $('pdf-tip');
  if (pdfTip) pdfTip.classList.add('hidden');
  if (!item.has_pdf) {
    if (item.has_html) {
      await openWebReport(item);
      return;
    }
    showPdfEmpty('<div class="big">该来源没有 PDF</div><div class="sub">网页报告或调研报告只有笔记内容，右侧查看即可。</div>');
    return;
  }
  $('pdf-toolbar').classList.remove('hidden');
  const token = ++pdfState.token;
  try {
    const loadingTask = pdfjsLib.getDocument({ url: `/api/paper/${encodeURIComponent(item.id)}/pdf` });
    pdfState.loadingTask = loadingTask;
    const doc = await loadingTask.promise;
    if (token !== pdfState.token) { try { doc.destroy(); } catch (e) { /* */ } return; }
    pdfState.doc = doc;
    pdfState.numPages = doc.numPages;
    const pages = [];
    let maxW = 0;
    for (let n = 1; n <= doc.numPages; n++) {
      const page = await doc.getPage(n);
      const vp = page.getViewport({ scale: 1 });
      pages.push({ num: n, baseW: vp.width, baseH: vp.height, el: null, rendered: false, rendering: false, renderedScale: null, canvasEl: null, textLayerEl: null });
      maxW = Math.max(maxW, vp.width);
    }
    if (token !== pdfState.token) return;
    pdfState.pages = pages;
    pdfState.maxW = maxW || 612;
    $('page-total').textContent = String(doc.numPages);
    buildPageElements();
    pdfState.zoomMode = 'fit';
    fitWidth();
    renderPdfTip();
  } catch (err) {
    if (token === pdfState.token) {
      console.error(err);
      if (err && err.name === 'RenderingCancelledException') return;
      showPdfEmpty(`<div class="big">PDF 加载失败</div><div class="sub">${escapeHtml(err.message || String(err))}</div>`);
    }
  }
}

/* ---------- 网页报告快照阅读视图 ---------- */
function hideWebViewer() {
  const v = $('web-viewer');
  if (v) v.classList.add('hidden');
  const body = $('web-viewer-body');
  if (body) body.innerHTML = '';
}

/** 在已解析的 HTML 文档上再做一遍前端清洗（去掉脚本/事件属性/危险链接），返回 article 元素。 */
function sanitizeWebReportDoc(doc) {
  const article = doc.querySelector('article.mr-web-report') || doc.body;
  if (!article) return null;
  article.querySelectorAll('script, style, iframe, frame, object, embed, form, input, button, select, textarea, link, meta, base, noscript, template, svg, canvas, video, audio, source').forEach((el) => el.remove());
  for (const el of article.querySelectorAll('*')) {
    for (const attr of [...el.attributes]) {
      const name = attr.name.toLowerCase();
      if (name.startsWith('on') || name === 'style' || name === 'srcdoc') el.removeAttribute(attr.name);
    }
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') {
      const href = (el.getAttribute('href') || '').trim();
      if (!/^https?:\/\//i.test(href)) el.removeAttribute('href');
      el.setAttribute('target', '_blank');
      el.setAttribute('rel', 'noopener noreferrer');
    } else if (tag === 'img') {
      const src = (el.getAttribute('src') || '').trim();
      if (!/^(data:image\/(png|jpeg|jpg|webp|gif);base64,|https?:\/\/)/i.test(src)) {
        el.removeAttribute('src');
        if (!(el.getAttribute('alt') || '').trim()) el.remove();
      }
    }
  }
  return article;
}

async function openWebReport(item) {
  const token = ++pdfState.token;
  $('pdf-toolbar').classList.add('hidden');
  const viewer = $('web-viewer');
  const body = $('web-viewer-body');
  $('web-viewer-title').textContent = displayTitle(item);
  $('web-viewer-site').textContent = item.site_name || '';
  const link = $('web-viewer-source');
  if (item.source_url) {
    link.href = item.source_url;
    link.classList.remove('hidden');
    link.title = item.source_url;
  } else {
    link.classList.add('hidden');
  }
  const added = item.added_at ? String(item.added_at).replace('T', ' ').slice(0, 16) : '';
  $('web-viewer-time').textContent = added ? `抓取于 ${added}` : '';
  viewer.classList.remove('hidden');
  body.innerHTML = '';
  const loading = document.createElement('div');
  loading.className = 'web-viewer-loading';
  loading.textContent = '正在加载网页快照…';
  body.appendChild(loading);
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/html`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const html = await res.text();
    if (token !== pdfState.token || !state.current || state.current.id !== item.id) return;
    const doc = new DOMParser().parseFromString(html, 'text/html');
    const article = sanitizeWebReportDoc(doc);
    body.innerHTML = '';
    if (!article) throw new Error('快照内容为空');
    body.appendChild(document.importNode(article, true));
    body.scrollTop = 0;
  } catch (err) {
    if (token !== pdfState.token) return;
    body.innerHTML = '';
    const box = document.createElement('div');
    box.className = 'empty-state';
    const big = document.createElement('div');
    big.className = 'big';
    big.textContent = '网页快照加载失败';
    const sub = document.createElement('div');
    sub.className = 'sub';
    sub.textContent = err.message || String(err);
    box.append(big, sub);
    body.appendChild(box);
  }
}

function buildPageElements() {
  const pagesEl = $('pdf-pages');
  pagesEl.innerHTML = '';
  if (pdfState.observer) pdfState.observer.disconnect();
  pdfState.observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const info = pdfState.pages.find((p) => p.el === entry.target);
      if (info) renderPage(info);
    }
  }, { root: $('pdf-container'), rootMargin: '900px 0px' });

  for (const info of pdfState.pages) {
    const div = document.createElement('div');
    div.className = 'pdf-page';
    div.dataset.page = String(info.num);
    const loading = document.createElement('div');
    loading.className = 'page-loading';
    loading.textContent = `第 ${info.num} 页`;
    div.appendChild(loading);
    const annLayer = document.createElement('div');
    annLayer.className = 'ann-layer';
    annLayer.setAttribute('aria-hidden', 'true');
    div.appendChild(annLayer);
    info.el = div;
    info.rendered = false;
    info.rendering = false;
    info.renderedScale = null;
    info.canvasEl = null;
    info.textLayerEl = null;
    info.annLayerEl = annLayer;
    pagesEl.appendChild(div);
    pdfState.observer.observe(div);
  }
  resizePageElements();
  const c = $('pdf-container');
  c.scrollTop = 0;
  pdfState.currentPage = 1;
}

function resizePageElements() {
  for (const info of pdfState.pages) {
    if (!info.el) continue;
    info.el.style.width = Math.floor(info.baseW * pdfState.scale) + 'px';
    info.el.style.height = Math.floor(info.baseH * pdfState.scale) + 'px';
  }
}

function clearRendered() {
  for (const info of pdfState.pages) {
    if (!info.el) continue;
    info.el.querySelectorAll('canvas, .textLayer').forEach((n) => n.remove());
    info.rendered = false;
    info.rendering = false;
    info.renderedScale = null;
    info.canvasEl = null;
    info.textLayerEl = null;
    if (!info.el.querySelector('.page-loading')) {
      const loading = document.createElement('div');
      loading.className = 'page-loading';
      loading.textContent = `第 ${info.num} 页`;
      info.el.appendChild(loading);
    }
  }
}

async function renderPage(info) {
  if (!pdfState.doc || !info.el || info.rendering || info.rendered) return;
  const token = pdfState.token;
  const gen = pdfState.zoomGen;
  const scale = pdfState.scale;
  info.rendering = true;
  let canvas = null;
  let textDiv = null;
  try {
    const page = await pdfState.doc.getPage(info.num);
    if (token !== pdfState.token || gen !== pdfState.zoomGen) return;
    const viewport = page.getViewport({ scale });
    const dpr = window.devicePixelRatio || 1;
    canvas = document.createElement('canvas');
    canvas.width = Math.floor(viewport.width * dpr);
    canvas.height = Math.floor(viewport.height * dpr);
    const ctx = canvas.getContext('2d');
    const renderTask = page.render({ canvasContext: ctx, viewport, transform: [dpr, 0, 0, dpr, 0, 0] });
    await renderTask.promise;
    if (token !== pdfState.token || gen !== pdfState.zoomGen) return;
    textDiv = document.createElement('div');
    textDiv.className = 'textLayer';
    textDiv.style.width = viewport.width + 'px';
    textDiv.style.height = viewport.height + 'px';
    textDiv.style.setProperty('--total-scale-factor', String(viewport.scale));
    textDiv.style.setProperty('--scale-factor', String(viewport.scale));
    const loading = info.el.querySelector('.page-loading');
    if (loading) loading.remove();
    info.el.appendChild(canvas);
    info.el.appendChild(textDiv);
    info.canvasEl = canvas;
    info.textLayerEl = textDiv;
    info.renderedScale = scale;
    if (Math.abs(pdfState.scale - scale) > 0.001) {
      textDiv.style.transform = `scale(${pdfState.scale / scale})`;
    }
    const textLayer = new pdfjsLib.TextLayer({
      textContentSource: page.streamTextContent(),
      container: textDiv,
      viewport,
    });
    await textLayer.render();
    if (token !== pdfState.token || gen !== pdfState.zoomGen) {
      canvas.remove();
      textDiv.remove();
      info.canvasEl = null;
      info.textLayerEl = null;
      return;
    }
    info.rendered = true;
    highlightPageText(info);
    restoreCurrentPdfMark(info);
    renderAnnotationsForPage(info);
  } catch (e) {
    if (e && e.name !== 'RenderingCancelledException') console.error('render page', info.num, e);
    if (token === pdfState.token && gen === pdfState.zoomGen) {
      if (canvas) canvas.remove();
      if (textDiv) textDiv.remove();
      info.canvasEl = null;
      info.textLayerEl = null;
      info.rendered = false;
    }
  } finally {
    info.rendering = false;
  }
}

function captureZoomAnchor(cx, cy) {
  const c = $('pdf-container');
  if (!c) return null;
  const box = c.getBoundingClientRect();
  let ax = cx;
  let ay = cy;
  if (ax == null || ay == null) { ax = box.left + box.width / 2; ay = box.top + box.height / 2; }
  for (const info of pdfState.pages) {
    if (!info.el) continue;
    const r = info.el.getBoundingClientRect();
    if (ax >= r.left && ax <= r.right && ay >= r.top && ay <= r.bottom) {
      return { info, rx: (ax - r.left) / pdfState.scale, ry: (ay - r.top) / pdfState.scale, ax, ay };
    }
  }
  return {
    fallback: true,
    fx: (c.scrollLeft + (ax - box.left)) / Math.max(1, c.scrollWidth),
    fy: (c.scrollTop + (ay - box.top)) / Math.max(1, c.scrollHeight),
    ox: ax - box.left,
    oy: ay - box.top,
  };
}

function restoreZoomAnchor(anchor) {
  if (!anchor) return;
  const c = $('pdf-container');
  if (anchor.fallback) {
    c.scrollLeft = anchor.fx * c.scrollWidth - anchor.ox;
    c.scrollTop = anchor.fy * c.scrollHeight - anchor.oy;
    return;
  }
  if (anchor.info && anchor.info.el) {
    const r = anchor.info.el.getBoundingClientRect();
    const px = r.left + anchor.rx * pdfState.scale;
    const py = r.top + anchor.ry * pdfState.scale;
    c.scrollLeft += px - anchor.ax;
    c.scrollTop += py - anchor.ay;
  }
}

/** 缩放结束后的防抖重绘：把快速缩放阶段拉伸的位图按新比例重渲染清晰版本。 */
function scheduleZoomSettle() {
  clearTimeout(pdfState.settleTimer);
  pdfState.settleTimer = setTimeout(() => {
    if (!pdfState.doc) return;
    pdfState.zoomGen++;
    clearRendered();
    renderVisiblePages();
  }, 180);
}

function zoomTo(newScale, anchorClient, fast = false, mode = 'manual') {
  if (!pdfState.doc) return;
  newScale = Math.min(4, Math.max(0.3, newScale));
  if (Math.abs(newScale - pdfState.scale) < 0.0005) return;
  const anchor = captureZoomAnchor(anchorClient && anchorClient.x, anchorClient && anchorClient.y);
  pdfState.scale = newScale;
  pdfState.zoomMode = mode;
  $('zoom-label').textContent = Math.round(newScale * 100) + '%';
  if (fast) {
    resizePageElements();
    for (const info of pdfState.pages) {
      if (info.textLayerEl && info.renderedScale) {
        info.textLayerEl.style.transform = `scale(${newScale / info.renderedScale})`;
      }
    }
    restoreZoomAnchor(anchor);
    scheduleZoomSettle();
  } else {
    pdfState.zoomGen++;
    clearRendered();
    resizePageElements();
    restoreZoomAnchor(anchor);
    renderVisiblePages();
  }
}

function fitWidth() {
  const c = $('pdf-container');
  if (!pdfState.doc || !pdfState.maxW) return;
  const avail = Math.max(200, c.clientWidth - 40);
  const scale = Math.min(3, Math.max(0.35, avail / pdfState.maxW));
  pdfState.zoomMode = 'fit';
  if (Math.abs(scale - pdfState.scale) < 0.0005) {
    $('zoom-label').textContent = Math.round(pdfState.scale * 100) + '%';
    return;
  }
  zoomTo(scale, null, false, 'fit');
}

function renderVisiblePages() {
  const c = $('pdf-container');
  const top = c.scrollTop - 900;
  const bottom = c.scrollTop + c.clientHeight + 900;
  for (const info of pdfState.pages) {
    if (!info.el) continue;
    const y = info.el.offsetTop;
    const h = info.el.offsetHeight;
    if (y + h >= top && y <= bottom) renderPage(info);
  }
}

function gotoPage(n) {
  const num = Math.min(pdfState.numPages, Math.max(1, parseInt(n, 10) || 1));
  const info = pdfState.pages[num - 1];
  if (!info || !info.el) return;
  $('pdf-container').scrollTo({ top: Math.max(0, info.el.offsetTop - 12), behavior: 'auto' });
  pdfState.currentPage = num;
  $('page-input').value = String(num);
}

let scrollTick = null;
function onPdfScroll() {
  if (scrollTick) return;
  scrollTick = requestAnimationFrame(() => {
    scrollTick = null;
    const c = $('pdf-container');
    if (!pdfState.pages.length) return;
    const y = c.scrollTop + 130;
    let cur = 1;
    for (const info of pdfState.pages) {
      if (!info.el) continue;
      if (info.el.offsetTop <= y) cur = info.num; else break;
    }
    if (cur !== pdfState.currentPage) {
      pdfState.currentPage = cur;
      if (document.activeElement !== $('page-input')) $('page-input').value = String(cur);
    }
  });
}

/** 触控板捏合（Chrome 发 ctrlKey wheel）与 ⌘/Ctrl + 滚轮缩放。 */
function onPdfWheel(e) {
  if (!(e.ctrlKey || e.metaKey)) return;
  if (!pdfState.doc) return;
  e.preventDefault();
  let dy = e.deltaY;
  if (e.deltaMode === 1) dy *= 16;
  if (e.deltaMode === 2) dy *= 400;
  let factor;
  if (Math.abs(dy) >= 40) factor = dy < 0 ? 1.12 : 1 / 1.12;
  else factor = Math.exp(-dy * 0.012);
  factor = Math.min(1.5, Math.max(1 / 1.5, factor));
  zoomTo(pdfState.scale * factor, { x: e.clientX, y: e.clientY }, true);
}

function initPdfGestures() {
  const pc = $('pdf-container');
  pc.addEventListener('wheel', onPdfWheel, { passive: false });
  let gestureStart = 1;
  pc.addEventListener('gesturestart', (e) => {
    if (!pdfState.doc) return;
    e.preventDefault();
    gestureStart = pdfState.scale;
  });
  pc.addEventListener('gesturechange', (e) => {
    if (!pdfState.doc) return;
    e.preventDefault();
    zoomTo(gestureStart * e.scale, { x: e.clientX, y: e.clientY }, true);
  });
}

/* ============================== PDF text search ============================== */
function escapeRegExp(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function normalizeSearchText(s) {
  return String(s).toLowerCase().replace(/\s+/g, ' ').trim();
}

function setPdfSearchCount(text) {
  $('pdf-search-count').textContent = text;
}

function updatePdfSearchCount() {
  const s = pdfState.search;
  if (!s.query.trim()) { setPdfSearchCount(''); return; }
  if (!s.matches.length) { setPdfSearchCount('无结果'); return; }
  setPdfSearchCount((s.index >= 0 ? s.index + 1 : 1) + '/' + s.matches.length);
}

function resetPdfSearch() {
  const s = pdfState.search;
  clearTimeout(s.inputTimer);
  s.open = false;
  s.query = '';
  s.pageTexts = null;
  s.building = null;
  s.matches = [];
  s.index = -1;
  s.token++;
  pdfState.textCache.clear();
  const panel = $('pdf-search');
  if (panel) panel.classList.add('hidden');
  const input = $('pdf-search-input');
  if (input) input.value = '';
  setPdfSearchCount('');
}

async function getPageTextContent(n) {
  if (pdfState.textCache.has(n)) return pdfState.textCache.get(n);
  const page = await pdfState.doc.getPage(n);
  const tc = await page.getTextContent();
  pdfState.textCache.set(n, tc);
  return tc;
}

async function buildPdfSearchIndex(token) {
  const s = pdfState.search;
  if (s.pageTexts) return s.pageTexts;
  if (s.building) return s.building;
  s.building = (async () => {
    const doc = pdfState.doc;
    const texts = [];
    if (!doc) return [];
    for (let n = 1; n <= doc.numPages; n++) {
      if (token !== s.token) return null;
      const tc = await getPageTextContent(n);
      const str = normalizeSearchText(tc.items.map((it) => it.str || '').join(' '));
      texts.push({ page: n, text: str });
    }
    s.pageTexts = texts;
    s.building = null;
    return texts;
  })();
  try { return await s.building; } catch (e) { s.building = null; throw e; }
}

function unwrapPdfMarks(root) {
  root.querySelectorAll('mark.pdf-hit').forEach((m) => {
    const parent = m.parentNode;
    while (m.firstChild) parent.insertBefore(m.firstChild, m);
    m.remove();
  });
  root.normalize();
}

/** 在单页文字层内按当前查询词包裹高亮标记（支持跨 span 的匹配）。 */
function highlightPageText(info) {
  const div = info && info.textLayerEl;
  if (!div) return;
  unwrapPdfMarks(div);
  const q = normalizeSearchText(pdfState.search.query);
  if (!q) return;
  const walker = document.createTreeWalker(div, NodeFilter.SHOW_TEXT);
  const nodes = [];
  let raw = '';
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (!n.nodeValue) continue;
    nodes.push({ node: n, start: raw.length });
    raw += n.nodeValue;
  }
  if (!raw) return;
  let norm = '';
  const map = [];
  let prevSpace = true;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (/\s/.test(ch)) {
      if (!prevSpace) { norm += ' '; map.push(i); prevSpace = true; }
    } else {
      norm += ch;
      map.push(i);
      prevSpace = false;
    }
  }
  const ranges = [];
  const re = new RegExp(escapeRegExp(q), 'gi');
  let m;
  while ((m = re.exec(norm))) {
    if (!m[0].length) { re.lastIndex++; continue; }
    const rawStart = map[m.index];
    const rawEnd = map[m.index + m[0].length - 1] + 1;
    ranges.push({ s: rawStart, e: rawEnd });
    if (ranges.length > 500) break;
  }
  if (!ranges.length) return;
  for (let ord = ranges.length - 1; ord >= 0; ord--) {
    const r = ranges[ord];
    for (let k = nodes.length - 1; k >= 0; k--) {
      const nd = nodes[k];
      const nStart = nd.start;
      const nEnd = nStart + nd.node.nodeValue.length;
      const s = Math.max(r.s, nStart) - nStart;
      const e = Math.min(r.e, nEnd) - nStart;
      if (e <= s) continue;
      let target = nd.node;
      if (e < target.nodeValue.length) target.splitText(e);
      if (s > 0) target = target.splitText(s);
      const mark = document.createElement('mark');
      mark.className = 'pdf-hit';
      mark.dataset.matchIdx = String(ord);
      target.parentNode.insertBefore(mark, target);
      mark.appendChild(target);
    }
  }
}

function refreshPdfSearchHighlights() {
  for (const info of pdfState.pages) {
    if (info.textLayerEl) highlightPageText(info);
  }
}

function clearCurrentPdfMark() {
  document.querySelectorAll('mark.pdf-hit.current').forEach((m) => m.classList.remove('current'));
}

function findPdfMatchMark(pageNum, idx) {
  const info = pdfState.pages[pageNum - 1];
  if (!info || !info.textLayerEl) return null;
  const marks = info.textLayerEl.querySelectorAll('mark.pdf-hit');
  if (!marks.length) return null;
  const exact = [...marks].find((m) => Number(m.dataset.matchIdx) === idx);
  if (exact) return exact;
  const last = [...marks].find((m) => Number(m.dataset.matchIdx) >= idx);
  return last || marks[marks.length - 1];
}

/** 重新渲染（缩放/跳页）后恢复当前搜索命中项的橙色标记。 */
function restoreCurrentPdfMark(info) {
  const s = pdfState.search;
  if (s.index < 0 || !s.matches.length) return;
  const m = s.matches[s.index];
  if (!m || m.page !== info.num) return;
  const mark = findPdfMatchMark(info.num, m.idx);
  if (mark) mark.classList.add('current');
}

async function ensurePageRendered(num) {
  const info = pdfState.pages[num - 1];
  if (!info || !info.el) return null;
  if (!info.rendered) {
    gotoPage(num);
    renderPage(info);
    const t0 = Date.now();
    while (!info.rendered && Date.now() - t0 < 5000) {
      await new Promise((r) => setTimeout(r, 40));
    }
  }
  return info;
}

async function goToPdfMatch(i) {
  const s = pdfState.search;
  if (!s.matches.length) return;
  const n = ((i % s.matches.length) + s.matches.length) % s.matches.length;
  s.index = n;
  updatePdfSearchCount();
  const m = s.matches[n];
  clearCurrentPdfMark();
  gotoPage(m.page);
  const info = await ensurePageRendered(m.page);
  if (!info || s.index !== n) return;
  if (!info.textLayerEl || !info.textLayerEl.querySelector('mark.pdf-hit')) highlightPageText(info);
  const mark = findPdfMatchMark(m.page, m.idx);
  if (mark) {
    mark.classList.add('current');
    mark.scrollIntoView({ block: 'center', behavior: 'auto' });
    const c = $('pdf-container');
    const minTop = Math.max(0, info.el.offsetTop - 100);
    if (c.scrollTop < minTop) c.scrollTop = minTop;
  }
}

async function runPdfSearch(query) {
  const s = pdfState.search;
  s.query = query || '';
  s.matches = [];
  s.index = -1;
  const token = ++s.token;
  clearCurrentPdfMark();
  if (!s.query.trim() || !pdfState.doc) {
    refreshPdfSearchHighlights();
    updatePdfSearchCount();
    return;
  }
  setPdfSearchCount('…');
  let texts;
  try { texts = await buildPdfSearchIndex(token); } catch (e) { texts = null; }
  if (!texts || token !== s.token) return;
  const q = normalizeSearchText(s.query);
  if (!q) { refreshPdfSearchHighlights(); updatePdfSearchCount(); return; }
  const matches = [];
  for (const t of texts) {
    const re = new RegExp(escapeRegExp(q), 'g');
    let m, idx = 0;
    while ((m = re.exec(t.text))) {
      matches.push({ page: t.page, idx: idx++ });
      if (!m[0].length) re.lastIndex++;
    }
  }
  s.matches = matches;
  s.index = matches.length ? 0 : -1;
  refreshPdfSearchHighlights();
  updatePdfSearchCount();
  if (matches.length) goToPdfMatch(0);
}

function openPdfSearch() {
  if (!pdfState.doc) return;
  pdfState.search.open = true;
  const panel = $('pdf-search');
  panel.classList.remove('hidden');
  const input = $('pdf-search-input');
  input.focus();
  input.select();
  if (input.value.trim()) runPdfSearch(input.value);
}

function closePdfSearch() {
  const s = pdfState.search;
  if (!s.open) return;
  clearTimeout(s.inputTimer);
  s.open = false;
  s.query = '';
  s.matches = [];
  s.index = -1;
  s.token++;
  const panel = $('pdf-search');
  panel.classList.add('hidden');
  const input = $('pdf-search-input');
  input.value = '';
  input.blur();
  refreshPdfSearchHighlights();
  updatePdfSearchCount();
}

/* ============================== selection translation ============================== */
const TRANSLATE_BTN_SIZE = 32;
let translateCardPos = null;   // 用户拖动后的卡片左上角（视口坐标）；null = 默认贴在 PDF 区右下角

function hideTranslateButton() {
  $('sel-toolbar').classList.add('hidden');
}
const hideSelectionToolbar = hideTranslateButton;

/** 取选区末尾那一行文本的视口矩形，用于把选区浮条紧贴选区末尾的右下方。 */
function selectionEndRect(range) {
  const rects = range.getClientRects ? Array.from(range.getClientRects()) : [];
  let last = null;
  for (const r of rects) {
    if (r.width > 0 && r.height > 0) last = r;
  }
  return last || range.getBoundingClientRect();
}

/** 显示选区浮条（4 色高亮 + AI + 译），以「译」按钮为右端锚点向左展开。 */
function showSelectionToolbar(endRect) {
  const bar = $('sel-toolbar');
  bar.classList.remove('hidden');
  const w = bar.offsetWidth || 220;
  const h = bar.offsetHeight || 42;
  let left = endRect.right + 8 - w;
  let top = endRect.bottom + 4;
  if (top + h > window.innerHeight - 8) top = endRect.top - h - 4;
  left = Math.min(Math.max(8, left), Math.max(8, window.innerWidth - w - 8));
  top = Math.min(Math.max(8, top), Math.max(8, window.innerHeight - h - 8));
  bar.style.left = left + 'px';
  bar.style.top = top + 'px';
}
const showTranslateButton = showSelectionToolbar;

function clampTranslateCard(left, top) {
  const card = $('translate-card');
  const w = card.offsetWidth || Math.min(480, window.innerWidth - 36);
  const h = card.offsetHeight || 0;
  const pad = 8;
  const maxLeft = Math.max(pad, window.innerWidth - w - pad);
  const maxTop = Math.max(pad, window.innerHeight - h - pad);
  return { left: Math.min(Math.max(pad, left), maxLeft), top: Math.min(Math.max(pad, top), maxTop) };
}

/** 译文卡片定位：未拖动时贴在 PDF 区域右下角（宽度跟随 PDF 区），拖动过则保持视口内自由位置。 */
function layoutTranslateCard() {
  const card = $('translate-card');
  if (card.classList.contains('hidden')) return;
  if (translateCardPos) {
    const w = Math.min(480, window.innerWidth - 36);
    card.style.width = w + 'px';
    const pos = clampTranslateCard(translateCardPos.left, translateCardPos.top);
    translateCardPos = pos;
    card.style.left = pos.left + 'px';
    card.style.top = pos.top + 'px';
    card.style.bottom = 'auto';
    return;
  }
  const pane = $('pdf-pane').getBoundingClientRect();
  const w = Math.min(480, Math.max(200, pane.width - 36));
  card.style.width = w + 'px';
  card.style.left = Math.max(8, pane.right - 18 - w) + 'px';
  card.style.top = 'auto';
  card.style.bottom = Math.max(8, window.innerHeight - pane.bottom + 18) + 'px';
}

function initTranslateCardDrag() {
  const card = $('translate-card');
  const head = card.querySelector('.tc-head');
  head.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || (e.target.closest && e.target.closest('button'))) return;
    e.preventDefault();
    const rect = card.getBoundingClientRect();
    const startX = e.clientX;
    const startY = e.clientY;
    let moved = false;
    head.setPointerCapture(e.pointerId);
    const onMove = (ev) => {
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      if (!moved) {
        if (Math.hypot(dx, dy) < 3) return;
        moved = true;
        card.classList.add('dragging');
      }
      translateCardPos = { left: rect.left + dx, top: rect.top + dy };
      layoutTranslateCard();
    };
    const onUp = (ev) => {
      card.classList.remove('dragging');
      head.removeEventListener('pointermove', onMove);
      head.removeEventListener('pointerup', onUp);
      head.removeEventListener('pointercancel', onUp);
      if (head.hasPointerCapture(ev.pointerId)) head.releasePointerCapture(ev.pointerId);
    };
    head.addEventListener('pointermove', onMove);
    head.addEventListener('pointerup', onUp);
    head.addEventListener('pointercancel', onUp);
  });
  head.addEventListener('dblclick', (e) => {
    if (e.target.closest && e.target.closest('button')) return;
    translateCardPos = null;
    layoutTranslateCard();
  });
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => layoutTranslateCard());
    ro.observe(card);
    ro.observe($('pdf-pane'));
  }
}

let autoTranslateTimer = null;

/** 划选即译：松开鼠标后稍作延迟再翻译，避免拖选过程中的中间选区误触发。 */
function scheduleAutoTranslate() {
  clearTimeout(autoTranslateTimer);
  autoTranslateTimer = setTimeout(() => {
    autoTranslateTimer = null;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return;
    const text = sel.toString();
    if (!text.trim() || text !== state.translate.text) return;
    translateSelection();
  }, 250);
}

function onPdfMouseUp() {
  setTimeout(() => {
    if (state.crop.active) { hideTranslateButton(); return; }
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) { hideTranslateButton(); return; }
    const text = sel.toString();
    if (!text.trim()) { hideTranslateButton(); return; }
    const range = sel.getRangeAt(0);
    const inPdf = $('pdf-pages').contains(range.commonAncestorContainer);
    const inWeb = $('web-viewer-body').contains(range.commonAncestorContainer);
    if (!inPdf && !inWeb) { hideTranslateButton(); return; }
    state.translate.text = text;
    showTranslateButton(selectionEndRect(range));
    if ($('auto-translate').checked) scheduleAutoTranslate();
  }, 0);
}

function resetTranslateUI() {
  clearTimeout(autoTranslateTimer);
  autoTranslateTimer = null;
  if (state.translate.controller) { state.translate.controller.abort(); state.translate.controller = null; }
  state.translate.streaming = false;
  state.translate.text = '';
  translateCardPos = null;
  hideTranslateButton();
  $('translate-card').classList.add('hidden');
}

function setTranslateBody(text, cls = '') {
  const body = $('tc-body');
  body.textContent = text;
  body.className = 'tc-body ' + cls;
}

async function translateSelection() {
  const raw = state.translate.text;
  if (!raw || !raw.trim()) return;
  hideTranslateButton();
  if (state.translate.controller) state.translate.controller.abort();
  const controller = new AbortController();
  state.translate.controller = controller;
  state.translate.streaming = true;

  state.translate.original = raw.trim().replace(/\s+/g, ' ');
  state.translate.result = '';
  state.translate.page = pdfState.currentPage;
  const card = $('translate-card');
  card.classList.remove('hidden');
  $('tc-original').textContent = state.translate.original;
  $('tc-model').textContent = '';
  if (!llmConfigured()) {
    state.translate.streaming = false;
    const body = $('tc-body');
    body.className = 'tc-body error';
    body.innerHTML = '';
    const wrap = document.createElement('div');
    wrap.className = 'tc-setup';
    const p = document.createElement('div');
    p.textContent = '还没有配置模型 API Key，划词翻译暂时不可用。';
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'text-btn primary'; btn.textContent = '去配置模型';
    btn.addEventListener('click', () => openSettings('llm'));
    wrap.append(p, btn);
    body.appendChild(wrap);
    layoutTranslateCard();
    return;
  }
  setTranslateBody('翻译中…', 'streaming');
  layoutTranslateCard();

  let acc = '';
  try {
    const res = await fetch('/api/translate', {
      method: 'POST',
      headers: HDR_JSON,
      signal: controller.signal,
      body: JSON.stringify({
        text: raw,
        paper_id: state.current ? state.current.id : null,
        title: state.current ? state.current.title : null,
        page: pdfState.currentPage,
      }),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      setTranslateBody(j.message || `请求失败（HTTP ${res.status}）`, 'error');
      state.translate.streaming = false;
      return;
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    let first = true;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        for (const line of block.split('\n')) {
          if (!line.startsWith('data:')) continue;
          let obj;
          try { obj = JSON.parse(line.slice(5).trim()); } catch (e) { continue; }
          if (obj.type === 'meta') {
            $('tc-model').textContent = (obj.model || '') + (obj.cached ? ' · 缓存' : '');
          } else if (obj.type === 'delta') {
            acc += obj.text || '';
            state.translate.result = acc;
            if (first) { first = false; setTranslateBody('', 'streaming'); }
            $('tc-body').textContent = acc;
            $('tc-body').scrollTop = $('tc-body').scrollHeight;
          } else if (obj.type === 'error') {
            setTranslateBody((acc ? acc + '\n\n' : '') + '翻译失败：' + (obj.message || '未知错误'), acc ? '' : 'error');
            state.translate.streaming = false;
          } else if (obj.type === 'done') {
            if (!acc) setTranslateBody('（模型没有返回内容）', 'error');
          }
        }
      }
    }
    if (state.translate.streaming) setTranslateBody(acc || '（没有返回内容）', acc ? '' : 'error');
    state.translate.streaming = false;
  } catch (e) {
    if (e.name === 'AbortError') return;
    setTranslateBody('翻译失败：' + e.message, 'error');
    state.translate.streaming = false;
  }
}

/** 把划选的原文和当前译文作为引用块追加到当前笔记末尾。 */
async function insertTranslationToNote() {
  const item = state.current;
  if (!item) { toast('请先打开一篇论文'); return; }
  const orig = (state.translate.original || '').trim();
  const trans = (state.translate.result || '').trim();
  if (!orig || !trans) { toast(state.translate.streaming ? '译文还在生成中，稍等一下' : '还没有可存入的译文'); return; }
  const quoteText = (t) => t.replace(/\s*\n\s*/g, '\n').split('\n').map((l) => l.trim()).filter(Boolean).join('\n');
  const lines = ['', `> [!QUOTE] 原文 · 第 ${state.translate.page} 页`, ...quoteText(orig).split('\n').map((l) => '> ' + l), '>', ...quoteText(trans).split('\n').map((l) => '> ' + l), ''];
  const ok = await appendToNote(lines.join('\n'));
  if (ok) toast('已存入笔记');
}

/* ============================== annotations (highlights / notes) ============================== */
function nowLocalIso() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function newAnnotationId() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  const stamp = `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  const rnd = Math.floor(Math.random() * 0xffff).toString(16).padStart(4, '0');
  return `an_${stamp}_${rnd}`;
}

/** 与后端 _clean_selection 同规则：去软连字符、合并断行与空白，截断到 4000 字符。 */
function cleanSelectionText(text) {
  return String(text || '')
    .replace(/\u00ad/g, '')
    .replace(/-\s*\n\s*/g, '')
    .replace(/\s*\n\s*/g, ' ')
    .replace(/[ \t]+/g, ' ')
    .trim()
    .slice(0, 4000);
}

function currentAssetUrl(asset) {
  const pid = state.current ? state.current.id : '';
  return `/api/paper/${encodeURIComponent(pid)}/asset/` + String(asset || '').split('/').map(encodeURIComponent).join('/');
}

function annotationById(id) {
  return state.annotations.items.find((x) => x.id === id) || null;
}

function annotationsForPage(pageNum) {
  return state.annotations.items.filter((x) => x.page === pageNum);
}

function resetAnnotations() {
  clearTimeout(state.annotations.timer);
  clearTimeout(state.ann.noteTimer);
  exitCropMode();
  hideCropPreview();
  state.annotations = { items: [], etag: null, loading: false, saving: false, dirty: false, needSave: false, timer: null };
  closeAnnPopover(true);
  updateAnnCount();
  refreshAnnotations();
  renderAnnPanel();
}

async function loadAnnotations(item) {
  const pid = item.id;
  state.annotations.loading = true;
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(pid)}/annotations`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = await res.json();
    if (!state.current || state.current.id !== pid) return;
    state.annotations.items = Array.isArray(j.items) ? j.items : [];
    state.annotations.etag = j.etag ?? null;
  } catch (e) {
    console.warn('[annotations] load failed', e);
  } finally {
    if (state.current && state.current.id === pid) state.annotations.loading = false;
  }
  if (!state.current || state.current.id !== pid) return;
  refreshAnnotations();
  renderAnnPanel();
  updateAnnCount();
}

function scheduleSaveAnnotations(delay = 300) {
  const a = state.annotations;
  a.dirty = true;
  clearTimeout(a.timer);
  a.timer = setTimeout(() => { a.timer = null; saveAnnotations(); }, delay);
}

/** 串行保存批注：保存期间的新修改在完成后补存一次；409 时重载并提示。 */
async function saveAnnotations() {
  const a = state.annotations;
  const item = state.current;
  if (!item) return;
  if (a.saving) { a.needSave = true; return; }
  if (!a.dirty && !a.needSave) return;
  a.dirty = false;
  a.needSave = false;
  a.saving = true;
  const pid = item.id;
  const etag = a.etag;
  const body = JSON.stringify({ items: a.items, base_etag: etag });
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(pid)}/annotations`, { method: 'PUT', headers: HDR_JSON, body });
    if (res.status === 409) {
      const j = await res.json().catch(() => ({}));
      if (state.current && state.current.id === pid) {
        a.items = Array.isArray(j.items) ? j.items : [];
        a.etag = j.etag ?? null;
        a.dirty = false;
        a.needSave = false;
        closeAnnPopover(true);
        refreshAnnotations();
        renderAnnPanel();
        updateAnnCount();
        toast('批注已在别处更新，已重新加载');
      }
      return;
    }
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      a.dirty = true;
      toast('保存批注失败：' + (j.message || `HTTP ${res.status}`));
      return;
    }
    const j = await res.json();
    if (state.current && state.current.id === pid && a.etag === etag) a.etag = j.etag ?? null;
  } catch (e) {
    a.dirty = true;
    toast('保存批注失败：' + e.message);
  } finally {
    a.saving = false;
    if (a.needSave && state.current && state.current.id === pid) {
      a.needSave = false;
      a.dirty = true;
      saveAnnotations();
    }
  }
}

async function flushAnnotationSave() {
  const a = state.annotations;
  if (a.timer) { clearTimeout(a.timer); a.timer = null; }
  if (a.dirty || a.needSave) await saveAnnotations();
}

function pushAnnotationChange() {
  refreshAnnotations();
  renderAnnPanel();
  updateAnnCount();
  scheduleSaveAnnotations();
}

function applyRectStyle(el, r) {
  el.style.left = (r[0] * 100).toFixed(3) + '%';
  el.style.top = (r[1] * 100).toFixed(3) + '%';
  el.style.width = (r[2] * 100).toFixed(3) + '%';
  el.style.height = (r[3] * 100).toFixed(3) + '%';
}

function renderAnnotationsForPage(info) {
  if (!info || !info.el) return;
  let layer = info.annLayerEl;
  if (!layer) {
    layer = info.el.querySelector('.ann-layer');
    if (layer) info.annLayerEl = layer;
  }
  if (!layer) return;
  layer.innerHTML = '';
  for (const item of annotationsForPage(info.num)) {
    if (item.type === 'image') {
      for (const r of item.rects || []) {
        const box = document.createElement('div');
        box.className = 'ann-img-box';
        box.dataset.id = item.id;
        applyRectStyle(box, r);
        layer.appendChild(box);
      }
      continue;
    }
    for (const r of item.rects || []) {
      const el = document.createElement('div');
      el.className = 'ann-rect ann-' + (item.color || 'yellow');
      el.dataset.id = item.id;
      applyRectStyle(el, r);
      layer.appendChild(el);
    }
  }
}

function refreshAnnotations() {
  for (const info of pdfState.pages) {
    if (info.el) renderAnnotationsForPage(info);
  }
}

function updateAnnCount() {
  const n = state.annotations.items.length;
  const badge = $('ann-count');
  if (!badge) return;
  badge.textContent = String(n);
  badge.classList.toggle('hidden', n === 0);
  const btn = $('btn-annotations');
  if (btn) btn.classList.toggle('is-on', !$('ann-panel').classList.contains('hidden'));
}

function hitTestAnnotation(pageNum, nx, ny, tolX, tolY) {
  const items = annotationsForPage(pageNum);
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i];
    for (const r of item.rects || []) {
      if (nx >= r[0] - tolX && nx <= r[0] + r[2] + tolX && ny >= r[1] - tolY && ny <= r[1] + r[3] + tolY) return item;
    }
  }
  return null;
}

function onPdfPagesClick(e) {
  if (state.crop.active) return;
  if (state.crop.suppressClick) { state.crop.suppressClick = false; return; }
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed) return;
  const pageEl = e.target && e.target.closest ? e.target.closest('.pdf-page') : null;
  if (!pageEl) {
    if (state.ann.popoverId) closeAnnPopover();
    return;
  }
  const rect = pageEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const nx = (e.clientX - rect.left) / rect.width;
  const ny = (e.clientY - rect.top) / rect.height;
  const item = hitTestAnnotation(Number(pageEl.dataset.page), nx, ny, 3 / rect.width, 3 / rect.height);
  if (item) openAnnPopover(item, { x: e.clientX, y: e.clientY });
  else if (state.ann.popoverId) closeAnnPopover();
}

function renderAnnPopover() {
  const item = annotationById(state.ann.popoverId);
  if (!item) { closeAnnPopover(true); return; }
  const pop = $('ann-popover');
  const isImage = item.type === 'image';
  pop.querySelector('.ann-pop-colors').style.display = isImage ? 'none' : '';
  pop.querySelectorAll('.ann-pop-dot').forEach((dot) => dot.classList.toggle('current', dot.dataset.color === item.color));
  const quote = $('ann-pop-quote');
  if (isImage) {
    quote.textContent = '';
    $('ann-pop-image').classList.remove('hidden');
    $('ann-pop-img').src = currentAssetUrl(item.asset);
    $('ann-pop-insert').textContent = '插入笔记';
  } else {
    quote.textContent = item.text || '';
    $('ann-pop-image').classList.add('hidden');
    $('ann-pop-img').removeAttribute('src');
    $('ann-pop-insert').textContent = '存入笔记';
  }
  const ta = $('ann-pop-note');
  if (document.activeElement !== ta) ta.value = item.note || '';
  setFormMsg('ann-pop-msg', '');
}

function layoutAnnPopover() {
  const pop = $('ann-popover');
  if (pop.classList.contains('hidden')) return;
  const anchor = state.ann.anchor || { x: window.innerWidth / 2, y: window.innerHeight / 3 };
  const w = pop.offsetWidth || 340;
  const h = pop.offsetHeight || 260;
  let left = anchor.x + 10;
  let top = anchor.y + 12;
  if (left + w > window.innerWidth - 8) left = anchor.x - w - 10;
  if (top + h > window.innerHeight - 8) top = anchor.y - h - 10;
  left = Math.min(Math.max(8, left), Math.max(8, window.innerWidth - w - 8));
  top = Math.min(Math.max(8, top), Math.max(8, window.innerHeight - h - 8));
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}

function openAnnPopover(item, anchor) {
  if (!item) return;
  state.ann.popoverId = item.id;
  state.ann.anchor = anchor || null;
  renderAnnPopover();
  const pop = $('ann-popover');
  pop.classList.remove('hidden');
  layoutAnnPopover();
  if (item.type === 'highlight') $('ann-pop-note').focus({ preventScroll: true });
}

/** 把弹层里的批注输入同步到内存状态（输入时已实时写入，这里只清定时器并刷新列表）。 */
function commitAnnNoteInput() {
  clearTimeout(state.ann.noteTimer);
  renderAnnPanel();
}

function onAnnNoteInput() {
  const item = annotationById(state.ann.popoverId);
  if (!item) return;
  item.note = $('ann-pop-note').value.slice(0, 20000);
  item.updated_at = nowLocalIso();
  scheduleSaveAnnotations(600);
  clearTimeout(state.ann.noteTimer);
  state.ann.noteTimer = setTimeout(renderAnnPanel, 300);
}

function closeAnnPopover(skipFlush = false) {
  const pop = $('ann-popover');
  if (!pop || pop.classList.contains('hidden')) { state.ann.popoverId = null; return; }
  if (!skipFlush) {
    commitAnnNoteInput();
    flushAnnotationSave();
  }
  pop.classList.add('hidden');
  state.ann.popoverId = null;
  state.ann.anchor = null;
}

function deleteAnnotation(id) {
  const a = state.annotations;
  const idx = a.items.findIndex((x) => x.id === id);
  if (idx < 0) return;
  if (!window.confirm('删除这条批注？')) return;
  a.items.splice(idx, 1);
  if (state.ann.popoverId === id) closeAnnPopover(true);
  if (state.cropPreview && state.cropPreview.id === id) hideCropPreview();
  pushAnnotationChange();
}

function setAnnotationColor(id, color) {
  if (!HIGHLIGHT_COLORS.includes(color)) return;
  const item = annotationById(id);
  if (!item || item.type !== 'highlight' || item.color === color) return;
  item.color = color;
  item.updated_at = nowLocalIso();
  renderAnnPopover();
  pushAnnotationChange();
}

function annotationToMarkdown(item) {
  const page = item.page;
  if (item.type === 'image') return `![摘录 · 第 ${page} 页](${item.asset})`;
  const lines = [`> [!QUOTE] 摘录 · 第 ${page} 页`];
  const quote = (item.text || '').replace(/\s*\n\s*/g, '\n').split('\n').map((l) => l.trim()).filter(Boolean);
  if (quote.length) quote.forEach((l) => lines.push('> ' + l));
  else lines.push('>');
  const noteLines = (item.note || '').replace(/\r\n?/g, '\n').split('\n').map((l) => l.trim()).filter((l) => l.length);
  if (noteLines.length) {
    lines.push('>');
    lines.push('> 批注：' + noteLines[0]);
    for (let i = 1; i < noteLines.length; i++) lines.push('> ' + noteLines[i]);
  }
  return lines.join('\n');
}

async function insertAnnotationToNote(item) {
  if (!item) return;
  const md = annotationToMarkdown(item);
  const ok = await appendToNote('\n' + md + '\n');
  if (ok) toast(item.type === 'image' ? '已插入笔记' : '已存入笔记');
}

/** 把当前选区的 client rects 按所属页面分组并归一化为 [x,y,w,h]（0..1）。 */
function selectionRectsByPage(range) {
  const pagesEl = $('pdf-pages');
  const pageEls = [...pagesEl.querySelectorAll('.pdf-page')];
  const pageBoxes = pageEls.map((el) => {
    const b = el.getBoundingClientRect();
    return { el, b, page: Number(el.dataset.page) };
  }).filter((x) => x.b.width > 0 && x.b.height > 0);
  const groups = new Map();
  const rects = range.getClientRects ? [...range.getClientRects()] : [];
  for (const r of rects) {
    if (r.width < 0.5 || r.height < 0.5) continue;
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const pb = pageBoxes.find((x) => cx >= x.b.left && cx <= x.b.right && cy >= x.b.top && cy <= x.b.bottom);
    if (!pb) continue;
    let nx = (r.left - pb.b.left) / pb.b.width;
    let ny = (r.top - pb.b.top) / pb.b.height;
    let nw = r.width / pb.b.width;
    let nh = r.height / pb.b.height;
    nx = Math.max(0, nx); ny = Math.max(0, ny);
    nw = Math.min(nw, 1 - nx); nh = Math.min(nh, 1 - ny);
    if (nw <= 0 || nh <= 0) continue;
    const rect = [nx, ny, nw, nh].map((v) => Number(v.toFixed(5)));
    if (rect[2] <= 0 || rect[3] <= 0) continue;
    if (!groups.has(pb.page)) groups.set(pb.page, []);
    groups.get(pb.page).push(rect);
  }
  return groups;
}

function createHighlightFromSelection(color) {
  if (!HIGHLIGHT_COLORS.includes(color)) return;
  if (!state.current) return;
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return;
  const range = sel.getRangeAt(0);
  if (!$('pdf-pages').contains(range.commonAncestorContainer)) return;
  const groups = selectionRectsByPage(range);
  if (!groups.size) { toast('没有可高亮的文字'); return; }
  const rawText = cleanSelectionText(sel.toString());
  const now = nowLocalIso();
  const pageNums = [...groups.keys()].sort((a, b) => a - b);
  let created = 0;
  for (const pageNum of pageNums) {
    const rects = groups.get(pageNum);
    if (!rects.length) continue;
    state.annotations.items.push({
      id: newAnnotationId(), type: 'highlight', color, page: pageNum, rects,
      text: pageNum === pageNums[0] ? rawText : '', note: '', created_at: now, updated_at: now,
    });
    created++;
  }
  if (!created) { toast('没有可高亮的文字'); return; }
  sel.removeAllRanges();
  hideSelectionToolbar();
  pushAnnotationChange();
  toast('已高亮');
}

function onSelAiClick() {
  const text = (state.translate.text || '').trim();
  hideSelectionToolbar();
  if (!state.current) { toast('请先打开一篇论文'); return; }
  if (!text) { toast('请先选中一段文字'); return; }
  state.ai.pendingSelection = text.slice(0, 2000);
  setNoteTab('ai');
}

function toggleAnnPanel(force) {
  const panel = $('ann-panel');
  const show = force === undefined ? panel.classList.contains('hidden') : !!force;
  panel.classList.toggle('hidden', !show);
  if (show) renderAnnPanel();
  updateAnnCount();
}

function renderAnnPanel() {
  const list = $('ann-panel-list');
  if (!list) return;
  const items = [...state.annotations.items].sort((a, b) => (a.page - b.page)
    || String(a.created_at || '').localeCompare(String(b.created_at || '')));
  $('ann-panel-title').textContent = `批注（${items.length}）`;
  list.innerHTML = '';
  if (!items.length) {
    const empty = document.createElement('div');
    empty.className = 'ann-panel-empty';
    empty.textContent = '还没有批注：在 PDF 中划选文字，点色点即可高亮；点击高亮可编辑、改色或存入笔记。';
    list.appendChild(empty);
    return;
  }
  for (const item of items) {
    const row = document.createElement('div');
    row.className = 'ann-item';
    row.dataset.id = item.id;
    const bar = document.createElement('div');
    bar.className = 'ann-item-bar ' + (item.type === 'image' ? 'ann-image' : 'ann-' + (item.color || 'yellow'));
    const main = document.createElement('div');
    main.className = 'ann-item-main';
    const top = document.createElement('div');
    top.className = 'ann-item-top';
    const pageEl = document.createElement('span');
    pageEl.textContent = `第 ${item.page} 页` + (item.type === 'image' ? ' · 截图' : '');
    const actions = document.createElement('span');
    actions.className = 'ann-item-actions';
    const ins = document.createElement('button');
    ins.type = 'button'; ins.className = 'text-btn ghost'; ins.textContent = item.type === 'image' ? '插入笔记' : '存入笔记';
    ins.dataset.action = 'insert';
    const del = document.createElement('button');
    del.type = 'button'; del.className = 'text-btn ghost danger'; del.textContent = '删除';
    del.dataset.action = 'delete';
    actions.append(ins, del);
    top.append(pageEl, actions);
    main.appendChild(top);
    if (item.type === 'image') {
      const img = document.createElement('img');
      img.className = 'ann-item-thumb';
      img.src = currentAssetUrl(item.asset);
      img.alt = `摘录 · 第 ${item.page} 页`;
      img.loading = 'lazy';
      main.appendChild(img);
    } else if (item.text) {
      const t = document.createElement('div');
      t.className = 'ann-item-text';
      t.textContent = item.text;
      main.appendChild(t);
    }
    if (item.note) {
      const n = document.createElement('div');
      n.className = 'ann-item-note';
      n.textContent = item.note;
      main.appendChild(n);
    }
    row.append(bar, main);
    list.appendChild(row);
  }
}

async function focusAnnotation(item) {
  if (!item) return;
  const info = await ensurePageRendered(item.page);
  if (!info || !info.el) return;
  const r = (item.rects && item.rects[0]) || [0, 0, 0, 0];
  const container = $('pdf-container');
  const targetTop = info.el.offsetTop + r[1] * info.el.offsetHeight - container.clientHeight / 3;
  container.scrollTo({ top: Math.max(0, targetTop), behavior: 'auto' });
  pdfState.currentPage = item.page;
  $('page-input').value = String(item.page);
  setTimeout(() => {
    const el = info.el.querySelector(`.ann-rect[data-id="${CSS.escape(item.id)}"], .ann-img-box[data-id="${CSS.escape(item.id)}"]`);
    if (el) {
      el.classList.remove('flash');
      void el.offsetWidth;
      el.classList.add('flash');
      setTimeout(() => el.classList.remove('flash'), 1300);
    }
    if (item.type === 'image') openLightbox(currentAssetUrl(item.asset), `摘录 · 第 ${item.page} 页`);
  }, 60);
}

/* ============================== screenshot crop ============================== */
const CAPTURE_SCALE = 2.5;
const MAX_CAPTURE_DIM = 4000;

function enterCropMode() {
  if (!pdfState.doc) { toast('请先打开一篇 PDF'); return; }
  closeAnnPopover();
  hideSelectionToolbar();
  state.crop = { active: true, page: null, dragging: false, start: null, pageEl: null, box: $('crop-box'), suppressClick: false };
  document.body.classList.add('crop-mode');
  $('btn-crop').classList.add('is-on');
  $('crop-box').classList.add('hidden');
}

function exitCropMode() {
  state.crop.active = false;
  state.crop.dragging = false;
  state.crop.start = null;
  state.crop.pageEl = null;
  document.body.classList.remove('crop-mode');
  const btn = $('btn-crop');
  if (btn) btn.classList.remove('is-on');
  const box = $('crop-box');
  if (box) box.classList.add('hidden');
}

function updateCropBox(x1, y1, x2, y2) {
  const box = state.crop.box || $('crop-box');
  const left = Math.min(x1, x2);
  const top = Math.min(y1, y2);
  box.style.left = left + 'px';
  box.style.top = top + 'px';
  box.style.width = Math.abs(x2 - x1) + 'px';
  box.style.height = Math.abs(y2 - y1) + 'px';
}

function initCropGestures() {
  const pagesEl = $('pdf-pages');
  pagesEl.addEventListener('pointerdown', (e) => {
    if (!state.crop.active || e.button !== 0) return;
    const pageEl = e.target && e.target.closest ? e.target.closest('.pdf-page') : null;
    if (!pageEl) return;
    e.preventDefault();
    const b = pageEl.getBoundingClientRect();
    const x = Math.min(Math.max(e.clientX, b.left), b.right);
    const y = Math.min(Math.max(e.clientY, b.top), b.bottom);
    state.crop.dragging = true;
    state.crop.pageEl = pageEl;
    state.crop.page = Number(pageEl.dataset.page);
    state.crop.start = { x, y, left: b.left, top: b.top, right: b.right, bottom: b.bottom };
    state.crop.box = $('crop-box');
    updateCropBox(x, y, x, y);
    state.crop.box.classList.remove('hidden');
    try { pagesEl.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  });
  pagesEl.addEventListener('pointermove', (e) => {
    if (!state.crop.dragging || !state.crop.start) return;
    const s = state.crop.start;
    updateCropBox(s.x, s.y,
      Math.min(Math.max(e.clientX, s.left), s.right), Math.min(Math.max(e.clientY, s.top), s.bottom));
  });
  pagesEl.addEventListener('pointerup', (e) => {
    if (!state.crop.dragging || !state.crop.start) return;
    const s = state.crop.start;
    state.crop.dragging = false;
    $('crop-box').classList.add('hidden');
    const x = Math.min(Math.max(e.clientX, s.left), s.right);
    const y = Math.min(Math.max(e.clientY, s.top), s.bottom);
    const left = Math.min(s.x, x);
    const top = Math.min(s.y, y);
    const w = Math.abs(x - s.x);
    const h = Math.abs(y - s.y);
    if (w < 8 || h < 8) return;  // 太小的框选视为取消，保持框选模式
    const pageEl = state.crop.pageEl;
    const pageNum = state.crop.page;
    const b = pageEl.getBoundingClientRect();
    const rectNorm = [left - b.left, top - b.top, w, h].map((v, i) => {
      const denom = i % 2 === 0 ? b.width : b.height;
      return Number(Math.min(1, Math.max(0, v / denom)).toFixed(5));
    });
    exitCropMode();
    state.crop.suppressClick = true;
    setTimeout(() => { state.crop.suppressClick = false; }, 400);
    captureAndUploadCrop(pageNum, rectNorm).catch((err) => { toast('截图失败：' + (err.message || err), 4200); });
  });
  pagesEl.addEventListener('pointercancel', () => {
    state.crop.dragging = false;
    $('crop-box').classList.add('hidden');
  });
}

/** 离屏渲染指定页并按归一化矩形裁剪，返回 PNG Blob。 */
async function capturePageRegion(pageNum, rectNorm) {
  if (!pdfState.doc) throw new Error('PDF 未加载');
  const page = await pdfState.doc.getPage(pageNum);
  let viewport = page.getViewport({ scale: CAPTURE_SCALE });
  const maxDim = Math.max(viewport.width, viewport.height);
  if (maxDim > MAX_CAPTURE_DIM) viewport = page.getViewport({ scale: CAPTURE_SCALE * MAX_CAPTURE_DIM / maxDim });
  const full = document.createElement('canvas');
  full.width = Math.max(1, Math.floor(viewport.width));
  full.height = Math.max(1, Math.floor(viewport.height));
  const ctx = full.getContext('2d');
  await page.render({ canvasContext: ctx, viewport }).promise;
  const sx = Math.round(rectNorm[0] * full.width);
  const sy = Math.round(rectNorm[1] * full.height);
  const sw = Math.max(1, Math.round(rectNorm[2] * full.width));
  const sh = Math.max(1, Math.round(rectNorm[3] * full.height));
  const crop = document.createElement('canvas');
  crop.width = sw;
  crop.height = sh;
  crop.getContext('2d').drawImage(full, sx, sy, sw, sh, 0, 0, sw, sh);
  return await new Promise((resolve, reject) => {
    crop.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('PNG 生成失败'))), 'image/png');
  });
}

async function uploadAnnotationAsset(blob, page) {
  const item = state.current;
  if (!item) throw new Error('请先打开一篇论文');
  const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/assets?page=${page}`, {
    method: 'POST', headers: { 'X-Paper-Reader': '1', 'Content-Type': 'image/png' }, body: blob,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(j.message || `上传失败（HTTP ${res.status}）`), { code: j.error, status: res.status });
  return j;
}

async function captureAndUploadCrop(pageNum, rectNorm) {
  if (!state.current) return;
  const pid = state.current.id;
  hideCropPreview();
  const blob = await capturePageRegion(pageNum, rectNorm);
  if (!state.current || state.current.id !== pid) return;
  const j = await uploadAnnotationAsset(blob, pageNum);
  if (!state.current || state.current.id !== pid) return;
  const now = nowLocalIso();
  const item = {
    id: newAnnotationId(), type: 'image', color: null, page: pageNum, rects: [rectNorm],
    text: '', note: '', asset: j.rel, created_at: now, updated_at: now,
  };
  state.annotations.items.push(item);
  pushAnnotationChange();
  showCropPreview(item);
  toggleAnnPanel(true);
}

function showCropPreview(item) {
  state.cropPreview = { id: item.id, inserted: false };
  $('crop-preview-img').src = currentAssetUrl(item.asset);
  $('crop-preview-label').textContent = `摘录 · 第 ${item.page} 页`;
  $('crop-discard').classList.remove('hidden');
  $('crop-preview').classList.remove('hidden');
}

function hideCropPreview() {
  state.cropPreview = null;
  const el = $('crop-preview');
  if (!el) return;
  el.classList.add('hidden');
  $('crop-preview-img').removeAttribute('src');
}

async function cropPreviewInsert() {
  const cp = state.cropPreview;
  const item = cp && annotationById(cp.id);
  if (!item) { hideCropPreview(); return; }
  const ok = await appendToNote('\n' + annotationToMarkdown(item) + '\n');
  if (!ok) return;
  if (state.cropPreview && state.cropPreview.id === item.id) {
    state.cropPreview.inserted = true;
    $('crop-discard').classList.add('hidden');
  }
  toast('已插入笔记');
}

async function cropPreviewDiscard() {
  const cp = state.cropPreview;
  const item = cp && annotationById(cp.id);
  if (!item) { hideCropPreview(); return; }
  if (cp.inserted) { hideCropPreview(); return; }
  const pid = state.current ? state.current.id : '';
  const idx = state.annotations.items.findIndex((x) => x.id === item.id);
  if (idx >= 0) state.annotations.items.splice(idx, 1);
  if (state.ann.popoverId === item.id) closeAnnPopover(true);
  hideCropPreview();
  pushAnnotationChange();
  if (pid) {
    try {
      await fetch(`/api/paper/${encodeURIComponent(pid)}/assets/${item.asset.split('/').map(encodeURIComponent).join('/')}`,
        { method: 'DELETE', headers: HDR_WRITE });
    } catch (e) { /* ignore */ }
  }
}

function cropPreviewAnnotate() {
  const cp = state.cropPreview;
  const item = cp && annotationById(cp.id);
  if (!item) return;
  const r = $('crop-preview').getBoundingClientRect();
  openAnnPopover(item, { x: r.left + r.width / 2, y: r.top - 10 });
}

/* ============================== AI 辅读问答 ============================== */
const AI_CONTEXT_BUDGET = 12000;          // 回退模式（无法构建全文上下文包）时按页节选的字符预算
const AI_SELECTED_LIMIT = 4000;
const AI_BUNDLE_FIGURE_MAX = 12;          // 全文模式下随文本附带的图表页图像上限
const AI_BUNDLE_SCAN_MAX = 16;            // 扫描件（几乎没有文本层）退化时渲染的页数上限
const AI_BUNDLE_IMAGE_WIDTH = 1200;       // 图表页渲染宽度（像素）
const AI_BUNDLE_IMAGE_QUALITY = 0.8;
const AI_BUNDLE_CHAR_LIMIT = 1900000;     // 服务端单篇文本上限 200 万字符，留余量
const AI_PAGE_CHAR_LIMIT = 30000;         // 单页文本截断上限
const AI_QUICK_ASKS = [
  { title: '总结要点', desc: '研究问题、方法、发现与结论', prompt: '请总结这篇论文的核心内容：研究问题、方法、主要发现与结论。' },
  { title: '逐节精读', desc: '按章节顺序梳理关键内容', prompt: '请按章节顺序带我精读这篇论文，解释每一节的关键内容与论证。' },
  { title: '贡献与局限', desc: '主要贡献、局限与存疑之处', prompt: '这篇论文的主要贡献与局限性分别是什么？' },
  { title: '方法拆解', desc: '核心方法与关键公式逐步说明', prompt: '请拆解这篇论文的方法与关键公式，说明每一步的直觉与前提。' },
];
const CHAT_NOT_CONFIGURED_TEXT = '还没有配置模型 API Key：请在「设置 → 模型」中填写。';
const AI_SETUP_DISMISSED_KEY = 'paperReader.aiSetupDismissed';
const CHECKLIST_HIDDEN_KEY = 'paperReader.checklistHidden';
const CHECKLIST_ASKED_KEY = 'paperReader.askedFirst';
const PDF_TIP_SEEN_KEY = 'paperReader.tipSelect';
const LLM_PRESETS = {
  'kimi-code': { label: 'Kimi Code（k3.2-flash）', base_url: 'https://api.kimi.com/coding/v1', model: 'k3.2-flash', effort: 'low' },
  openai: { label: 'OpenAI（gpt-4o-mini）', base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', effort: '' },
  deepseek: { label: 'DeepSeek（deepseek-chat）', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', effort: '' },
};
const aiBundleCache = new Map();
const AI_STOPWORDS = new Set([
  'the', 'and', 'for', 'that', 'with', 'this', 'from', 'are', 'was', 'were', 'have', 'has', 'had', 'not', 'but',
  'you', 'your', 'can', 'will', 'would', 'should', 'could', 'what', 'which', 'who', 'whom', 'why', 'how', 'when',
  'where', 'does', 'did', 'doing', 'into', 'about', 'than', 'then', 'them', 'they', 'their', 'there', 'here',
  'also', 'such', 'use', 'used', 'using', 'based', 'between', 'over', 'under', 'more', 'most', 'some', 'any',
  'each', 'other', 'only', 'very', 'just', 'like', 'one', 'two', 'all', 'out', 'its', 'not', 'per', 'via', 'etc',
]);

/** 从问题与选中文本中抽取检索关键词：英文词（≥3 字母）、数字、中文二元片段。 */
function aiExtractKeywords(text) {
  const kws = new Set();
  const src = String(text || '');
  for (const w of src.match(/[A-Za-z][A-Za-z0-9-]{2,}/g) || []) {
    const low = w.toLowerCase();
    if (!AI_STOPWORDS.has(low)) kws.add(low);
  }
  for (const n of src.match(/\d+(?:\.\d+)?/g) || []) {
    if (n.length >= 2) kws.add(n);
  }
  for (const run of src.match(/[\u4e00-\u9fff]{2,}/g) || []) {
    if (run.length <= 6) kws.add(run);
    for (let i = 0; i + 2 <= run.length; i++) kws.add(run.slice(i, i + 2));
  }
  return [...kws].filter((k) => k && k.length >= 2).slice(0, 80);
}

function aiCountOccurrences(haystack, needle) {
  if (!needle) return 0;
  let count = 0;
  let pos = 0;
  while (true) {
    const idx = haystack.indexOf(needle, pos);
    if (idx < 0) break;
    count++;
    pos = idx + needle.length;
  }
  return count;
}

/** 读取单页纯文本（按行拼接），失败返回空串。 */
async function aiPageText(n) {
  try {
    const tc = await getPageTextContent(n);
    const raw = (tc.items || []).map((it) => (it.str || '') + (it.hasEOL ? '\n' : ' ')).join('');
    return raw.replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
  } catch (e) {
    return '';
  }
}

function aiWithTimeout(promise, ms) {
  return Promise.race([
    Promise.resolve(promise).catch(() => ''),
    new Promise((resolve) => setTimeout(() => resolve(''), ms)),
  ]);
}

/**
 * 组装发送给 AI 的上下文：选中文本 > 当前页 > 首页 > 关键词匹配页，总预算约 12,000 字符。
 * Returns: {context, pages, hasText}
 */
async function buildAiContext(question, selectedText) {
  const selected = String(selectedText || '').replace(/\s+/g, ' ').trim().slice(0, AI_SELECTED_LIMIT);
  const selParts = [];
  const pageParts = [];
  let budget = AI_CONTEXT_BUDGET;
  if (selected) {
    const block = '【选中文本】\n' + selected;
    selParts.push(block);
    budget -= block.length + 2;
  }
  const doc = pdfState.doc;
  if (!doc || !pdfState.numPages) return { context: selParts.join('\n\n'), pages: [], hasText: false };

  const cache = new Map();
  const loadPage = async (n) => {
    if (!cache.has(n)) cache.set(n, await aiWithTimeout(aiPageText(n), 10000));
    return cache.get(n);
  };
  const numPages = pdfState.numPages;
  const cur = Math.min(numPages, Math.max(1, pdfState.currentPage || 1));
  const basePages = [cur];
  if (cur !== 1) basePages.push(1);
  const baseTexts = await Promise.all(basePages.map(loadPage));

  // 关键词匹配页：复用搜索索引的逐页文本
  let matched = [];
  try {
    const kws = aiExtractKeywords(question + ' ' + selected);
    if (kws.length) {
      const texts = await aiWithTimeout(buildPdfSearchIndex(pdfState.search.token), 10000);
      if (Array.isArray(texts)) {
        const scored = [];
        for (const t of texts) {
          if (basePages.includes(t.page)) continue;
          const low = t.text || '';
          let score = 0;
          for (const k of kws) score += aiCountOccurrences(low, k);
          if (score > 0) scored.push({ page: t.page, score });
        }
        scored.sort((a, b) => b.score - a.score || a.page - b.page);
        matched = scored.slice(0, 3).map((x) => x.page);
      }
    }
  } catch (e) {
    matched = [];
  }

  // 按优先级累加预算（当前页 > 首页 > 匹配页）
  const ordered = [...basePages, ...matched];
  for (const n of ordered) {
    const text = cache.has(n) ? cache.get(n) : await loadPage(n);
    if (!text) continue;
    if (pageParts.some((p) => p.page === n)) continue;
    const head = `【第 ${n} 页】\n`;
    const remain = budget - head.length;
    if (remain < 40) break;
    const body = text.length > remain ? text.slice(0, remain) : text;
    pageParts.push({ page: n, block: head + body });
    budget -= head.length + body.length + 2;
  }
  pageParts.sort((a, b) => a.page - b.page);
  return {
    context: [...selParts, ...pageParts.map((p) => p.block)].join('\n\n'),
    pages: pageParts.map((p) => p.page),
    hasText: pageParts.length > 0,
  };
}

/* ---------- 论文 AI 上下文包：逐页文本 + 图表页图像（服务端缓存后拼成固定前缀） ---------- */
function aiPdfSig(item) {
  if (!item) return '';
  if (item.has_pdf) return `${item.pdf_mtime ?? ''}:${item.pdf_size ?? ''}`;
  if (item.has_html) return `${item.html_mtime ?? ''}:${item.html_size ?? ''}`;
  return '';
}

/** 等待当前论文的 pdf.js 文档就绪；超时或切换论文返回 null。 */
async function aiWaitPdfDoc(pid, timeoutMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (state.current && state.current.id === pid && pdfState.doc && pdfState.numPages) return pdfState.doc;
    if (state.current && state.current.id !== pid) return null;
    await new Promise((r) => setTimeout(r, 120));
  }
  return null;
}

/** 把单页渲染成 JPEG data URL（白底，控制宽度与体积，解码后不超过 2MB）。 */
async function aiRenderPageImage(n, maxWidth = AI_BUNDLE_IMAGE_WIDTH, quality = AI_BUNDLE_IMAGE_QUALITY) {
  const doc = pdfState.doc;
  if (!doc) return null;
  const page = await doc.getPage(n);
  const base = page.getViewport({ scale: 1 });
  const scale = Math.min(2.2, Math.max(0.6, maxWidth / Math.max(1, base.width)));
  const viewport = page.getViewport({ scale });
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.ceil(viewport.width));
  canvas.height = Math.max(1, Math.ceil(viewport.height));
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  await page.render({ canvasContext: ctx, viewport }).promise;
  let q = quality;
  let url = canvas.toDataURL('image/jpeg', q);
  while (url.length > 2600000 && q > 0.45) { q -= 0.1; url = canvas.toDataURL('image/jpeg', q); }
  if (url.length > 2800000) return null;
  return url;
}

/** 分析单页内容算子与图注，判断是否为图表页。 */
async function aiPageFigureStats(n, text = '') {
  const doc = pdfState.doc;
  if (!doc) return null;
  try {
    const page = await doc.getPage(n);
    const ops = await page.getOperatorList();
    const fn = ops.fnArray || [];
    const args = ops.argsArray || [];
    const OPS = (typeof pdfjsLib !== 'undefined' && pdfjsLib.OPS) || {};
    const imageOps = new Set([OPS.paintImageXObject, OPS.paintInlineImageXObject, OPS.paintImageMaskXObject,
      OPS.paintJpegXObject, OPS.paintImageXObjectRepeat].filter((v) => v !== undefined));
    let images = 0;
    let bigImages = 0;
    let paths = 0;
    for (let i = 0; i < fn.length; i++) {
      const f = fn[i];
      if (f === OPS.constructPath) { paths++; continue; }
      if (!imageOps.has(f)) continue;
      images++;
      const a = args[i] || [];
      const first = a[0];
      let w = 0;
      let h = 0;
      if (first && typeof first === 'object' && (first.width || first.height)) {
        w = first.width || 0;
        h = first.height || 0;
      } else if (typeof a[1] === 'number' && typeof a[2] === 'number') {
        w = a[1];
        h = a[2];
      }
      if (w * h >= 70000 && w >= 180 && h >= 150) bigImages++;
    }
    const caption = /(?:^|\n)\s*(?:figure|fig\.?|table|图|表)\s*\d+/i.test(text || '');
    const figure = bigImages >= 1 || images >= 3 || paths >= 180 || (caption && (images >= 1 || paths >= 80));
    const score = bigImages * 4 + Math.min(images, 6) + Math.min(paths, 500) / 80 + (caption ? 2 : 0);
    return { figure, score };
  } catch (e) {
    return null;
  }
}

/** 当前阅读页是否像图表页（结果按文档缓存）。 */
async function aiPageLooksLikeFigure(n) {
  if (pdfState.figureStats.has(n)) return !!pdfState.figureStats.get(n).figure;
  const text = await aiPageText(n);
  const stn = await aiPageFigureStats(n, text);
  if (stn) pdfState.figureStats.set(n, stn);
  return !!(stn && stn.figure);
}

/**
 * 确保当前论文的 AI 上下文包已上传到服务端（逐页文本 + 图表页图像）。
 * 服务端已有同一 PDF 签名的上下文包时直接复用。失败返回 null（调用方回退到旧版按页节选）。
 */
async function aiEnsureBundle(item, onProgress) {
  const pid = item && item.id;
  if (!pid) return null;
  const sig = aiPdfSig(item);
  if (!sig) return null;
  const cached = aiBundleCache.get(pid);
  if (cached && cached.sig === sig) {
    if (cached.info) return cached.info;
    if (cached.promise) return cached.promise;
  }
  const entry = { sig, info: null, promise: null };
  aiBundleCache.set(pid, entry);
  const report = (done, total, phase) => { if (typeof onProgress === 'function') onProgress(done, total, phase); };
  entry.promise = (async () => {
    try {
      const res = await fetch(`/api/paper/${encodeURIComponent(pid)}/ai-context`);
      if (res.ok) {
        const info = await res.json().catch(() => null);
        if (info && info.ready && info.sig === sig) {
          entry.info = info;
          return info;
        }
      }
      if (item.has_html && !item.has_pdf) throw new Error('网页报告上下文尚未就绪');
      const doc = await aiWaitPdfDoc(pid);
      if (!doc) throw new Error('PDF 尚未就绪');
      const total = doc.numPages;
      const pages = [];
      const texts = [];
      let chars = 0;
      for (let n = 1; n <= total; n++) {
        report(n, total, 'text');
        if (!state.current || state.current.id !== pid) throw new Error('已切换论文');
        let text = await aiPageText(n);
        if (text.length > AI_PAGE_CHAR_LIMIT) text = text.slice(0, AI_PAGE_CHAR_LIMIT);
        if (chars + text.length > AI_BUNDLE_CHAR_LIMIT) text = '';
        chars += text.length;
        texts.push(text);
        pages.push({ n, text });
      }
      const textPages = texts.filter((t) => t.trim().length >= 20).length;
      const scanned = textPages < Math.max(1, Math.ceil(total * 0.3));
      const figSet = new Set();
      if (scanned) {
        for (let n = 1; n <= Math.min(total, AI_BUNDLE_SCAN_MAX); n++) figSet.add(n);
      } else {
        const candidates = [];
        const detectStart = Date.now();
        for (let n = 1; n <= total; n++) {
          if (Date.now() - detectStart > 15000) break;
          if (!texts[n - 1]) continue;
          const stn = await aiPageFigureStats(n, texts[n - 1]);
          if (stn) pdfState.figureStats.set(n, stn);
          if (stn && stn.figure) candidates.push({ n, score: stn.score });
          if (n % 5 === 0) report(n, total, 'detect');
        }
        candidates.sort((a, b) => b.score - a.score || a.n - b.n);
        for (const c of candidates.slice(0, AI_BUNDLE_FIGURE_MAX)) figSet.add(c.n);
      }
      const figPages = [...figSet].sort((a, b) => a - b);
      const figures = [];
      for (let i = 0; i < figPages.length; i++) {
        const n = figPages[i];
        report(i + 1, figPages.length, 'render');
        if (!state.current || state.current.id !== pid) throw new Error('已切换论文');
        try {
          const dataUrl = await aiRenderPageImage(n);
          if (dataUrl) figures.push({ n, data_url: dataUrl });
        } catch (e) { /* 单页渲染失败跳过 */ }
      }
      report(figPages.length, figPages.length, 'upload');
      let putRes = await fetch(`/api/paper/${encodeURIComponent(pid)}/ai-context`, {
        method: 'POST', headers: HDR_JSON, body: JSON.stringify({ sig, page_count: total, pages, figures }),
      });
      if (putRes.status === 413 && figures.length > 1) {
        const half = figures.slice(0, Math.floor(figures.length / 2));
        putRes = await fetch(`/api/paper/${encodeURIComponent(pid)}/ai-context`, {
          method: 'POST', headers: HDR_JSON, body: JSON.stringify({ sig, page_count: total, pages, figures: half }),
        });
      }
      if (!putRes.ok) {
        const j = await putRes.json().catch(() => ({}));
        throw new Error(j.message || `HTTP ${putRes.status}`);
      }
      const info = await putRes.json();
      entry.info = info;
      return info;
    } catch (e) {
      if (aiBundleCache.get(pid) === entry) aiBundleCache.delete(pid);
      throw e;
    }
  })();
  return entry.promise;
}

/** 把上下文包构建进度写进输入框提示与状态。 */
function aiBundleProgressText(p) {
  if (!p) return '';
  const phase = p.phase;
  if (phase === 'text') return p.total ? `正在通读论文全文… ${p.done}/${p.total} 页` : '正在通读论文全文…';
  if (phase === 'detect') return `正在定位图表页… ${p.done}/${p.total} 页`;
  if (phase === 'render') return `正在渲染图表页… ${p.done}/${p.total}`;
  if (phase === 'upload') return '正在整理论文上下文…';
  return '';
}

function aiCleanForSave(messages) {
  return messages.slice(-200).map((m) => {
    const out = { role: m.role, content: m.content || '', ts: m.ts || nowLocalIso() };
    if (m.role === 'compaction') {
      if (m.meta && typeof m.meta === 'object') out.meta = m.meta;
      return out;
    }
    if (m.role === 'assistant') {
      if (Array.isArray(m.pages) && m.pages.length) out.pages = m.pages;
      if (m.reasoning) out.reasoning = String(m.reasoning).slice(0, 100000);
      if (m.usage) out.usage = m.usage;
      if (m.model) out.model = String(m.model).slice(0, 120);
      if (typeof m.effort === 'string' && m.effort) out.effort = m.effort.slice(0, 40);
    }
    if (m.role === 'user') {
      if (m.selected_text) out.selected_text = String(m.selected_text).slice(0, 4000);
      if (Array.isArray(m.extra_images) && m.extra_images.length) out.extra_images = m.extra_images.slice(0, 4);
    }
    return out;
  });
}

async function putAiHistory(pid, st, retryOnce = true) {
  const body = { messages: aiCleanForSave(st.messages), base_etag: st.etag };
  for (let attempt = 0; attempt < (retryOnce ? 2 : 1); attempt++) {
    let res;
    try {
      res = await fetch(`/api/paper/${encodeURIComponent(pid)}/chat`, { method: 'PUT', headers: HDR_JSON, body: JSON.stringify(body) });
    } catch (e) {
      continue;
    }
    if (res.status === 409) {
      const j = await res.json().catch(() => ({}));
      if (state.current && state.current.id === pid) {
        st.messages = Array.isArray(j.messages) ? j.messages : [];
        st.etag = j.etag ?? null;
        st.dirty = false;
        renderAiMessages();
        toast('对话已在别处更新，已重新加载');
      }
      return false;
    }
    if (!res.ok) continue;
    const j = await res.json().catch(() => ({}));
    if (j.etag) st.etag = j.etag;
    st.dirty = false;
    return true;
  }
  return false;
}

async function saveAiHistory() {
  const item = state.current;
  if (!item) return;
  state.ai.dirty = true;
  await putAiHistory(item.id, state.ai, true);
}

async function loadAiHistory(item) {
  const st = state.ai;
  const pid = item.id;
  if (st.loading && st.loadingPid === pid && st.loadingPromise) return st.loadingPromise;
  const seq = ++st.seq;
  st.loading = true;
  st.loadingPid = pid;
  st.loadingPromise = (async () => {
    try {
      const res = await fetch(`/api/paper/${encodeURIComponent(pid)}/chat`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (seq !== st.seq || !state.current || state.current.id !== pid) return;
      st.messages = Array.isArray(data.messages) ? data.messages : [];
      st.etag = data.etag ?? null;
      st.context = data.context || null;
      st.lastUsage = aiLastUsage(st.messages);
      st.loaded = true;
      st.dirty = false;
      renderAiMessages();
      if (item.has_pdf || item.has_html) aiEnsureBundle(item).catch(() => {});
    } catch (e) {
      if (state.current && state.current.id === pid) toast('读取对话记录失败');
    } finally {
      if (st.loadingPid === pid) { st.loading = false; st.loadingPid = null; st.loadingPromise = null; }
    }
  })();
  return st.loadingPromise;
}

function aiSetStreaming(on) {
  state.ai.streaming = !!on;
  const send = $('ai-send');
  const stop = $('ai-stop');
  if (send) send.classList.toggle('hidden', !!on);
  if (stop) stop.classList.toggle('hidden', !on);
  updateAiToolbar();
}

function autosizeAiInput() {
  const el = $('ai-input');
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(140, Math.max(36, el.scrollHeight)) + 'px';
}

function aiFmtTokens(n) {
  const v = Number(n) || 0;
  if (v >= 100000) return Math.round(v / 1000) + 'k';
  if (v >= 1000) return (v / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  return String(Math.round(v));
}

function aiLastUsage(messages) {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m && m.role === 'assistant' && m.usage && typeof m.usage === 'object') return m.usage;
  }
  return null;
}

function renderAiBanner() {
  const el = $('ai-banner');
  if (!el) return;
  const n = state.ai.notice;
  if (!n || !n.message) {
    el.classList.add('hidden');
    el.innerHTML = '';
    return;
  }
  el.className = 'ai-banner' + (n.level === 'warn' ? ' warn' : '');
  el.innerHTML = '';
  const span = document.createElement('span');
  span.textContent = n.message;
  const x = document.createElement('button');
  x.type = 'button'; x.className = 'ai-banner-close'; x.title = '关闭'; x.setAttribute('aria-label', '关闭提示');
  x.textContent = '×';
  x.addEventListener('click', () => { state.ai.notice = null; renderAiBanner(); });
  el.append(span, x);
}

function updateAiToolbar() {
  const st = state.ai;
  const eff = (state.configInfo && state.configInfo.effective_llm) || {};
  const modelEl = $('ai-model');
  if (modelEl) {
    const model = st.model || eff.model || '';
    const effort = st.effort != null ? st.effort : (eff.reasoning_effort || '');
    const label = [model, effort].filter(Boolean).join(' · ');
    modelEl.textContent = label;
    modelEl.title = label ? '当前模型' + (eff.base_url ? '：' + eff.base_url : '') : '';
  }
  const ctxEl = $('ai-ctx');
  if (ctxEl) {
    const ctx = st.context;
    if (ctx && ctx.context_window) {
      ctxEl.classList.remove('hidden');
      const pct = Math.max(0, Number(ctx.context_percent) || 0);
      ctxEl.textContent = '上下文 ' + (pct >= 10 ? Math.round(pct) : pct.toFixed(1)) + '%';
      const parts = [`已用约 ${aiFmtTokens(ctx.context_tokens)} / ${aiFmtTokens(ctx.context_window)} tokens` +
        (ctx.source === 'usage' ? '（上一轮真实用量）' : '（本地估算）')];
      if (ctx.auto_compact_at) parts.push(`达到 ${Math.round(ctx.auto_compact_at * 100 / ctx.context_window)}% 自动压缩`);
      const lu = st.lastUsage;
      if (lu && lu.prompt_tokens && typeof lu.cached_tokens === 'number' && lu.cached_tokens > 0) {
        parts.push(`上次缓存命中 ${Math.round(lu.cached_tokens * 100 / lu.prompt_tokens)}%`);
      }
      ctxEl.title = parts.join(' · ');
      ctxEl.className = 'ai-ctx' + (ctx.auto_compact_at && ctx.context_tokens >= ctx.auto_compact_at
        ? ' hot' : (pct >= 70 ? ' warm' : ''));
    } else {
      ctxEl.classList.add('hidden');
      ctxEl.textContent = '';
    }
  }
  const compactBtn = $('ai-compact');
  if (compactBtn) {
    compactBtn.classList.toggle('hidden', st.messages.length < 2 || st.streaming);
    compactBtn.disabled = !!st.compacting;
    compactBtn.textContent = st.compacting ? '压缩中…' : '压缩上下文';
  }
  const clearBtn = $('ai-clear');
  if (clearBtn) clearBtn.classList.toggle('hidden', !st.messages.length || st.streaming || st.compacting);
  const hint = $('ai-hint');
  if (hint) {
    if (st.bundleProgress) hint.textContent = aiBundleProgressText(st.bundleProgress);
    else if (st.compacting) hint.textContent = '正在整理上下文…';
    else if (st.streaming) hint.textContent = '正在生成回答…';
    else hint.textContent = '基于论文全文与图表页回答';
  }
  const notice = $('ai-notice');
  if (notice) {
    const configured = llmConfigured();
    const dismissed = localStorage.getItem(AI_SETUP_DISMISSED_KEY) === '1';
    if (configured || dismissed) {
      notice.classList.add('hidden');
      notice.classList.remove('ai-setup-wrap');
      notice.innerHTML = '';
    } else if (!notice.firstChild) {
      notice.classList.remove('hidden');
      notice.classList.add('ai-setup-wrap');
      notice.innerHTML = `<div class="ai-setup-card">
        <div class="ai-setup-title">配置模型，解锁 AI 精读与划词翻译</div>
        <div class="ai-setup-desc">填写 OpenAI 兼容接口的 Base URL、模型名与 API Key 即可使用，Key 只保存在本机；翻译与 AI 问答共用这份配置。</div>
        <div class="ai-setup-actions">
          <button type="button" class="text-btn primary" data-action="ai-setup-config">去配置模型</button>
          <button type="button" class="text-btn ghost" data-action="ai-setup-later">暂不配置</button>
        </div>
      </div>`;
      const cfgBtn = notice.querySelector('[data-action="ai-setup-config"]');
      if (cfgBtn) cfgBtn.addEventListener('click', () => openSettings('llm'));
      const laterBtn = notice.querySelector('[data-action="ai-setup-later"]');
      if (laterBtn) laterBtn.addEventListener('click', () => {
        localStorage.setItem(AI_SETUP_DISMISSED_KEY, '1');
        updateAiToolbar();
      });
    } else {
      notice.classList.remove('hidden');
    }
  }
}

/** 当前是否已配置模型 Key（优先用 /api/health 的结果，其次用配置接口）。 */
function llmConfigured() {
  if (state.health) return !!state.health.llm_configured;
  if (state.configInfo) return !!state.configInfo.llm_key_configured;
  return true;
}

function renderAiAssistantBubble(bubble, msg) {
  bubble.innerHTML = '';
  bubble.classList.toggle('ai-streaming', !!msg.streaming);
  if (msg.reasoning) {
    const det = document.createElement('details');
    det.className = 'ai-reasoning';
    if (msg._reasonOpen) det.open = true;
    const sum = document.createElement('summary');
    const thinking = !!msg.streaming && !msg.content;
    sum.textContent = (thinking ? '正在思考…' : '思考过程') + ' · ' + msg.reasoning.length + ' 字';
    det.addEventListener('toggle', () => { msg._reasonOpen = det.open; });
    const rbody = document.createElement('div');
    rbody.className = 'ai-reasoning-body';
    rbody.textContent = msg.reasoning;
    det.append(sum, rbody);
    bubble.appendChild(det);
  }
  const content = msg.content || '';
  if (content) {
    const mdEl = document.createElement('div');
    mdEl.className = 'ai-md';
    mdEl.innerHTML = aiMd.render(content);
    bubble.appendChild(mdEl);
  }
  if (!content && msg.status) {
    const st = document.createElement('div');
    st.className = 'ai-stream-status';
    st.textContent = msg.status;
    bubble.appendChild(st);
  }
  if (msg.error) {
    const st = document.createElement('div');
    st.className = 'ai-stream-status error';
    st.textContent = (content ? '\n' : '') + msg.error;
    st.style.whiteSpace = 'pre-wrap';
    bubble.appendChild(st);
    if (msg.notConfigured) {
      const btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'text-btn ai-open-settings'; btn.textContent = '打开设置';
      btn.addEventListener('click', () => openSettings('llm'));
      bubble.appendChild(btn);
    }
  }
}

function buildAiCompactionEl(msg, idx) {
  const wrap = document.createElement('div');
  wrap.className = 'ai-compaction';
  wrap.dataset.idx = String(idx);
  const meta = msg.meta || {};
  const head = document.createElement('button');
  head.type = 'button';
  head.className = 'ai-compaction-head';
  head.title = '点击展开或收起摘要';
  const label = document.createElement('span');
  label.className = 'ai-compaction-label';
  const kind = meta.reason === 'manual' ? '已手动压缩早期对话' : '已自动压缩早期对话';
  const counts = meta.summarized ? `（${meta.summarized} 条 → 摘要${meta.kept ? '，保留最近 ' + meta.kept + ' 条' : ''}）` : '';
  label.textContent = kind + counts;
  const lineL = document.createElement('span');
  lineL.className = 'ai-compaction-line';
  const lineR = document.createElement('span');
  lineR.className = 'ai-compaction-line';
  head.append(lineL, label, lineR);
  const body = document.createElement('div');
  body.className = 'ai-compaction-body hidden';
  const mdEl = document.createElement('div');
  mdEl.className = 'ai-md';
  mdEl.innerHTML = aiMd.render(msg.content || '');
  body.appendChild(mdEl);
  if (meta.focus) {
    const f = document.createElement('div');
    f.className = 'ai-compaction-focus';
    f.textContent = '摘要重点：' + meta.focus;
    body.appendChild(f);
  }
  head.addEventListener('click', () => {
    const open = body.classList.toggle('hidden') === false;
    wrap.classList.toggle('open', open);
  });
  wrap.append(head, body);
  return wrap;
}

function buildAiMessageEl(msg, idx) {
  if (msg.role === 'compaction') return buildAiCompactionEl(msg, idx);
  const wrap = document.createElement('div');
  wrap.className = 'ai-msg ' + (msg.role === 'user' ? 'ai-msg-user' : 'ai-msg-assistant');
  wrap.dataset.idx = String(idx);
  const bubble = document.createElement('div');
  bubble.className = 'ai-bubble';
  wrap.appendChild(bubble);
  if (msg.role === 'user') {
    if (msg.selected_text) {
      const q = document.createElement('div');
      q.className = 'ai-quote';
      q.textContent = msg.selected_text;
      bubble.appendChild(q);
    }
    if (Array.isArray(msg.extra_images) && msg.extra_images.length) {
      const tag = document.createElement('div');
      tag.className = 'ai-extra-tag';
      tag.textContent = '附图：第 ' + msg.extra_images.map((x) => x.page).join('、') + ' 页';
      bubble.appendChild(tag);
    }
    const body = document.createElement('div');
    body.className = 'ai-text';
    body.textContent = msg.content || '';
    bubble.appendChild(body);
    return wrap;
  }
  renderAiAssistantBubble(bubble, msg);
  const meta = document.createElement('div');
  meta.className = 'ai-msg-meta';
  if (Array.isArray(msg.pages) && msg.pages.length) {
    const ref = document.createElement('span');
    ref.className = 'ai-ref';
    ref.textContent = '参考：第 ' + msg.pages.join('、') + ' 页';
    meta.appendChild(ref);
  }
  if (msg.usage && msg.usage.prompt_tokens && typeof msg.usage.cached_tokens === 'number' && msg.usage.cached_tokens > 0) {
    const u = document.createElement('span');
    u.className = 'ai-usage';
    u.textContent = `缓存命中 ${Math.round(msg.usage.cached_tokens * 100 / msg.usage.prompt_tokens)}%`;
    meta.appendChild(u);
  }
  if (msg.content) {
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'text-btn ghost ai-copy';
    copy.textContent = '复制';
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(msg.content || '');
        toast('已复制回答');
      } catch (e) {
        toast('复制失败');
      }
    });
    meta.appendChild(copy);
  }
  if (meta.childNodes.length) wrap.appendChild(meta);
  return wrap;
}

function renderAiEmpty(box) {
  const empty = document.createElement('div');
  empty.className = 'ai-empty';
  const title = document.createElement('div');
  title.className = 'ai-empty-title';
  title.textContent = '精读这篇论文';
  const sub = document.createElement('div');
  sub.className = 'ai-empty-sub';
  sub.textContent = 'AI 会通读全文与图表页，回答标注原文页码；论文没写的会直说。';
  const quick = document.createElement('div');
  quick.className = 'ai-quick';
  for (const item of AI_QUICK_ASKS) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ai-quick-card';
    const t = document.createElement('span');
    t.className = 'ai-quick-title';
    t.textContent = item.title;
    const d = document.createElement('span');
    d.className = 'ai-quick-desc';
    d.textContent = item.desc;
    b.append(t, d);
    b.addEventListener('click', () => sendAiQuestion(item.prompt));
    quick.appendChild(b);
  }
  empty.append(title, sub, quick);
  box.appendChild(empty);
}

function renderAiMessages() {
  const box = $('ai-messages');
  if (!box) return;
  box.innerHTML = '';
  const st = state.ai;
  const msgs = st.messages;
  if (!msgs.length) {
    renderAiEmpty(box);
  } else {
    msgs.forEach((msg, idx) => box.appendChild(buildAiMessageEl(msg, idx)));
  }
  if (st.compacting) {
    const c = document.createElement('div');
    c.className = 'ai-compacting';
    c.textContent = '正在整理上下文…';
    box.appendChild(c);
  }
  updateAiToolbar();
  renderAiBanner();
  box.scrollTop = box.scrollHeight;
}

function scheduleAiStreamRender() {
  const st = state.ai;
  if (st.renderTimer) return;
  st.renderTimer = setTimeout(() => {
    st.renderTimer = null;
    const idx = st.messages.length - 1;
    const msg = st.messages[idx];
    const box = $('ai-messages');
    if (!msg || msg.role !== 'assistant' || !box) return;
    const bubble = box.querySelector(`.ai-msg[data-idx="${idx}"] .ai-bubble`);
    if (bubble) renderAiAssistantBubble(bubble, msg);
    box.scrollTop = box.scrollHeight;
  }, 80);
}

/** 自己构造一轮回答的前缀信息：论文全文上下文包 + 当前页图表附图。 */
async function aiPrepareRequest(item, q, selectedText, assistant, ctxRef) {
  const pid = item.id;
  let bundle = null;
  try {
    state.ai.bundleProgress = { phase: 'text', done: 0, total: 0 };
    updateAiToolbar();
    bundle = await aiEnsureBundle(item, (done, total, phase) => {
      if (state.current && state.current.id === pid) {
        state.ai.bundleProgress = { phase, done, total };
        updateAiToolbar();
        if (assistant && assistant.streaming && phase === 'text') scheduleAiStreamRender();
      }
    });
  } catch (e) {
    bundle = null;
  } finally {
    if (state.current && state.current.id === pid) {
      state.ai.bundleProgress = null;
      updateAiToolbar();
    }
  }
  if (state.current && state.current.id === pid) {
    await aiPrepareExtraImage(pid, bundle, ctxRef);
  }
  if (bundle) return { context: '', bundle };
  const ctx = await buildAiContext(q, selectedText);
  ctxRef.hasText = ctx.hasText;
  ctxRef.context = ctx.context;
  return { context: ctx.context, bundle: null };
}

/** 当前阅读页是图表页且不在全文前缀里时，把它作为附图上传并挂到本轮问题。 */
async function aiPrepareExtraImage(pid, bundle, ctxRef) {
  ctxRef.extraImages = [];
  if (!bundle || !bundle.ready || bundle.has_text === false) return;
  if (!pdfState.doc || !pdfState.numPages) return;
  const cur = Number(pdfState.currentPage) || 0;
  if (!(cur >= 1 && cur <= pdfState.numPages)) return;
  const figs = new Set(bundle.figure_pages || []);
  if (figs.has(cur)) return;
  try {
    if (!(await aiPageLooksLikeFigure(cur))) return;
    const dataUrl = await aiRenderPageImage(cur);
    if (!dataUrl) return;
    const r = await fetch(`/api/paper/${encodeURIComponent(pid)}/ai-image`, {
      method: 'POST', headers: HDR_JSON, body: JSON.stringify({ page: cur, data_url: dataUrl }),
    });
    if (!r.ok) return;
    const j = await r.json();
    if (j && j.id) ctxRef.extraImages.push({ page: cur, id: j.id });
  } catch (e) { /* 附图失败不影响提问 */ }
}

async function sendAiQuestion(question, opts = {}) {
  const item = state.current;
  const q = String(question || '').trim();
  if (!item) { toast('请先打开一篇论文'); return; }
  if (!q) return;
  if (state.ai.streaming) { toast('回答还在生成中，请稍候或先点「停止」'); return; }
  if (state.ai.compacting) { toast('正在整理上下文，请稍候'); return; }
  markFirstAskDone();
  if (!state.ai.loaded) await loadAiHistory(item);
  if (!state.current || state.current.id !== item.id) return;
  const st = state.ai;
  const pid = item.id;
  const selectedText = String(opts.selectedText || '').trim().slice(0, AI_SELECTED_LIMIT);
  const historyForRequest = aiCleanForSave(st.messages);
  const userMsg = { role: 'user', content: q, ts: nowLocalIso() };
  if (selectedText) userMsg.selected_text = selectedText;
  const assistant = { role: 'assistant', content: '', ts: nowLocalIso(), pages: [], streaming: true, status: '正在阅读论文…' };
  st.messages.push(userMsg, assistant);
  st.dirty = true;
  st.notice = null;
  const seq = ++st.seq;
  const controller = new AbortController();
  st.controller = controller;
  aiSetStreaming(true);
  renderAiMessages();

  try {
    const ctxRef = { context: '', hasText: true, extraImages: [] };
    const prepared = await aiPrepareRequest(item, q, selectedText, assistant, ctxRef);
    if (seq !== st.seq || !state.current || state.current.id !== pid) return;
    // 每次请求携带「上一轮」为基准的历史；新问题通过 question 字段单独发送
    const extraImages = (ctxRef.extraImages || []).slice(0, 4);
    if (extraImages.length) userMsg.extra_images = extraImages;
    if (!prepared.bundle && ctxRef.hasText === false) assistant.status = '未能从 PDF 提取文本，回答可能仅基于问题本身';
    else assistant.status = '正在思考…';
    scheduleAiStreamRender();
    const curPage = pdfState.numPages ? Math.min(pdfState.numPages, Math.max(1, pdfState.currentPage || 1)) : null;
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: HDR_JSON,
      signal: controller.signal,
      body: JSON.stringify({
        paper_id: pid, title: displayTitle(item) || item.title || '', question: q,
        context: prepared.context, selected_text: selectedText, history: historyForRequest,
        current_page: curPage, extra_images: extraImages,
      }),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      if (j.error === 'llm_not_configured') {
        assistant.error = j.message || CHAT_NOT_CONFIGURED_TEXT;
        assistant.notConfigured = true;
      } else {
        assistant.error = j.message || `请求失败（HTTP ${res.status}）`;
      }
      return;
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        for (const line of block.split('\n')) {
          if (!line.startsWith('data:')) continue;
          let obj;
          try { obj = JSON.parse(line.slice(5).trim()); } catch (e) { continue; }
          if (obj.type === 'meta') {
            if (obj.model) st.model = obj.model;
            if (typeof obj.reasoning_effort === 'string') st.effort = obj.reasoning_effort;
            if (typeof obj.context_window === 'number') {
              st.context = {
                context_window: obj.context_window, auto_compact_at: obj.auto_compact_at,
                context_tokens: obj.context_tokens, context_percent: obj.context_percent, source: 'estimate',
              };
            }
            if (obj.will_compact) assistant.status = '上下文已满，正在整理早期对话…';
            if (obj.cache_reset) toast('模型或思考强度已变更，将重建对话缓存');
            updateAiToolbar();
            scheduleAiStreamRender();
          } else if (obj.type === 'compaction') {
            const comp = {
              role: 'compaction', content: obj.summary || '', ts: obj.ts || nowLocalIso(),
              meta: { summarized: obj.summarized, kept: obj.kept, reason: obj.reason || 'auto' },
            };
            if (obj.focus) comp.meta.focus = obj.focus;
            const maxPos = Math.max(0, st.messages.length - 2);
            const pos = Math.max(0, Math.min(Number(obj.at_index) || 0, maxPos));
            st.messages.splice(pos, 0, comp);
            st.dirty = true;
            assistant.status = '上下文已整理，正在回答…';
            if (st.renderTimer) { clearTimeout(st.renderTimer); st.renderTimer = null; }
            renderAiMessages();
          } else if (obj.type === 'notice') {
            st.notice = { level: obj.level || 'warn', message: obj.message || '' };
            renderAiBanner();
          } else if (obj.type === 'reasoning') {
            if (assistant.status) assistant.status = '';
            assistant.reasoning = (assistant.reasoning || '') + (obj.text || '');
            scheduleAiStreamRender();
          } else if (obj.type === 'delta') {
            if (assistant.status) assistant.status = '';
            assistant.content += obj.text || '';
            scheduleAiStreamRender();
          } else if (obj.type === 'error') {
            assistant.error = obj.message || '未知错误';
            assistant.status = '';
          } else if (obj.type === 'done') {
            assistant.status = '';
            if (Array.isArray(obj.pages)) assistant.pages = obj.pages.slice();
            if (obj.usage && typeof obj.usage === 'object') { assistant.usage = obj.usage; st.lastUsage = obj.usage; }
            if (obj.model) assistant.model = obj.model;
            if (typeof obj.effort === 'string') assistant.effort = obj.effort;
            if (typeof obj.context_tokens === 'number') {
              const prev = st.context || {};
              const cw = prev.context_window || 262144;
              st.context = {
                context_window: cw, auto_compact_at: prev.auto_compact_at || Math.floor(cw * 0.9),
                context_tokens: obj.context_tokens,
                context_percent: typeof obj.context_percent === 'number'
                  ? obj.context_percent : Math.round(obj.context_tokens * 1000 / cw) / 10,
                source: obj.context_source || 'usage',
              };
            }
            updateAiToolbar();
          }
        }
      }
    }
    if (!assistant.content && !assistant.error) assistant.error = '模型没有返回内容';
  } catch (e) {
    if (!(e && e.name === 'AbortError')) assistant.error = '请求失败：' + (e.message || e);
  } finally {
    if (st.controller === controller) st.controller = null;
    if (seq === st.seq) {
      delete assistant.streaming;
      delete assistant.status;
      if (st.renderTimer) { clearTimeout(st.renderTimer); st.renderTimer = null; }
      aiSetStreaming(false);
      renderAiMessages();
      scheduleAiSave();
    }
  }
}

/** 手动压缩上下文：把较早的对话整理成摘要（可填写摘要重点）。 */
async function compactAiHistory() {
  const item = state.current;
  if (!item) return;
  const st = state.ai;
  if (st.streaming) { toast('回答生成中，请稍候或先点「停止」'); return; }
  if (st.compacting) return;
  if (!st.messages.length) { toast('还没有可压缩的对话'); return; }
  let focus = '';
  try {
    focus = window.prompt('压缩上下文：把较早的对话整理成摘要。\n可填写希望摘要重点保留的内容（留空则自动总结）：', '');
  } catch (e) { return; }
  if (focus === null) return;
  if (!st.loaded) await loadAiHistory(item);
  if (!state.current || state.current.id !== item.id) return;
  const pid = item.id;
  st.compacting = true;
  renderAiMessages();
  try {
    const body = { history: aiCleanForSave(st.messages) };
    if (focus.trim()) body.focus = focus.trim().slice(0, 200);
    const res = await fetch(`/api/paper/${encodeURIComponent(pid)}/chat/compact`, {
      method: 'POST', headers: HDR_JSON, body: JSON.stringify(body),
    });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (j.error === 'nothing_to_compact') toast('对话还太短，暂时不需要压缩');
      else toast(j.message || `压缩失败（HTTP ${res.status}）`);
      return;
    }
    if (state.current && state.current.id === pid) {
      st.messages = Array.isArray(j.messages) ? j.messages : st.messages;
      if (j.context) st.context = j.context;
      st.lastUsage = aiLastUsage(st.messages);
      toast('已压缩上下文');
      await saveAiHistory();
    }
  } catch (e) {
    toast('压缩失败：' + (e.message || e));
  } finally {
    st.compacting = false;
    if (state.current && state.current.id === pid) renderAiMessages();
  }
}

function scheduleAiSave() {
  const st = state.ai;
  if (st.saveTimer) clearTimeout(st.saveTimer);
  st.dirty = true;
  st.saveTimer = setTimeout(() => {
    st.saveTimer = null;
    const item = state.current;
    if (item && st.dirty) putAiHistory(item.id, st, true);
  }, 150);
}

/** 中止当前流式回答；save=true 时保留已生成内容并保存历史（用户点「停止」）。 */
function abortAiStream(save = true) {
  const st = state.ai;
  const controller = st.controller;
  st.seq++;
  if (controller) { try { controller.abort(); } catch (e) { /* ignore */ } }
  st.controller = null;
  if (st.renderTimer) { clearTimeout(st.renderTimer); st.renderTimer = null; }
  for (const m of st.messages) { delete m.streaming; delete m.status; }
  aiSetStreaming(false);
  renderAiMessages();
  if (save) scheduleAiSave();
}

async function clearAiChat() {
  const item = state.current;
  if (!item || !state.ai.messages.length) return;
  if (!window.confirm('清空当前论文的对话记录？')) return;
  if (state.ai.streaming) abortAiStream(false);
  if (state.ai.saveTimer) { clearTimeout(state.ai.saveTimer); state.ai.saveTimer = null; }
  state.ai.messages = [];
  state.ai.notice = null;
  renderAiMessages();
  await putAiHistory(item.id, state.ai, false);
}

/** 离开当前论文的 AI 会话：中止流式并尽力保存已生成内容。 */
async function leaveAiForPaper(prevItem) {
  const st = state.ai;
  const wasStreaming = st.streaming;
  if (wasStreaming) abortAiStream(false);
  if (st.saveTimer) { clearTimeout(st.saveTimer); st.saveTimer = null; }
  for (const m of st.messages) { delete m.streaming; delete m.status; }
  if (prevItem && st.messages.length && (st.dirty || wasStreaming)) {
    await putAiHistory(prevItem.id, st, true);
  }
  state.ai = freshAiState();
  aiSetStreaming(false);
  renderAiMessages();
}

function resetAiForPaper() {
  const st = state.ai;
  if (st.controller) { try { st.controller.abort(); } catch (e) { /* ignore */ } }
  if (st.renderTimer) clearTimeout(st.renderTimer);
  if (st.saveTimer) clearTimeout(st.saveTimer);
  state.ai = freshAiState();
  aiSetStreaming(false);
  renderAiMessages();
}

/** 根据当前页签显示/隐藏笔记区与 AI 面板；切到 AI 时强制隐藏笔记区。 */
function applyNoteTabVisibility() {
  const panel = $('ai-panel');
  if (!panel) return;
  const ai = state.noteTab === 'ai' && !!state.current;
  panel.classList.toggle('hidden', !ai);
  const noteIds = ['note-view', 'note-edit', 'note-empty'];
  if (ai) {
    noteIds.forEach((id) => $(id).classList.add('hidden'));
    $('note-toc').classList.add('hidden');
    return;
  }
  if (!state.current) {
    noteIds.forEach((id) => $(id).classList.add('hidden'));
    return;
  }
  const note = state.note;
  if (!note.exists) {
    $('note-empty').classList.remove('hidden');
    $('note-view').classList.add('hidden');
    $('note-edit').classList.add('hidden');
  } else if (note.mode === 'edit') {
    $('note-edit').classList.remove('hidden');
    $('note-view').classList.add('hidden');
    $('note-empty').classList.add('hidden');
  } else {
    $('note-view').classList.remove('hidden');
    $('note-edit').classList.add('hidden');
    $('note-empty').classList.add('hidden');
  }
}

function setNoteTab(tab, opts = {}) {
  const t = tab === 'ai' ? 'ai' : 'notes';
  if (opts.expand !== false && document.body.classList.contains('notes-collapsed')) setNotesCollapsed(false);
  state.noteTab = t;
  localStorage.setItem('paperReader.noteTab', t);
  const pane = $('notes-pane');
  if (pane) pane.classList.toggle('ai-tab', t === 'ai');
  const tn = $('tab-notes');
  const ta = $('tab-ai');
  if (tn) { tn.classList.toggle('active', t === 'notes'); tn.setAttribute('aria-selected', t === 'notes' ? 'true' : 'false'); }
  if (ta) { ta.classList.toggle('active', t === 'ai'); ta.setAttribute('aria-selected', t === 'ai' ? 'true' : 'false'); }
  document.body.classList.toggle('ai-tab', t === 'ai');
  applyNoteTabVisibility();
  if (t === 'ai') {
    updateAiToolbar();
    if (state.current && !state.ai.loaded && !state.ai.loading) loadAiHistory(state.current);
    if (state.ai.pendingSelection && state.current) {
      const sel = state.ai.pendingSelection;
      state.ai.pendingSelection = null;
      const clean = sel.replace(/\s+/g, ' ').trim();
      sendAiQuestion('请解释这段内容在论文中的含义与作用：\n\n> ' + clean, { selectedText: sel });
    }
  } else if (state.current && state.note.exists && state.note.dirty) {
    saveNote();
  }
}

/* ============================== layout / resizers / theme ============================== */
function initResizers() {
  const drag = (handle, onMove, onEnd) => {
    handle.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      handle.classList.add('dragging');
      handle.setPointerCapture(e.pointerId);
      const startX = e.clientX;
      const move = (ev) => onMove(ev.clientX - startX);
      const up = (ev) => {
        handle.classList.remove('dragging');
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
        handle.removeEventListener('pointercancel', up);
        if (onEnd) onEnd(ev.clientX - startX);
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
      handle.addEventListener('pointercancel', up);
    });
  };
  drag($('sidebar-resizer'), (dx) => {
    const base = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-w'), 10) || 272;
    const w = Math.min(460, Math.max(180, base + dx));
    document.documentElement.style.setProperty('--sidebar-w', w + 'px');
    localStorage.setItem('paperReader.sidebarW', String(w));
  }, () => {});
  let notesStart = 0;
  const notesResizer = $('notes-resizer');
  notesResizer.addEventListener('pointerdown', () => {
    notesStart = $('notes-pane').getBoundingClientRect().width;
  });
  drag(notesResizer, (dx) => {
    const w = Math.min(window.innerWidth - 360, Math.max(300, notesStart - dx));
    document.documentElement.style.setProperty('--notes-w', w + 'px');
    localStorage.setItem('paperReader.notesW', String(w));
  }, () => {
    if (pdfState.zoomMode === 'fit') fitWidth();
  });
}

function setNotesCollapsed(collapsed) {
  document.body.classList.toggle('notes-collapsed', collapsed);
  localStorage.setItem('paperReader.notesCollapsed', collapsed ? '1' : '0');
  if (pdfState.zoomMode === 'fit') fitWidth();
}

function toggleNotesCollapsed(force) {
  const next = force === undefined ? !document.body.classList.contains('notes-collapsed') : !!force;
  setNotesCollapsed(next);
}

function applySavedLayout() {
  const sw = localStorage.getItem('paperReader.sidebarW');
  if (sw) document.documentElement.style.setProperty('--sidebar-w', sw + 'px');
  const nw = localStorage.getItem('paperReader.notesW');
  if (nw) document.documentElement.style.setProperty('--notes-w', nw + 'px');
  if (localStorage.getItem('paperReader.notesCollapsed') === '1') document.body.classList.add('notes-collapsed');
  const auto = localStorage.getItem('paperReader.autoTranslate');
  $('auto-translate').checked = auto === '1';
}

function applyTheme(theme) {
  const dark = theme === 'dark';
  if (dark) document.documentElement.dataset.theme = 'dark';
  else document.documentElement.removeAttribute('data-theme');
  $('hl-dark').disabled = !dark;
  $('hl-light').disabled = dark;
  localStorage.setItem('paperReader.theme', dark ? 'dark' : 'light');
}

function toggleTheme() {
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
}

/* ============================== config / settings / wizard / binding ============================== */
async function loadConfig() {
  try {
    const res = await fetch('/api/config');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.configInfo = data;
    state.config = data.config || null;
    state.setupRequired = !!data.setup_required;
    return data;
  } catch (e) {
    console.warn('[config] load failed', e);
    state.configInfo = null;
    state.config = null;
    state.setupRequired = false;
    return null;
  }
}

function setFormMsg(id, text, isErr = false) {
  const el = $(id);
  if (!el) return;
  el.textContent = text || '';
  el.className = 'form-msg' + (text ? (isErr ? ' err' : ' ok') : '');
}

function canBindNote(item) {
  return !!item && item.source === 'folder';
}

function cloneConfigForEdit() {
  const info = state.configInfo || {};
  const cfg = state.config ? JSON.parse(JSON.stringify(state.config)) : {};
  const eff = info.effective_llm || {};
  const roots = (Array.isArray(cfg.roots) ? cfg.roots : []).map((r) => ({
    id: r.id || '', type: r.type || 'folder', name: r.name || '', path: r.path || '', enabled: r.enabled !== false,
    group_by: r.group_by || (r.type === 'archive' ? 'category' : 'folder'),
    recursive: r.recursive !== false,
    notes_dir: r.notes_dir || '',
    note_mode: r.note_mode || (r.id === 'loose' ? 'sidecar' : 'mirror'),
    state_dir: r.state_dir || '',
  }));
  return {
    port: cfg.port ?? 8787,
    roots,
    note_template: cfg.note_template ?? '# {title} 阅读笔记\n\n',
    import_max_mb: cfg.import?.max_mb ?? 200,
    import_arxiv: cfg.import?.arxiv_enabled !== false,
    import_default_root: cfg.import?.default_root_id || '',
    import_oa_lookup: cfg.import?.oa_lookup !== false,
    import_contact_email: cfg.import?.contact_email || '',
    notion_enabled: !!cfg.notion?.enabled,
    notion_script: cfg.notion?.publish_script || '',
    llm_base_url: cfg.llm?.base_url ?? eff.base_url ?? '',
    llm_model: cfg.llm?.model ?? eff.model ?? '',
    llm_effort: cfg.llm?.reasoning_effort ?? eff.reasoning_effort ?? '',
    llm_had_config: !!cfg.llm,
    llm_eff_base_url: eff.base_url ?? '',
    llm_eff_model: eff.model ?? '',
    llm_eff_effort: eff.reasoning_effort ?? '',
    llm_key_input: '',
    llm_clear_key: false,
    ai_context_window: cfg.ai?.context_window ?? 262144,
    ai_auto_ratio: cfg.ai?.auto_compact_ratio ?? 0.9,
    ai_send_figures: cfg.ai?.send_figures !== false,
  };
}

function renderRootCard(r, i) {
  const isArchive = r.type === 'archive';
  const folderFields = isArchive ? '' : `
      <label class="set-mini"><span>笔记模式</span><select class="input" data-rf="note_mode">
        <option value="mirror" ${r.note_mode === 'mirror' ? 'selected' : ''}>笔记目录镜像（推荐）</option>
        <option value="sidecar" ${r.note_mode === 'sidecar' ? 'selected' : ''}>与 PDF 同目录（sidecar）</option>
      </select></label>
      <label class="set-mini" data-notes-dir-row ${r.note_mode === 'mirror' ? '' : 'style="display:none"'}><span>笔记目录</span><input class="input" data-rf="notes_dir" type="text" value="${escapeHtml(r.notes_dir)}" spellcheck="false"></label>
      <label class="set-row inline"><input type="checkbox" data-rf="recursive" ${r.recursive ? 'checked' : ''}><span>递归扫描子文件夹</span></label>
      <label class="set-mini"><span>分组方式</span><select class="input" data-rf="group_by">
        <option value="folder" ${r.group_by === 'folder' ? 'selected' : ''}>按文件夹</option>
        <option value="flat" ${r.group_by === 'flat' ? 'selected' : ''}>平铺</option>
      </select></label>`;
  return `<div class="set-root-card" data-idx="${i}">
    <div class="set-root-head">
      <input type="checkbox" data-rf="enabled" ${r.enabled ? 'checked' : ''} title="启用">
      <input class="input sm" data-rf="name" type="text" value="${escapeHtml(r.name)}" placeholder="名称">
      <span class="badge">${isArchive ? '归档型' : '通用型'}</span>
      <span class="spacer"></span>
      <button type="button" class="text-btn ghost danger" data-action="remove-root" data-idx="${i}">移除</button>
    </div>
    <div class="set-root-grid">
      <label class="set-mini"><span>路径</span><input class="input" data-rf="path" type="text" value="${escapeHtml(r.path)}" spellcheck="false"></label>
      ${folderFields}
      <label class="set-mini"><span>状态目录（可选）</span><input class="input" data-rf="state_dir" type="text" value="${escapeHtml(r.state_dir || '')}" placeholder="默认 <根>/.paper-reader" spellcheck="false"></label>
      <button type="button" class="text-btn" data-action="validate-root" data-idx="${i}">校验路径</button>
    </div>
    <div class="form-msg" data-root-msg="${i}"></div>
  </div>`;
}

function renderSettings() {
  const d = state.settings.draft;
  if (!d) return;
  const info = state.configInfo || {};
  const sourceLabel = { env: '环境变量', 'llm.env': 'llm.env', 'kimi.env': 'kimi.env' }[info.llm_key_source] || '';
  const keyStatus = info.llm_key_configured ? `已配置（来源：${sourceLabel}）` : '未配置';
  const rootCards = d.roots.map((r, i) => renderRootCard(r, i)).join('');
  const importRootOpts = d.roots.filter((r) => r.type === 'folder' && r.id)
    .map((r) => `<option value="${escapeHtml(r.id)}" ${d.import_default_root === r.id ? 'selected' : ''}>${escapeHtml(r.name || r.id)}</option>`)
    .join('');
  const presetOpts = Object.entries(LLM_PRESETS).map(([key, p]) =>
    `<option value="${key}" ${d.llm_base_url === p.base_url && d.llm_model === p.model ? 'selected' : ''}>${escapeHtml(p.label)}</option>`).join('');
  const html = `
    <div class="set-group-title">基础</div>
    <section class="set-section" data-section="roots">
      <h3>文献库根</h3>
      <div id="settings-roots">${rootCards || '<div class="form-hint">还没有文件夹根。点击下方按钮添加。</div>'}</div>
      <div class="set-add-row">
        <button type="button" class="text-btn" data-action="add-root" data-type="folder">＋ 添加文件夹（通用型）</button>
        <button type="button" class="text-btn" data-action="add-root" data-type="archive">＋ 添加归档型目录</button>
      </div>
    </section>
    <section class="set-section" data-section="note">
      <h3>笔记</h3>
      <div class="set-row col"><span class="set-label">新建笔记模板</span>
        <textarea id="set-note-template" class="input" rows="2" spellcheck="false">${escapeHtml(d.note_template)}</textarea>
        <span class="form-hint">支持占位符 {title}（论文标题）；留空表示新建空文件。不强制 front-matter，不会改写已有笔记。</span>
      </div>
    </section>
    <section class="set-section" data-section="import">
      <h3>导入</h3>
      <div class="set-row"><span class="set-label">单文件大小上限（MB）</span><input id="set-max-mb" class="input sm" type="number" min="1" max="2048" value="${escapeHtml(String(d.import_max_mb))}"></div>
      <label class="set-row"><span class="set-label">启用从 arXiv 导入</span><input id="set-arxiv" type="checkbox" ${d.import_arxiv ? 'checked' : ''}></label>
      <label class="set-row"><span class="set-label">论文页无 PDF 时查询开放获取版本</span><input id="set-oa-lookup" type="checkbox" ${d.import_oa_lookup ? 'checked' : ''}></label>
      <div class="set-row"><span class="set-label">联系邮箱（可选）</span><input id="set-contact-email" class="input" type="email" value="${escapeHtml(d.import_contact_email || '')}" placeholder="例如 you@example.com（用于 Unpaywall 查询）" spellcheck="false"></div>
      <div class="set-row"><span class="set-label">默认导入目录</span><select id="set-default-import" class="input">
        <option value="">自动（第一个通用型文件夹根）</option>${importRootOpts}
      </select></div>
      <span class="form-hint">拖拽导入和未指定目录的导入会保存到该根的 inbox 文件夹（平铺根则保存到根目录顶层）。开放获取查询会按 DOI 依次查询 arXiv、OpenAlex，填写邮箱后还会查询 Unpaywall；不会绕过任何付费墙。</span>
    </section>
    <div class="set-group-title">可选增强</div>
    <section class="set-section" data-section="llm">
      <h3>模型（OpenAI 兼容接口）</h3>
      <div class="set-row"><span class="set-label">快速填充</span><select id="set-llm-preset" class="input">
        <option value="">选择预设（可选）…</option>${presetOpts}
      </select></div>
      <div class="set-row"><span class="set-label">Base URL</span><input id="set-llm-base" class="input" type="text" value="${escapeHtml(d.llm_base_url)}" spellcheck="false"></div>
      <div class="set-row"><span class="set-label">模型名</span><input id="set-llm-model" class="input" type="text" value="${escapeHtml(d.llm_model)}" spellcheck="false"></div>
      <div class="set-row"><span class="set-label">reasoning_effort</span><input id="set-llm-effort" class="input sm" type="text" value="${escapeHtml(d.llm_effort)}" placeholder="留空 = 不发送" spellcheck="false"></div>
      <div class="set-row"><span class="set-label">API Key</span><input id="set-llm-key" class="input" type="password" value="" placeholder="${info.llm_key_configured ? '已配置（留空表示不改）' : '未配置'}" autocomplete="new-password">
        <button type="button" class="text-btn ghost" data-action="clear-key">清除 Key</button></div>
      <div class="set-sub-row">
        <span class="form-hint">当前状态：${escapeHtml(keyStatus)}${d.llm_clear_key ? '（保存后将清除已保存的 Key）' : ''}</span>
        <button type="button" class="text-btn" data-action="test-llm">测试连接</button>
        <span id="settings-llm-test" class="form-msg"></span>
      </div>
      <span class="form-hint">Key 只保存在本机配置目录的 llm.env（权限 0600），不会写入 config.json，也不会回传到页面。划词翻译与 AI 问答共用这里的配置。</span>
    </section>
    <section class="set-section" data-section="ai">
      <h3>AI 上下文</h3>
      <div class="set-row"><span class="set-label">上下文窗口（tokens）</span><input id="set-ai-window" class="input sm" type="number" min="8192" max="2000000" step="1024" value="${escapeHtml(String(d.ai_context_window))}"></div>
      <div class="set-row"><span class="set-label">自动压缩阈值（%）</span><input id="set-ai-ratio" class="input sm" type="number" min="50" max="98" step="1" value="${escapeHtml(String(Math.round(d.ai_auto_ratio * 100)))}"></div>
      <label class="set-row"><span class="set-label">随全文附带图表页图像</span><input id="set-ai-figures" type="checkbox" ${d.ai_send_figures ? 'checked' : ''}></label>
      <span class="form-hint">上下文窗口应与所用模型的总上下文长度一致（256K 填 262144）。对话用量接近阈值时会自动把较早的内容整理成摘要，原始消息仍保留可回看。关闭图表页图像可显著减少 tokens 消耗。</span>
    </section>
    <section class="set-section" data-section="notion">
      <h3>Notion 同步（可选）</h3>
      <label class="set-row"><span class="set-label">启用 Notion 同步</span><input id="set-notion-enabled" type="checkbox" ${d.notion_enabled ? 'checked' : ''}></label>
      <div class="set-row"><span class="set-label">发布脚本路径</span><input id="set-notion-script" class="input" type="text" value="${escapeHtml(d.notion_script)}" placeholder="例如 ~/bin/notion_publish.py" spellcheck="false"></div>
      <span class="form-hint">仅归档型根且笔记带有 Notion 页面信息的论文会显示「同步到 Notion」按钮。</span>
    </section>
    <div class="set-group-title">高级</div>
    <section class="set-section" data-section="advanced">
      <h3>高级</h3>
      <div class="set-row"><span class="set-label">端口（重启生效）</span><input id="set-port" class="input sm" type="number" min="1" max="65535" value="${escapeHtml(String(d.port))}"></div>
      <div class="set-row"><span class="set-label">配置文件位置</span><span class="set-readonly">${escapeHtml(info.config_dir || '')}</span></div>
      <div class="set-row"><span class="set-label">新手引导</span><button type="button" class="text-btn" data-action="replay-onboarding">重播新手引导</button></div>
    </section>
  `;
  $('settings-body').innerHTML = html;
}

function collectSettingsDraft() {
  const body = $('settings-body');
  const d = state.settings.draft;
  if (!d || !body) return d;
  const cards = [...body.querySelectorAll('.set-root-card')];
  const roots = cards.map((card) => {
    const prev = d.roots[Number(card.dataset.idx)] || {};
    const get = (name) => card.querySelector(`[data-rf="${name}"]`);
    return {
      id: prev.id || '',
      type: prev.type === 'archive' ? 'archive' : 'folder',
      enabled: get('enabled') ? get('enabled').checked : true,
      name: get('name') ? get('name').value.trim() : '',
      path: get('path') ? get('path').value.trim() : '',
      group_by: get('group_by') ? get('group_by').value : 'category',
      recursive: get('recursive') ? get('recursive').checked : true,
      notes_dir: get('notes_dir') ? get('notes_dir').value.trim() : '',
      note_mode: get('note_mode') ? get('note_mode').value : '',
      state_dir: get('state_dir') ? get('state_dir').value.trim() : '',
    };
  });
  const val = (id) => { const el = $(id); return el ? el.value : ''; };
  const chk = (id, fallback) => { const el = $(id); return el ? el.checked : fallback; };
  return {
    ...d,
    roots,
    port: Number(val('set-port')) || d.port,
    note_template: val('set-note-template'),
    import_max_mb: Number(val('set-max-mb')) || d.import_max_mb,
    import_arxiv: chk('set-arxiv', d.import_arxiv),
    import_oa_lookup: chk('set-oa-lookup', d.import_oa_lookup),
    import_contact_email: val('set-contact-email').trim(),
    import_default_root: val('set-default-import'),
    notion_enabled: chk('set-notion-enabled', d.notion_enabled),
    notion_script: val('set-notion-script').trim(),
    llm_base_url: val('set-llm-base').trim(),
    llm_model: val('set-llm-model').trim(),
    llm_effort: val('set-llm-effort').trim(),
    llm_key_input: val('set-llm-key').trim(),
    ai_context_window: Number(val('set-ai-window')) || d.ai_context_window,
    ai_auto_ratio: (Number(val('set-ai-ratio')) || Math.round((d.ai_auto_ratio || 0.9) * 100)) / 100,
    ai_send_figures: chk('set-ai-figures', d.ai_send_figures),
  };
}

function draftToConfig(d) {
  const roots = d.roots.map((r) => ({
    id: r.id || '', type: r.type === 'archive' ? 'archive' : 'folder', name: r.name || '',
    path: r.path, enabled: !!r.enabled,
    group_by: r.type === 'archive' ? 'category' : (r.group_by || 'folder'),
    recursive: r.type === 'archive' ? true : !!r.recursive,
    notes_dir: r.type === 'archive' ? null : (r.notes_dir || null),
    note_mode: r.type === 'archive' ? null : (r.note_mode || 'mirror'),
    state_dir: r.state_dir || null,
  }));
  const folderIds = new Set(roots.filter((r) => r.type === 'folder' && r.id).map((r) => r.id));
  const defImportRoot = d.import_default_root && folderIds.has(d.import_default_root) ? d.import_default_root : null;
  const clamp = (v, lo, hi, fallback) => {
    const n = Number(v);
    return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback;
  };
  const aiWindow = Math.round(clamp(d.ai_context_window, 8192, 2000000, 262144));
  const aiRatio = Math.round(clamp(d.ai_auto_ratio, 0.5, 0.98, 0.9) * 100) / 100;
  const cfg = {
    version: 1,
    port: Number(d.port) || 8787,
    roots,
    note_template: d.note_template,
    import: { max_mb: Number(d.import_max_mb) || 200, arxiv_enabled: !!d.import_arxiv, default_root_id: defImportRoot,
              oa_lookup: d.import_oa_lookup !== false, contact_email: d.import_contact_email || null },
    notion: { enabled: !!d.notion_enabled, publish_script: d.notion_script || null },
    ai: { context_window: aiWindow, auto_compact_ratio: aiRatio, send_figures: d.ai_send_figures !== false },
  };
  const cur = state.config || {};
  if (d.llm_had_config) cfg.llm = { base_url: d.llm_base_url, model: d.llm_model, reasoning_effort: d.llm_effort };
  if (typeof cur.legacy_seeded === 'boolean') cfg.legacy_seeded = cur.legacy_seeded;
  if (typeof cur.onboarding_done === 'boolean') cfg.onboarding_done = cur.onboarding_done;
  return cfg;
}

function llmFieldsEdited(d) {
  if (d.llm_had_config) return false;
  return d.llm_base_url !== d.llm_eff_base_url || d.llm_model !== d.llm_eff_model || d.llm_effort !== d.llm_eff_effort;
}

async function openSettings(section) {
  await loadConfig();
  state.settings.draft = cloneConfigForEdit();
  state.settings.open = true;
  setFormMsg('settings-msg', '');
  renderSettings();
  $('settings-modal').classList.remove('hidden');
  if (section) {
    const el = $('settings-body').querySelector(`[data-section="${section}"]`);
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'start' });
  }
}

function closeSettings() {
  $('settings-modal').classList.add('hidden');
  state.settings.open = false;
  state.settings.draft = null;
}

async function saveSettings() {
  const modal = $('settings-modal');
  if (modal.classList.contains('hidden')) return;
  const d = collectSettingsDraft();
  state.settings.draft = d;
  setFormMsg('settings-msg', '');
  let res;
  try {
    res = await fetch('/api/config', { method: 'PUT', headers: HDR_JSON, body: JSON.stringify(draftToConfig(d)) });
  } catch (e) { setFormMsg('settings-msg', '保存失败：' + e.message, true); return; }
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    setFormMsg('settings-msg', j.message || `保存失败（HTTP ${res.status}）`, true);
    return;
  }
  const needLlm = !!(d.llm_key_input || d.llm_clear_key || llmFieldsEdited(d));
  if (needLlm) {
    const body = {};
    if (llmFieldsEdited(d)) {
      body.base_url = d.llm_base_url; body.model = d.llm_model; body.reasoning_effort = d.llm_effort;
    }
    if (d.llm_key_input) body.api_key = d.llm_key_input;
    if (d.llm_clear_key) body.clear_key = true;
    try {
      const r2 = await fetch('/api/config/llm', { method: 'PUT', headers: HDR_JSON, body: JSON.stringify(body) });
      if (!r2.ok) {
        const j = await r2.json().catch(() => ({}));
        setFormMsg('settings-msg', j.message || `保存模型配置失败（HTTP ${r2.status}）`, true);
        return;
      }
    } catch (e) { setFormMsg('settings-msg', '保存模型配置失败：' + e.message, true); return; }
  }
  await afterConfigChange({ closeSettings: true });
}

async function afterConfigChange(opts = {}) {
  const hadCurrent = !!state.current;
  await loadConfig();
  await loadLibrary();
  await loadHealth();
  if (state.setupRequired) return;
  if (hadCurrent) {
    const fresh = state.byId.get(state.current.id);
    if (fresh) { state.current = fresh; updateNoteToolbar(); }
    else clearCurrentView();
  } else if (state.library.length) {
    openInitialPaper();
  } else {
    showEmptyLibrary();
  }
  if (opts.closeSettings) closeSettings();
  toast('设置已保存');
}

async function testLlmConnection() {
  const d = collectSettingsDraft();
  const out = $('settings-llm-test');
  if (out) { out.textContent = '测试中…'; out.className = 'form-msg'; }
  const body = { base_url: d.llm_base_url, model: d.llm_model };
  if (d.llm_key_input) body.api_key = d.llm_key_input;
  try {
    const r = await fetch('/api/config/test-llm', { method: 'POST', headers: HDR_JSON, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (out) {
      out.textContent = j.ok ? `连接成功（${j.latency_ms ?? '?'} ms）` : (j.message || '连接失败');
      out.className = 'form-msg ' + (j.ok ? 'ok' : 'err');
    }
  } catch (e) {
    if (out) { out.textContent = '连接失败：' + e.message; out.className = 'form-msg err'; }
  }
}

async function validatePathFor(input, msgEl, kind, extraInput) {
  const path = (input && input.value || '').trim();
  if (msgEl) { msgEl.textContent = '校验中…'; msgEl.className = 'form-msg'; }
  try {
    const r = await fetch('/api/config/validate-path', { method: 'POST', headers: HDR_JSON, body: JSON.stringify({ path, kind }) });
    const j = await r.json();
    let text = j.message || (j.ok ? '可用' : '不可用');
    let ok = !!j.ok;
    if (extraInput && extraInput.value.trim()) {
      const r2 = await fetch('/api/config/validate-path', { method: 'POST', headers: HDR_JSON, body: JSON.stringify({ path: extraInput.value.trim(), kind }) });
      const j2 = await r2.json();
      text += `；笔记目录：${j2.message || ''}`;
      ok = ok && !!j2.ok;
    }
    if (msgEl) { msgEl.textContent = text; msgEl.className = 'form-msg ' + (ok ? 'ok' : 'err'); }
  } catch (e) {
    if (msgEl) { msgEl.textContent = '校验失败：' + e.message; msgEl.className = 'form-msg err'; }
  }
}

async function rescanLibrary(showToast = true) {
  try {
    const res = await fetch('/api/rescan', { method: 'POST', headers: HDR_WRITE });
    const j = await res.json().catch(() => ({}));
    await loadLibrary();
    if (state.current) {
      const fresh = state.byId.get(state.current.id);
      if (fresh) state.current = fresh; else toast('当前论文已不在库中');
    }
    if (showToast) {
      const c = j.counts || {};
      toast(`已扫描：共 ${c.total ?? state.library.length} 篇`);
    }
  } catch (e) { toast('重新扫描失败：' + e.message); }
}

let lastFocusScan = 0;
async function lightRescanOnFocus() {
  if (!state.config || state.setupRequired) return;
  if (Date.now() - lastFocusScan < 3000) return;
  if (Date.now() - state.lastLibraryLoad < 3000) return;
  lastFocusScan = Date.now();
  await loadLibrary();
  if (state.current) {
    const fresh = state.byId.get(state.current.id);
    if (fresh) state.current = fresh; else toast('当前论文已不在库中');
  }
}

/* ---------- note binding ---------- */
function openBindNoteModal() {
  const item = state.current;
  if (!item || !canBindNote(item)) return;
  state.binding = { open: true, itemId: item.id, dir: '' };
  $('nb-path').value = '';
  setFormMsg('nb-msg', '');
  $('note-binding-modal').classList.remove('hidden');
  browseNoteDir('~').catch((e) => setFormMsg('nb-msg', '无法浏览：' + e.message, true));
}

function closeBindNoteModal() {
  $('note-binding-modal').classList.add('hidden');
  state.binding.open = false;
}

function joinFsPath(dir, name) {
  if (!dir) return name;
  return dir.endsWith('/') ? dir + name : dir + '/' + name;
}

async function browseNoteDir(path) {
  let url = '/api/fs/browse?kind=md';
  if (path) url += '&path=' + encodeURIComponent(path);
  const res = await fetch(url);
  const j = await res.json().catch(() => ({}));
  if (!res.ok) { setFormMsg('nb-msg', j.message || `无法浏览（HTTP ${res.status}）`, true); return; }
  setFormMsg('nb-msg', '');
  state.binding.dir = j.path;
  $('nb-path').value = j.path;
  const list = $('nb-list');
  list.innerHTML = '';
  const addItem = (label, isDir, onClick) => {
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'nb-item' + (isDir ? ' dir' : '');
    row.textContent = (isDir ? '📁 ' : '📄 ') + label;
    row.addEventListener('click', onClick);
    list.appendChild(row);
  };
  if (j.parent) addItem('..', true, () => browseNoteDir(joinFsPath(j.path, '..')).catch(() => {}));
  for (const d of j.dirs || []) addItem(d, true, () => browseNoteDir(joinFsPath(j.path, d)).catch(() => {}));
  for (const f of j.files || []) addItem(f, false, () => { $('nb-path').value = joinFsPath(j.path, f); });
  if (!j.dirs.length && !j.files.length && !j.parent) {
    const empty = document.createElement('div');
    empty.className = 'form-hint';
    empty.textContent = '这个目录下没有子目录或 .md 文件';
    list.appendChild(empty);
  }
}

async function saveNoteBinding() {
  const item = state.current;
  if (!item) return;
  const path = $('nb-path').value.trim();
  setFormMsg('nb-msg', '');
  try {
    const res = await fetch(`/api/paper/${encodeURIComponent(item.id)}/note-binding`, {
      method: 'PUT', headers: HDR_JSON, body: JSON.stringify({ path: path || null }),
    });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) { setFormMsg('nb-msg', j.message || `关联失败（HTTP ${res.status}）`, true); return; }
    closeBindNoteModal();
    await loadLibrary();
    const fresh = state.byId.get(item.id);
    if (fresh) state.current = fresh;
    if (state.current) await loadNote(state.current, ++state.openSeq);
    toast(path ? '已关联笔记' : '已解除关联');
  } catch (e) { setFormMsg('nb-msg', '关联失败：' + e.message, true); }
}

/* ---------- first-run wizard ---------- */
function openWizard() {
  state.wizard = {
    open: true, step: 0,
    draft: { pdf: '~/PaperReader/papers', notes: '~/PaperReader/notes', sidecar: false },
  };
  $('wizard-modal').classList.remove('hidden');
  setFormMsg('wizard-msg', '');
  renderWizard();
}

function closeWizard() {
  $('wizard-modal').classList.add('hidden');
  state.wizard.open = false;
}

function renderWizard() {
  const w = state.wizard;
  const step = w.step;
  const d = w.draft;
  const body = $('wizard-body');
  const titles = ['第 1 步 · PDF 目录', '第 2 步 · 笔记目录'];
  $('wizard-title').textContent = titles[step] || '';
  $('wizard-back').classList.toggle('hidden', step === 0);
  $('wizard-next').textContent = step === 1 ? '完成' : '下一步';
  $('wizard-skip').textContent = '跳过配置';
  if (step === 0) {
    body.innerHTML = `<div class="wiz-field">
      <label class="set-label">PDF 文件夹</label>
      <div class="form-row"><input id="wiz-pdf" class="input" type="text" value="${escapeHtml(d.pdf)}" spellcheck="false"><button type="button" class="text-btn" data-wiz="validate" data-target="wiz-pdf" data-msg="wiz-pdf-msg">校验</button></div>
      <div class="form-msg" id="wiz-pdf-msg"></div>
      <div class="form-hint">会递归扫描该文件夹及其子文件夹中的 PDF 文件。目录不存在时，保存配置时会自动创建。</div>
    </div>`;
  } else {
    body.innerHTML = `<div class="wiz-field">
      <label class="set-label">笔记目录</label>
      <div class="form-row"><input id="wiz-notes" class="input" type="text" value="${escapeHtml(d.notes)}" spellcheck="false" ${d.sidecar ? 'disabled' : ''}><button type="button" class="text-btn" data-wiz="validate" data-target="wiz-notes" data-msg="wiz-notes-msg" ${d.sidecar ? 'disabled' : ''}>校验</button></div>
      <div class="form-msg" id="wiz-notes-msg"></div>
      <div class="form-hint">每篇 PDF 的笔记按相对路径镜像存放，例如 papers/cv/foo.pdf → notes/cv/foo.md；适合指向 Obsidian vault 的一个子目录。</div>
      <label class="set-row inline"><input id="wiz-sidecar" type="checkbox" ${d.sidecar ? 'checked' : ''}><span>改为与 PDF 同目录（sidecar）</span></label>
      <div class="form-hint">开启后，新笔记与截图资产直接保存在 PDF 旁边（&lt;同名&gt;.md）。</div>
    </div>`;
  }
}

function collectWizardStep() {
  const w = state.wizard;
  if (!w.open) return;
  const d = w.draft;
  if (w.step === 0) {
    const el = $('wiz-pdf'); if (el) d.pdf = el.value.trim();
  } else if (w.step === 1) {
    const el = $('wiz-notes'); if (el) d.notes = el.value.trim();
    const sc = $('wiz-sidecar'); if (sc) d.sidecar = sc.checked;
  }
}

function wizardNext() {
  const w = state.wizard;
  collectWizardStep();
  if (w.step === 0 && !w.draft.pdf) { setFormMsg('wizard-msg', '请填写 PDF 文件夹', true); return; }
  if (w.step === 1 && !w.draft.sidecar && !w.draft.notes) { setFormMsg('wizard-msg', '请填写笔记目录，或改为与 PDF 同目录', true); return; }
  if (w.step >= 1) { wizardFinish(); return; }
  w.step++;
  setFormMsg('wizard-msg', '');
  renderWizard();
}

function wizardBack() {
  collectWizardStep();
  const w = state.wizard;
  if (w.step > 0) { w.step--; setFormMsg('wizard-msg', ''); renderWizard(); }
}

async function wizardFinish() {
  const w = state.wizard;
  collectWizardStep();
  const d = w.draft;
  const root = {
    id: '', type: 'folder', name: 'Papers', path: d.pdf, enabled: true, group_by: 'folder', recursive: true,
    notes_dir: d.sidecar ? null : d.notes, note_mode: d.sidecar ? 'sidecar' : 'mirror', state_dir: null,
  };
  const cfg = {
    version: 1, port: 8787, roots: [root], note_template: '# {title} 阅读笔记\n\n',
    import: { max_mb: 200, arxiv_enabled: true }, notion: { enabled: false, publish_script: null }, onboarding_done: true,
  };
  setFormMsg('wizard-msg', '正在完成配置…');
  try {
    const r = await fetch('/api/config', { method: 'PUT', headers: HDR_JSON, body: JSON.stringify({ ...cfg, create_dirs: true }) });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      setFormMsg('wizard-msg', j.message || `保存失败（HTTP ${r.status}）`, true);
      return;
    }
  } catch (e) { setFormMsg('wizard-msg', '保存失败：' + e.message, true); return; }
  closeWizard();
  await loadConfig();
  await loadLibrary();
  await loadHealth();
  if (state.library.length) openInitialPaper(); else showEmptyLibrary();
  toast('配置已保存，模型 Key 可以稍后在 AI 页里配置');
}

async function wizardSkip() {
  if (state.setupRequired || !state.config) {
    try {
      await fetch('/api/config', { method: 'PUT', headers: HDR_JSON, body: JSON.stringify({ version: 1, roots: [], onboarding_done: true }) });
    } catch (e) { /* ignore */ }
  }
  closeWizard();
  await loadConfig();
  await loadLibrary();
  await loadHealth();
  showEmptyLibrary();
}

/* ============================== onboarding / checklist ============================== */
function openOnboarding() {
  const modal = $('onboarding-modal');
  if (!modal) return;
  setFormMsg('onboarding-msg', '');
  const obAuto = $('onboarding-auto-translate');
  if (obAuto) obAuto.checked = $('auto-translate').checked;
  modal.classList.remove('hidden');
}

function closeOnboarding() {
  const modal = $('onboarding-modal');
  if (modal) modal.classList.add('hidden');
  if (state.setupRequired) showEmptyLibrary();
}

async function onboardingPickFolder() {
  closeOnboarding();
  openWizard();
}

async function onboardingUseDemo() {
  const btn = $('onboarding-demo');
  if (btn && btn.disabled) return;
  setFormMsg('onboarding-msg', '正在准备示例论文…');
  if (btn) btn.disabled = true;
  try {
    const r = await fetch('/api/onboarding/demo', { method: 'POST', headers: HDR_WRITE });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      setFormMsg('onboarding-msg', j.message || `准备示例论文失败（HTTP ${r.status}）`, true);
      return;
    }
    closeOnboarding();
    await loadConfig();
    await loadLibrary();
    await loadHealth();
    const demo = state.library.find((x) => String(x.id).startsWith('fld__demo__')) || state.byId.get('demo');
    if (demo) openPaper(demo.id);
    else if (state.library.length) openInitialPaper();
    else showEmptyLibrary();
    toast('已添加示例论文，开始体验吧');
  } catch (e) {
    setFormMsg('onboarding-msg', '准备示例论文失败：' + e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderChecklist() {
  const box = $('onboarding-checklist');
  if (!box) return;
  const hidden = localStorage.getItem(CHECKLIST_HIDDEN_KEY) === '1';
  if (state.setupRequired || !state.config || hidden) {
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  const roots = Array.isArray(state.config.roots) ? state.config.roots : [];
  const hasOwnRoot = roots.some((r) => r && r.enabled !== false && r.id !== 'demo');
  const hasKey = llmConfigured();
  const asked = localStorage.getItem(CHECKLIST_ASKED_KEY) === '1';
  const items = [
    { key: 'root', done: hasOwnRoot, label: '添加文献库文件夹' },
    { key: 'key', done: hasKey, label: '配置模型 Key（可选）' },
    { key: 'ask', done: asked, label: '打开论文，在 AI 页问第一个问题' },
  ];
  const doneCount = items.filter((it) => it.done).length;
  box.classList.remove('hidden');
  box.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'checklist-head';
  const title = document.createElement('span');
  title.className = 'checklist-title';
  title.textContent = doneCount === items.length ? '新手清单 · 全部完成' : `新手清单 ${doneCount}/${items.length}`;
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'checklist-close';
  close.title = '收起清单';
  close.setAttribute('aria-label', '收起清单');
  close.textContent = '×';
  close.addEventListener('click', () => {
    localStorage.setItem(CHECKLIST_HIDDEN_KEY, '1');
    renderChecklist();
  });
  head.append(title, close);
  box.appendChild(head);
  for (const it of items) {
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'checklist-item' + (it.done ? ' done' : '');
    row.dataset.key = it.key;
    const mark = document.createElement('span');
    mark.className = 'checklist-mark';
    mark.textContent = it.done ? '✓' : '○';
    const label = document.createElement('span');
    label.className = 'checklist-label';
    label.textContent = it.label;
    row.append(mark, label);
    row.addEventListener('click', () => {
      if (it.done) return;
      if (it.key === 'root') openSettings('roots');
      else if (it.key === 'key') openSettings('llm');
      else {
        if (!state.current) { toast('先在左侧打开一篇论文'); return; }
        setNoteTab('ai');
        const input = $('ai-input');
        if (input) input.focus();
      }
    });
    box.appendChild(row);
  }
}

function markFirstAskDone() {
  if (localStorage.getItem(CHECKLIST_ASKED_KEY) === '1') return;
  localStorage.setItem(CHECKLIST_ASKED_KEY, '1');
  renderChecklist();
}

function renderPdfTip() {
  const tip = $('pdf-tip');
  if (!tip) return;
  if (localStorage.getItem(PDF_TIP_SEEN_KEY) === '1' || !pdfState.doc) {
    tip.classList.add('hidden');
    return;
  }
  tip.classList.remove('hidden');
}

function dismissPdfTip() {
  localStorage.setItem(PDF_TIP_SEEN_KEY, '1');
  const tip = $('pdf-tip');
  if (tip) tip.classList.add('hidden');
}

function replayOnboarding() {
  localStorage.removeItem(AI_SETUP_DISMISSED_KEY);
  localStorage.removeItem(CHECKLIST_HIDDEN_KEY);
  openOnboarding();
  renderChecklist();
  updateAiToolbar();
}


/* ============================== import PDF ============================== */
function importableRoots() {
  const roots = state.config && Array.isArray(state.config.roots) ? state.config.roots : [];
  return roots.filter((r) => r.type === 'folder' && r.enabled !== false);
}

/** 根的默认导入子目录：递归且按文件夹分组的根用 inbox，否则顶层。 */
function defaultImportDir(root) {
  if (!root) return '';
  return (root.recursive !== false && (root.group_by || 'folder') === 'folder') ? 'inbox' : '';
}

/** 默认导入目标（拖拽导入 / 未指定目标时）：import.default_root_id 优先，否则第一个通用型根。 */
function defaultImportTarget() {
  const roots = importableRoots();
  if (!roots.length) return null;
  const wanted = state.config && state.config.import && state.config.import.default_root_id;
  const root = roots.find((r) => r.id === wanted) || roots[0];
  return { root, dir: defaultImportDir(root) };
}

function importRootById(id) {
  return importableRoots().find((r) => r.id === id) || null;
}

function updateImportDirList() {
  const d = state.importDialog;
  const dl = $('imp-dir-list');
  if (!dl) return;
  const dirs = new Set();
  const root = importRootById(d.rootId);
  const defDir = defaultImportDir(root);
  if (defDir) dirs.add(defDir);
  for (const item of state.library) {
    if (item.root_id === d.rootId && item.dir_rel) dirs.add(item.dir_rel);
  }
  dl.innerHTML = '';
  for (const dir of [...dirs].sort((a, b) => a.localeCompare(b))) {
    const opt = document.createElement('option');
    opt.value = dir;
    dl.appendChild(opt);
  }
  const hint = $('imp-target-hint');
  if (hint) {
    if (!root) hint.textContent = '没有可用的通用型文件夹根：请先到「设置 → 文献库根」添加一个通用型文件夹。';
    else hint.textContent = `保存到：${root.path}${d.dir.trim() ? ' / ' + d.dir.trim().replace(/^\/+|\/+$/g, '') : ''}（不存在的子文件夹会自动创建）`;
  }
}

const LINK_IMPORT_HINT = 'arXiv 链接（含 /html/、ar5iv、arXiv DOI、Hugging Face papers）与 PDF 直链会保存为 PDF；会议 / 期刊论文页会尝试自动下载 PDF 或查找开放获取版本；需要登录或订阅的付费页面会提示手动下载后改用「本地 PDF」导入；普通网页（博客 / 技术报告）会保存为可离线阅读的网页快照。';

function setImportTab(tab) {
  const d = state.importDialog;
  d.tab = tab === 'link' ? 'link' : 'local';
  $('import-tab-local').classList.toggle('active', d.tab === 'local');
  $('import-tab-link').classList.toggle('active', d.tab === 'link');
  $('imp-pane-local').classList.toggle('hidden', d.tab !== 'local');
  $('imp-pane-link').classList.toggle('hidden', d.tab !== 'link');
  $('imp-link-go').disabled = d.busy || !d.rootId;
  const lh = $('imp-link-hint');
  if (lh) {
    const arxivOn = !state.config || !state.config.import || state.config.import.arxiv_enabled !== false;
    lh.textContent = (arxivOn ? '' : '已在设置中关闭 arXiv 链接导入（其余链接不受影响）。') + LINK_IMPORT_HINT;
  }
}

function renderImportResults() {
  const box = $('imp-results');
  if (!box) return;
  box.innerHTML = '';
  for (const row of state.importDialog.results) {
    const el = document.createElement('div');
    el.className = 'imp-row';
    const nm = document.createElement('span');
    nm.className = 'imp-name';
    nm.textContent = row.name;
    nm.title = row.name;
    const st = document.createElement('span');
    st.className = 'imp-status ' + row.status;
    st.textContent = row.text;
    el.append(nm, st);
    if (row.actions && row.actions.length) {
      const acts = document.createElement('span');
      acts.className = 'imp-actions';
      for (const a of row.actions) {
        if (a.href) {
          const link = document.createElement('a');
          link.className = 'imp-action';
          link.href = a.href;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = a.label;
          acts.appendChild(link);
        } else {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'imp-action';
          btn.textContent = a.label;
          btn.addEventListener('click', a.onClick);
          acts.appendChild(btn);
        }
      }
      el.appendChild(acts);
    }
    box.appendChild(el);
  }
}

function renderImportDialog() {
  const d = state.importDialog;
  const roots = importableRoots();
  const sel = $('imp-root');
  sel.innerHTML = '';
  for (const r of roots) {
    const opt = document.createElement('option');
    opt.value = r.id;
    opt.textContent = `${r.name || r.id}（${r.path}）`;
    sel.appendChild(opt);
  }
  if (!d.rootId || !roots.some((r) => r.id === d.rootId)) {
    const target = defaultImportTarget();
    d.rootId = target ? target.root.id : null;
    d.dir = target ? target.dir : '';
  }
  sel.value = d.rootId || '';
  sel.disabled = d.busy || !roots.length;
  $('imp-dir').value = d.dir;
  $('imp-dir').disabled = d.busy || !roots.length;
  $('imp-drop').style.opacity = roots.length && !d.busy ? '' : '0.55';
  updateImportDirList();
  setImportTab(d.tab);
  renderImportResults();
}

async function openImportDialog(tab = 'local') {
  if (!state.config) await loadConfig();
  state.importDialog = { open: true, tab, rootId: null, dir: '', busy: false, results: [] };
  setFormMsg('imp-msg', '');
  $('import-modal').classList.remove('hidden');
  renderImportDialog();
  if (tab === 'link') $('imp-link-input').focus();
}

function closeImportDialog() {
  if (state.importDialog.busy) { toast('正在导入，请稍候'); return; }
  $('import-modal').classList.add('hidden');
  state.importDialog.open = false;
  state.importDialog.results = [];
  $('imp-results').innerHTML = '';
  $('imp-files').value = '';
}

function setImportBusy(busy) {
  state.importDialog.busy = busy;
  $('imp-root').disabled = busy || !importableRoots().length;
  $('imp-dir').disabled = busy || !importableRoots().length;
  $('imp-link-go').disabled = busy || !state.importDialog.rootId;
}

async function uploadPdfFile(file, rootId, dir) {
  const params = new URLSearchParams({ root_id: rootId, name: file.name });
  if (dir !== null && dir !== undefined) params.set('dir', dir);
  const res = await fetch('/api/import/upload?' + params.toString(), {
    method: 'POST', headers: { 'X-Paper-Reader': '1', 'Content-Type': 'application/pdf' }, body: file,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(j.message || `导入失败（HTTP ${res.status}）`), { code: j.error, status: res.status });
  return j;
}

async function uploadPdfBatch(files, rootId, dir, onEach) {
  let okCount = 0, skipCount = 0;
  const errors = [];
  let lastItem = null;
  for (const file of files) {
    const row = onEach ? onEach(file) : null;
    try {
      const j = await uploadPdfFile(file, rootId, dir);
      if (j.created) {
        okCount++;
        if (row) { row.status = 'ok'; row.text = '已导入' + (j.path ? '：' + j.path : ''); }
      } else {
        skipCount++;
        if (row) { row.status = 'skip'; row.text = '已存在相同内容，已跳过'; }
      }
      if (j.item) lastItem = j.item;
    } catch (e) {
      errors.push(`${file.name}：${e.message || '导入失败'}`);
      if (row) { row.status = 'err'; row.text = e.message || '导入失败'; }
    }
    if (row) renderImportResults();
  }
  return { okCount, skipCount, errors, lastItem };
}

async function handleLocalImportFiles(fileList) {
  const d = state.importDialog;
  if (d.busy) { toast('正在导入，请稍候'); return; }
  const all = [...fileList];
  const files = all.filter((f) => /\.pdf$/i.test(f.name) || f.type === 'application/pdf');
  const ignored = all.length - files.length;
  if (!files.length) { setFormMsg('imp-msg', '请选择 PDF 文件', true); return; }
  if (!d.rootId) { setFormMsg('imp-msg', '请先在设置里添加一个通用型文件夹根', true); return; }
  setFormMsg('imp-msg', '');
  setImportBusy(true);
  const res = await uploadPdfBatch(files, d.rootId, d.dir, (file) => {
    const row = { name: file.name, status: 'busy', text: '上传中…' };
    d.results.unshift(row);
    renderImportResults();
    return row;
  });
  setImportBusy(false);
  const parts = [];
  if (res.okCount) parts.push(`成功 ${res.okCount} 篇`);
  if (res.skipCount) parts.push(`跳过 ${res.skipCount} 篇`);
  if (res.errors.length) parts.push(`失败 ${res.errors.length} 篇`);
  if (ignored) parts.push(`忽略 ${ignored} 个非 PDF 文件`);
  setFormMsg('imp-msg', parts.join('，') || '没有导入任何文件', res.errors.length > 0);
  await loadLibrary();
  if (res.lastItem && state.byId.has(res.lastItem.id)) await openPaper(res.lastItem.id);
}

async function importFromLink(input, rootId, dir) {
  const body = { input };
  if (rootId) body.root_id = rootId;
  if (dir !== null && dir !== undefined) body.dir = dir;
  const res = await fetch('/api/import/url', { method: 'POST', headers: HDR_JSON, body: JSON.stringify(body) });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(j.message || `导入失败（HTTP ${res.status}）`), { code: j.error, status: res.status });
  return j;
}

async function handleLinkImport() {
  const d = state.importDialog;
  if (d.busy) return;
  const input = $('imp-link-input').value.trim();
  if (!input) { setFormMsg('imp-msg', '请输入链接或 arXiv 编号', true); return; }
  if (!d.rootId) { setFormMsg('imp-msg', '请先在设置里添加一个通用型文件夹根', true); return; }
  setFormMsg('imp-msg', '');
  setImportBusy(true);
  const row = { name: input, status: 'busy', text: '解析链接…', actions: [] };
  d.results.unshift(row);
  renderImportResults();
  try {
    const j = await importFromLink(input, d.rootId, d.dir);
    if (j.existing) {
      row.status = 'skip';
      row.text = '已在库中';
      toast('这篇内容已在库中：' + (j.title || input));
    } else if (j.kind === 'web_report') {
      row.status = 'ok';
      row.text = '已保存为网页报告' + (j.path ? '：' + j.path : '');
      toast('已保存网页报告：' + (j.title || input));
    } else {
      row.status = 'ok';
      row.text = '已导入' + (j.path ? '：' + j.path : '');
      toast('已导入：' + (j.title || input));
    }
    if (j.title) row.name = j.title;
    $('imp-link-input').value = '';
    setImportBusy(false);
    renderImportResults();
    await loadLibrary();
    if (j.item && state.byId.has(j.item.id)) {
      await openPaper(j.item.id);
      setImportBusy(false);
      $('import-modal').classList.add('hidden');
      state.importDialog.open = false;
      state.importDialog.results = [];
      $('imp-results').innerHTML = '';
    }
  } catch (e) {
    row.status = 'err';
    row.text = e.message || '导入失败';
    if (e.code === 'paywalled' || e.code === 'pdf_unavailable') {
      const actions = [];
      if (/^https?:\/\//i.test(input)) actions.push({ label: '打开原链接', href: input });
      actions.push({ label: '改用本地 PDF', onClick: () => { setImportTab('local'); $('imp-files').click(); } });
      row.actions = actions;
    }
    setImportBusy(false);
    renderImportResults();
    setFormMsg('imp-msg', e.message || '导入失败', true);
  }
}

async function importDroppedFiles(files, rootId, dir) {
  const pdfs = files.filter((f) => /\.pdf$/i.test(f.name) || f.type === 'application/pdf');
  if (!pdfs.length) { toast('只能导入 PDF 文件'); return; }
  const res = await uploadPdfBatch(pdfs, rootId, dir);
  await loadLibrary();
  const parts = [];
  if (res.okCount) parts.push(`成功 ${res.okCount} 篇`);
  if (res.skipCount) parts.push(`跳过 ${res.skipCount} 篇`);
  if (res.errors.length) parts.push(`失败 ${res.errors.length} 篇（${res.errors[0]}${res.errors.length > 1 ? ' 等' : ''}）`);
  toast('导入完成：' + (parts.join('，') || '没有导入任何文件'), res.errors.length ? 5200 : 2800);
  if (res.lastItem && state.byId.has(res.lastItem.id)) await openPaper(res.lastItem.id);
}

function initDropImport() {
  let depth = 0;
  const hasFiles = (e) => {
    const dt = e.dataTransfer;
    return !!(dt && dt.types && [...dt.types].includes('Files'));
  };
  const otherModalOpen = () => ['settings-modal', 'wizard-modal', 'note-binding-modal']
    .some((id) => $(id) && !$(id).classList.contains('hidden'));
  const importModalOpen = () => $('import-modal') && !$('import-modal').classList.contains('hidden');
  const hideOverlay = () => { depth = 0; $('drop-overlay').classList.add('hidden'); };

  window.addEventListener('dragenter', (e) => {
    if (!hasFiles(e)) return;
    if (otherModalOpen() || importModalOpen()) return;
    e.preventDefault();
    depth++;
    const target = defaultImportTarget();
    const sub = $('drop-overlay-sub');
    if (sub) {
      sub.textContent = target
        ? '导入到：' + (target.root.name || target.root.id) + (target.dir ? ' / ' + target.dir : '')
        : '还没有通用型文件夹根，请先在设置里添加';
    }
    $('drop-overlay').classList.remove('hidden');
  });
  window.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
  });
  window.addEventListener('dragleave', (e) => {
    if (!hasFiles(e)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) $('drop-overlay').classList.add('hidden');
  });
  window.addEventListener('drop', async (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    hideOverlay();
    const files = [...(e.dataTransfer.files || [])];
    if (otherModalOpen()) return;
    if (importModalOpen()) { await handleLocalImportFiles(files); return; }
    const target = defaultImportTarget();
    if (!target) {
      toast('请先在设置里添加一个通用型文件夹根');
      openSettings('roots');
      return;
    }
    await importDroppedFiles(files, target.root.id, target.dir);
  });
}

/* ============================== events / init ============================== */
function bindEvents() {
  $('btn-sidebar').addEventListener('click', () => document.body.classList.toggle('sidebar-collapsed'));
  $('btn-collapse-notes').addEventListener('click', () => toggleNotesCollapsed(true));
  $('notes-rail').addEventListener('click', () => toggleNotesCollapsed(false));
  $('search').addEventListener('input', (e) => { state.filter = e.target.value; renderSidebar(); });
  $('theme-toggle').addEventListener('click', toggleTheme);
  $('btn-settings').addEventListener('click', () => openSettings());
  $('kimi-status').addEventListener('click', () => openSettings('llm'));
  $('settings-close').addEventListener('click', closeSettings);
  $('settings-cancel').addEventListener('click', closeSettings);
  $('settings-save').addEventListener('click', saveSettings);
  $('settings-rescan').addEventListener('click', async () => {
    const before = state.library.length;
    await rescanLibrary(false);
    toast(`已重新扫描：共 ${state.library.length} 篇${before !== state.library.length ? `（${state.library.length - before >= 0 ? '+' : ''}${state.library.length - before}）` : ''}`);
  });
  $('btn-rescan').addEventListener('click', () => rescanLibrary());
  $('btn-bind-note').addEventListener('click', openBindNoteModal);
  $('btn-import').addEventListener('click', () => openImportDialog('local'));
  $('import-close').addEventListener('click', closeImportDialog);
  $('imp-done').addEventListener('click', closeImportDialog);
  $('import-tab-local').addEventListener('click', () => setImportTab('local'));
  $('import-tab-link').addEventListener('click', () => { setImportTab('link'); $('imp-link-input').focus(); });
  $('imp-root').addEventListener('change', (e) => {
    const d = state.importDialog;
    d.rootId = e.target.value || null;
    d.dir = defaultImportDir(importRootById(d.rootId));
    $('imp-dir').value = d.dir;
    updateImportDirList();
    setImportTab(d.tab);
  });
  $('imp-dir').addEventListener('input', (e) => {
    state.importDialog.dir = e.target.value;
    updateImportDirList();
  });
  $('imp-drop').addEventListener('click', () => { if (!state.importDialog.busy && importableRoots().length) $('imp-files').click(); });
  $('imp-drop').addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && !state.importDialog.busy) { e.preventDefault(); $('imp-files').click(); }
  });
  $('imp-drop').addEventListener('dragenter', () => $('imp-drop').classList.add('dragover'));
  $('imp-drop').addEventListener('dragleave', () => $('imp-drop').classList.remove('dragover'));
  $('imp-drop').addEventListener('drop', () => $('imp-drop').classList.remove('dragover'));
  $('imp-files').addEventListener('change', (e) => {
    const files = [...e.target.files];
    e.target.value = '';
    if (files.length) handleLocalImportFiles(files);
  });
  $('imp-link-go').addEventListener('click', handleLinkImport);
  $('imp-link-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); handleLinkImport(); }
  });
  initDropImport();
  $('settings-body').addEventListener('change', (e) => {
    const t = e.target;
    if (t && t.matches && t.matches('[data-rf="note_mode"]')) {
      const card = t.closest('.set-root-card');
      const row = card && card.querySelector('[data-notes-dir-row]');
      if (row) row.style.display = t.value === 'mirror' ? '' : 'none';
    }
    if (t && t.id === 'set-llm-preset') {
      const p = LLM_PRESETS[t.value];
      if (p) {
        const set = (id, v) => { const el = $(id); if (el) el.value = v; };
        set('set-llm-base', p.base_url);
        set('set-llm-model', p.model);
        set('set-llm-effort', p.effort);
        state.settings.draft = collectSettingsDraft();
      }
    }
  });
  $('settings-body').addEventListener('click', async (e) => {
    const btn = e.target.closest ? e.target.closest('button[data-action]') : null;
    if (!btn) return;
    const action = btn.dataset.action;
    if (action === 'add-root') {
      const draft = collectSettingsDraft();
      const type = btn.dataset.type === 'archive' ? 'archive' : 'folder';
      draft.roots.push({
        id: '', type, name: type === 'archive' ? '归档目录' : '新文件夹', path: '', enabled: true,
        group_by: type === 'archive' ? 'category' : 'folder', recursive: true, notes_dir: '', note_mode: 'mirror', state_dir: '',
      });
      state.settings.draft = draft;
      renderSettings();
    } else if (action === 'remove-root') {
      const idx = Number(btn.dataset.idx);
      if (!window.confirm('从设置中移除这个根？不会删除磁盘上的文件。')) return;
      const draft = collectSettingsDraft();
      draft.roots.splice(idx, 1);
      state.settings.draft = draft;
      renderSettings();
    } else if (action === 'validate-root') {
      const card = btn.closest('.set-root-card');
      const pathInput = card.querySelector('[data-rf="path"]');
      const notesInput = card.querySelector('[data-rf="notes_dir"]');
      const msg = card.querySelector('[data-root-msg]');
      await validatePathFor(pathInput, msg, 'dir', notesInput);
    } else if (action === 'clear-key') {
      const draft = collectSettingsDraft();
      draft.llm_clear_key = true;
      draft.llm_key_input = '';
      state.settings.draft = draft;
      renderSettings();
    } else if (action === 'test-llm') {
      testLlmConnection();
    } else if (action === 'replay-onboarding') {
      closeSettings();
      replayOnboarding();
    }
  });
  $('nb-close').addEventListener('click', closeBindNoteModal);
  $('nb-cancel').addEventListener('click', closeBindNoteModal);
  $('nb-open').addEventListener('click', () => browseNoteDir($('nb-path').value.trim()).catch(() => {}));
  $('nb-save').addEventListener('click', saveNoteBinding);
  $('nb-path').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); browseNoteDir($('nb-path').value.trim()).catch(() => {}); }
  });
  $('wizard-next').addEventListener('click', wizardNext);
  $('wizard-back').addEventListener('click', wizardBack);
  $('wizard-skip').addEventListener('click', wizardSkip);
  $('wizard-body').addEventListener('change', (e) => {
    if (e.target && e.target.id === 'wiz-sidecar') {
      collectWizardStep();
      state.wizard.draft.sidecar = e.target.checked;
      renderWizard();
    }
  });
  $('wizard-body').addEventListener('click', async (e) => {
    const btn = e.target.closest ? e.target.closest('button[data-wiz]') : null;
    if (!btn) return;
    if (btn.dataset.wiz === 'validate') {
      const input = $(btn.dataset.target);
      const msg = $(btn.dataset.msg);
      await validatePathFor(input, msg, 'dir');
    }
  });
  $('onboarding-pick-folder').addEventListener('click', onboardingPickFolder);
  $('onboarding-demo').addEventListener('click', onboardingUseDemo);
  $('onboarding-close').addEventListener('click', closeOnboarding);
  $('pdf-tip-close').addEventListener('click', dismissPdfTip);

  $('btn-toggle-edit').addEventListener('click', toggleEdit);
  $('btn-new-note').addEventListener('click', createBlankNote);
  $('btn-sync').addEventListener('click', runNotionSync);
  $('btn-toc').addEventListener('click', () => toggleToc());
  $('toc-close').addEventListener('click', () => toggleToc(false));
  $('sync-close').addEventListener('click', () => $('sync-modal').classList.add('hidden'));
  $('sync-ok').addEventListener('click', () => $('sync-modal').classList.add('hidden'));
  $('btn-conflict-reload').addEventListener('click', onConflictReload);
  $('btn-conflict-overwrite').addEventListener('click', onConflictOverwrite);

  const edit = $('note-edit');
  edit.addEventListener('input', () => {
    state.note.content = edit.value;
    state.note.dirty = true;
    refreshNoteStatus();
    scheduleSave();
  });
  edit.addEventListener('keydown', (e) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      const start = edit.selectionStart;
      const end = edit.selectionEnd;
      edit.value = edit.value.slice(0, start) + '  ' + edit.value.slice(end);
      edit.selectionStart = edit.selectionEnd = start + 2;
      state.note.dirty = true;
      scheduleSave();
    }
  });

  const noteView = $('note-view');
  let noteScrollTick = null;
  noteView.addEventListener('scroll', () => {
    if (noteScrollTick) return;
    noteScrollTick = requestAnimationFrame(() => {
      noteScrollTick = null;
      updateNoteProgress();
      if (!$('note-toc').classList.contains('hidden')) updateTocActive();
    });
  });
  noteView.addEventListener('load', () => updateNoteProgress(), true);

  noteView.addEventListener('focusin', (e) => {
    const leaf = e.target && e.target.closest ? e.target.closest('[contenteditable="true"]') : null;
    if (!leaf || !noteView.contains(leaf)) return;
    if (activeBlock) commitActiveBlock();
    const top = topBlockOf(leaf);
    if (!top || top.dataset.srcStart == null) return;
    const [start, end] = getBlockRange(top);
    if (Number.isNaN(start) || Number.isNaN(end)) return;
    activeBlock = {
      el: top, leaf, start, end,
      origSource: state.note.content.split('\n').slice(start, end).join('\n'),
      snapshot: top.innerHTML,
      syncTimer: null,
    };
    top.classList.add('is-editing');
  });
  noteView.addEventListener('focusout', (e) => {
    if (!activeBlock) return;
    const leaf = e.target && e.target.closest ? e.target.closest('[contenteditable="true"]') : null;
    if (!leaf) return;
    commitActiveBlock();
  });
  noteView.addEventListener('input', (e) => {
    const t = e.target;
    if (!t || !t.isContentEditable || !activeBlock) return;
    clearTimeout(activeBlock.syncTimer);
    activeBlock.syncTimer = setTimeout(syncActiveBlock, 350);
    state.note.dirty = true;
    refreshNoteStatus();
  });
  noteView.addEventListener('paste', (e) => {
    const t = e.target;
    if (!t || !t.isContentEditable) return;
    e.preventDefault();
    const text = (e.clipboardData || window.clipboardData).getData('text/plain') || '';
    if (text) document.execCommand('insertText', false, text);
  });
  noteView.addEventListener('keydown', (e) => {
    const leaf = e.target && e.target.closest ? e.target.closest('[contenteditable="true"]') : null;
    if (!leaf) return;
    if (e.isComposing) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      cancelActiveBlock();
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      const soft = leaf.matches('p, li') && !leaf.classList.contains('figcaption') && !e.shiftKey;
      if (soft) {
        document.execCommand('insertLineBreak');
      } else {
        commitActiveBlock();
        leaf.blur();
      }
    }
  });
  noteView.addEventListener('dblclick', (e) => {
    const t = e.target;
    if (!t || !t.closest || t.closest('.code-copy')) return;
    const block = t.closest('.math-block, .code-block');
    if (!block || !noteView.contains(block)) return;
    e.preventDefault();
    if (activeBlock) commitActiveBlock();
    openBlockSourceEditor(block);
  });
  noteView.addEventListener('change', (e) => {
    const t = e.target;
    if (!t || !t.classList || !t.classList.contains('task-checkbox')) return;
    const top = topBlockOf(t);
    if (!top || top.dataset.srcStart == null) return;
    spliceTopBlock(top, serializeTopBlock(top));
  });

  noteView.addEventListener('click', async (e) => {
    const t = e.target;
    if (t && t.closest && t.closest('summary') && t.closest('.summary-text') && noteView.contains(t)) {
      e.preventDefault();
    }
    if (t && t.tagName === 'IMG') {
      openLightbox(t.currentSrc || t.src, t.alt || '');
      return;
    }
    const copyBtn = t && t.closest ? t.closest('.code-copy') : null;
    if (copyBtn) {
      const block = copyBtn.closest('.code-block');
      const code = block ? block.querySelector('pre code') : null;
      if (!code) return;
      try {
        await navigator.clipboard.writeText(code.innerText);
        copyBtn.textContent = '已复制';
        setTimeout(() => { copyBtn.textContent = '复制'; }, 1200);
      } catch (err) {
        toast('复制失败');
      }
    }
  });

  $('lightbox').addEventListener('click', (e) => {
    if (e.target === $('lightbox') || (e.target.closest && e.target.closest('#lightbox-close'))) closeLightbox();
  });

  $('page-prev').addEventListener('click', () => gotoPage(pdfState.currentPage - 1));
  $('page-next').addEventListener('click', () => gotoPage(pdfState.currentPage + 1));
  $('page-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { gotoPage(e.target.value); e.target.blur(); }
  });
  $('zoom-in').addEventListener('click', () => zoomTo(pdfState.scale * 1.15, null, false));
  $('zoom-out').addEventListener('click', () => zoomTo(pdfState.scale / 1.15, null, false));
  $('zoom-label').addEventListener('click', () => {
    if (!pdfState.doc) return;
    if (Math.abs(pdfState.scale - 1) < 0.002) fitWidth();
    else zoomTo(1, null, false);
  });
  $('zoom-fit').addEventListener('click', fitWidth);
  $('pdf-container').addEventListener('scroll', onPdfScroll);
  initPdfGestures();

  $('pdf-container').addEventListener('mouseup', onPdfMouseUp);
  $('web-viewer-body').addEventListener('mouseup', onPdfMouseUp);
  document.addEventListener('mousedown', (e) => {
    const t = e.target;
    if (!(t && t.closest && t.closest('#sel-toolbar'))) {
      if (!t || !t.closest || !t.closest('#translate-card')) hideSelectionToolbar();
    }
    if (state.ann.popoverId && !(t && t.closest && (t.closest('#ann-popover') || t.closest('#ann-panel') || t.closest('#lightbox')))) {
      closeAnnPopover();
    }
  });
  const selBar = $('sel-toolbar');
  selBar.addEventListener('mousedown', (e) => e.preventDefault());
  selBar.addEventListener('click', (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    const dot = t.closest('.sel-dot');
    if (dot) { createHighlightFromSelection(dot.dataset.color); return; }
    if (t.closest('#sel-ai')) { onSelAiClick(); return; }
    if (t.closest('#sel-translate')) { translateSelection(); return; }
  });
  $('tab-notes').addEventListener('click', () => setNoteTab('notes'));
  $('tab-ai').addEventListener('click', () => setNoteTab('ai'));
  $('ai-send').addEventListener('click', () => {
    const input = $('ai-input');
    const v = input.value;
    if (!v.trim()) return;
    input.value = '';
    autosizeAiInput();
    sendAiQuestion(v);
  });
  $('ai-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $('ai-send').click();
    }
  });
  $('ai-input').addEventListener('input', autosizeAiInput);
  $('ai-stop').addEventListener('click', () => abortAiStream());
  $('ai-clear').addEventListener('click', clearAiChat);
  $('ai-messages').addEventListener('click', async (e) => {
    const btn = e.target && e.target.closest ? e.target.closest('.ai-code-copy') : null;
    if (!btn) return;
    const code = btn.closest('.ai-code')?.querySelector('pre code');
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code.innerText);
      btn.textContent = '已复制';
      setTimeout(() => { btn.textContent = '复制'; }, 1200);
    } catch (err) {
      toast('复制失败');
    }
  });
  const compactBtn = $('ai-compact');
  if (compactBtn) compactBtn.addEventListener('click', compactAiHistory);
  $('btn-annotations').addEventListener('click', () => toggleAnnPanel());
  $('ann-panel-close').addEventListener('click', () => toggleAnnPanel(false));
  $('btn-crop').addEventListener('click', () => { if (state.crop.active) exitCropMode(); else enterCropMode(); });
  initCropGestures();
  $('crop-preview-close').addEventListener('click', hideCropPreview);
  $('crop-insert').addEventListener('click', cropPreviewInsert);
  $('crop-annotate').addEventListener('click', cropPreviewAnnotate);
  $('crop-discard').addEventListener('click', cropPreviewDiscard);
  $('crop-preview-img').addEventListener('click', () => {
    const cp = state.cropPreview;
    const item = cp && annotationById(cp.id);
    if (item) openLightbox(currentAssetUrl(item.asset), `摘录 · 第 ${item.page} 页`);
  });
  $('pdf-pages').addEventListener('click', onPdfPagesClick);
  $('ann-panel-list').addEventListener('click', (e) => {
    const row = e.target && e.target.closest ? e.target.closest('.ann-item') : null;
    if (!row) return;
    const item = annotationById(row.dataset.id);
    if (!item) return;
    const btn = e.target.closest('button[data-action]');
    if (btn) {
      if (btn.dataset.action === 'insert') insertAnnotationToNote(item);
      else if (btn.dataset.action === 'delete') deleteAnnotation(item.id);
      return;
    }
    if (state.ann.popoverId) closeAnnPopover();
    focusAnnotation(item);
  });
  $('ann-pop-close').addEventListener('click', () => closeAnnPopover());
  $('ann-pop-delete').addEventListener('click', () => { if (state.ann.popoverId) deleteAnnotation(state.ann.popoverId); });
  $('ann-pop-insert').addEventListener('click', () => { const it = annotationById(state.ann.popoverId); if (it) insertAnnotationToNote(it); });
  $('ann-pop-note').addEventListener('input', onAnnNoteInput);
  $('ann-popover').querySelectorAll('.ann-pop-dot').forEach((dot) => {
    dot.addEventListener('click', () => { if (state.ann.popoverId) setAnnotationColor(state.ann.popoverId, dot.dataset.color); });
  });
  $('ann-pop-img').addEventListener('click', () => {
    const it = annotationById(state.ann.popoverId);
    if (it && it.type === 'image') openLightbox(currentAssetUrl(it.asset), `摘录 · 第 ${it.page} 页`);
  });
  $('tc-close').addEventListener('click', () => {
    if (state.translate.controller) state.translate.controller.abort();
    $('translate-card').classList.add('hidden');
  });
  $('tc-copy').addEventListener('click', async () => {
    const text = $('tc-body').textContent || '';
    try { await navigator.clipboard.writeText(text); toast('已复制译文'); } catch (e) { toast('复制失败'); }
  });
  $('tc-retry').addEventListener('click', translateSelection);
  $('tc-insert').addEventListener('click', insertTranslationToNote);
  initTranslateCardDrag();

  $('btn-pdf-search').addEventListener('click', openPdfSearch);
  $('pdf-search-close').addEventListener('click', closePdfSearch);
  $('pdf-search-prev').addEventListener('click', () => goToPdfMatch(pdfState.search.index - 1));
  $('pdf-search-next').addEventListener('click', () => goToPdfMatch(pdfState.search.index + 1));
  const psInput = $('pdf-search-input');
  psInput.addEventListener('input', () => {
    clearTimeout(pdfState.search.inputTimer);
    pdfState.search.inputTimer = setTimeout(() => runPdfSearch(psInput.value), 220);
  });
  psInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      if (pdfState.search.matches.length && normalizeSearchText(psInput.value) === normalizeSearchText(pdfState.search.query)) {
        goToPdfMatch(pdfState.search.index + (e.shiftKey ? -1 : 1));
      } else {
        clearTimeout(pdfState.search.inputTimer);
        runPdfSearch(psInput.value);
      }
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closePdfSearch();
    }
  });
  $('auto-translate').addEventListener('change', (e) => {
    localStorage.setItem('paperReader.autoTranslate', e.target.checked ? '1' : '0');
  });
  $('onboarding-auto-translate').addEventListener('change', (e) => {
    const on = e.target.checked;
    $('auto-translate').checked = on;
    localStorage.setItem('paperReader.autoTranslate', on ? '1' : '0');
    toast(on ? '已开启「划选即译」：选中文字松开鼠标即自动翻译' : '已关闭「划选即译」：选中文字后点「译」按钮翻译');
  });

  window.addEventListener('resize', () => {
    if (pdfState.zoomMode === 'fit') fitWidth();
    layoutTranslateCard();
  });
  window.addEventListener('beforeunload', (e) => {
    if (state.note.exists && (state.note.dirty || activeBlock)) {
      e.preventDefault();
      e.returnValue = '';
    }
  });
  let focusTimer = null;
  window.addEventListener('focus', () => {
    clearTimeout(focusTimer);
    focusTimer = setTimeout(() => { refreshNoteFromDisk(); lightRescanOnFocus(); }, 300);
  });
  window.addEventListener('hashchange', () => {
    const id = new URLSearchParams(location.hash.slice(1)).get('id');
    if (id && state.byId.has(id) && (!state.current || state.current.id !== id)) openPaper(id);
  });

  document.addEventListener('keydown', (e) => {
    const inField = ['INPUT', 'TEXTAREA'].includes(document.activeElement && document.activeElement.tagName);
    const mod = e.metaKey || e.ctrlKey;
    if (e.key === 'Escape') {
      if (!$('note-binding-modal').classList.contains('hidden')) { closeBindNoteModal(); return; }
      if (!$('import-modal').classList.contains('hidden')) { closeImportDialog(); return; }
      if (!$('settings-modal').classList.contains('hidden')) { closeSettings(); return; }
      if (!$('wizard-modal').classList.contains('hidden')) return;
      if (!$('onboarding-modal').classList.contains('hidden')) {
        if (!state.setupRequired) closeOnboarding();
        return;
      }
      if (state.ann.popoverId) { closeAnnPopover(); return; }
      if (state.crop.active) { exitCropMode(); return; }
      if (state.cropPreview) { hideCropPreview(); return; }
      if (pdfState.search.open) { closePdfSearch(); return; }
      if (activeBlock) { cancelActiveBlock(); return; }
      hideTranslateButton();
      $('translate-card').classList.add('hidden');
      closeLightbox();
      return;
    }
    if (mod && e.key.toLowerCase() === 'f') {
      e.preventDefault();
      openPdfSearch();
      return;
    }
    if (mod && e.key.toLowerCase() === 'e') {
      e.preventDefault();
      if (state.note.exists) toggleEdit();
      return;
    }
    if (mod && (e.code === 'Backslash' || e.key === '\\')) {
      e.preventDefault();
      toggleNotesCollapsed();
      return;
    }
    if (mod && e.key.toLowerCase() === 's') {
      e.preventDefault();
      if (state.note.exists) saveNote();
      return;
    }
    if (mod && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      $('search').focus();
      $('search').select();
      return;
    }
    if (mod && !e.altKey && (e.key === '=' || e.key === '+')) {
      e.preventDefault();
      zoomTo(pdfState.scale * 1.15, null, true);
      return;
    }
    if (mod && !e.altKey && (e.key === '-' || e.key === '_')) {
      e.preventDefault();
      zoomTo(pdfState.scale / 1.15, null, true);
      return;
    }
    if (mod && !e.altKey && e.key === '0') {
      e.preventDefault();
      zoomTo(1, null, true);
      return;
    }
    if (mod && !e.altKey && e.key === '9') {
      e.preventDefault();
      fitWidth();
      return;
    }
    if (inField) return;
    if (e.key === 'ArrowLeft' || e.key === 'PageUp') { e.preventDefault(); gotoPage(pdfState.currentPage - 1); }
    if (e.key === 'ArrowRight' || e.key === 'PageDown') { e.preventDefault(); gotoPage(pdfState.currentPage + 1); }
  });
}

async function loadHealth() {
  try {
    const h = await fetch('/api/health').then((r) => r.json());
    state.health = h;
    state.notionEnabled = !!h.notion_enabled;
    const pill = $('kimi-status');
    const label = $('kimi-status-text');
    if (h.llm_configured) {
      label.textContent = `模型就绪 · ${h.llm_model}`;
      pill.className = 'pill pill-ok';
      pill.title = '模型 API Key 已配置（用于划词翻译与 AI 问答）';
    } else {
      label.textContent = '模型未配置';
      pill.className = 'pill pill-warn';
      pill.title = '还没有配置模型 API Key：点击打开设置';
    }
    if (state.current) updateNoteToolbar();
    updateAiToolbar();
    renderChecklist();
  } catch (e) { /* ignore */ }
}

function showEmptyLibrary() {
  setNoteStatus('');
  $('doc-title').textContent = '';
  showPdfEmpty(`<div class="big">还没有论文</div><div class="sub">导入本地 PDF 或粘贴链接（arXiv / 会议 / 期刊 / 网页），也可以在设置里添加已有的 PDF 文件夹；还可以把 PDF 直接拖进窗口。</div><div class="empty-actions"><button class="text-btn primary" id="empty-import">导入 PDF</button><button class="text-btn" id="empty-open-settings">打开设置</button></div>`);
  const b = $('empty-open-settings');
  if (b) b.addEventListener('click', () => openSettings('roots'));
  const imp = $('empty-import');
  if (imp) imp.addEventListener('click', () => openImportDialog('local'));
  $('note-view').classList.add('hidden');
  $('note-edit').classList.add('hidden');
  $('note-empty').classList.add('hidden');
  $('btn-toc').classList.add('hidden');
  $('note-toc').classList.add('hidden');
  hideConflict();
}

function clearCurrentView() {
  state.current = null;
  destroyPdf();
  state.note = freshNote();
  resetAnnotations();
  resetAiForPaper();
  applyNoteTabVisibility();
  $('ann-panel').classList.add('hidden');
  hideConflict();
  ['btn-toggle-edit', 'btn-new-note', 'btn-sync', 'btn-bind-note'].forEach((id) => $(id).classList.add('hidden'));
  showEmptyLibrary();
}

function openInitialPaper() {
  const hashId = new URLSearchParams(location.hash.slice(1)).get('id');
  const last = hashId || localStorage.getItem('paperReader.last');
  const target = state.byId.get(last)
    || state.library.find((x) => x.source === 'archive' && x.has_pdf && x.has_note)
    || state.library.find((x) => x.has_pdf)
    || state.library[0];
  if (target) {
    openPaper(target.id);
  } else {
    showEmptyLibrary();
  }
}

async function init() {
  applySavedLayout();
  applyTheme(localStorage.getItem('paperReader.theme') || 'light');
  setNoteTab(state.noteTab, { expand: false });
  bindEvents();
  initResizers();
  await loadConfig();
  await loadLibrary();
  loadHealth();
  if (state.setupRequired) {
    showEmptyLibrary();
    openOnboarding();
    return;
  }
  openInitialPaper();
}

init();
