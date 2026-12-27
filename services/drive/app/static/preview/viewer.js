/* Preview viewer controller. Glue only: every format is rendered by a vendored library that is
 * loaded lazily. All file content reaches the DOM through textContent, DOMPurify, or a library
 * that builds DOM nodes itself. No inline handlers, no eval. */
(function () {
  "use strict";

  var data = JSON.parse(document.getElementById("preview-data").textContent);
  var BASE = data.static_base + "vendor/";
  var V = {
    pdf: BASE + "pdfjs-dist-6.5.438/",
    marked: BASE + "marked-18.4.4/marked.umd.js",
    purify: BASE + "dompurify-3.5.2/purify.min.js",
    hljs: BASE + "highlight.js-11.13.0/highlight.min.js",
    katexJs: BASE + "katex-0.19.1/katex.min.js",
    katexCss: BASE + "katex-0.19.1/katex.min.css",
    mermaid: BASE + "mermaid-13.0.0/mermaid.min.js",
    jszip: BASE + "jszip-3.10.2/jszip.min.js",
    docx: BASE + "docx-preview-0.4.1/docx-preview.min.js",
    papa: BASE + "papaparse-5.7.2/papaparse.min.js",
    xlsx: BASE + "sheetjs-0.20.3/xlsx.mini.min.js"
  };
  var TEXT_CAP = 5 * 1024 * 1024;
  var HIGHLIGHT_CAP = 512 * 1024;
  var CSV_ROWS = 5000, CSV_COLS = 100, XLSX_ROWS = 2000, XLSX_COLS = 100;
  var MSG = {
    expired: "Link pratinjau sudah kedaluwarsa. Minta ulang di chat Telegram.",
    forbidden: "File ini tidak dapat dipratinjau.",
    notFound: "File tidak ditemukan.",
    tooLarge: "File terlalu besar untuk dipratinjau.",
    generic: "Gagal memuat pratinjau. Coba lagi nanti.",
    unsupported: "Jenis file ini belum didukung untuk pratinjau."
  };

  var el = function (id) { return document.getElementById(id); };
  var content = el("content"), tools = el("tools");
  var tg = window.Telegram && window.Telegram.WebApp;

  /* ---------- helpers ---------- */

  function make(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function humanSize(n) {
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }
  function showStatus(message, isError) {
    clear(content);
    content.appendChild(make("p", "status" + (isError ? " error" : ""), message));
  }
  function showLoading() {
    clear(content);
    content.appendChild(make("div", "spinner"));
  }
  function showNotice(parent, message) {
    parent.insertBefore(make("div", "notice", message), parent.firstChild);
  }
  function fail(err) {
    var status = err && err.status;
    var m = MSG.generic;
    if (status === 401) m = MSG.expired;
    else if (status === 403) m = MSG.forbidden;
    else if (status === 404) m = MSG.notFound;
    else if (status === 413) m = MSG.tooLarge;
    tools.hidden = true;
    showStatus(m, true);
    if (window.console) console.warn("preview failed", status || (err && err.name) || "error");
  }

  var loaded = {};
  function loadScript(src) {
    if (!loaded[src]) {
      loaded[src] = new Promise(function (resolve, reject) {
        var s = document.createElement("script");
        s.src = src;
        s.onload = function () { resolve(); };
        s.onerror = function () { reject(new Error("load")); };
        document.head.appendChild(s);
      });
    }
    return loaded[src];
  }
  function loadCss(href) {
    if (!loaded[href]) {
      loaded[href] = new Promise(function (resolve, reject) {
        var l = document.createElement("link");
        l.rel = "stylesheet";
        l.href = href;
        l.onload = function () { resolve(); };
        l.onerror = function () { reject(new Error("load")); };
        document.head.appendChild(l);
      });
    }
    return loaded[href];
  }

  function fetchRaw(opts) {
    return fetch(data.raw_url, Object.assign({ credentials: "omit", referrerPolicy: "no-referrer" }, opts || {}))
      .then(function (res) {
        if (!res.ok) { var e = new Error("http"); e.status = res.status; throw e; }
        return res;
      });
  }
  function fetchBuffer() { return fetchRaw().then(function (r) { return r.arrayBuffer(); }); }
  function fetchText() {
    var capped = data.size > TEXT_CAP;
    var opts = capped ? { headers: { Range: "bytes=0-" + (TEXT_CAP - 1) } } : {};
    return fetchRaw(opts).then(function (r) { return r.arrayBuffer(); }).then(function (buf) {
      if (buf.byteLength > TEXT_CAP) buf = buf.slice(0, TEXT_CAP);
      return { text: new TextDecoder("utf-8").decode(buf), truncated: capped };
    });
  }

  /* ---------- theme and Telegram ---------- */

  var COLOR = /^#[0-9a-f]{3,8}$/i;
  function setVar(name, value) {
    if (typeof value === "string" && COLOR.test(value)) document.documentElement.style.setProperty(name, value);
  }
  function applyTheme() {
    var root = document.documentElement;
    var scheme = "light";
    if (tg && tg.colorScheme) scheme = tg.colorScheme === "dark" ? "dark" : "light";
    else if (window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches) scheme = "dark";
    root.setAttribute("data-theme", scheme);
    if (tg && tg.themeParams) {
      var p = tg.themeParams;
      setVar("--bg", p.bg_color); setVar("--bg2", p.secondary_bg_color || p.section_bg_color);
      setVar("--fg", p.text_color); setVar("--hint", p.hint_color); setVar("--link", p.link_color);
      setVar("--btn", p.button_color); setVar("--btn-fg", p.button_text_color);
    }
  }
  function initTelegram() {
    return new Promise(function (resolve) {
      var done = false;
      function finish() {
        if (done) return;
        done = true;
        tg = window.Telegram && window.Telegram.WebApp;
        // Outside Telegram the SDK still defines WebApp, with platform "unknown" and a fake light scheme.
        if (tg && (!tg.platform || tg.platform === "unknown")) tg = null;
        resolve();
      }
      var s = document.createElement("script");
      s.src = "https://telegram.org/js/telegram-web-app.js";
      s.onload = finish;
      s.onerror = finish;
      document.head.appendChild(s);
      setTimeout(finish, 1500);
    }).then(function () {
      if (tg) {
        try { tg.ready(); tg.expand(); } catch (e) { /* older clients */ }
        try { tg.onEvent("themeChanged", applyTheme); } catch (e) { /* ignore */ }
      }
      applyTheme();
    });
  }
  if (window.matchMedia) {
    var mq = matchMedia("(prefers-color-scheme: dark)");
    var onScheme = function () { if (!tg) applyTheme(); };
    if (mq.addEventListener) mq.addEventListener("change", onScheme);
  }

  function absolute(path) { return new URL(path, location.href).href; }
  function openExternal(href) {
    if (tg && tg.openLink) { tg.openLink(href); return true; }
    return false;
  }

  /* ---------- header ---------- */

  function setupHeader() {
    el("fname").textContent = data.filename;
    el("fname").title = data.filename;
    el("fmeta").textContent = humanSize(data.size);
    var a = el("download");
    a.href = data.raw_url + "?download=1";
    a.download = data.filename;
    a.hidden = false;
    a.addEventListener("click", function (ev) {
      var url = absolute(a.href);
      if (tg && tg.downloadFile && tg.isVersionAtLeast && tg.isVersionAtLeast("8.0")) {
        ev.preventDefault();
        try { tg.downloadFile({ url: url, file_name: data.filename }); return; } catch (e) { /* fall through */ }
      }
      if (openExternal(url)) ev.preventDefault();
    });
  }

  /* ---------- sanitizer (DOMPurify) ---------- */

  // DOMPurify tests every attribute value that is not on its own safe list (type, align, ...)
  // against this pattern, so it must accept plain words. It is the library default minus the
  // schemes other than http(s) and mailto. data: is only reachable through <img src> (DATA_URI_TAGS).
  var SAFE_URI = /^(?:(?:https?|mailto):|[^a-z]|[a-z+.\-]+(?:[^a-z+.\-:]|$))/i;
  var SAFE_HREF = /^(https?:|mailto:|#)/i;
  var purifyReady = false;
  function purify() {
    return loadScript(V.purify).then(function () {
      if (!purifyReady) {
        purifyReady = true;
        DOMPurify.addHook("uponSanitizeAttribute", function (node, ev) {
          if (ev.attrName === "style" && /url\s*\(|expression|@import|javascript:/i.test(ev.attrValue)) {
            ev.keepAttr = false;
          }
        });
        DOMPurify.addHook("afterSanitizeAttributes", function (node) {
          var name = node.nodeName;
          if (name === "A") {
            var href = node.getAttribute("href");
            if (href !== null && !SAFE_HREF.test(href)) node.removeAttribute("href");
            node.setAttribute("rel", "noopener noreferrer");
            node.setAttribute("target", "_blank");
          } else if (name === "IMG") {
            var src = node.getAttribute("src") || "";
            if (!/^data:image\/(png|jpe?g|gif|webp);base64,/i.test(src)) {
              var ph = document.createElement("span");
              ph.className = "blocked-img";
              ph.textContent = "[gambar diblokir" + (node.getAttribute("alt") ? ": " + node.getAttribute("alt") : "") + "]";
              if (node.parentNode) node.parentNode.replaceChild(ph, node);
            }
          } else if (name === "INPUT") {
            if (node.getAttribute("type") !== "checkbox") {
              if (node.parentNode) node.parentNode.removeChild(node);
            } else {
              node.setAttribute("disabled", "");
            }
          }
        });
      }
      return DOMPurify;
    });
  }
  var MD_PURIFY = {
    FORBID_TAGS: ["style", "form", "iframe", "object", "embed", "svg", "math", "link", "meta", "base", "button", "textarea", "select"],
    FORBID_ATTR: ["style"],
    ALLOWED_URI_REGEXP: SAFE_URI,
    SANITIZE_NAMED_PROPS: true
  };
  document.addEventListener("click", function (ev) {
    var a = ev.target && ev.target.closest && ev.target.closest("a[href]");
    if (!a || !content.contains(a)) return;
    var href = a.getAttribute("href");
    if (href.charAt(0) === "#") { ev.preventDefault(); return; }
    if (openExternal(a.href)) ev.preventDefault();
  });

  /* ---------- tables (csv, xlsx) ---------- */

  function buildTable(rows, maxCols) {
    var wrap = make("div", "table-wrap");
    var table = make("table", "grid");
    var cols = 0;
    rows.forEach(function (r) { if (r.length > cols) cols = r.length; });
    cols = Math.min(cols, maxCols);
    var thead = make("thead"), htr = make("tr");
    htr.appendChild(make("th", "rn", "#"));
    var head = rows[0] || [];
    for (var c = 0; c < cols; c++) htr.appendChild(make("th", "", head[c] == null ? "" : String(head[c])));
    thead.appendChild(htr);
    table.appendChild(thead);
    var tbody = make("tbody");
    for (var i = 1; i < rows.length; i++) {
      var tr = make("tr"), row = rows[i];
      tr.appendChild(make("td", "rn", String(i)));
      for (var j = 0; j < cols; j++) tr.appendChild(make("td", "", row[j] == null ? "" : String(row[j])));
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return { wrap: wrap, table: table, columns: cols };
  }

  function tableSearch(getTable, info) {
    var box = make("input");
    box.type = "search";
    box.placeholder = "Cari di tabel";
    box.setAttribute("aria-label", "Cari di tabel");
    var timer = 0;
    function run() {
      var table = getTable();
      if (!table) return;
      var q = box.value.trim().toLowerCase(), shown = 0, rows = table.tBodies[0].rows;
      for (var i = 0; i < rows.length; i++) {
        var match = !q || rows[i].textContent.toLowerCase().indexOf(q) !== -1;
        rows[i].hidden = !match;
        if (match) shown++;
      }
      info.textContent = q ? shown + " dari " + rows.length + " baris" : rows.length + " baris";
    }
    box.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(run, 150); });
    return { box: box, run: run };
  }

  /* ---------- renderers ---------- */

  function renderImage() {
    clear(content);
    var stage = make("div", "stage");
    var img = document.createElement("img");
    img.alt = data.filename;
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    img.addEventListener("error", function () { fail({}); });
    img.src = data.raw_url;
    stage.appendChild(img);
    content.appendChild(stage);
    attachZoomPan(stage, img);
    var hint = make("span", "info", "Cubit untuk zoom, ketuk dua kali untuk reset");
    tools.appendChild(hint);
    tools.hidden = false;
  }

  /* Minimal pointer handler: two-pointer pinch, one-pointer pan, wheel, double tap. A library
   * would add 10 KB or more for what is about 60 lines, and the page has no other gesture needs. */
  function attachZoomPan(stage, img) {
    var s = 1, x = 0, y = 0, MAX = 8;
    var pts = {}, startDist = 0, startScale = 1, lastTap = 0;
    function apply() { img.style.transform = "translate(" + x + "px," + y + "px) scale(" + s + ")"; }
    function clampPan() {
      var rect = stage.getBoundingClientRect();
      var mx = Math.max(0, (img.offsetWidth * s - rect.width) / 2);
      var my = Math.max(0, (img.offsetHeight * s - rect.height) / 2);
      x = Math.min(mx, Math.max(-mx, x));
      y = Math.min(my, Math.max(-my, y));
    }
    function reset() { s = 1; x = 0; y = 0; apply(); }
    function dist() {
      var k = Object.keys(pts);
      return Math.hypot(pts[k[0]].x - pts[k[1]].x, pts[k[0]].y - pts[k[1]].y);
    }
    stage.addEventListener("pointerdown", function (e) {
      stage.setPointerCapture(e.pointerId);
      pts[e.pointerId] = { x: e.clientX, y: e.clientY };
      if (Object.keys(pts).length === 2) { startDist = dist(); startScale = s; }
    });
    stage.addEventListener("pointermove", function (e) {
      var p = pts[e.pointerId];
      if (!p) return;
      var n = Object.keys(pts).length;
      if (n === 2) {
        pts[e.pointerId] = { x: e.clientX, y: e.clientY };
        s = Math.min(MAX, Math.max(1, startScale * dist() / (startDist || 1)));
      } else if (n === 1) {
        x += e.clientX - p.x; y += e.clientY - p.y;
        pts[e.pointerId] = { x: e.clientX, y: e.clientY };
      }
      clampPan(); apply();
    });
    function up(e) {
      var wasSingle = Object.keys(pts).length === 1;
      delete pts[e.pointerId];
      if (e.type === "pointerup" && wasSingle) {
        var now = Date.now();
        if (now - lastTap < 300) { if (s > 1) reset(); else { s = 2; clampPan(); apply(); } lastTap = 0; }
        else lastTap = now;
      }
    }
    stage.addEventListener("pointerup", up);
    stage.addEventListener("pointercancel", up);
    stage.addEventListener("wheel", function (e) {
      e.preventDefault();
      s = Math.min(MAX, Math.max(1, s * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
      clampPan(); apply();
    }, { passive: false });
  }

  function renderText() {
    return Promise.all([fetchText(), data.extension === ".txt" || data.extension === ".log" ? null : loadScript(V.hljs).catch(function () { return null; })])
      .then(function (r) {
        var res = r[0];
        clear(content);
        if (res.truncated) showNotice(content, "File besar: hanya 5 MB pertama yang ditampilkan.");
        var pre = make("pre", "code");
        var code = make("code");
        var lang = { ".py": "python", ".ts": "typescript", ".js": "javascript", ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".sql": "sql" }[data.extension];
        if (lang && window.hljs && res.text.length <= HIGHLIGHT_CAP && hljs.getLanguage(lang)) {
          code.innerHTML = hljs.highlight(res.text, { language: lang, ignoreIllegals: true }).value;
        } else {
          code.textContent = res.text;
          if (!lang) pre.className = "code wrap";
        }
        pre.appendChild(code);
        content.appendChild(pre);
      });
  }

  function renderCsv() {
    return Promise.all([fetchText(), loadScript(V.papa)]).then(function (r) {
      var res = r[0];
      var parsed = Papa.parse(res.text, { skipEmptyLines: true, preview: CSV_ROWS + 1 });
      var rows = parsed.data.map(function (row) { return Array.isArray(row) ? row : []; });
      clear(content);
      if (!rows.length) { showStatus("File kosong.", false); return; }
      var maxCols = rows.reduce(function (m, row) { return Math.max(m, row.length); }, 0);
      var notes = [];
      if (res.truncated) notes.push("hanya 5 MB pertama dibaca");
      if (parsed.data.length > CSV_ROWS) notes.push("hanya " + CSV_ROWS + " baris pertama");
      if (maxCols > CSV_COLS) notes.push("hanya " + CSV_COLS + " kolom pertama");
      var t = buildTable(rows.slice(0, CSV_ROWS + 1), CSV_COLS);
      if (notes.length) showNotice(content, "Tabel dipotong: " + notes.join(", ") + ".");
      content.appendChild(t.wrap);
      var info = make("span", "info");
      var search = tableSearch(function () { return t.table; }, info);
      tools.appendChild(search.box);
      tools.appendChild(info);
      tools.hidden = false;
      search.run();
    });
  }

  function renderXlsx() {
    return Promise.all([fetchBuffer(), loadScript(V.xlsx)]).then(function (r) {
      var wb = XLSX.read(r[0], {
        type: "array", cellFormula: false, cellHTML: false, cellStyles: false, cellNF: false,
        bookVBA: false, sheetRows: XLSX_ROWS + 1, dense: true
      });
      var names = (wb.SheetNames || []).slice(0, 50);
      clear(content);
      if (!names.length) { showStatus("Spreadsheet kosong.", false); return; }
      var host = make("div");
      content.appendChild(host);
      var info = make("span", "info");
      var current = null;
      var search = tableSearch(function () { return current; }, info);
      var tabs = [];
      function show(name, button) {
        tabs.forEach(function (b) { b.setAttribute("aria-selected", b === button ? "true" : "false"); });
        clear(host);
        var ws = Object.prototype.hasOwnProperty.call(wb.Sheets, name) ? wb.Sheets[name] : null;
        var rows = ws ? XLSX.utils.sheet_to_json(ws, { header: 1, raw: false, defval: "", blankrows: false }) : [];
        var notes = [];
        var full = ws && (ws["!fullref"] || ws["!ref"]);
        if (full) {
          var range = XLSX.utils.decode_range(full);
          if (range.e.r + 1 > XLSX_ROWS + 1) notes.push("hanya " + XLSX_ROWS + " baris pertama");
          if (range.e.c + 1 > XLSX_COLS) notes.push("hanya " + XLSX_COLS + " kolom pertama");
        }
        if (notes.length) showNotice(host, "Sheet dipotong: " + notes.join(", ") + ".");
        if (!rows.length) { host.appendChild(make("p", "status", "Sheet kosong.")); current = null; info.textContent = ""; return; }
        var t = buildTable(rows.slice(0, XLSX_ROWS + 1), XLSX_COLS);
        host.appendChild(t.wrap);
        current = t.table;
        search.run();
      }
      names.forEach(function (name, i) {
        var b = make("button", "tab", name);
        b.type = "button";
        b.setAttribute("role", "tab");
        b.addEventListener("click", function () { show(name, b); });
        tabs.push(b);
        tools.appendChild(b);
      });
      tools.appendChild(search.box);
      tools.appendChild(info);
      tools.hidden = false;
      show(names[0], tabs[0]);
    });
  }

  function renderDocx() {
    return Promise.all([fetchBuffer(), loadScript(V.jszip).then(function () { return loadScript(V.docx); }), purify()]).then(function (r) {
      var body = document.createElement("div"), styles = document.createElement("div");
      return docx.renderAsync(r[0], body, styles, {
        className: "docx", inWrapper: true, ignoreWidth: false, breakPages: true, useBase64URL: true,
        renderHeaders: true, renderFooters: true, renderFootnotes: true, renderEndnotes: true,
        renderChanges: false, renderAltChunks: false, experimental: false
      }).then(function () {
        var css = Array.prototype.map.call(styles.querySelectorAll("style"), function (s) {
          return s.textContent.replace(/@import[^;]*;?/gi, "").replace(/url\(\s*(?!['"]?data:)[^)]*\)/gi, "none");
        }).join("\n");
        var html = DOMPurify.sanitize("<div class=\"docx-clean\"><style>" + css.replace(/</g, "\\3c ") + "</style>" + body.innerHTML + "</div>", {
          FORBID_TAGS: ["iframe", "object", "embed", "form", "link", "meta", "base", "svg", "math", "script", "button", "textarea", "select"],
          ADD_TAGS: ["style"], ALLOWED_URI_REGEXP: SAFE_URI, SANITIZE_NAMED_PROPS: true
        });
        clear(content);
        var host = make("div", "docx-host");
        host.innerHTML = html;
        content.appendChild(host);
        fitDocx(host);
        window.addEventListener("resize", function () { fitDocx(host); });
      });
    });
  }
  function fitDocx(host) {
    var page = host.querySelector("section.docx");
    var wrapper = host.querySelector(".docx-wrapper");
    if (!page || !wrapper) return;
    wrapper.style.zoom = "";
    var need = page.offsetWidth + 24, have = content.clientWidth;
    if (need > have) wrapper.style.zoom = String(Math.max(0.2, have / need));
  }

  function renderMarkdown() {
    return Promise.all([fetchText(), loadScript(V.marked), purify()]).then(function (r) {
      var res = r[0];
      marked.use(mathExtension());
      var raw = marked.parse(res.text, { gfm: true, breaks: false, async: false });
      var clean = DOMPurify.sanitize(raw, MD_PURIFY);
      clear(content);
      var root = make("article", "md");
      root.innerHTML = clean;
      content.appendChild(root);
      if (res.truncated) showNotice(root, "File besar: hanya 5 MB pertama yang ditampilkan.");
      root.querySelectorAll("table").forEach(function (t) { t.setAttribute("role", "table"); });
      var jobs = [];
      if (root.querySelector(".math")) jobs.push(renderMath(root));
      var blocks = root.querySelectorAll("pre > code");
      var mermaids = [], plain = [];
      blocks.forEach(function (c) { (c.classList.contains("language-mermaid") ? mermaids : plain).push(c); });
      if (plain.length) jobs.push(highlightBlocks(plain));
      if (mermaids.length) jobs.push(renderMermaid(mermaids));
      // Math, highlighting and diagrams are enhancements: a failure in one must not hide the text.
      return Promise.all(jobs.map(function (j) { return j.catch(function () { /* keep raw text */ }); }));
    });
  }

  function mathExtension() {
    return {
      extensions: [
        {
          name: "blockMath", level: "block",
          start: function (src) { var i = src.indexOf("$$"); return i < 0 ? undefined : i; },
          tokenizer: function (src) {
            var m = /^\$\$\n?([\s\S]+?)\n?\$\$[ \t]*(?:\n|$)/.exec(src);
            if (m) return { type: "blockMath", raw: m[0], text: m[1].trim() };
          },
          renderer: function (t) { return '<div class="math" data-display="1">' + escapeHtml(t.text) + "</div>\n"; }
        },
        {
          name: "inlineMath", level: "inline",
          start: function (src) { var i = src.indexOf("$"); return i < 0 ? undefined : i; },
          tokenizer: function (src) {
            var d = /^\$\$([^$\n]+?)\$\$/.exec(src);
            if (d) return { type: "inlineMath", raw: d[0], text: d[1].trim(), display: true };
            var m = /^\$(?!\s)((?:\\.|[^$\\\n])+?)(?<!\s)\$(?!\d)/.exec(src);
            if (m) return { type: "inlineMath", raw: m[0], text: m[1], display: false };
          },
          renderer: function (t) {
            return '<span class="math"' + (t.display ? ' data-display="1"' : "") + ">" + escapeHtml(t.text) + "</span>";
          }
        }
      ]
    };
  }

  function renderMath(root) {
    return Promise.all([loadCss(V.katexCss), loadScript(V.katexJs)]).then(function () {
      root.querySelectorAll(".math").forEach(function (node) {
        var tex = node.textContent;
        node.textContent = "";
        try {
          katex.render(tex, node, { displayMode: node.hasAttribute("data-display"), throwOnError: false, trust: false, strict: "ignore", maxExpand: 1000 });
        } catch (e) { node.textContent = tex; }
      });
    });
  }

  function highlightBlocks(codes) {
    return loadScript(V.hljs).then(function () {
      codes.forEach(function (c) {
        var m = /(?:^|\s)language-([\w+-]+)/.exec(c.className);
        var text = c.textContent;
        if (text.length > HIGHLIGHT_CAP) return;
        if (m && hljs.getLanguage(m[1])) {
          c.innerHTML = hljs.highlight(text, { language: m[1], ignoreIllegals: true }).value;
        }
      });
    });
  }

  function renderMermaid(codes) {
    return loadScript(V.mermaid).then(function () {
      var mm = window.mermaid && (window.mermaid.default || window.mermaid);
      var dark = document.documentElement.getAttribute("data-theme") === "dark";
      mm.initialize({ startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "default", htmlLabels: false, flowchart: { htmlLabels: false }, maxTextSize: 20000 });
      var seq = Promise.resolve();
      codes.forEach(function (c, i) {
        seq = seq.then(function () {
          return mm.render("mmd" + i, c.textContent).then(function (out) {
            var svg = DOMPurify.sanitize(out.svg, { USE_PROFILES: { svg: true, svgFilters: true }, ADD_TAGS: ["style"], FORBID_TAGS: ["script", "foreignObject"] });
            var box = make("div", "mermaid-box");
            box.innerHTML = svg;
            var pre = c.parentNode;
            pre.parentNode.replaceChild(box, pre);
          }).catch(function () { /* invalid diagram: leave the source visible */ });
        });
      });
      return seq;
    });
  }

  /* ---------- PDF ---------- */

  function renderPdf() {
    return import(V.pdf + "pdf.min.mjs").then(function (pdfjs) {
      pdfjs.GlobalWorkerOptions.workerSrc = V.pdf + "pdf.worker.min.mjs";
      var task = pdfjs.getDocument({
        url: data.raw_url, rangeChunkSize: 262144, disableAutoFetch: true, disableStream: false,
        isEvalSupported: false, enableXfa: false, wasmUrl: V.pdf + "wasm/", withCredentials: false
      });
      return task.promise.then(function (pdf) { return pdf.getPage(1).then(function (p1) { buildPdf(pdfjs, pdf, p1); }); });
    });
  }

  function buildPdf(pdfjs, pdf, firstPage) {
    clear(content);
    var holder = make("div", "pdf");
    content.appendChild(holder);
    var zoom = 1, baseVp = firstPage.getViewport({ scale: 1 });
    var pages = [], textCache = {}, query = "", hits = [], hitIdx = -1, visible = {}, current = 1;

    var zOut = make("button", "", "\u2212"), zIn = make("button", "", "+"), zFit = make("button", "", "Lebar");
    [zOut, zIn, zFit].forEach(function (b) { b.type = "button"; });
    zOut.setAttribute("aria-label", "Perkecil"); zIn.setAttribute("aria-label", "Perbesar"); zFit.setAttribute("aria-label", "Sesuaikan lebar");
    var pageInfo = make("span", "info", "1 / " + pdf.numPages);
    var box = make("input");
    box.type = "search"; box.placeholder = "Cari teks"; box.setAttribute("aria-label", "Cari teks");
    var prev = make("button", "", "Sblm"), next = make("button", "", "Lanj");
    prev.type = next.type = "button";
    prev.setAttribute("aria-label", "Sebelumnya"); next.setAttribute("aria-label", "Berikutnya");
    var findInfo = make("span", "info");
    [zOut, zIn, zFit, pageInfo, box, prev, next, findInfo].forEach(function (n) { tools.appendChild(n); });
    tools.hidden = false;

    function fitScale() { return Math.max(0.1, (content.clientWidth - 16) / baseVp.width); }
    function scale() { return fitScale() * zoom; }

    function Page(num) {
      var self = this;
      this.num = num; this.rendered = false; this.token = 0; this.page = null;
      this.div = make("div", "pdf-page");
      this.div.dataset.page = String(num);
      this.size();
      holder.appendChild(this.div);
      this.div.setAttribute("aria-label", "Halaman " + num);
      this.observe = function () { observer.observe(self.div); };
    }
    Page.prototype.size = function () {
      var s = scale();
      var ratio = this.ratio || baseVp.height / baseVp.width;
      this.div.style.width = Math.floor(baseVp.width * s) + "px";
      this.div.style.height = Math.floor(baseVp.width * s * ratio) + "px";
    };
    Page.prototype.release = function () {
      this.token++;
      this.rendered = false;
      clear(this.div);
      if (this.page) { try { this.page.cleanup(); } catch (e) { /* ignore */ } }
    };
    Page.prototype.render = function () {
      var self = this;
      if (self.rendered) return Promise.resolve();
      self.rendered = true;
      var token = ++self.token;
      return pdf.getPage(self.num).then(function (page) {
        if (token !== self.token) return;
        self.page = page;
        var vp = page.getViewport({ scale: scale() });
        self.ratio = vp.height / vp.width;
        self.div.style.width = Math.floor(vp.width) + "px";
        self.div.style.height = Math.floor(vp.height) + "px";
        var dpr = Math.min(window.devicePixelRatio || 1, 2);
        var canvas = document.createElement("canvas");
        canvas.width = Math.floor(vp.width * dpr);
        canvas.height = Math.floor(vp.height * dpr);
        var layer = make("div", "textLayer");
        layer.style.setProperty("--total-scale-factor", String(vp.scale));
        clear(self.div);
        self.div.appendChild(canvas);
        self.div.appendChild(layer);
        var ctx = canvas.getContext("2d");
        return page.render({ canvasContext: ctx, viewport: vp, transform: [dpr, 0, 0, dpr, 0, 0] }).promise.then(function () {
          if (token !== self.token) return;
          var tl = new pdfjs.TextLayer({ textContentSource: page.streamTextContent(), container: layer, viewport: vp });
          return tl.render().then(function () { self.spans = tl.textDivs; self.highlight(); });
        });
      }).catch(function (e) {
        if (e && e.name === "RenderingCancelledException") return;
        self.rendered = false;
      });
    };
    Page.prototype.highlight = function () {
      var q = query.toLowerCase();
      (this.spans || []).forEach(function (s) { s.classList.toggle("hit", !!q && s.textContent.toLowerCase().indexOf(q) !== -1); });
    };

    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        var pg = pages[Number(en.target.dataset.page) - 1];
        if (en.isIntersecting) pg.render(); else if (pg.rendered) pg.release();
      });
    }, { root: content, rootMargin: "100% 0px" });
    var viewObserver = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) { visible[en.target.dataset.page] = en.intersectionRatio; });
      var best = 0, bestNum = current;
      Object.keys(visible).forEach(function (k) { if (visible[k] > best) { best = visible[k]; bestNum = Number(k); } });
      current = bestNum;
      pageInfo.textContent = current + " / " + pdf.numPages;
    }, { root: content, threshold: [0, 0.25, 0.5, 0.75, 1] });

    for (var n = 1; n <= pdf.numPages; n++) {
      var p = new Page(n);
      pages.push(p);
      observer.observe(p.div);
      viewObserver.observe(p.div);
    }

    function relayout() {
      pages.forEach(function (pg) { pg.size(); if (pg.rendered) { pg.release(); } });
      pages.forEach(function (pg) { observer.unobserve(pg.div); observer.observe(pg.div); });
    }
    zIn.addEventListener("click", function () { zoom = Math.min(4, zoom * 1.25); relayout(); });
    zOut.addEventListener("click", function () { zoom = Math.max(0.5, zoom / 1.25); relayout(); });
    zFit.addEventListener("click", function () { zoom = 1; relayout(); });
    var lastWidth = content.clientWidth;
    window.addEventListener("resize", function () {
      if (content.clientWidth !== lastWidth) { lastWidth = content.clientWidth; relayout(); }
    });

    function pageText(num) {
      if (!textCache[num]) {
        textCache[num] = pdf.getPage(num).then(function (pg) { return pg.getTextContent(); }).then(function (tc) {
          return tc.items.map(function (it) { return it.str || ""; }).join(" ").toLowerCase();
        });
      }
      return textCache[num];
    }
    function goto(idx) {
      if (!hits.length) return;
      hitIdx = (idx + hits.length) % hits.length;
      findInfo.textContent = (hitIdx + 1) + " / " + hits.length;
      var pg = pages[hits[hitIdx] - 1];
      pg.div.scrollIntoView({ block: "start" });
    }
    var searchToken = 0;
    function search() {
      var q = box.value.trim().toLowerCase();
      var token = ++searchToken;
      query = q; hits = []; hitIdx = -1;
      pages.forEach(function (pg) { pg.highlight(); });
      if (!q) { findInfo.textContent = ""; return; }
      findInfo.textContent = "Mencari...";
      var chain = Promise.resolve();
      for (var i = 1; i <= pdf.numPages; i++) {
        (function (num) {
          chain = chain.then(function () {
            if (token !== searchToken) return;
            return pageText(num).then(function (text) {
              if (token !== searchToken) return;
              var pos = text.indexOf(q);
              while (pos !== -1) { hits.push(num); pos = text.indexOf(q, pos + q.length); }
            });
          });
        })(i);
      }
      chain.then(function () {
        if (token !== searchToken) return;
        if (!hits.length) { findInfo.textContent = "Tidak ditemukan"; return; }
        goto(0);
      });
    }
    var timer = 0;
    box.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(search, 300); });
    box.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); goto(hitIdx + 1); } });
    next.addEventListener("click", function () { goto(hitIdx + 1); });
    prev.addEventListener("click", function () { goto(hitIdx - 1); });
  }

  /* ---------- main ---------- */

  var RENDERERS = { image: renderImage, text: renderText, csv: renderCsv, xlsx: renderXlsx, docx: renderDocx, markdown: renderMarkdown, pdf: renderPdf };

  function start() {
    setupHeader();
    var fn = RENDERERS[data.type];
    if (!fn) { showStatus(MSG.unsupported, true); return; }
    if (data.type !== "image") showLoading();
    Promise.resolve().then(fn).catch(fail);
  }

  applyTheme();
  initTelegram().then(start, start);
})();
