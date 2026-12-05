/* Dashboard → Config 页（vanilla ES2017，零依赖）.
 *
 * - 唯一全局 window.ConfigTab = {mount, refresh, isDirty}；DOM 一律 createElement / textContent；
 * - 数据形状对齐 GET / PUT /api/config，所有请求携带 X-Coding-Proxy-Admin；
 * - 纯函数（diff、币种、loc 映射、载荷构建）经 module.exports 导出，供 Node 测试。
 */
(function () {
  'use strict';

  // ── 纯函数 ────────────────────────────────────────────────
  var EDITABLE = ['vendors', 'tiers', 'failover', 'model_mapping', 'pricing', 'native_api', 'session_policies', 'antigravity_gateway'];
  var PRICE_FIELDS = ['input_cost_per_mtok', 'output_cost_per_mtok', 'cache_write_cost_per_mtok', 'cache_read_cost_per_mtok'];
  var PRICE_RE = /^([$¥])\s*(.+)$/;
  var TOKEN_RE = /^[A-Za-z0-9_-]{32,}$/;

  function isObj(v) { return v !== null && typeof v === 'object' && !Array.isArray(v); }
  function clone(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }
  function deepEqual(a, b) {
    if (a === b) return true;
    if (Array.isArray(a) || Array.isArray(b)) {
      if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
      return a.every(function (x, i) { return deepEqual(x, b[i]); });
    }
    if (!isObj(a) || !isObj(b)) return false;
    var ka = Object.keys(a), kb = Object.keys(b);
    return ka.length === kb.length && ka.every(function (k) {
      return Object.prototype.hasOwnProperty.call(b, k) && deepEqual(a[k], b[k]);
    });
  }
  function isTmpl(v) { return isObj(v) && Object.keys(v).length === 1 && typeof v.$tmpl === 'string'; }
  function validToken(t) { return typeof t === 'string' && TOKEN_RE.test(t); }

  function getIn(obj, parts) {
    var cur = obj;
    for (var i = 0; i < parts.length; i++) {
      if (cur === null || typeof cur !== 'object') return undefined;
      cur = cur[parts[i]];
    }
    return cur;
  }
  function setIn(obj, parts, value) {
    var cur = obj;
    for (var i = 0; i < parts.length - 1; i++) {
      if (!isObj(cur[parts[i]]) && !Array.isArray(cur[parts[i]])) cur[parts[i]] = {};
      cur = cur[parts[i]];
    }
    cur[parts[parts.length - 1]] = value;
  }
  // 删除叶子，并剪除 base 中不存在的空父对象（改回缺省值后不残留 {}）
  function delIn(obj, parts, base) {
    var chain = [obj];
    for (var i = 0; i < parts.length - 1; i++) {
      var next = chain[i][parts[i]];
      if (!isObj(next)) return;
      chain.push(next);
    }
    delete chain[chain.length - 1][parts[parts.length - 1]];
    for (var j = parts.length - 2; j >= 0; j--) {
      if (Object.keys(chain[j + 1]).length || getIn(base, parts.slice(0, j + 1)) !== undefined) break;
      delete chain[j][parts[j]];
    }
  }
  // 写入字段：base 未显式设置且新值等于 schema 缺省 → 删除键，避免「改回原值仍 dirty」
  function assignField(work, base, parts, value, dflt) {
    if (base && getIn(base, parts) === undefined && dflt !== undefined && deepEqual(value, dflt)) delIn(work, parts, base);
    else setIn(work, parts, value);
  }

  function parsePrice(v) {
    if (typeof v === 'number') return { currency: null, amount: String(v) };
    if (typeof v === 'string') {
      var m = PRICE_RE.exec(v.trim());
      if (m) return { currency: m[1] === '$' ? 'USD' : 'CNY', amount: m[2].trim() };
      return { currency: null, amount: v.trim() };
    }
    return { currency: null, amount: '0' };
  }
  // 与后端一致：首个带 $ / ¥ 前缀的单价决定整行币种，无前缀默认 USD
  function entryCurrency(entry) {
    for (var i = 0; i < PRICE_FIELDS.length; i++) {
      var p = parsePrice((entry || {})[PRICE_FIELDS[i]]);
      if (p.currency) return p.currency;
    }
    return 'USD';
  }
  function priceText(currency, amount) {
    var a = String(amount === undefined || amount === null ? '' : amount).trim();
    if (/^\d+$/.test(a)) a += '.0';
    return (currency === 'CNY' ? '¥' : '$') + a;
  }
  function withCurrency(entry, currency) {
    var out = clone(entry);
    PRICE_FIELDS.forEach(function (f) { out[f] = priceText(currency, parsePrice(out[f]).amount); });
    return out;
  }

  function locToPath(loc) {
    if (!Array.isArray(loc) || !loc.length) return '';
    if (loc[0] === 'secret_ops' && loc.length > 1) return String(loc[1]);
    return loc.map(String).join('.');
  }
  function pathCandidates(path) {
    var parts = path ? path.split('.') : [];
    var out = [];
    for (var i = parts.length; i > 0; i--) out.push(parts.slice(0, i).join('.'));
    return out;
  }
  // 展示名：vendor 类型字面量（anthropic / zhipu …）在界面上一律首字母大写，品牌有自己的
  // 大小写写法时以品牌为准（OpenAI / MiniMax）；配置键、URL、data-* 与保存载荷仍用原字面量。
  // 品牌表与 Dashboard Overview 的 vendorShortName 保持一致，新增 vendor 时两处同步
  var BRAND_NAME = { openai: 'OpenAI', minimax: 'MiniMax' };
  function prettyName(t) {
    if (t === null || t === undefined) return t;
    var s = String(t);
    if (BRAND_NAME[s]) return BRAND_NAME[s];
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function pillOf(path) {
    var head = String(path || '').split('.')[0];
    if (head === 'antigravity_gateway') return 'clients';  // Antigravity 配置节并入 Clients pill 展示
    if (head === 'native_api' || head === 'tiers' || head === 'model_mapping') return 'vendors';  // 均为 Vendors 的子项展示
    return EDITABLE.indexOf(head) >= 0 ? head : 'system';
  }

  function vendorMap(list) {
    var m = {};
    (list || []).forEach(function (v) { if (isObj(v)) m[v.vendor] = v; });
    return m;
  }
  function dirtySections(base, work) {
    return EDITABLE.filter(function (s) { return !deepEqual(base[s], work[s]); });
  }
  function countDiff(a, b, sec) {
    if (deepEqual(a, b)) return 0;
    if (isObj(a) && isObj(b)) {
      var keys = Object.keys(a).concat(Object.keys(b).filter(function (k) { return !(k in a); }));
      return keys.reduce(function (n, k) { return n + countDiff(a[k], b[k]); }, 0);
    }
    if (Array.isArray(a) && Array.isArray(b) && a.every(isObj) && b.every(isObj)) {
      // 有行键的列表（pricing / model_mapping …）按键配对：行序变化不计字段，仅增删与字段变化计数
      if (ROW_KEY[sec]) {
        var pool = {}, paired = 0, n = 0;
        b.forEach(function (y) { var k = rowKeyOf(sec, y); (pool[k] = pool[k] || []).push(y); });
        a.forEach(function (x) {
          var q = pool[rowKeyOf(sec, x)];
          if (q && q.length) { paired++; n += countDiff(x, q.shift(), sec); } else n += 1;
        });
        return n + (b.length - paired);
      }
      if (a.length === b.length) return a.reduce(function (n, x, i) { return n + countDiff(x, b[i], sec); }, 0);
    }
    return 1;
  }
  function activeOps(ops) {
    return Object.keys(ops || {}).filter(function (p) { return ops[p] && ops[p].op !== 'keep'; });
  }
  function countChangedFields(base, work, ops) {
    var n = 0;
    dirtySections(base, work).forEach(function (s) {
      if (s !== 'vendors') { n += countDiff(base[s], work[s], s) || 1; return; }  // 0 = 仅行序变化
      var a = vendorMap(base.vendors), b = vendorMap(work.vendors);
      var types = Object.keys(a).concat(Object.keys(b).filter(function (t) { return !(t in a); }));
      var m = types.reduce(function (k, t) { return k + (t in a && t in b ? countDiff(a[t], b[t]) : 1); }, 0);
      n += m || 1; // 仅顺序变化
    });
    return n + activeOps(ops).length;
  }
  function buildPayload(revisions, base, work, ops) {
    var out = { revisions: {}, sections: {}, secret_ops: {} };
    dirtySections(base, work).forEach(function (s) {
      out.sections[s] = clone(work[s]);
      out.revisions[s] = revisions && typeof revisions[s] === 'number' ? revisions[s] : 0;
    });
    activeOps(ops).forEach(function (p) {
      out.secret_ops[p] = ops[p].op === 'set' ? { op: 'set', value: ops[p].value || '' } : { op: ops[p].op };
    });
    return out;
  }
  // 预测「目标地址变化 → 清空密钥」（服务端为准，仅用于确认框提示）：
  // 计入有存储记录（recorded）的密钥，以及本次保存将新建覆盖的 vendor——
  // 服务端会先物化其默认 env 密钥记录，再因目标地址变化将其清空
  function predictClearedSecrets(o) {
    var before = vendorMap(o.base.vendors), after = vendorMap(o.work.vendors), dflt = vendorMap(o.defaults.vendors);
    var target = function (v) {
      return ['base_url', 'token_url'].map(function (k) { return v && k in v ? v[k] : o.targetDefaults[k]; });
    };
    var overridden = function (v) { return v !== undefined && !deepEqual(v, dflt[v.vendor] || v); };
    var out = [];
    Object.keys(after).forEach(function (t) {
      if (deepEqual(target(before[t] || dflt[t]), target(after[t]))) return;
      if (deepEqual(target(after[t]), target(dflt[t]))) return; // 新目标即包内默认 → 服务端保留密钥
      var newlyOverridden = !overridden(before[t]) && overridden(after[t]);
      (o.secretFields[t] || []).forEach(function (f) {
        var p = 'vendors.' + t + '.' + f, op = (o.ops || {})[p], st = (o.secrets || {})[p];
        if (op && op.op !== 'keep') return;
        if (st && (st.recorded || (newlyOverridden && st.default_env && st.kind === 'env'))) out.push(p);
      });
    });
    return out;
  }
  // 表格列宽拟合（水位填充）：cols = [{ cap: 理想宽度, min: 下限 }]，width = 容器宽度。
  // 预算 = 容器宽；各列按 cap/Σcap 缩放，缩到下限的列钉在下限并退出，余下列重新分配剩余预算；
  // 容器宽于 Σ理想宽度 时各列停在理想宽度（余量归填充列）；全部在下限以上时各列取整到 px
  // （向下取整，Σ ≤ 容器宽）；Σ下限 > 容器宽时各列停在下限、表格宽于容器 → 出现横向滚动。
  // 返回与 cols 等长的 px 数组
  function fitColumnWidths(cols, width) {
    var out = new Array(cols.length), free = [], i;
    var budget = Math.min(width, cols.reduce(function (n, c) { return n + c.cap; }, 0));
    for (i = 0; i < cols.length; i++) free.push(i);
    while (free.length) {
      var caps = 0;
      free.forEach(function (k) { caps += cols[k].cap; });
      var hit = free.filter(function (k) { return cols[k].cap / caps * budget < cols[k].min; });
      if (!hit.length) {
        // 四舍五入到 px；Σ 若因进位超出预算，从最宽的列逐个扣 1px（保证 Σ ≤ 容器宽，不差出一条滚动条）
        var exact = free.map(function (k) { return cols[k].cap / caps * budget; });
        var sum = exact.reduce(function (n, w) { return n + Math.round(w); }, 0);
        var over = sum - budget, order = free.slice().sort(function (a, b) { return exact[free.indexOf(b)] - exact[free.indexOf(a)]; });
        free.forEach(function (k, j) { out[k] = Math.round(exact[j]); });
        for (var o = 0; over > 0 && o < order.length; o++, over--) out[order[o]] -= 1;
        break;
      }
      hit.forEach(function (k) { out[k] = cols[k].min; budget -= cols[k].min; });
      free = free.filter(function (k) { return hit.indexOf(k) < 0; });
    }
    return out;
  }
  // move(from, to) 后展开行的新下标：被移动行跟随自身，夹在区间内的其余行 ±1 平移
  function movedOpenIndex(open, from, to) {
    if (open === null || open === undefined) return open;
    if (open === from) return to;
    if (from < to && open > from && open <= to) return open - 1;
    if (to < from && open >= to && open < from) return open + 1;
    return open;
  }
  function enabledChain() {
    var m = vendorMap(S.work.vendors);
    return effectiveChain(S.work.tiers, S.work.vendors).filter(function (t) { return m[t] && m[t].enabled !== false; });
  }
  function effectiveChain(tiers, vendors) {
    if (Array.isArray(tiers)) return tiers.slice();
    return (vendors || []).filter(function (v) { return v.enabled !== false; }).map(function (v) { return v.vendor; });
  }
  function pricingKey(e) { return (e && e.vendor) + '\u0000' + (e && e.model); }
  // 某 vendor 的定价行（空 vendor 名归为 ''，界面叫 Unassigned）
  function pricingRowsOf(list, v) {
    return (Array.isArray(list) ? list : []).filter(function (r) { return isObj(r) && String(r.vendor || '') === v; });
  }
  // Models 页子页签清单：有定价行（工作副本 ∪ 已保存 ∪ 包内默认）的 vendor，按 Vendors 页顺序
  // （tiers enum）在前、其余按出现顺序在后；一张表都没有时退回全部 vendor 类型，便于按 vendor 添加
  function pricingVendorList(work, base, defaults, types) {
    var seen = {}, order = [];
    var touch = function (v) { v = String(v || ''); if (!seen[v]) { seen[v] = true; order.push(v); } };
    [work, base, defaults].forEach(function (l) { (Array.isArray(l) ? l : []).forEach(function (r) { if (isObj(r)) touch(r.vendor); }); });
    var known = types || [], typed = known.filter(function (t) { return seen[t]; });
    var rest = order.filter(function (v) { return known.indexOf(v) < 0; });
    var out = typed.concat(rest);
    return out.length ? out : known.slice();
  }
  function newDefaultRows(current, defaults) {
    var seen = {};
    (current || []).forEach(function (e) { seen[pricingKey(e)] = true; });
    return (defaults || []).filter(function (e) { return !seen[pricingKey(e)]; });
  }
  // 可合并的默认定价行：仅 pricing 已覆盖时；以已保存表为基准（未保存的删除不计入），已在工作副本中的不再提示
  function pricingMergeRows(overridden, base, work, defaults) {
    if ((overridden || []).indexOf('pricing') < 0) return [];
    return newDefaultRows(work, newDefaultRows(base, defaults));
  }

  // 字段级 diff（保存确认框用）：对象按路径递归；vendors 按 vendor 名配对；列表型 section 按行键配对
  var ROW_KEY = {
    pricing: ['vendor', 'model'], model_mapping: ['pattern'], 'session_policies.policies': ['name'],
    'session_policies.bindable_models': ['label'], 'session_policies.title_vendor_bindings': ['prefix'],
  };
  function rowKeyOf(sec, row) {
    var ks = ROW_KEY[sec];
    return ks && isObj(row) ? ks.map(function (k) { return String(row[k]); }).join('/') : JSON.stringify(row);
  }
  function shortVal(v) {
    var s = Array.isArray(v) ? (v.length ? v.map(String).join(' → ') : '[]') : fmtVal(v);
    return s.length > 60 ? s.slice(0, 57) + '…' : s;
  }
  function maskUrl(v) { return typeof v === 'string' ? v.replace(/\/\/[^/@\s]+@/, '//***@') : v; }
  function diffLeaves(a, b, path, out, o) {
    if (deepEqual(a, b)) return;
    if (Array.isArray(a) && Array.isArray(b) && ROW_KEY[path]) { diffRows(path, a, b, out, o); return; }
    if (isObj(a) && isObj(b)) {
      Object.keys(a).concat(Object.keys(b).filter(function (k) { return !(k in a); }))
        .forEach(function (k) { if (!o.skip(path + '.' + k)) diffLeaves(a[k], b[k], path + '.' + k, out, o); });
      return;
    }
    out.push({ path: path, label: o.label(path), before: maskUrl(shortVal(a)), after: maskUrl(shortVal(b)) });
  }
  function diffRows(sec, a, b, out, o) {
    var pool = {}, hit = {};
    (b || []).forEach(function (r, j) { var k = rowKeyOf(sec, r); (pool[k] = pool[k] || []).push(j); });
    (a || []).forEach(function (r, i) {
      var q = pool[rowKeyOf(sec, r)];
      if (q && q.length) { var j = q.shift(); hit[j] = true; diffLeaves(r, b[j], sec + '.' + j, out, o); }
      else out.push({ path: sec + '.' + i, label: o.rowTitle(sec, r), before: '', after: '', removed: true });
    });
    (b || []).forEach(function (r, j) { if (!hit[j]) out.push({ path: sec + '.' + j, label: o.rowTitle(sec, r), before: '', after: '', added: true }); });
  }
  // 返回按 section 分组的差异行；数组型 section 只给「新增 / 移除 / 同键条目的字段变化」
  function changedRows(base, work, o) {
    var groups = [], open = function (title) { var g = { title: title, rows: [] }; groups.push(g); return g.rows; };
    dirtySections(base, work).forEach(function (s) {
      if (s === 'vendors') {
        var a = vendorMap(base.vendors), b = vendorMap(work.vendors);
        var oa = (base.vendors || []).map(function (v) { return v.vendor; }), ob = (work.vendors || []).map(function (v) { return v.vendor; });
        if (oa.join('\u0000') !== ob.join('\u0000') && oa.slice().sort().join('\u0000') === ob.slice().sort().join('\u0000')) {
          open(o.sectionLabel(s)).push({ path: 'vendors', label: '顺序', before: oa.join(' → '), after: ob.join(' → ') });
        }
          Object.keys(a).concat(Object.keys(b).filter(function (t) { return !(t in a); })).forEach(function (t) {
          var rows = open(o.sectionLabel(s) + ' › ' + prettyName(t));
          if (!a[t]) rows.push({ path: 'vendors.' + t, label: prettyName(t), before: '', after: '', added: true });
          else if (!b[t]) rows.push({ path: 'vendors.' + t, label: prettyName(t), before: '', after: '', removed: true });
          else diffLeaves(a[t], b[t], 'vendors.' + t, rows, o);
        });
        return;
      }
      var rows = open(o.sectionLabel(s));
      if (Array.isArray(base[s]) || Array.isArray(work[s])) {
        diffRows(s, base[s] || [], work[s] || [], rows, o);
        var ka = (base[s] || []).map(function (r) { return rowKeyOf(s, r); }), kb = (work[s] || []).map(function (r) { return rowKeyOf(s, r); });
        // 仅行序变化（键集合相同）：按行键配对的 diff 看不到，单独给一条「顺序」
        if (ROW_KEY[s] && ka.length === kb.length && ka.join('\u0000') !== kb.join('\u0000') && ka.slice().sort().join('\u0000') === kb.slice().sort().join('\u0000')) {
          rows.push({ path: s, label: '顺序', before: (base[s] || []).map(function (r) { return o.rowTitle(s, r); }).join(' → '), after: (work[s] || []).map(function (r) { return o.rowTitle(s, r); }).join(' → ') });
        }
      }
      else diffLeaves(base[s], work[s], s, rows, o);
    });
    return groups.filter(function (g) { return g.rows.length; });
  }
  // 保存后果清单（非空才弹确认框）：只返回原因码与数据，文案由界面层生成
  function saveImpact(o) {
    var out = [], p = o.payload, v = o.view, st = o.status || {}, tiers = st.tiers || [];
    var names = function (pred) { return tiers.filter(pred).map(function (t) { return t.name; }); };
    var ops = Object.keys(p.secret_ops);
    if (ops.length) out.push({ code: 'secrets', danger: ops.some(function (x) { return p.secret_ops[x].op === 'clear'; }), paths: ops });
    if (o.cleared.length) out.push({ code: 'cleared', danger: true, paths: o.cleared });
    if (st.in_flight > 0) out.push({ code: 'inflight', n: st.in_flight });
    var cb = names(function (t) { return t.circuit_breaker && t.circuit_breaker.state && t.circuit_breaker.state !== 'closed'; });
    var rl = names(function (t) { return t.rate_limit && t.rate_limit.is_rate_limited; });
    var qx = names(function (t) { return [t.quota_guard, t.weekly_quota_guard].some(function (q) { return q && q.state === 'quota_exceeded'; }); });
    if (cb.length) out.push({ code: 'breaker', names: cb });
    if (rl.length) out.push({ code: 'ratelimit', names: rl });
    if (qx.length) out.push({ code: 'quota', names: qx });
    var running = v.running && v.running.tiers;
    if (Array.isArray(running) && (p.sections.vendors || p.sections.tiers) && !deepEqual(running, o.chain)) out.push({ code: 'tiers' });
    var boot = (v.running && v.running.boot_revisions) || {};
    var pend = Object.keys(p.sections).filter(function (s) { return s in boot && boot[s] !== v.revisions[s]; });
    if (pend.length) out.push({ code: 'pending', sections: pend });
    var before = vendorMap(o.base.vendors), after = vendorMap(o.work.vendors);
    var gone = Object.keys(before).filter(function (t) { return !after[t]; });
    if (gone.length && p.sections.vendors) out.push({ code: 'removed', vendors: gone });
    return out;
  }

  var helpers = {
    deepEqual: deepEqual, clone: clone, isTmpl: isTmpl, validToken: validToken, assignField: assignField,
    parsePrice: parsePrice, entryCurrency: entryCurrency, priceText: priceText, withCurrency: withCurrency,
    locToPath: locToPath, pathCandidates: pathCandidates, pillOf: pillOf, dirtySections: dirtySections,
    countChangedFields: countChangedFields, buildPayload: buildPayload, predictClearedSecrets: predictClearedSecrets,
    movedOpenIndex: movedOpenIndex, prettyName: prettyName, fitColumnWidths: fitColumnWidths,
    pricingRowsOf: pricingRowsOf, pricingVendorList: pricingVendorList,
    effectiveChain: effectiveChain, newDefaultRows: newDefaultRows, pricingMergeRows: pricingMergeRows,
    changedRows: changedRows, saveImpact: saveImpact,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = helpers;
  if (typeof window === 'undefined' || typeof document === 'undefined') return;

  // ── 状态 ──────────────────────────────────────────────────
  var TOKEN_KEY = 'coding-proxy.admin-token';
  // 一级页签顺序：Vendors › Models › Clients › Sessions › Failover › System。
  // tiers 与 model_mapping 不是一级页签：tiers 是 Vendors 的首个子页签，
  // model_mapping 按 vendor scope 拆到各 vendor 子页签（General 与 Circuit Breaker 之间）；
  // Models（pricing）按 vendor 拆成子页签，每个 vendor 一张独立定价表
  var PILLS = [
    ['vendors', 'Vendors'], ['pricing', 'Models'], ['clients', 'Clients'], ['session_policies', 'Sessions'],
    ['failover', 'Failover'], ['system', 'System'],
  ];
  var TIERS_SUB = 'tiers';  // Vendors 下的 Tiers 子页签键（与 vendor 名同域，vendor 名不会叫 tiers）
  var MODE_TEXT = {
    store: '配置存储正常（config.db）',
    defaults: '尚未初始化配置存储，当前使用包内默认值',
    legacy_readonly: '旧 YAML 与导入结果不一致，正在以旧 YAML 只读运行，不可在此修改',
    degraded: '存储的配置无效，代理请求暂停服务（503）；请修复下列错误后保存',
  };
  var S = {
    root: null, token: null, view: null, base: {}, work: {}, ops: {}, errors: [], notice: null,
    pill: 'vendors', vendor: null, client: null, modelVendor: null, sec: null, expanded: {}, loaded: false, saving: false, readonly: false,
    specs: [], specMap: {}, schema: { fields: {}, groups: {} },
    retryOnly: null, fatalText: null,
    confirming: false, focus: null, focusTo: null, focusRemap: null, newRow: null, undo: null, live: null,
    moves: {}, drag: null, hideOffline: hideOfflinePref(),
  };
  var uid = 0;

  // ── DOM 工具 ──────────────────────────────────────────────
  function h(tag, props, kids) {
    var el = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) {
      var v = props[k];
      if (v === undefined || v === null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = String(v);
      else if (k.slice(0, 2) === 'on') el.addEventListener(k.slice(2), v);
      else if (['value', 'checked', 'disabled', 'readOnly', 'selected'].indexOf(k) >= 0) el[k] = v;
      else el.setAttribute(k, v === true ? '' : String(v));
    });
    return add(el, kids);
  }
  function add(el, kids) {
    [].concat(kids === undefined ? [] : kids).forEach(function (k) {
      if (k === null || k === undefined || k === false) return;
      el.appendChild(typeof k === 'object' ? k : document.createTextNode(String(k)));
    });
    return el;
  }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function btn(text, onclick, cls, extra) {
    return h('button', Object.assign({ type: 'button', class: 'cfg-btn ' + (cls || ''), text: text, onclick: onclick }, extra || {}));
  }
  function badge(text, kind, title) {
    return h('span', { class: 'status-badge cfg-trunc sb-' + (kind || 'info'), text: text, title: title });
  }
  function fmtVal(v) {
    if (v === null || v === undefined || v === '') return '—';
    if (Array.isArray(v)) return v.length ? v.map(fmtVal).join(', ') : '[]';
    if (isTmpl(v)) return v.$tmpl;
    return typeof v === 'object' ? JSON.stringify(v) : String(v);
  }
  function spec(path) { return S.specMap[path] || { path: path, label: path, widget: 'text', description: '' }; }
  function dflt(specPath) { return specPath in S.schema.groups ? null : S.schema.fields[specPath]; }
  function findVendor(list, t) { return vendorMap(list)[t]; }
  function vendorTypes() { return spec('tiers').enum || []; }

  // ── Admin token ───────────────────────────────────────────
  function storageGet() { try { return window.localStorage.getItem(TOKEN_KEY); } catch (e) { return null; } }
  // Models 页「隐藏已下线」是浏览习惯，不是配置：按浏览器记忆，不进 payload
  var HIDE_KEY = 'coding-proxy.config-hide-offline';
  function hideOfflinePref() { try { return window.localStorage.getItem(HIDE_KEY) === '1'; } catch (e) { return false; } }
  function setHideOffline(v) {
    S.hideOffline = v;
    try { window.localStorage.setItem(HIDE_KEY, v ? '1' : '0'); } catch (e) { /* 存储不可用时仅本次会话生效 */ }
  }
  function storageSet(v) {
    try { if (v) window.localStorage.setItem(TOKEN_KEY, v); else window.localStorage.removeItem(TOKEN_KEY); } catch (e) { /* 存储不可用时仅保留内存态 */ }
  }
  function captureFragmentToken() {
    var m = /(?:^#|&)admin=([^&]*)/.exec(window.location.hash || '');
    if (!m) return;
    var t = '';
    try { t = decodeURIComponent(m[1]); } catch (e) { /* ignore */ }
    if (validToken(t)) { S.token = t; storageSet(t); }
    try { window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search); } catch (e) { /* ignore */ }
  }
  function token() { return S.token || storageGet(); }
  function forgetToken() { S.token = null; storageSet(null); }

  function request(method, body) { return apiRequest(method, '/api/config', body); }
  function apiRequest(method, path, body) {
    var headers = { 'X-Coding-Proxy-Admin': token() || '' };
    var init = { method: method, headers: headers, cache: 'no-store', credentials: 'same-origin' };
    if (body !== undefined) { headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
    return fetch(path, init).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) { return { status: res.status, data: data || {} }; });
    });
  }
  function errText(data) {
    var e = data && (data.message || data.error);
    return typeof e === 'string' ? e : (e && e.message) || '';
  }

  // ── 加载 ──────────────────────────────────────────────────
  // 返回 Promise<true|false|'locked'>（成功 adopt 为 true；'locked' 已渲染解锁界面；
  // false 为致命失败并已 renderFatal）——调用方据 false 走 fatal 分支
  function load(only) {
    if (!validToken(token())) { renderLocked(); return Promise.resolve('locked'); }
    return request('GET').then(function (r) {
      if (r.status === 401) { forgetToken(); renderLocked('管理 token 无效或已更换，请重新解锁'); return 'locked'; }
      if (r.status !== 200) { renderFatal('加载配置失败（HTTP ' + r.status + '）' + errText(r.data)); return false; }
      adopt(r.data, only);
      S.loaded = true;
      S.retryOnly = null;
      rerender();
      return true;
    }, function () { renderFatal('加载配置失败：网络错误'); return false; });
  }
  function adopt(view, only) {
    var prev = S.view;
    if (only && prev) {
      only.forEach(function (s) {
        if (EDITABLE.indexOf(s) < 0) return;
        S.base[s] = clone(view.values[s]);
        S.work[s] = clone(view.values[s]);
        prev.values[s] = view.values[s];
        prev.revisions[s] = view.revisions[s];
      });
      ['mode', 'errors', 'notices', 'overridden', 'vendor_overrides', 'secrets', 'sources', 'running', 'apply_supported']
        .forEach(function (k) { prev[k] = view[k]; });
      prev.values.absent_vendors = view.values.absent_vendors;
      clearUndo(only); // 冲突 section 的工作副本已被服务器值替换
    } else {
      S.view = view;
      S.undo = null;
      S.history = null; // 整体重载后历史页重新拉取（保存 / 回滚都会产生新条目）
      S.base = {};
      S.work = {};
      S.ops = {};
      EDITABLE.forEach(function (s) { S.base[s] = clone(view.values[s]); S.work[s] = clone(view.values[s]); });
      S.errors = (view.errors || []).slice();
    }
    S.specs = (view.registry && view.registry.fields) || [];
    S.specMap = {};
    S.specs.forEach(function (sp) { S.specMap[sp.path] = sp; });
    S.readonly = S.view.mode === 'legacy_readonly';
  }

  // ── 渲染骨架 ──────────────────────────────────────────────
  // ── 焦点找回：rerender 整体重建 DOM，按「容器路径 + 控件角色」把焦点还给同一控件 ──
  var ROLE_CLASS = /^(cfg-(input|num|check|info|chip-add|chip-x|link|secret-menu|secret-input|map-key|btn-icon|btn-sm|btn-primary)|range-btn)$/;
  function roleOf(el) {
    if (!el || !el.getAttribute) return null;
    var aria = el.getAttribute('aria-label');
    if (aria) return el.tagName + '@' + aria;
    if (/^(BUTTON|A|SUMMARY)$/.test(el.tagName)) return el.tagName + ':' + String(el.textContent || '').trim().slice(0, 24);
    var cls = String(el.className || '').split(/\s+/).filter(function (c) { return ROLE_CLASS.test(c); });
    return el.tagName + '.' + (cls[0] || '');
  }
  // :focus-visible 在旧浏览器是未知伪类，matches() 会抛 SyntaxError
  function visibleRing(el) {
    if (!el || !el.matches) return false;
    try { return el.matches(':focus-visible'); } catch (e) { return false; }
  }
  function captureFocus() {
    S.focus = null;
    var a = document.activeElement;
    if (!a || a === document.body || !S.root) return;
    if (S.root.contains && !S.root.contains(a)) return;
    var host = a.closest && a.closest('[data-path], [data-pill], [data-vendor]');
    if (!host) return;
    var attr = host.hasAttribute('data-path') ? 'data-path' : host.hasAttribute('data-pill') ? 'data-pill' : 'data-vendor';
    var loose = looseRole(a);
    S.focus = { attr: attr, val: host.getAttribute(attr), role: roleOf(a), loose: loose, li: sameLoose(host, loose).indexOf(a), ring: visibleRing(a) };
  }
  // 容器内与某控件同属一类的控件（文档序），用于按钮文案变化后按序号找回
  function sameLoose(host, loose) {
    return [host].concat(Array.prototype.slice.call(host.querySelectorAll('*'))).filter(function (n) { return looseRole(n) === loose; });
  }
  // 按钮文案会变（编辑 ↔ 收起），用「标签 + 首个按钮类」做第二级匹配
  function looseRole(el) {
    if (!/^(BUTTON|A|SUMMARY)$/.test(el.tagName)) return roleOf(el);
    var c = String(el.className || '').split(/\s+/).filter(function (x) { return /^(cfg-btn|range-btn)/.test(x); });
    return el.tagName + '.' + (c[c.length - 1] || '');
  }
  function focusable(n) {
    return !!(n && n.focus && !n.disabled && n.getAttribute('tabindex') !== '-1');
  }
  // 落点优先级：调用方指定的 S.focusTo > 同容器内同角色 > 同容器内同类按钮 > 同容器内首个控件 > 当前激活的 pill；
  // 目标必须可聚焦（如上移到首行后「上移」已禁用，落到同行的「下移」）
  function restoreFocus() {
    // focusRemap 无条件取走：鼠标点 ↑/↓ 不聚焦按钮的浏览器不会带 key，不能让它留到下一次重绘
    var pick = S.focusTo, key = S.focus, remap = S.focusRemap;
    S.focusTo = null; S.focus = null; S.focusRemap = null;
    if (!S.root) return;
    var target = null, ring = !!(key && key.ring);
    // 调用方的落点：返回 false 表示「不聚焦」（如撤销目标已不在当前页），不走回退
    if (pick) { try { target = pick(); } catch (e) { target = null; } if (target === false) return; }
    if (!target && key && key.val !== null && key.role) {
      var val = remap && remap.from === key.val ? remap.to : key.val;
      var host = S.root.querySelector('[' + key.attr + '="' + val + '"]');
      if (host) {
        var first = function (list, f) { for (var i = 0; i < list.length; i++) if (f(list[i]) && focusable(list[i])) return list[i]; return null; };
        var all = [host].concat(Array.prototype.slice.call(host.querySelectorAll('*')));
        target = first(all, function (n) { return roleOf(n) === key.role; });
        if (!target) {
          // 按钮文案会变（编辑 ↔ 收起、下线 ↔ 上线）：按它在同类按钮里的序号找回同一位置的那颗
          var peers = sameLoose(host, key.loose);
          target = first([peers[Math.min(key.li, peers.length - 1)]], function () { return true; }) || first(peers, function () { return true; });
        }
        if (!target) target = first(all, function (n) { return /^(BUTTON|INPUT|SELECT|TEXTAREA|A)$/.test(n.tagName) && n.type !== 'hidden'; });
      }
      if (!target) target = S.root.querySelector('.cfg-pills .range-btn.active');
    }
    if (!focusable(target)) return;
    // 焦点原由键盘而来时，重绘后脚本聚焦不触发 :focus-visible，用属性补回焦点环，失焦即撤
    if (ring && target.setAttribute) {
      target.setAttribute('data-focus-ring', '1');
      target.addEventListener('blur', function () { target.removeAttribute('data-focus-ring'); });
    }
    // 不用 preventScroll：控件被常驻保存栏盖住时，让浏览器按 scroll-padding-bottom 把它滚出来；
    // 控件本来就在视口内时 focus() 不会滚动
    target.focus();
  }
  // 「添加」后的新行：高亮 2 秒，并把展开的编辑表单滚到视口中部
  function flashNewRow() {
    var key = S.newRow;
    S.newRow = null;
    if (!key || !S.root) return;
    var row = S.root.querySelector('.cfg-list-row[data-path="' + key + '"]');
    if (!row) return;
    row.classList.add('cfg-row-new');
    if (row.nextElementSibling && row.nextElementSibling.scrollIntoView) row.nextElementSibling.scrollIntoView({ block: 'center' });
    setTimeout(function () { row.classList.remove('cfg-row-new'); }, 2000);
  }
  function rerender() {
    if (!S.root || !S.view) return;
    captureFocus();
    var nodes = [renderToolbar()].concat(renderBanners());
    var body = h('div', { class: 'card cfg-body', 'data-path': S.pill === 'system' ? null : S.pill });
    RENDER[S.pill](body);
    nodes.push(body, renderSaveBar());
    clear(S.root);
    add(S.root, nodes);
    fitTables();
    applyErrors();
    syncTruncTitles();
    updateDirty();
    restoreFocus();
    flashNewRow();
  }
  function renderToolbar() {
    // pills 为按钮组（非 tabs 模式）：当前项以 aria-current 标注
    var pills = h('div', { class: 'cfg-pills', role: 'group', 'aria-label': 'Config sections' });
    PILLS.forEach(function (p) {
      pills.appendChild(h('button', {
        type: 'button', class: 'range-btn' + (S.pill === p[0] ? ' active' : ''), 'data-pill': p[0], text: p[1],
        'aria-current': S.pill === p[0] ? 'true' : null, onclick: function () { goPill(p[0]); },
      }));
    });
    return h('div', { class: 'cfg-toolbar' }, [
      pills,
      btn('锁定', lockNow, 'cfg-btn-sm', { title: '清除本浏览器保存的管理 token' }),
    ]);
  }
  function lockNow() {
    var run = function () { forgetToken(); S.undo = null; renderLocked(); };
    if (!isDirty()) { run(); return; }
    askConfirm({ title: '锁定并丢弃修改？', body: '锁定会丢弃全部未保存的修改，已保存的配置不受影响。', confirmText: '丢弃并锁定', danger: true }, run);
  }
  // Clients 页内子页签：每个客户端（+ Antigravity Gateway）独立展示
  function goClient(cat) {
    S.pill = 'clients';
    S.sec = null;
    S.client = cat;
    syncUrl();
    S.focusTo = function () { return S.root.querySelector('.cfg-subpills .range-btn[data-vendor="' + cat + '"]'); };
    rerender();
  }
  // 二级页签的当前项：Vendors 页是 S.vendor，Models 页是 S.modelVendor（Clients 走 goClient）
  function subOf(name) { return name === 'pricing' ? S.modelVendor : S.vendor; }
  function goPill(name, vendor) {
    var has = vendor !== undefined && vendor !== null;  // Models 的 Unassigned 页签键是 ''，不能按假值当成「未传」
    var ctx = name + ':' + (has ? vendor : (name === S.pill ? subOf(name) : null));
    if (ctx !== S.pill + ':' + subOf(name)) S.sec = null;  // 切换一级/二级上下文时三级页签回到首个
    S.pill = name;
    if (has) { if (name === 'pricing') S.modelVendor = vendor; else S.vendor = vendor; }
    syncUrl();
    // 整页重绘后焦点落到新的激活项，而不是掉回 body
    var sel = vendor ? '.cfg-subpills .range-btn[data-vendor="' + vendor + '"]' : '.cfg-pills .range-btn[data-pill="' + name + '"]';
    S.focusTo = function () { return S.root.querySelector(sel); };
    rerender();
  }
  // ── 三级子页签（二级页签内的模块导航） ──────────────────────
  // 一级 pill › 二级（Vendors 的 Tiers/vendor、Models 的 vendor、Clients 的客户端）› 三级（vendor 的 General /
  // Model Mapping / Circuit Breaker…、Sessions 的 Policies / Bindable Models…、System 的
  // Server / Logging…）。单模块不出页签；S.sec 为当前三级 id，切换上下文时复位。
  function sectionTabs(items, label) {
    if (items.length < 2) return { el: null, active: items[0] ? items[0].id : null };
    var ids = items.map(function (i) { return i.id; });
    if (ids.indexOf(S.sec) < 0) S.sec = ids[0];
    var el = h('div', { class: 'cfg-subpills cfg-subpills-3', role: 'tablist', 'aria-label': label || 'Sections' }, items.map(function (i) {
      return h('button', {
        type: 'button', class: 'range-btn' + (S.sec === i.id ? ' active' : '') + (i.dot ? ' cfg-has-dot' : '') + (i.err ? ' cfg-has-err' : ''),
        text: i.label, 'data-sec': i.id, 'aria-current': S.sec === i.id ? 'true' : null, title: i.title || null,
        onclick: function () { goSection(i.id); },
      });
    }));
    return { el: el, active: S.sec };
  }
  function goSection(id) {
    if (S.sec === id) return;
    S.sec = id;
    syncUrl();
    S.focusTo = function () { return S.root.querySelector('.cfg-subpills-3 .range-btn[data-sec="' + id + '"]'); };
    rerender();
  }
  // dirty / error 判定（三级页签圆点）：按配置前缀比对 work 与 base（含 secret ops）
  function secDirty(prefix) {
    var b = getIn(S.base, prefix.split('.')), w = getIn(S.work, prefix.split('.'));
    if (!deepEqual(b, w)) return true;
    return activeOps(S.ops).some(function (k) { return k === prefix || k.indexOf(prefix + '.') === 0; });
  }
  function secErr(prefix) { return errorAt(prefix); }
  // URL 体系（唯一入口，无旧链接兼容层）：
  //   ?tab=config&section=<pill>            一级页签：vendors | models | clients | session_policies | failover | system
  //   ?tab=config&section=vendors.<sub>     Vendors 子页签：tiers | native_api | <vendor 名>
  //   ?tab=config&section=models.<vendor>    Models 子页签：<vendor 名>（定价表按 vendor 拆分）
  //   ?tab=config&section=clients.<cat>     Clients 子页签：<client category> | antigravity_gateway
  // 末段再带 .<sec>                      三级子页签：general | model_mapping | policies | server …
  // URL 段名与页签文案一致：配置键 pricing 的页签叫 Models，URL 写 models（读取时仍接受 pricing）；
  // vendor 段用配置字面量（anthropic / zhipu），不用展示名
  var URL_NAME = { pricing: 'models' };
  var PILL_BY_URL = {};
  Object.keys(URL_NAME).forEach(function (k) { PILL_BY_URL[URL_NAME[k]] = k; });
  function syncUrl() {
    try {
      var url = new URL(window.location.href);
      var sec = URL_NAME[S.pill] || S.pill;
      if (S.pill === 'vendors' && S.vendor) sec = 'vendors.' + S.vendor;
      else if (S.pill === 'pricing' && S.modelVendor) sec = 'models.' + S.modelVendor;
      else if (S.pill === 'clients' && S.client) sec = 'clients.' + S.client;
      if (S.sec) sec += '.' + S.sec;
      url.searchParams.set('section', sec);
      window.history.replaceState(window.history.state, '', url);
    } catch (e) { /* ignore */ }
  }
  function readUrlSection() {
    try {
      var parts = (new URL(window.location.href).searchParams.get('section') || '').split('.');
      parts[0] = PILL_BY_URL[parts[0]] || parts[0];
      if (!PILLS.some(function (p) { return p[0] === parts[0]; })) return;  // 未知 section 走默认页签
      S.pill = parts[0];
      if (parts[1] && parts[0] === 'vendors') S.vendor = parts[1];
      if (parts[1] && parts[0] === 'pricing') S.modelVendor = parts[1];
      if (parts[1] && parts[0] === 'clients') S.client = parts[1];
      S.sec = parts[2] || null;
    } catch (e) { /* ignore */ }
  }
  function banner(kind, text, extra) {
    return h('div', { class: 'cfg-banner cfg-banner-' + kind, role: kind === 'err' ? 'alert' : 'status' }, [h('div', { class: 'cfg-banner-text' }, text)].concat(extra || []));
  }
  function noticeBanner(onClose) {
    return banner(S.notice.kind, [S.notice.text].concat((S.notice.lines || []).map(function (l) { return h('div', { class: 'cfg-note', text: l }); })),
      [btn('关闭', function () { S.notice = null; (onClose || rerender)(); }, 'cfg-btn-sm')]);
  }
  function renderBanners() {
    var out = [], v = S.view;
    if (v.mode !== 'store') out.push(banner(v.mode === 'defaults' ? 'info' : 'err', MODE_TEXT[v.mode] || v.mode));
    if (!v.apply_supported && !S.readonly) out.push(banner('info', '当前实例不支持在线生效：保存会写入 config.db，需重启 coding-proxy 后生效'));
    var boot = (v.running && v.running.boot_revisions) || {};
    var pending = EDITABLE.filter(function (s) { return s in boot && boot[s] !== v.revisions[s]; });
    if (pending.length) out.push(banner('warn', '以下 section 已保存但尚未在运行实例生效：' + pending.join(', ')));
    return out;
  }
  function renderLocked(reason) {
    if (!S.root) return;
    S.loaded = false;
    S.view = null; // 丢弃工作副本（含待设置的密钥明文）
    S.ops = {};
    S.undo = null;
    updateDirty(); // 清除 Config 页签上的 dirty 点
    var input = h('input', {
      type: 'password', class: 'cfg-input', autocomplete: 'off', 'aria-label': 'Admin token',
      placeholder: '粘贴 coding-proxy config token 的输出',
      onkeydown: function (e) { if (e.key === 'Enter') unlock(); },
    });
    var err = h('div', { class: 'cfg-err', role: 'alert' });
    function unlock() {
      var t = input.value.trim();
      if (!validToken(t)) { err.textContent = 'token 格式无效（至少 32 位 URL-safe 字符）'; return; }
      input.value = '';
      S.token = t;
      storageSet(t);
      load();
    }
    clear(S.root);
    S.root.appendChild(h('div', { class: 'card cfg-lock' }, [
      h('div', { class: 'cfg-section-title', text: 'Admin Token' }),
      h('p', { class: 'cfg-note', text: reason || '读写配置需要管理 token（防止同机其他进程篡改配置）。请使用 coding-proxy start 打印的 Dashboard 链接打开，或在终端运行 coding-proxy config token 并粘贴输出。' }),
      h('div', { class: 'cfg-lock-row' }, [input, btn('解锁', unlock, 'cfg-btn-primary')]),
      err,
    ]));
    input.focus();
  }
  function renderFatal(text) {
    if (!S.root) return;
    S.fatalText = text;
    clear(S.root);
    // 保留保存结果提示：PUT 已成功而重载失败时，不让「加载失败」掩盖「已保存」
    if (S.notice) { var nb = noticeBanner(function () { nb.remove(); }); S.root.appendChild(nb); }
    S.root.appendChild(banner('err', text, [btn('重试', function () { retryLoad(); }, 'cfg-btn-sm')]));
  }

  // 重试按失败时的定向范围加载（409 冲突重载失败 → 仅重载冲突 section，保住其余本地修改）
  function retryLoad() {
    var only = S.retryOnly;
    if (only) S.notice = null; // 「重新加载失败」的提示在重试后不再成立
    // 失败时保留 only：再次点「重试」仍仅重载冲突 section，其余本地修改不丢
    return load(only);
  }

  // ── 表单行与控件 ──────────────────────────────────────────
  function infoTip(label, desc, withLabel) {
    var id = 'cfg-tip' + (++uid);
    // Esc 隐藏全部说明；再次悬停或聚焦某个 ⓘ 时恢复该项
    var rearm = function (e) { e.currentTarget.classList.remove('cfg-tip-off'); };
    return h('span', { class: 'cfg-info-wrap', onmouseenter: rearm, onfocusin: rearm }, [
      h('button', { type: 'button', class: 'cfg-info', 'aria-label': 'Help: ' + label, 'aria-describedby': id, text: 'ⓘ' }),
      h('span', { class: 'cfg-tip', role: 'tooltip', id: id, text: withLabel && desc ? label + '：' + desc : (desc || label) }),
    ]);
  }
  var LABELABLE = ['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON', 'OUTPUT', 'METER', 'PROGRESS'];
  function formRow(sp, path, build, extras) {
    var id = 'cfg-f' + (++uid), lid = id + '-label';
    var ctrl = build(id);
    var target = ctrl && (ctrl.id === id ? ctrl : ctrl.querySelector('#' + id));
    // 只读值 / 无可编辑控件时 <label for> 无关联目标：改由 group + aria-labelledby 命名值区域
    var labelable = !!target && LABELABLE.indexOf(target.tagName) >= 0;
    return h('div', { class: 'cfg-row', 'data-path': path }, [
      labelable
        ? h('label', { class: 'cfg-label cfg-trunc', for: id, text: sp.label })
        : h('span', { class: 'cfg-label cfg-trunc', id: lid, text: sp.label }),
      infoTip(sp.label, sp.description, true),
      h('div', { class: 'cfg-control', role: labelable ? null : 'group', 'aria-labelledby': labelable ? null : lid },
        [ctrl, sp.unit ? h('span', { class: 'cfg-unit', text: sp.unit }) : null].concat(extras || [])),
    ]);
  }
  // 绑定：container() 返回被编辑对象（work），baseC() 返回对应 base；parts 为相对路径
  function bindObj(container, baseC, parts, path, specPath) {
    return {
      path: path,
      get: function () { var v = getIn(container(), parts); return v === undefined ? dflt(specPath) : v; },
      set: function (v) { var c = container(); if (!c) return; assignField(c, baseC(), parts, v, dflt(specPath)); changed(); },
    };
  }
  function bindRoot(parts, specPath) {
    return bindObj(function () { return S.work; }, function () { return S.base; }, parts, parts.join('.'), specPath || parts.join('.'));
  }
  function numVal(s) { if (s === '') return null; var n = Number(s); return isFinite(n) ? n : s; }
  function sourceBadges(path, value) {
    var src = (S.view.sources || {})[path], out = [];
    if (isTmpl(value)) out.push(badge('Template', 'info', '该值为环境变量模板，仅可经 coding-proxy config import 修改'));
    if (src === 'env') out.push(badge('Env override', 'warn', '运行时被环境变量覆盖；该变量存在时此处的值不生效'));
    if (src === 'cli') out.push(badge('CLI', 'warn', '本次启动被命令行参数覆盖'));
    return out;
  }
  function field(sp, b, extraLock) {
    var v = b.get(), dis = S.readonly || sp.readonly || extraLock;
    return formRow(sp, b.path, function (id) { return control(sp, b, id, dis); }, sourceBadges(b.path, v));
  }
  function control(sp, b, id, dis) {
    var v = b.get();
    if (isTmpl(v)) return h('input', { id: id, class: 'cfg-input', type: 'text', value: v.$tmpl, readOnly: true });
    if (sp.widget === 'bool') {
      return h('input', { id: id, type: 'checkbox', class: 'cfg-check', checked: !!v, disabled: dis, onchange: function (e) { b.set(e.target.checked); } });
    }
    if (sp.widget === 'number') {
      return h('input', {
        id: id, type: 'number', step: 'any', min: sp.min, max: sp.max, class: 'cfg-input cfg-num', disabled: dis,
        value: v === null || v === undefined ? '' : String(v), oninput: function (e) { b.set(b.raw ? e.target.value : numVal(e.target.value)); },
      });
    }
    if (sp.widget === 'enum') {
      var opts = (sp.enum || []).slice();
      if (v !== undefined && v !== null && opts.indexOf(v) < 0) opts.push(v);
      return h('select', { id: id, class: 'cfg-input', disabled: dis, onchange: function (e) { b.set(e.target.value); } },
        opts.map(function (o) { return h('option', { value: o, text: b.optLabel ? b.optLabel(o) : enumLabel(sp, o), selected: o === v }); }));
    }
    if (sp.widget === 'list') return listWidget(sp, b, id, dis);
    if (sp.widget === 'map') return mapWidget(sp, b, id, dis);
    if (sp.widget === 'secret') return secretWidget(sp, b.path, id);
    return h('input', {
      id: id, type: 'text', class: 'cfg-input', spellcheck: 'false', disabled: dis,
      value: v === null || v === undefined ? '' : String(v), oninput: function (e) { b.set(e.target.value); },
    });
  }
  // vendor 枚举（tiers / *.vendors / *.tiers）的选项文案用展示名，值仍为字面量
  function isVendorEnum(sp) { return /(^|\.)(vendors?|tiers)$/.test(String(sp.path || '')); }
  function enumLabel(sp, o) { return isVendorEnum(sp) ? prettyName(o) : o; }
  function listWidget(sp, b, id, dis) {
    var wrap = h('div', { class: 'cfg-chips' });
    var numeric = /status_codes$/.test(sp.path);
    function cur() { var v = b.get(); return Array.isArray(v) ? v : []; }
    function commit(next) { b.set(next); redraw(); var a = wrap.querySelector('.cfg-chip-add'); if (a) a.focus(); }
    function addText(input) {
      var t = input.value.trim();
      if (!t) return;
      var v = numeric ? Number(t) : t;
      if (numeric && !Number.isInteger(v)) { input.classList.add('cfg-bad'); return; }
      if (cur().indexOf(v) < 0) commit(cur().concat([v]));
      else input.value = '';
    }
    function redraw() {
      clear(wrap);
      cur().forEach(function (item, i) {
        wrap.appendChild(h('span', { class: 'cfg-chip' }, [
          h('span', { class: 'cfg-chip-text cfg-trunc', text: String(item) }),
          dis ? null : h('button', {
            type: 'button', class: 'cfg-chip-x', text: '×', 'aria-label': '移除 ' + item,
            onclick: function () { var n = cur().slice(); n.splice(i, 1); commit(n); },
          }),
        ]));
      });
      if (dis) return;
      if (sp.enum) {
        var left = sp.enum.filter(function (o) { return cur().indexOf(o) < 0; });
        wrap.appendChild(h('select', {
          id: id, class: 'cfg-input cfg-chip-add', onchange: function (e) { if (e.target.value) commit(cur().concat([e.target.value])); },
        }, [h('option', { value: '', text: '+ 添加' })].concat(left.map(function (o) { return h('option', { value: o, text: enumLabel(sp, o) }); }))));
      } else {
        wrap.appendChild(h('input', {
          id: id, type: 'text', class: 'cfg-input cfg-chip-add', placeholder: '输入后回车添加', spellcheck: 'false',
          onkeydown: function (e) { if (e.key === 'Enter') { e.preventDefault(); addText(e.target); } },
          onblur: function (e) { addText(e.target); },
        }));
      }
    }
    redraw();
    return wrap;
  }
  function mapWidget(sp, b, id, dis) {
    var wrap = h('div', { class: 'cfg-map' });
    function cur() { var v = b.get(); return isObj(v) ? clone(v) : {}; }
    function redraw() {
      clear(wrap);
      Object.keys(cur()).forEach(function (k) {
        wrap.appendChild(h('div', { class: 'cfg-map-row' }, [
          h('span', { class: 'cfg-map-key cfg-trunc', text: k }),
          h('input', {
            type: 'number', class: 'cfg-input cfg-num', value: String(cur()[k]), disabled: dis, 'aria-label': k,
            oninput: function (e) { var n = cur(); n[k] = numVal(e.target.value); b.set(n); },
          }),
          dis ? null : btn('移除', function () {
            var n = cur(), old = n[k];
            delete n[k];
            // 先记撤销再写工作副本（b.set 会立刻重建保存栏）；b.path 只是展示路径（vendors 是数组），撤销用闭包回写
            S.undo = { kind: 'fn', section: b.path.split('.')[0], path: b.path, label: '已移除 ' + sp.label + ' 中的 ' + k, run: function () { var m = cur(); m[k] = old; b.set(m); } };
            b.set(n);
            redraw();
            var add = wrap.querySelector('[data-map-add]');
            if (add && add.focus) add.focus();
          }, 'cfg-btn-sm'),
        ]));
      });
      if (dis) return;
      var key = h('input', { id: id, type: 'text', class: 'cfg-input cfg-map-key', placeholder: '模型名', spellcheck: 'false' });
      var val = h('input', { type: 'number', class: 'cfg-input cfg-num', placeholder: '上限', 'aria-label': '上限' });
      wrap.appendChild(h('div', { class: 'cfg-map-row' }, [key, val, btn('添加', function () {
        var k = key.value.trim();
        if (!k || val.value === '') return;
        var n = cur(); n[k] = numVal(val.value); b.set(n); redraw();
        var first = wrap.querySelector('.cfg-map-key[type="text"]');
        if (first && first.focus) first.focus();
      }, 'cfg-btn-sm', { 'data-map-add': '1' })]));
    }
    redraw();
    return wrap;
  }
  function secretPill(st, op, sp) {
    var kind = 'muted', text = 'Empty', title = sp.unset_hint ? '未设置：' + sp.unset_hint : '未设置';
    if (op) {
      kind = 'info';
      text = op.op === 'set' ? 'Pending: Set' : op.op === 'clear' ? 'Pending: Clear' : 'Pending: Env ' + st.default_env;
      title = '保存后生效';
    } else if (st.kind === 'stored') {
      kind = st.resolved ? 'ok' : 'err';
      text = st.resolved ? 'Stored' + (st.hint ? ' ' + st.hint : '') : 'Unresolved';
      title = st.resolved ? '已加密保存在 config.db' : '无法解密：master key 与存储不匹配';
    } else if (st.kind === 'env') {
      kind = st.resolved ? 'ok' : 'warn';
      text = 'Env ' + st.env_var + (st.hint ? ' ' + st.hint : '');
      title = st.resolved ? '读取环境变量 ' + st.env_var : '环境变量 ' + st.env_var + ' 未设置' + (sp.unset_hint ? '；' + sp.unset_hint : '');
    } else if (st.kind === 'default') {
      text = 'Default';
      title = sp.unset_hint || '使用内置默认值';
    }
    return badge(text, kind, title);
  }
  function setOp(path, kind) {
    if (!kind || kind === 'keep') delete S.ops[path];
    else S.ops[path] = kind === 'set' ? { op: 'set', value: '' } : { op: kind };
    changed();
    S.focusTo = function () {
      return S.root.querySelector(kind === 'set' ? '.cfg-secret-input[data-for="' + path + '"]' : 'select.cfg-secret-menu[data-for="' + path + '"]');
    };
    rerender();
  }
  function secretWidget(sp, path, id) {
    var st = (S.view.secrets || {})[path] || { kind: 'empty' }, op = S.ops[path];
    var wrap = h('div', { class: 'cfg-secret' }, [secretPill(st, op, sp)]);
    if (S.readonly || sp.readonly) return wrap;
    wrap.appendChild(h('select', {
      id: id, class: 'cfg-input cfg-secret-menu', 'data-for': path, onchange: function (e) { var k = e.target.value; e.target.value = ''; if (k) setOp(path, k); },
    }, [
      h('option', { value: '', text: '更改 ▾' }),
      h('option', { value: 'set', text: '设置新值' }),
      st.default_env ? h('option', { value: 'default_env', text: '使用默认环境变量 ' + st.default_env }) : null,
      h('option', { value: 'clear', text: '清空' }),
      op ? h('option', { value: 'keep', text: '撤销更改' }) : null,
    ]));
    if (op && op.op === 'set') {
      wrap.appendChild(h('input', {
        type: 'password', class: 'cfg-input cfg-secret-input', autocomplete: 'new-password', 'data-for': path,
        'aria-label': sp.label + ' 新值', placeholder: '输入新值（保存后不可查看）', value: op.value,
        oninput: function (e) { op.value = e.target.value; changed(); },
      }));
    }
    return wrap;
  }
  function group(title, rows, cls) {
    return h('div', { class: 'cfg-group ' + (cls || '') }, [title ? h('div', { class: 'cfg-group-title', text: title }) : null].concat(rows));
  }
  function sectionHead(title, sp, actions) {
    return h('div', { class: 'cfg-section-head' }, [
      h('div', { class: 'cfg-section-title' }, [h('span', { text: title }), sp ? infoTip(title, sp.description) : null]),
      h('div', { class: 'cfg-actions' }, actions || []),
    ]);
  }
  // 「恢复默认」：vendors 的入口重置全部 vendor，改名并降权；会替换已保存值或波及当前对象之外时先确认
  function resetBtn(section) {
    if (S.readonly) return null;
    var all = section === 'vendors';
    var n = ((S.view.defaults || {}).vendors || S.work.vendors || []).length;
    return btn(all ? '全部恢复默认' : '恢复默认', function () { resetSection(section); }, 'cfg-btn-sm' + (all ? ' cfg-btn-ghost' : ''), all
      ? { title: '把全部 ' + n + ' 个 vendor 改回包内默认值，其他 vendor 上未保存的修改也会丢弃（保存后生效）', 'aria-label': '全部恢复默认（所有 vendor）' }
      : { title: '把本 section 改回包内默认值（保存后生效）' });
  }
  function resetSection(section) {
    var dflt = S.view.defaults[section];
    if (deepEqual(S.work[section], dflt)) return;
    var all = section === 'vendors';
    var saved = (S.view.overridden || []).indexOf(section) >= 0;
    var run = function () { S.work[section] = clone(dflt); S.undo = null; changed(); rerender(); };
    if (!all && !saved) { run(); return; }
    var name = all ? '全部 ' + ((S.view.defaults.vendors || S.work.vendors || []).length) + ' 个 vendor' : sectionLabel(section);
    askConfirm({
      title: (all ? '全部' : '') + '恢复默认？',
      body: '以下范围将改回包内默认值：' + name + '。' + (saved ? '已保存的自定义值会在保存后被替换。' : '') + (all ? '其他 vendor 上未保存的修改也会丢弃。' : ''),
      confirmText: all ? '全部恢复默认' : '恢复默认', danger: true,
    }, run);
  }

  // ── 表格 ──────────────────────────────────────────────────
  // 列宽（规范见用户级 AGENTS.md「UI Table Design Norms」）：--col-* 是理想宽度，--col-*-min 是下限（表头实测宽）。
  // <col> 上带 data-cap / data-min，style.width 先写理想宽度作无 JS 回退；挂载后 fitColumns 按
  // 容器宽度拟合（水位填充，见 fitColumnWidths），ResizeObserver 跟随容器变化。
  // 注意：table-layout: fixed 下 <col>/<th> 的 width 含 min()/max() 会被浏览器当作 auto，不能纯 CSS 实现
  var COL_TOKENS = ['order', 'vendor', 'name', 'model', 'pattern', 'target', 'list', 'state', 'currency', 'price', 'bool', 'actions'];
  var _colCaps = null;
  function colCaps() {
    if (_colCaps) return _colCaps;
    var cs = window.getComputedStyle && document.documentElement ? window.getComputedStyle(document.documentElement) : null;
    if (!cs) return {};  // 无样式环境（Node shim）退回固定宽度；不缓存，样式可用后再取
    _colCaps = {};
    COL_TOKENS.forEach(function (k) {
      var cap = parseFloat(cs.getPropertyValue('--col-' + k)), min = parseFloat(cs.getPropertyValue('--col-' + k + '-min'));
      if (cap > 0) _colCaps['--col-' + k] = { cap: cap, min: min > 0 ? Math.min(min, cap) : 0 };
    });
    return _colCaps;
  }
  // 对一张表的 <colgroup> 拟合：供 Config 表与 Sessions 表（dashboard 内联脚本）共用
  function fitColumns(wrap) {
    if (!wrap) return;
    var cols = Array.prototype.slice.call(wrap.querySelectorAll('col[data-cap]'));
    if (!cols.length) return;
    var specs = cols.map(function (c) { return { cap: Number(c.getAttribute('data-cap')), min: Number(c.getAttribute('data-min')) || 0 }; });
    var widths = fitColumnWidths(specs, wrap.clientWidth);
    cols.forEach(function (c, i) { c.style.width = widths[i] + 'px'; });
    syncTruncTitles(wrap);  // 列宽变了，截断状态随之变化：立即补 / 撤 tooltip，不等悬停
  }
  var _tableRO = null;
  // rerender 整体重建 DOM 后调用：先拟合一次，再让 ResizeObserver 跟随（旧节点随 disconnect 释放）
  function fitTables() {
    if (!S.root || !window.getComputedStyle) return;
    var wraps = Array.prototype.slice.call(S.root.querySelectorAll('.ft-table-wrap'));
    if (window.ResizeObserver) {
      if (!_tableRO) _tableRO = new window.ResizeObserver(function (entries) { entries.forEach(function (e) { fitColumns(e.target); }); });
      else _tableRO.disconnect();
    }
    wraps.forEach(function (w) { fitColumns(w); if (_tableRO) _tableRO.observe(w); });
  }
  function table(cols, rows, path) {
    var cg = h('colgroup'), caps = colCaps();
    cols.forEach(function (c) {
      var col = h('col'), spec = caps[c.w];
      col.style.width = 'var(' + c.w + ')';
      if (spec) { col.setAttribute('data-cap', String(spec.cap)); col.setAttribute('data-min', String(spec.min)); }
      cg.appendChild(col);
    });
    cg.appendChild(h('col', { class: 'cfg-col-fill' }));
    var head = h('tr', {}, cols.map(function (c) { return h('th', { scope: 'col', class: 'cfg-trunc', text: c.label }); }).concat([h('th', { 'aria-hidden': 'true' })]));
    return h('div', { class: 'ft-table-wrap', 'data-path': path }, h('table', { class: 'cfg-table' }, [cg, h('thead', {}, head), h('tbody', {}, rows)]));
  }
  function cell(text, cls) { return h('td', { class: 'cfg-trunc ' + (cls || ''), text: fmtVal(text) }); }
  function orderCell(arr, i, onMove, prefix) {
    // 拖拽手柄（HTML5 DnD，事件委托见 bindListDnd）与 ↑/↓ 等价；只读态不出手柄
    var handle = S.readonly ? null : h('span', {
      class: 'cfg-drag-handle', draggable: 'true', text: '⋮⋮', 'aria-hidden': 'true', title: '拖拽调整顺序（或用 ↑ / ↓）',
      onclick: function (e) { e.stopPropagation(); },
    });
    return h('td', { class: 'cfg-cell-actions cfg-cell-order' }, [handle,
      btn('↑', function (e) { e.stopPropagation(); onMove(i, i - 1); }, 'cfg-btn-icon', { 'aria-label': '上移', disabled: S.readonly || i === 0 }),
      btn('↓', function (e) { e.stopPropagation(); onMove(i, i + 1); }, 'cfg-btn-icon', { 'aria-label': '下移', disabled: S.readonly || i === arr.length - 1 }),
    ]);
  }
  // 列表行拖拽排序：dragstart 只从手柄发起，dragover / drop 限定在同一张表（同 prefix）内；
  // 真正的移动复用 listBlock 的 move（经 S.moves 注册表，每次渲染刷新）
  function listRowsOf(wrap) { return Array.prototype.slice.call(wrap.querySelectorAll('tr.cfg-list-row')); }
  function dragRowOf(el) { return el && el.closest ? el.closest('tr.cfg-list-row') : null; }
  function clearDragVisual() {
    if (!S.root) return;
    Array.prototype.forEach.call(S.root.querySelectorAll('.cfg-dragging, .cfg-drag-above, .cfg-drag-below'), function (el) {
      el.classList.remove('cfg-dragging'); el.classList.remove('cfg-drag-above'); el.classList.remove('cfg-drag-below');
    });
  }
  // 松手后移动行的新下标：夹在区间内的其余行 ±1 平移（与 move 的 splice 语义一致）
  function bindListDnd() {
    var root = S.root;
    root.addEventListener('dragstart', function (e) {
      var handle = e.target && e.target.closest ? e.target.closest('.cfg-drag-handle') : null;
      var row = dragRowOf(handle);
      if (!row) return;
      var wrap = row.closest('.ft-table-wrap'), rows = listRowsOf(wrap);
      if (rows.length < 2) { e.preventDefault(); return; }
      S.drag = { prefix: wrap.getAttribute('data-path'), from: rows.indexOf(row) };
      row.classList.add('cfg-dragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setDragImage(row, 0, 0); } catch (err) { /* 部分浏览器不支持自定义拖影 */ }
        try { e.dataTransfer.setData('text/plain', ''); } catch (err) { /* Firefox 需要 setData 才能开始拖拽 */ }
      }
    });
    root.addEventListener('dragover', function (e) {
      if (!S.drag) return;
      var row = dragRowOf(e.target), wrap = row && row.closest('.ft-table-wrap');
      if (!wrap || wrap.getAttribute('data-path') !== S.drag.prefix) return;
      e.preventDefault();  // 允许落下
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      Array.prototype.forEach.call(wrap.querySelectorAll('.cfg-drag-above, .cfg-drag-below'), function (el) { el.classList.remove('cfg-drag-above'); el.classList.remove('cfg-drag-below'); });
      if (row.classList.contains('cfg-dragging')) return;
      var rect = row.getBoundingClientRect ? row.getBoundingClientRect() : { top: 0, height: 0 };
      row.classList.add(e.clientY > rect.top + rect.height / 2 ? 'cfg-drag-below' : 'cfg-drag-above');
    });
    root.addEventListener('drop', function (e) {
      if (!S.drag) return;
      var row = dragRowOf(e.target), wrap = row && row.closest('.ft-table-wrap'), d = S.drag;
      if (!wrap || wrap.getAttribute('data-path') !== d.prefix) return;
      e.preventDefault();
      S.drag = null;
      clearDragVisual();
      var to = dropIndexOf(d, row, e.clientY);
      if (to !== d.from && S.moves[d.prefix]) S.moves[d.prefix](d.from, to);
    });
    root.addEventListener('dragend', function () { S.drag = null; clearDragVisual(); });
  }
  function dropIndexOf(d, row, clientY) {
    var wrap = row.closest('.ft-table-wrap'), rows = listRowsOf(wrap), idx = rows.indexOf(row);
    var rect = row.getBoundingClientRect ? row.getBoundingClientRect() : { top: 0, height: 0 };
    var lower = clientY === undefined ? true : clientY > rect.top + rect.height / 2;
    var to = d.from < idx ? (lower ? idx : idx - 1) : (lower ? idx + 1 : idx);
    return Math.max(0, Math.min(rows.length - 1, to));
  }
  // 列表 section：固定列宽表格 + 展开行编辑 +（可选）↑/↓ 排序
  // 被移除行在保存栏里的名字：取前两列；刚「添加」还没填的空行统一叫「空行」
  function rowName(o, item) {
    var name = o.cols.slice(0, 2).map(function (c) { return fmtVal(c.text(item)); }).join(' / ');
    return name === '— / —' ? '空行' : name;
  }
  // o.deletable(item, i)：行级移除开关（返回 false 不出「移除」）；o.rowActions(item, i)：行内额外按钮
  // 二者的 i 与 o.fields(i) 一致：过滤视图下是真实数组的下标（o.filter 存在时视图下标 ≠ 真实下标）
  function listBlock(o) {
    // o.filter：按条目过滤的视图（如 Model Mapping 按 vendor scope 拆分）。列表操作的是
    // 过滤后的子集；写回时按原子集下标「原位回填」（新增条目追加到真实数组末尾），
    // 绑定路径（prefix.真实下标）与全量视图一致，保存/diff 无感知
    var real = function () { var a = getIn(S.work, o.parts); return Array.isArray(a) ? a : []; };
    var slotsOf = function (a) { return a.map(function (_, i) { return i; }).filter(function (i) { return !o.filter || o.filter(a[i]); }); };
    var slots = slotsOf(real());
    var ri = function (i) { return o.filter ? slots[i] : i; };
    var arr = function () { var a = real(); return o.filter ? slots.map(function (k) { return a[k]; }) : a; };
    var setArr = function (a, open) {
      if (!o.filter) { setIn(S.work, o.parts, a); }
      else {
        // 原位回填：过滤视图第 k 行落到其在全量中的 slot，非视图行原位保留（可在任意位置），新行追加末尾。
        // 视图里移除行后 a 比 slots 短：多出的 slot 没有对应行，丢弃（否则数组尾部会回填 undefined）
        var full = real(), back = [];
        full.forEach(function (row, i) {
          var k = slots.indexOf(i);
          if (k < 0) back.push(row); else if (k < a.length) back.push(a[k]);
        });
        setIn(S.work, o.parts, back.concat(a.slice(slots.length)));
      }
      S.expanded[o.key] = open; changed(); rerender();
    };
    var prefix = o.parts.join('.');
    var pathOf = function (i) { return prefix + '.' + ri(i); };
    var canDelete = o.deletable || function () { return true; };
    var cols = (o.ordered ? [{ label: 'Order', w: '--col-order' }] : []).concat(o.cols, [{ label: 'Actions', w: '--col-actions' }]);
    var move = function (from, to) {
      var a = arr().slice(), item = a.splice(from, 1)[0];
      a.splice(to, 0, item);
      S.focusRemap = { from: pathOf(from), to: pathOf(to) };
      S.undo = null; // 撤销按下标插回，行序变了就不再是原位
      setArr(a, movedOpenIndex(S.expanded[o.key], from, to));
    };
    S.moves[prefix] = move;  // 拖拽排序入口（bindListDnd）
    // 移除一行：不弹确认，保存栏给单级「撤销」（插回原位，不影响其后的其它编辑）
    var removeRow = function (i) {
      var a = arr().slice(), item = a.splice(i, 1)[0];
      S.undo = { kind: 'row', section: o.parts[0], key: o.key, label: '已移除 ' + o.title + ' 的「' + rowName(o, item) + '」', parts: o.parts, index: ri(i), item: clone(item) };  // 撤销按真实下标插回原位
      S.focusTo = function () {
        var wrap = S.root.querySelector('.ft-table-wrap[data-path="' + prefix + '"]');
        var rs = wrap.querySelectorAll('.cfg-list-row');
        if (!rs.length) { // 表已空：落到该表的「添加」
          var acts = wrap.parentNode.querySelector('.cfg-section-head .cfg-actions');
          return acts && acts.children.length ? acts.children[acts.children.length - 1] : false;
        }
        var r = rs[Math.min(i, rs.length - 1)];
        return r.querySelector('.cfg-btn-sm') || false;
      };
      setArr(a, null);
    };
    var rows = [];
    arr().forEach(function (item, i) {
      var open = S.expanded[o.key] === i;
      var cells = o.cols.map(function (c) { return cell(c.text(item), c.mono ? 'cfg-mono' : ''); });
      var refresh = function () { var it = real()[ri(i)]; o.cols.forEach(function (c, k) { cells[k].textContent = fmtVal(c.text(it)); }); };
      var toggle = function () { if (window.getSelection && String(window.getSelection())) return; S.expanded[o.key] = open ? null : i; rerender(); };
      rows.push(h('tr', { class: 'cfg-list-row' + (open ? ' cfg-row-open' : ''), 'data-path': pathOf(i), onclick: toggle },
        (o.ordered ? [orderCell(arr(), i, move, prefix)] : []).concat(cells, [h('td', { class: 'cfg-cell-actions' }, [
          btn(open ? '收起' : '编辑', function (e) { e.stopPropagation(); toggle(); }, 'cfg-btn-sm', { 'aria-expanded': open ? 'true' : 'false' }),
        ].concat(o.rowActions ? (o.rowActions(item, ri(i)) || []) : [], [
          S.readonly || !canDelete(item, ri(i)) ? null : btn('移除', function (e) { e.stopPropagation(); removeRow(i); }, 'cfg-btn-sm cfg-btn-danger'),
        ])), h('td')])));
      if (!open) return;
      var fields = o.fields(ri(i)).map(function (f) {
        var b = f.bind, set = b.set;
        b.set = function (v) { set(v); refresh(); };
        return f.row ? f.row(b) : field(f.spec, b);
      });
      rows.push(h('tr', { class: 'cfg-detail-row' }, h('td', { colspan: String(cols.length + 1) }, h('div', { class: 'detail-card cfg-detail' }, fields))));
    });
    if (!rows.length) rows.push(h('tr', {}, h('td', { colspan: String(cols.length + 1), class: 'empty', text: '暂无条目' })));
    var actions = (o.actions || []).concat(S.readonly ? [] : [btn('添加', function () {
      var a = arr().slice(); a.push(o.blank());
      S.undo = null;
      var at = a.length - 1;
      // 过滤视图的新行追加到真实数组末尾（见 setArr），下标 = 当前真实长度
      S.newRow = prefix + '.' + (o.filter ? real().length : at);
      // 落点限定在「新行自己的展开表单」：别的行可能也处于展开状态
      S.focusTo = function () {
        var row = S.root.querySelector('.cfg-list-row[data-path="' + S.newRow + '"]');
        var detail = row && row.nextElementSibling;
        return detail ? detail.querySelector('.cfg-control input, .cfg-control select') : null;
      };
      setArr(a, a.length - 1);
    }, 'cfg-btn-sm')]);
    return h('div', { class: 'cfg-list' }, [sectionHead(o.title, spec(o.specPath), actions)].concat(o.before || [], [table(cols, rows, prefix)]));
  }
  function itemBind(parts, i, rel, specPath) {
    return bindObj(function () { return (getIn(S.work, parts) || [])[i]; }, function () { return (getIn(S.base, parts) || [])[i]; },
      rel.split('.'), parts.concat([i, rel]).join('.'), specPath);
  }
  function itemFields(parts, i, rels) {
    var sp = parts.join('.') + '.*.';
    return rels.map(function (rel) { return { spec: spec(sp + rel), bind: itemBind(parts, i, rel, sp + rel) }; });
  }

  // ── Sections ──────────────────────────────────────────────
  var RENDER = {};
  function vendorDirty(t) {
    if (t === TIERS_SUB) {
      return dirtySections(S.base, S.work).indexOf('tiers') >= 0 || activeOps(S.ops).some(function (k) { return k.indexOf('tiers.') === 0; });
    }
    if (t === 'native_api') {
      return dirtySections(S.base, S.work).indexOf('native_api') >= 0
        || activeOps(S.ops).some(function (k) { return k.split('.')[0] === 'native_api'; });
    }
    var p = 'vendors.' + t + '.';
    if (!deepEqual(findVendor(S.base.vendors, t), findVendor(S.work.vendors, t)) || activeOps(S.ops).some(function (k) { return k.indexOf(p) === 0; })) return true;
    return mappingDirtyFor(t);
  }
  // Model Mapping 按 vendor scope 拆到各 vendor 子页签：全局规则（vendors 为空）与点名本 vendor 的规则归本页
  function mappingScope(item) { return Array.isArray(item.vendors) && item.vendors.length ? item.vendors : null; }
  function mappingShownIn(item, t) { var sc = mappingScope(item); return !sc || sc.indexOf(t) >= 0; }
  function mappingDirtyFor(t) {
    if (activeOps(S.ops).some(function (k) { return k.indexOf('model_mapping.') === 0; })) return true;
    var shown = function (l) { return (l || []).filter(function (m) { return mappingShownIn(m, t); }); };
    return !deepEqual(shown(S.work.model_mapping), shown(S.base.model_mapping)) || concurrencyDirtyFor(t);
  }
  // Model Mapping 子页签的「并发度」列写的是 vendors.<t>.concurrency.models，一并算进该子页签的 dirty
  function concurrencyDirtyFor(t) {
    if (activeOps(S.ops).some(function (k) { return k.indexOf('vendors.' + t + '.concurrency.') === 0; })) return true;
    return !deepEqual(perModelLimits(S.work.vendors, t), perModelLimits(S.base.vendors, t));
  }
  // 该 vendor 是否支持每模型并发度（注册表 vendors.*.concurrency 点名的 vendor）
  function hasConcurrency(t) {
    var sp = specFor('vendors.' + t + '.concurrency');
    return !!(sp && (!sp.vendors || sp.vendors.indexOf(t) >= 0));
  }
  function perModelLimits(list, t) {
    var v = findVendor(list, t), c = v && v.concurrency;
    return c && isObj(c.models) ? c.models : {};
  }
  function defaultConcurrency(t) {
    var v = findVendor(S.work.vendors, t), d = v && v.concurrency && v.concurrency.default;
    if (d === undefined) d = dflt('vendors.*.concurrency.default');
    return d === undefined || d === null ? 3 : d;
  }
  // 并发度字段：读写 vendors.<vendor>.concurrency.models[target]；清空即删键（回落 vendor 默认）
  function concurrencyField(vendor, target) {
    var sp = clone(specFor('vendors.' + vendor + '.concurrency.models')) || {};
    Object.assign(sp, {
      path: 'vendors.' + vendor + '.concurrency.models.' + target, label: 'Concurrency', widget: 'number', min: 1, max: 20,
      description: '该 target 模型的并发上限（映射后模型名）；留空沿用 ' + prettyName(vendor) + ' 的默认并行度 ' + defaultConcurrency(vendor) + '。与 Overview 的 Model Calling 内联编辑同一份数据',
    });
    return { spec: sp, bind: {
      path: sp.path,
      get: function () { var v = perModelLimits(S.work.vendors, vendor)[target]; return v === undefined ? null : v; },
      set: function (v) {
        var w = findVendor(S.work.vendors, vendor), b = findVendor(S.base.vendors, vendor);
        if (!w) return;
        var parts = ['concurrency', 'models', target];
        if (v === null || v === undefined || v === '') delIn(w, parts, b); else setIn(w, parts, v);
        changed();
      },
    } };
  }
  function errorAt(prefix) {
    return S.errors.some(function (e) { var p = locToPath(e.loc); return p === prefix || p.indexOf(prefix + '.') === 0; });
  }
  RENDER.vendors = function (body) {
    var present = vendorMap(S.work.vendors);
    var types = (S.work.vendors || []).map(function (v) { return v.vendor; });
    vendorTypes().forEach(function (t) { if (types.indexOf(t) < 0) types.push(t); });
    if (types.indexOf(S.vendor) < 0 && S.vendor !== 'native_api' && S.vendor !== TIERS_SUB) S.vendor = types[0];
    var nativeCls = 'range-btn' + (S.vendor === 'native_api' ? ' active' : '') + (vendorDirty('native_api') ? ' cfg-has-dot' : '') + (errorAt('native_api') ? ' cfg-has-err' : '');
    var tiersCls = 'range-btn' + (S.vendor === TIERS_SUB ? ' active' : '') + (dirtySections(S.base, S.work).indexOf('tiers') >= 0 || activeOps(S.ops).some(function (k) { return k.indexOf('tiers.') === 0; }) ? ' cfg-has-dot' : '') + (errorAt('tiers') ? ' cfg-has-err' : '');
    body.appendChild(h('div', { class: 'cfg-subpills', role: 'group', 'aria-label': 'Vendors' }, [
      h('button', { type: 'button', class: tiersCls, text: 'Tiers', 'data-vendor': TIERS_SUB, 'aria-current': S.vendor === TIERS_SUB ? 'true' : null,
        title: '链路优先级顺序：勾选参与路由的 vendor 并拖动排序', onclick: function () { goPill('vendors', TIERS_SUB); } }),
    ].concat(types.map(function (t) {
      var v = present[t];
      var cls = 'range-btn' + (S.vendor === t ? ' active' : '') + (!v || v.enabled === false ? ' cfg-muted' : '') +
        (vendorDirty(t) ? ' cfg-has-dot' : '') + (errorAt('vendors.' + t) ? ' cfg-has-err' : '');
      return h('button', { type: 'button', class: cls, text: prettyName(t), 'data-vendor': t, 'aria-current': S.vendor === t ? 'true' : null, onclick: function () { goPill('vendors', t); } });
    })).concat([
      h('span', { class: 'cfg-spacer' }),
      h('button', { type: 'button', class: nativeCls, text: 'Native API', 'data-vendor': 'native_api', 'aria-current': S.vendor === 'native_api' ? 'true' : null, onclick: function () { goPill('vendors', 'native_api'); } }),
      resetBtn('vendors'),
    ])));
    if (S.vendor === TIERS_SUB) { RENDER.tiers(body); return; }
    if (S.vendor === 'native_api') { RENDER.native_api(body); return; }
    var t = S.vendor, vendor = present[t];
    if (!vendor) {
      body.appendChild(group(null, [
        sectionHead(prettyName(t), null, [S.readonly ? null : btn('添加', function () { addVendor(t); }, 'cfg-btn-primary cfg-btn-sm')]),
        badge('Not configured', 'muted'),
        h('p', { class: 'cfg-note', text: '该 vendor 未在配置中，不参与路由。添加后以包内默认参数开始，可在此调整。' }),
      ]));
      return;
    }
    body.appendChild(vendorHeader(t, vendor));
    var groups = [], byName = {};
    S.specs.forEach(function (sp) {
      if (sp.path.indexOf('vendors.*.') !== 0 || (sp.vendors && sp.vendors.indexOf(t) < 0)) return;
      var g = sp.group || 'General';
      if (!byName[g]) { byName[g] = []; groups.push(g); }
      byName[g].push(sp);
    });
    var container = function () { return findVendor(S.work.vendors, t); };
    var baseC = function () { return findVendor(S.base.vendors, t); };
    var vb = function (sp) {
      var rel = sp.path.slice('vendors.*.'.length).split('.');
      return bindObj(container, baseC, rel, 'vendors.' + t + '.' + rel.join('.'), sp.path);
    };
    // 三级页签：General › Model Mapping › Circuit Breaker › 其余分组（Concurrency / Credentials…）
    var cb = groups.indexOf('Circuit Breaker');
    if (cb < 0) cb = groups.indexOf('General') + 1;
    if (cb < 0) cb = 0;
    groups.splice(cb, 0, '__model_mapping__');
    var secId = function (g) { return g === '__model_mapping__' ? 'model_mapping' : g.toLowerCase().replace(/\s+/g, '_'); };
    var secLabel = function (g) { return g === '__model_mapping__' ? 'Model Mapping' : g; };
    var tabs = sectionTabs(groups.map(function (g) {
      var dot, err;
      if (g === '__model_mapping__') { dot = mappingDirtyFor(t); err = errorAt('model_mapping'); }
      else {
        dot = byName[g].some(function (sp) { return secDirty('vendors.' + t + '.' + sp.path.slice('vendors.*.'.length)); });
        err = byName[g].some(function (sp) { return secErr('vendors.' + t + '.' + sp.path.slice('vendors.*.'.length)); });
      }
      return { id: secId(g), label: secLabel(g), dot: dot, err: err };
    }), 'Vendor sections');
    if (tabs.el) body.appendChild(tabs.el);
    groups.forEach(function (g) {
      if (secId(g) !== tabs.active) return;
      if (g === '__model_mapping__') { body.appendChild(mappingBlock(t)); return; }
      var rows = [], gate = byName[g].filter(function (sp) { return sp.widget === 'optional_group'; })[0];
      var on = !gate || vb(gate).get() !== null && vb(gate).get() !== undefined;
      byName[g].forEach(function (sp) {
        if (sp === gate) { rows.push(optionalToggle(sp, vb(sp), initialGroup(t, sp.path))); return; }
        if (gate && !on && sp.path.indexOf(gate.path + '.') === 0) return;
        rows.push(sp.widget === 'secret' ? field(sp, { path: 'vendors.' + t + '.' + sp.path.split('.').pop(), get: function () { return null; } }) : field(sp, vb(sp)));
      });
      body.appendChild(group(null, rows));
    });
  };
  // vendor 字段相对路径 → 所属三级页签 id（错误定位用）
  function vendorSecOfPath(rel) {
    var full = 'vendors.*.' + rel, sp = S.specs.filter(function (x) { return full === x.path || full.indexOf(x.path + '.') === 0; })[0];
    return sp ? (sp.group || 'General').toLowerCase().replace(/\s+/g, '_') : null;
  }
  // 可选分组开启时的初始值：已保存值 → 包内默认 vendor 值 → schema 缺省
  function initialGroup(t, specPath) {
    var rel = specPath.slice('vendors.*.'.length).split('.');
    return getIn(findVendor(S.base.vendors, t), rel) || getIn(findVendor(S.view.defaults.vendors, t), rel) || S.schema.groups[specPath] || {};
  }
  function optionalToggle(sp, b, initial) {
    var v = b.get(), on = v !== null && v !== undefined;
    return formRow(sp, b.path, function (id) {
      return h('input', {
        id: id, type: 'checkbox', class: 'cfg-check', checked: on, disabled: S.readonly,
        onchange: function (e) { b.set(e.target.checked ? clone(initial) : null); rerender(); },
      });
    }, [h('span', { class: 'cfg-note', text: on ? '已启用' : '未启用' })]);
  }
  function vendorHeader(t, v) {
    var chain = effectiveChain(S.work.tiers, S.work.vendors), pos = chain.indexOf(t);
    var badges = [
      v.enabled === false ? badge('Disabled', 'muted') : badge('Enabled', 'ok'),
      pos >= 0 ? badge('Tier #' + (pos + 1), 'info') : badge('Not in chain', 'warn', '未加入 tiers 链路，不参与路由'),
      (S.view.vendor_overrides || []).indexOf(t) >= 0 ? badge('Overridden', 'info', '已在 config.db 中覆盖包内默认值') : null,
    ];
    var key = 'vendors.' + t + '.api_key', st = (S.view.secrets || {})[key];
    if (st && !st.resolved && !S.ops[key]) badges.push(badge('API key unset', 'warn', 'API Key 未配置或环境变量未设置，请求将失败'));
    var scoped = (S.work.model_mapping || []).some(function (r) { return (r.vendors || []).indexOf(t) >= 0; });
    if (t !== 'anthropic' && !scoped) badges.push(badge('No scoped mapping', 'warn', '没有仅作用于该 vendor 的 model_mapping 规则，请求模型名可能被通用规则映射'));
    return h('div', { class: 'cfg-vendor-head' }, [
      sectionHead(prettyName(t), null, S.readonly ? [] : [
        btn('恢复默认', function () { resetVendor(t); }, 'cfg-btn-sm', { title: '把该 vendor 改回包内默认参数（保存后生效）', 'aria-label': '恢复默认（' + prettyName(t) + '）' }),
        btn('移除', function () { removeVendor(t); }, 'cfg-btn-sm cfg-btn-danger', { title: '从配置中移除该 vendor（同时移出 tiers）', 'aria-label': '移除 ' + prettyName(t) }),
      ]),
      h('div', { class: 'cfg-badges' }, badges),
    ]);
  }
  function addVendor(t) {
    var v = clone(findVendor(S.base.vendors, t) || findVendor(S.view.defaults.vendors, t)) || { vendor: t };
    S.work.vendors = (S.work.vendors || []).concat([v]);
    S.undo = null;
    changed();
    rerender();
  }
  function replaceVendor(t, v) {
    S.work.vendors = (S.work.vendors || []).map(function (x) { return x.vendor === t ? v : x; });
    changed();
    rerender();
  }
  // vendor 级恢复默认：只在会替换已保存的自定义值时确认
  function resetVendor(t) {
    var v = clone(findVendor(S.view.defaults.vendors, t)) || { vendor: t };
    if (deepEqual(findVendor(S.work.vendors, t), v)) return;
    var run = function () { replaceVendor(t, v); };
    if ((S.view.vendor_overrides || []).indexOf(t) < 0) { run(); return; }
    askConfirm({ title: '恢复默认？', body: prettyName(t) + ' 有已保存的自定义参数，恢复默认后会在保存时被替换（保存前可用「放弃修改」找回）。', confirmText: '恢复默认', danger: true }, run);
  }
  // 移除 vendor：总是确认（会同时移出 tiers 链路）；保存栏给单级「撤销」
  function removeVendor(t) {
    var pos = effectiveChain(S.work.tiers, S.work.vendors).indexOf(t);
    askConfirm({
      title: '移除 ' + prettyName(t) + '？',
      body: '将从配置中移除 ' + prettyName(t) + (pos >= 0 ? '，并移出 Tiers 链路（当前 Tier #' + (pos + 1) + '）' : '') + '。已保存的密钥不会删除，重新添加后仍可用。',
      confirmText: '移除', danger: true,
    }, function () {
      var list = S.work.vendors || [], i = -1;
      list.forEach(function (x, k) { if (x.vendor === t) i = k; });
      if (i < 0) return;
      S.undo = { kind: 'vendor', section: 'vendors', label: '已移除 vendor ' + prettyName(t), index: i, vendor: clone(list[i]), tierIndex: Array.isArray(S.work.tiers) ? S.work.tiers.indexOf(t) : -1 };
      S.work.vendors = list.filter(function (x) { return x.vendor !== t; });
      if (Array.isArray(S.work.tiers)) S.work.tiers = S.work.tiers.filter(function (x) { return x !== t; });
      changed();
      rerender();
    });
  }

  RENDER.tiers = function (body) {
    var present = vendorMap(S.work.vendors), chain = effectiveChain(S.work.tiers, S.work.vendors);
    var running = (S.view.running && S.view.running.tiers) || null;
    var setChain = function (next) { S.work.tiers = next; changed(); rerender(); };
    var actions = [];
    if (!S.readonly && Array.isArray(running) && !deepEqual(running, enabledChain())) {
      actions.push(btn('使用运行中顺序', function () {
        var head = running.filter(function (t) { return present[t]; });
        setChain(head.concat(chain.filter(function (t) { return head.indexOf(t) < 0; })));
      }, 'cfg-btn-sm', { title: '采用运行实例当前的优先级（含 Overview 拖拽调整）' }));
    }
    if (!S.readonly && Array.isArray(S.work.tiers)) actions.push(btn('按 vendors 顺序', function () { setChain(null); }, 'cfg-btn-sm', { title: '不显式设置 tiers，按 vendors 列表中已启用的 vendor 顺序' }));
    actions.push(resetBtn('tiers'));
    body.appendChild(sectionHead('Tiers', spec('tiers'), actions));
    if (!Array.isArray(S.work.tiers)) body.appendChild(h('p', { class: 'cfg-note', text: '未显式设置 tiers：链路按 vendors 列表中已启用的 vendor 顺序组成。' }));
    var order = chain.concat(vendorTypes().filter(function (t) { return chain.indexOf(t) < 0; }));
    var move = function (from, to) { var c = chain.slice(), x = c.splice(from, 1)[0]; c.splice(to, 0, x); setChain(c); };
    var rows = order.map(function (t, i) {
      var inChain = i < chain.length, v = present[t], rpos = Array.isArray(running) ? running.indexOf(t) : -1;
      return h('tr', { 'data-path': 'tiers.' + t }, [
        inChain ? orderCell(chain, i, move) : h('td'),
        h('td', {}, h('input', {
          type: 'checkbox', class: 'cfg-check', checked: inChain, disabled: S.readonly || !v, 'aria-label': 'In chain: ' + prettyName(t),
          onchange: function (e) { setChain(e.target.checked ? chain.concat([t]) : chain.filter(function (x) { return x !== t; })); },
        })),
        h('td', { class: 'cfg-trunc' }, h('button', { type: 'button', class: 'cfg-link', text: prettyName(t), onclick: function () { goPill('vendors', t); } })),
        h('td', { class: 'cfg-trunc' }, !v ? badge('Not configured', 'muted') : v.enabled === false ? badge('Disabled', 'warn', '已禁用：运行时跳过该层级') : badge('Enabled', 'ok')),
        cell(rpos >= 0 ? '#' + (rpos + 1) : '–'),
        h('td'),
      ]);
    });
    body.appendChild(table([
      { label: 'Order', w: '--col-order' }, { label: 'In Chain', w: '--col-bool' }, { label: 'Vendor', w: '--col-vendor' },
      { label: 'Enabled', w: '--col-state' }, { label: 'Running', w: '--col-order' },
    ], rows, 'tiers'));
  };

  RENDER.failover = function (body) {
    body.appendChild(sectionHead('Failover', null, [resetBtn('failover')]));
    body.appendChild(group(null, ['status_codes', 'error_types', 'error_message_patterns'].map(function (k) {
      return field(spec('failover.' + k), bindRoot(['failover', k]));
    })));
  };

  function mappingBlock(vendor) {
    // vendor 为 null = 全量；否则只显示全局规则 + 点名该 vendor 的规则（原位回填，见 listBlock o.filter）
    var o = {
      key: vendor ? 'model_mapping@' + vendor : 'model_mapping', parts: ['model_mapping'], specPath: 'model_mapping', title: 'Model Mapping', ordered: true,
      cols: [
        { label: 'Pattern', w: '--col-pattern', mono: true, text: function (r) { return r.pattern; } },
        { label: 'Target', w: '--col-target', text: function (r) { return r.target; } },
        { label: 'Regex', w: '--col-bool', text: function (r) { return r.is_regex ? 'Yes' : 'No'; } },
        { label: 'Vendor Scope', w: '--col-list', text: function (r) { return (r.vendors || []).map(prettyName); } },
      ],
      fields: function (i) { return itemFields(['model_mapping'], i, ['pattern', 'target', 'is_regex', 'vendors']); },
      blank: function () { return { pattern: '', target: '', is_regex: false, vendors: vendor ? [vendor] : [] }; },
    };
    // 支持每模型并发度的 vendor：每条规则的 target 多一列「并发度」（留空 = 沿用 vendor 默认）
    if (vendor && hasConcurrency(vendor)) {
      o.cols.push({ label: 'Concurrency', w: '--col-bool', text: function (r) {
        var v = perModelLimits(S.work.vendors, vendor)[r.target];
        return v === undefined ? '默认 ' + defaultConcurrency(vendor) : String(v);
      } });
      var baseFields = o.fields;
      o.fields = function (i) {
        var target = (S.work.model_mapping[i] || {}).target;
        return baseFields(i).concat(target ? [concurrencyField(vendor, target)] : []);
      };
    }
    if (vendor) {
      o.filter = function (r) { return mappingShownIn(r, vendor); };
      o.before = [h('p', { class: 'cfg-note', text: '只列作用域为 All 或点名 ' + prettyName(vendor) + ' 的规则（与全局 Model Mapping 同一份数据，原位编辑）；新规则默认作用域为 ' + prettyName(vendor) + '。' })];
    }
    return listBlock(o);
  }


  // ── Models（pricing）：按 vendor 拆成子页签，每个 vendor 一张独立定价表 ──
  // 表与全局是同一份数组（过滤视图原位回填，见 listBlock o.filter）；子页签顺序见 pricingVendorList；
  // 新增行默认归当前 vendor；展开状态按 vendor 记（key = pricing@<vendor>）
  var UNASSIGNED = 'Unassigned';  // 空 vendor 名的定价行（历史数据）的归属页签名
  function modelTabLabel(v) { return v ? prettyName(v) : UNASSIGNED; }
  function modelTabs() { return pricingVendorList(S.work.pricing, S.base.pricing, S.view.defaults.pricing, vendorTypes()); }
  function pricingVendorDirty(v) { return !deepEqual(pricingRowsOf(S.base.pricing, v), pricingRowsOf(S.work.pricing, v)); }
  function pricingVendorErr(v) {
    return S.errors.some(function (e) {
      var p = locToPath(e.loc), m = /^pricing\.(\d+)/.exec(p);
      if (!m) return false;
      var row = (S.work.pricing || S.base.pricing || [])[Number(m[1])];
      return row && String(row.vendor || '') === v;
    });
  }
  RENDER.pricing = function (body) {
    var tabs = modelTabs(), cur = S.modelVendor;
    if (tabs.indexOf(cur) < 0) { cur = S.modelVendor = tabs[0] || null; syncUrl(); }  // 粘滞的 vendor 已无定价行：URL 跟着纠正
    var all = S.work.pricing || [];
    var mine = pricingRowsOf(all, cur);
    var fresh = pricingMergeRows(S.view.overridden, S.base.pricing, S.work.pricing, S.view.defaults.pricing);
    body.appendChild(h('div', { class: 'cfg-subpills', role: 'group', 'aria-label': 'Models by vendor' }, tabs.map(function (v) {
      return h('button', {
        type: 'button', class: 'range-btn' + (v === cur ? ' active' : '') + (pricingVendorDirty(v) ? ' cfg-has-dot' : '') + (pricingVendorErr(v) ? ' cfg-has-err' : ''),
        text: modelTabLabel(v), 'data-vendor': v, 'aria-current': v === cur ? 'true' : null, title: modelTabLabel(v) + ' 的定价表',
        onclick: function () { goPill('pricing', v); },
      });
    })));
    var before = [h('p', { class: 'cfg-note', text: '每个 vendor 一个子页签，表内只列 ' + modelTabLabel(cur) + ' 的定价。单价单位为每百万 token；修改后历史用量成本按新价格重算。行序即表内顺序，可拖拽或用 ↑ / ↓ 调整。Label 是 Model Bind 下拉的展示名，留空回落内置 label 或 model 名；本 vendor 原生模型配价后即进 Model Bind 下拉。定价行不可删除：退役模型请下线（不进 Model Bind 下拉，已绑会话保留，成本照常计价）；下线按模型名匹配 Model Bind 目录，忽略日期快照后缀与 . / - 写法差异，同名模型任一行下线即下线。' })];
    if (fresh.length && !S.readonly) {
      before.push(banner('info', '包内默认定价中有 ' + fresh.length + ' 行不在已保存的定价表中（定价表已覆盖默认值，不会自动合入；合并后各归其 vendor 子页签）',
        [btn('合并', function () { S.work.pricing = (S.work.pricing || []).concat(clone(fresh)); changed(); rerender(); }, 'cfg-btn-sm')]));
    }
    var price = function (f) { return function (r) { return r[f] === undefined ? '0' : fmtVal(r[f]); }; };
    var curSpec = { label: 'Currency', description: '整行单价的币种：$ 为 USD，¥ 为 CNY', widget: 'enum', enum: ['USD', 'CNY'] };
    var savedRow = function (i) { return i < (S.base.pricing || []).length; };
    // pricing 行不可删除（Model Bind 目录派生与下线的锚）：已保存行只可下线/上线，vendor/model 不可改名
    var restoreBtn = btn('恢复默认价格', function () {
      var defaults = S.view.defaults.pricing || [];
      var merged = (S.work.pricing || []).map(function (row) {
        var hit = defaults.filter(function (d) { return pricingKey(d) === pricingKey(row); })[0];
        return hit ? clone(hit) : row;
      });
      defaults.forEach(function (d) {
        if (!merged.some(function (row) { return pricingKey(row) === pricingKey(d); })) merged.push(clone(d));
      });
      S.work.pricing = merged;
      changed();
      rerender();
    }, 'cfg-btn-sm', { title: '默认行恢复包内默认价格，自定义行保留（pricing 行不可删除）' });
    // 「隐藏已下线」只影响本页视图（过滤视图，下标原位回填），按浏览器记忆，不是配置；计数按当前 vendor
    var offlineCount = mine.filter(function (r) { return r.online === false; }).length;
    var hideBtn = btn(S.hideOffline ? '显示已下线（' + offlineCount + '）' : '隐藏已下线', function () {
      setHideOffline(!S.hideOffline);
      S.expanded['pricing@' + cur] = null;  // 展开下标是过滤视图内的下标，视图变了就收起
      rerender();
    }, 'cfg-btn-sm', { 'aria-pressed': S.hideOffline ? 'true' : 'false', title: S.hideOffline ? '显示 online=false 的定价行' : '收起 online=false 的定价行（不影响保存内容与 Model Bind）' });
    body.appendChild(listBlock({
      key: 'pricing@' + cur, parts: ['pricing'], specPath: 'pricing', title: 'Pricing', ordered: true, before: before,
      actions: S.readonly ? [hideBtn] : [restoreBtn, hideBtn],
      filter: function (r) { return String(r.vendor || '') === cur && (!S.hideOffline || r.online !== false); },
      deletable: function (item, i) { return !savedRow(i); },
      rowActions: function (item, i) {
        if (S.readonly || !savedRow(i)) return null;
        var off = item.online === false;
        return [btn(off ? '上线' : '下线', function (e) {
          e.stopPropagation();
          var row = S.work.pricing[i];
          if (off) delete row.online; else row.online = false;
          changed();
          rerender();
        }, 'cfg-btn-sm', { title: off ? '重新进入 Model Bind 下拉，新绑定可用' : '不进 Model Bind 下拉；已绑会话保留，成本照常计价' })];
      },
      cols: [
        { label: 'Vendor', w: '--col-vendor', text: function (r) { return prettyName(r.vendor); } },
        { label: 'Model', w: '--col-model', mono: true, text: function (r) { return r.model; } },
        { label: 'Label', w: '--col-name', text: function (r) { return r.label || '–'; } },
        { label: 'Currency', w: '--col-currency', text: entryCurrency },
        { label: 'Status', w: '--col-bool', text: function (r) { return r.online === false ? 'Offline' : 'Online'; } },
        { label: 'Input', w: '--col-price', mono: true, text: price(PRICE_FIELDS[0]) },
        { label: 'Output', w: '--col-price', mono: true, text: price(PRICE_FIELDS[1]) },
        { label: 'Cache W', w: '--col-price', mono: true, text: price(PRICE_FIELDS[2]) },
        { label: 'Cache R', w: '--col-price', mono: true, text: price(PRICE_FIELDS[3]) },
      ],
      fields: function (i) {
        var row = function () { return S.work.pricing[i]; };
        var cur = {
          path: 'pricing.' + i + '.currency', optLabel: function (c) { return c === 'CNY' ? 'CNY ¥' : 'USD $'; },
          get: function () { return entryCurrency(row()); },
          set: function (c) {
            var next = withCurrency(row(), c), orig = (S.base.pricing || [])[i];
            // 改回原币种且金额未变 → 恢复原始写法，dirty 随之清除
            if (orig && entryCurrency(orig) === c && deepEqual(withCurrency(orig, c), next)) next = clone(orig);
            S.work.pricing[i] = next;
            changed();
          },
        };
        var baseFields = itemFields(['pricing'], i, ['vendor', 'model', 'label']);
        // 已保存行的 vendor / model 锁定（identity 键，pricing 行不可删除）；label 可改
        var keys = ['vendor', 'model', 'label'];
        if (savedRow(i)) {
          baseFields = baseFields.map(function (f, k) {
            return keys[k] === 'label' ? f : { spec: f.spec, bind: f.bind, row: function (b) { return field(spec('pricing.*.' + keys[k]), b, true); } };
          });
        }
        return baseFields.concat([{ spec: curSpec, bind: cur }], PRICE_FIELDS.map(function (f) {
          return {
            spec: spec('pricing.*.' + f),
            bind: {
              path: 'pricing.' + i + '.' + f, raw: true,
              get: function () { var e = row(); return e && e[f] !== undefined ? parsePrice(e[f]).amount : '0'; },
              set: function (v) { var e = row(); e[f] = priceText(entryCurrency(e), v === '' ? '0' : v); changed(); },
            },
          };
        }));
      },
      blank: function () { return { vendor: cur || '', model: '', label: '', input_cost_per_mtok: '$0.0', output_cost_per_mtok: '$0.0', cache_write_cost_per_mtok: '$0.0', cache_read_cost_per_mtok: '$0.0' }; },
    }));
  };

  RENDER.native_api = function (body) {
    body.appendChild(sectionHead('Native API', null, [resetBtn('native_api')]));
    var byGroup = {}, order = [];
    S.specs.forEach(function (sp) {
      if (sp.path.indexOf('native_api.') !== 0) return;
      var g = sp.path.split('.')[1];
      if (!byGroup[g]) { byGroup[g] = []; order.push(g); }
      byGroup[g].push(field(sp, bindRoot(sp.path.split('.'))));
    });
    // 三级页签：按 provider（OpenAI / Gemini / Anthropic）
    var tabs = sectionTabs(order.map(function (g) {
      return { id: g, label: prettyName(g), dot: secDirty('native_api.' + g), err: secErr('native_api.' + g) };
    }), 'Native API providers');
    if (tabs.el) body.appendChild(tabs.el);
    order.forEach(function (g) { if (g === tabs.active) body.appendChild(group(null, byGroup[g])); });
  };

  RENDER.antigravity_gateway = function (body) {
    body.appendChild(sectionHead('Antigravity Gateway', null, [resetBtn('antigravity_gateway')]));
    var fields = [];
    S.specs.forEach(function (sp) {
      if (sp.path.indexOf('antigravity_gateway.') !== 0) return;
      fields.push(field(sp, bindRoot(sp.path.split('.'))));
    });
    body.appendChild(group('antigravity', fields));
  };

  RENDER.session_policies = function (body) {
    var parts = ['session_policies'];
    body.appendChild(sectionHead('Sessions', null, [resetBtn('session_policies')]));
    // 二级页签：Policies › Bindable Models › Title Bindings › Exempt Prefixes
    var tabs = sectionTabs([
      { id: 'policies', label: 'Policies', dot: secDirty('session_policies.policies'), err: secErr('session_policies.policies') },
      { id: 'bindable', label: 'Bindable Models', dot: secDirty('session_policies.bindable_models'), err: secErr('session_policies.bindable_models'),
        title: 'Model Bind 下拉的显式定制层；留空 = 不做定制（内置目录与 Pricing 照常生效）' },
      { id: 'bindings', label: 'Title Bindings', dot: secDirty('session_policies.title_vendor_bindings'), err: secErr('session_policies.title_vendor_bindings') },
      { id: 'exempt', label: 'Exempt Prefixes', dot: secDirty('session_policies.title_exempt_prefixes'), err: secErr('session_policies.title_exempt_prefixes'),
        title: '标题豁免前缀：命中的标题不参与 Title Bindings 自动绑定' },
    ], 'Session policy sections');
    if (tabs.el) body.appendChild(tabs.el);
    var blocks = {
      policies: function () { return listBlock({
        key: 'policies', parts: parts.concat(['policies']), specPath: 'session_policies.policies', title: 'Policies', ordered: true,
        cols: [
          { label: 'Name', w: '--col-name', text: function (r) { return r.name; } },
          { label: 'Session Keys', w: '--col-list', mono: true, text: function (r) { return (r.match && r.match.session_keys) || []; } },
          { label: 'Tiers', w: '--col-list', text: function (r) { return r.tiers || []; } },
          { label: 'Model', w: '--col-model', mono: true, text: function (r) { return r.model || '–'; } },
        ],
        fields: function (i) { return itemFields(parts.concat(['policies']), i, ['name', 'match.session_keys', 'match.client_category', 'tiers', 'model']); },
        blank: function () { return { name: '', match: { session_keys: [] }, tiers: [], model: null }; },
      }); },
      bindable: function () { return listBlock({
        key: 'bindable', parts: parts.concat(['bindable_models']), specPath: 'session_policies.bindable_models',
        title: 'Bindable Models', ordered: true,
        cols: [
          { label: 'Label', w: '--col-name', text: function (r) { return r.label; } },
          { label: 'Model', w: '--col-model', mono: true, text: function (r) { return r.model; } },
          { label: 'Tiers', w: '--col-list', text: function (r) { return r.tiers || []; } },
          { label: 'Excl', w: '--col-bool', text: function (r) { return r.exclude ? 'Yes' : 'No'; } },
        ],
        fields: function (i) { return itemFields(parts.concat(['bindable_models']), i, ['label', 'model', 'tiers', 'exclude']); },
        blank: function () { return { label: '', model: '', tiers: [], exclude: false }; },
      }); },
      bindings: function () { return listBlock({
        key: 'bindings', parts: parts.concat(['title_vendor_bindings']), specPath: 'session_policies.title_vendor_bindings',
        title: 'Title Bindings', ordered: true,
        cols: [
          { label: 'Prefix', w: '--col-pattern', mono: true, text: function (r) { return r.prefix; } },
          { label: 'Vendor', w: '--col-vendor', text: function (r) { return prettyName(r.vendor); } },
        ],
        fields: function (i) { return itemFields(parts.concat(['title_vendor_bindings']), i, ['prefix', 'vendor']); },
        blank: function () { return { prefix: '', vendor: '' }; },
      }); },
      exempt: function () { return group(null, [field(spec('session_policies.title_exempt_prefixes'), bindRoot(['session_policies', 'title_exempt_prefixes']))]); },
    };
    body.appendChild(blocks[tabs.active]());
  };

  // ── Clients 接入注册表 ────────────────────────────────────
  // 只读展示 + PI 一键写入；无 schema 字段，不参与保存/预检管线
  var clientsState = null;
  function clientsRequest(method, url, body) {
    var headers = { 'X-Coding-Proxy-Admin': token() || '' };
    var init = { method: method, headers: headers, cache: 'no-store', credentials: 'same-origin' };
    if (body !== undefined) { headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
    return fetch(url, init).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) { return { status: res.status, data: data || {} }; });
    });
  }
  function copyText(text, el) {
    navigator.clipboard.writeText(text).then(function () {
      el.classList.add('copied'); el.textContent = '已复制';
      setTimeout(function () { el.classList.remove('copied'); el.textContent = '复制'; }, 1500);
    }, function () { /* 剪贴板不可用时保持原样 */ });
  }
  function clientCodeBlock(name, art) {
    return h('div', { class: 'cfg-client-artifact' }, [
      h('div', { class: 'cfg-field-label' }, [h('span', { text: name })]),
      h('div', { class: 'cfg-client-code' }, [
        h('pre', { class: 'cfg-client-pre', text: art.code }),
        btn('复制', function () { copyText(art.code, this); }, 'cfg-btn-sm cfg-client-copy'),
      ]),
      art.hint ? h('p', { class: 'cfg-note', text: art.hint }) : null,
    ]);
  }
  function piStateBadge(fs) {
    if (!fs) return null;
    if (fs.configured) return badge('已接入', 'ok', 'models.json 已指向本代理');
    if (fs.exists) return badge('未接入', 'warn', 'models.json 存在但未指向本代理');
    return badge('未配置', 'muted', 'models.json 尚不存在');
  }
  function loadClients() {
    clientsRequest('GET', '/api/dashboard/clients').then(function (r) {
      if (r.status === 200) { clientsState = r.data; if (S.pill === 'clients') rerender(); return; }
      clientsState = { error: r.status === 401 ? '管理 token 无效' : ('加载失败（HTTP ' + r.status + '）') };
      if (S.pill === 'clients') rerender();
    });
  }
  function clientSetupBtn(c) {
    if (c.category !== 'pi') return null;
    return btn('写入 models.json', function () {
      clientsRequest('POST', '/api/dashboard/clients/pi/setup').then(function (r) {
        if (r.status === 200) {
          clientsState = null; loadClients();
          S.notice = { kind: 'ok', text: r.data.changed ? 'models.json 已更新' : 'models.json 已是目标状态，未改动', lines: [r.data.state && r.data.state.path, r.data.backup ? ('备份: ' + r.data.backup) : null].filter(Boolean) };
          rerender();
          return;
        }
        S.notice = { kind: 'err', text: errText(r.data) || ('写入失败（HTTP ' + r.status + '）') };
        rerender();
      });
    }, 'cfg-btn-sm');
  }
  RENDER.clients = function (body) {
    body.appendChild(sectionHead('Clients', null, []));
    body.appendChild(h('p', { class: 'cfg-note', text: 'Coding Agent 客户端接入本代理的配置产物与状态；用量按 User-Agent 自动归因（client_category），无需额外上报。' }));
    if (!clientsState) {
      body.appendChild(h('p', { class: 'cfg-note', text: '加载中…' }));
      loadClients();
      return;
    }
    if (clientsState.error) {
      body.appendChild(banner('err', clientsState.error));
      return;
    }
    // 每个客户端一个子页签；Antigravity 网关配置归属 Clients：它本质上也是一种客户端接入方式（antigravity 客户端 → 本代理网关）
    var cats = clientsState.clients.map(function (c) { return c.category; });
    cats.push('antigravity_gateway');
    if (cats.indexOf(S.client) < 0) S.client = cats[0];
    var labels = { antigravity_gateway: 'Antigravity Gateway' };
    clientsState.clients.forEach(function (c) { labels[c.category] = c.label; });
    body.appendChild(h('div', { class: 'cfg-subpills', role: 'group', 'aria-label': 'Clients' }, cats.map(function (t) {
      return h('button', {
        type: 'button', class: 'range-btn' + (S.client === t ? ' active' : ''), text: labels[t], 'data-vendor': t,
        'aria-current': S.client === t ? 'true' : null, onclick: function () { goClient(t); },
      });
    })));
    if (S.client === 'antigravity_gateway') { RENDER.antigravity_gateway(body); return; }
    var c = clientsState.clients.filter(function (x) { return x.category === S.client; })[0];
    if (!c) return;
    var card = h('div', { class: 'cfg-client-card' }, [sectionHead(c.label, null, [piStateBadge(c.file_state), clientSetupBtn(c), h('a', { class: 'cfg-client-docs', href: c.docs_url, target: '_blank', rel: 'noreferrer', text: '文档 ↗' })])]);
    card.appendChild(h('p', { class: 'cfg-note', text: '会话归因: ' + c.session_attribution }));
    Object.keys(c.artifacts || {}).forEach(function (k) { card.appendChild(clientCodeBlock(k, c.artifacts[k])); });
    body.appendChild(card);
  };

  RENDER.system = function (body) {
    var v = S.view;
    body.appendChild(sectionHead('System', null, []));
    body.appendChild(h('p', { class: 'cfg-note', text: 'Bootstrap 字段只读：修改请运行 coding-proxy config set <path> <value>，重启后生效。Google Secret 例外：可在此更改，仅用于 CLI 登录流程（auth login、start 自动登录），不影响运行中的代理。' }));
    var groups = [], byGroup = {}, groupPaths = {};
    S.specs.forEach(function (sp) {
      var section = sp.path.split('.')[0];
      if (['server', 'logging', 'database', 'auth'].indexOf(section) < 0) return;
      (groupPaths[sp.group || section] = groupPaths[sp.group || section] || []).push(sp.path);
      var g = sp.group || section;
      if (!byGroup[g]) { byGroup[g] = []; groups.push(g); }
      if (sp.widget === 'secret') { byGroup[g].push(field(sp, { path: sp.path, get: function () { return null; } })); return; }
      var value = getIn(v.values, sp.path.split('.'));
      var src = (v.sources || {})[sp.path] || ((v.overridden || []).indexOf(section) >= 0 ? 'store' : 'default');
      byGroup[g].push(formRow(sp, sp.path, function (id) { return h('span', { id: id, class: 'cfg-ro cfg-trunc', text: fmtVal(value) }); },
        [badge(src.toUpperCase(), src === 'default' ? 'muted' : 'info', '值来源：' + src)]));
    });
    var groupsErr = function (g) { return (groupPaths[g] || []).some(errorAt); };
    // 二级页签：Server › Logging › Database › Auth › Migration
    var tabs = sectionTabs(groups.concat(['Migration', 'History']).map(function (g) {
      var err = g === 'Migration' ? (v.errors || []).length > 0 : groupsErr(g);
      return { id: g.toLowerCase(), label: g, err: err, title: g === 'Migration' ? '配置来源模式、生效方式、覆盖项与启动提示' : (g === 'History' ? '配置变更历史与一键回滚' : null) };
    }), 'System sections');
    if (tabs.el) body.appendChild(tabs.el);
    var migration = null;
    var info = function (label, desc, kids) {
      return formRow({ label: label, description: desc }, null, function () { return h('div', { class: 'cfg-ro-list' }, kids); });
    };
    var list = function (items, empty) {
      return items.length ? items.map(function (t) { return h('div', { class: 'cfg-trunc', text: t }); }) : [h('span', { class: 'cfg-note', text: empty })];
    };
    migration = group('Migration', [
      info('Mode', '配置来源模式', [badge(v.mode, v.mode === 'store' ? 'ok' : v.mode === 'defaults' ? 'info' : 'err'), ' ', MODE_TEXT[v.mode] || '']),
      info('Apply', '保存后的生效方式', [v.apply_supported ? '保存即在线生效（generation swap）' : '保存后需重启生效']),
      info('Overridden', '已在 config.db 中覆盖默认值的 section', list(v.overridden || [], '无（全部为包内默认值）')),
      info('Notices', '启动与迁移提示（如旧 YAML 的处理建议）', list(v.notices || [], '无')),
      info('Errors', '启动或加载时的配置错误', list((v.errors || []).map(function (e) { return (locToPath(e.loc) || '<root>') + '：' + e.msg; }), '无')),
    ]);
    var current = tabs.active.charAt(0).toUpperCase() + tabs.active.slice(1);
    if (current === 'History') { RENDER.history(body); return; }
    body.appendChild(current === 'Migration' ? migration : group(null, byGroup[current] || []));
  };

  // ── 变更历史与一键回滚（System › History，#286）─────────────────
  // 每次成功写入（Dashboard 保存 / CLI / Overview 运行时调整写穿）记一条，只保留最近 50 条；
  // 快照只含非密钥 section，回滚不动密钥与 bootstrap 字段。「回到此版」= 该条目之后的配置，
  // 「撤销」= 该条目之前的配置（更旧一条的快照；没有则恢复默认）。
  RENDER.history = function (body) {
    body.appendChild(sectionHead('History', null, [
      btn('刷新', function () { S.history = null; rerender(); }, 'cfg-btn-sm', { 'aria-label': '刷新变更历史' }),
    ]));
    body.appendChild(h('p', { class: 'cfg-note', text: '每次保存（Dashboard / CLI / 运行时调整）记一条，保留最近 50 条。回滚只还原可编辑 section 的配置值，不改动密钥与需重启的 bootstrap 字段；回滚本身也会记一条。' }));
    if (!S.history) {
      body.appendChild(h('p', { class: 'cfg-note', text: '加载中…' }));
      apiRequest('GET', '/api/config/history?limit=50').then(function (r) {
        if (r.status !== 200) { S.history = []; S.notice = { kind: 'err', text: '加载变更历史失败（HTTP ' + r.status + '）' }; }
        else S.history = r.data.history || [];
        rerender();
      }, function () { S.history = []; S.notice = { kind: 'err', text: '加载变更历史失败：网络错误' }; rerender(); });
      return;
    }
    if (!S.history.length) {
      body.appendChild(h('p', { class: 'cfg-note', text: '暂无变更记录。' }));
      return;
    }
    var rows = S.history.map(function (e, i) {
      var what = e.sections.map(sectionLabel).concat(e.secret_paths.map(function (p) { return '密钥 ' + p; }));
      var actions = [];
      if (!S.readonly) {
        if (i > 0 && e.diff.length) actions.push(btn('回到此版', function () { rollbackTo(e, 'after'); }, 'cfg-btn-sm', { 'aria-label': '回到 #' + e.id + ' 之后的配置' }));
        actions.push(btn('撤销', function () { rollbackTo(e, 'before'); }, 'cfg-btn-sm', { 'aria-label': '撤销 #' + e.id + ' 这次的变更' }));
      }
      return h('tr', { 'data-path': 'history.' + e.id }, [
        h('td', { class: 'cfg-trunc', text: '#' + e.id }),
        h('td', { class: 'cfg-trunc', text: fmtHistoryTime(e.at) }),
        h('td', { class: 'cfg-trunc', title: e.actor, text: e.actor }),
        h('td', { class: 'cfg-trunc', title: what.join('、'), text: what.join('、') || '（无 section 变化）' }),
        h('td', { class: 'cfg-trunc', text: e.diff.length ? ('与当前不同：' + e.diff.map(sectionLabel).join('、')) : '与当前一致' }),
        h('td', { class: 'cfg-cell-actions' }, actions),
      ]);
    });
    body.appendChild(table([
      { label: '#', w: '--col-order' }, { label: 'Time', w: '--col-state' }, { label: 'By', w: '--col-vendor' },
      { label: 'Changed', w: '--col-pattern' }, { label: 'vs Current', w: '--col-pattern' },
    ], rows, 'history'));
  };
  function fmtHistoryTime(iso) {
    try { var d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString(); } catch (e) { return iso; }
  }
  function rollbackTo(entry, mode) {
    var verb = mode === 'before' ? '撤销 #' + entry.id + ' 这次的变更' : '回到 #' + entry.id + ' 之后的配置';
    apiRequest('GET', '/api/config/history/' + entry.id + '?mode=' + mode).then(function (r) {
      var changes = (r.status === 200 && r.data.changes) || [];
      var editable = changes.filter(function (c) { return c.editable; });
      askConfirm({
        title: verb,
        danger: true,
        confirmText: '回滚',
        body: editable.length ? '将写回 ' + editable.length + ' 个 section：' + editable.map(function (c) { return sectionLabel(c.section); }).join('、') + '。' : '目标 section 与当前一致，无需回滚。',
        diff: [{ title: '将写回的 section（当前 → 目标；— 为默认值）', rows: editable.map(function (c) { return { label: sectionLabel(c.section), before: fmtVal(c.current), after: fmtVal(c.target) }; }) }],
      }, function () {
        S.saving = true; updateDirty();
        apiRequest('POST', '/api/config/history/' + entry.id + '/rollback?mode=' + mode).then(function (res) {
          S.saving = false;
          if (res.status !== 200) {
            S.notice = { kind: 'err', text: '回滚失败（HTTP ' + res.status + '）' + (errText(res.data) ? '：' + errText(res.data) : '') };
            rerender(); return;
          }
          var d = res.data;
          S.notice = { kind: 'ok', text: verb + ' 已完成', lines: (d.reset_runtime || []).concat([d.applied ? '已在线生效' : ('尚未生效：' + (d.apply_error || '需重启'))]) };
          S.history = null;
          load();
        }, function () { S.saving = false; S.notice = { kind: 'err', text: '回滚请求失败：网络错误' }; rerender(); });
      });
    });
  }
  // ── Dirty / 错误 / 保存 ───────────────────────────────────
  function isDirty() { return !!S.view && (dirtySections(S.base, S.work).length > 0 || activeOps(S.ops).length > 0); }
  function changed() { if (S.notice && S.notice.kind === 'ok') S.notice = null; updateDirty(); }
  function affectedSections() {
    var set = {};
    dirtySections(S.base, S.work).forEach(function (s) { set[s] = true; });
    activeOps(S.ops).forEach(function (p) { set[p.split('.')[0]] = true; });
    return Object.keys(set);
  }
  function updateDirty() {
    var dirty = isDirty(), tab = document.getElementById('tab-btn-config');
    if (tab) tab.classList.toggle('cfg-dirty', dirty);
    if (!S.root || !S.view) return;
    // 保存进行中（含确认框与重载）冻结表单：期间的编辑会被随后的整体重载覆盖
    var body = S.root.querySelector('.cfg-body');
    if (body) {
      ['inert', 'aria-busy'].forEach(function (a) { if (S.saving) body.setAttribute(a, a === 'inert' ? '' : 'true'); else body.removeAttribute(a); });
    }
    Array.prototype.forEach.call(S.root.querySelectorAll('.cfg-toolbar .cfg-btn'), function (b) { b.disabled = S.saving; });
    var pills = {};
    affectedSections().forEach(function (s) { pills[pillOf(s)] = true; });
    var errs = {};
    S.errors.forEach(function (e) { errs[pillOf(locToPath(e.loc))] = true; });
    Array.prototype.forEach.call(S.root.querySelectorAll('.cfg-pills .range-btn'), function (b) {
      b.classList.toggle('cfg-has-dot', !!pills[b.getAttribute('data-pill')]);
      b.classList.toggle('cfg-has-err', !!errs[b.getAttribute('data-pill')]);
    });
    // 二级页签圆点：仅 Vendors 页的 vendor 子页签按 vendorDirty 判定（三级页签的圆点随渲染计算）
    Array.prototype.forEach.call(S.root.querySelectorAll('.cfg-body[data-path="vendors"] .cfg-subpills .range-btn[data-vendor]'), function (b) {
      var v = b.getAttribute('data-vendor');
      if (v === TIERS_SUB) return;
      b.classList.toggle('cfg-has-dot', vendorDirty(v));
    });
    var bar = S.root.querySelector('.cfg-savebar');
    if (bar) fillSaveBar(bar);
  }
  function sectionLabel(s) {
    if (s === 'antigravity_gateway') return 'Clients › Antigravity Gateway';
    if (s === 'native_api') return 'Vendors › Native API';
    if (s === 'tiers') return 'Vendors › Tiers';
    if (s === 'session_policies') return 'Sessions';
    if (s === 'model_mapping') return 'Vendors › Model Mapping';
    for (var i = 0; i < PILLS.length; i++) if (PILLS[i][0] === s) return PILLS[i][1];
    return s;
  }
  // 待保存范围的可读名称：vendors / pricing 细到具体 vendor，其余用 pill 名
  function scopeText() {
    return affectedSections().map(function (s) {
      if (s === 'model_mapping') {  // 拆到各 vendor 子页签：点名涉及的 vendor（全部 vendor 都涉及 = All）
        var mv = vendorTypes().filter(function (t) { return mappingDirtyFor(t); });
        var who = mv.length === vendorTypes().length ? 'All' : mv.slice(0, 3).map(prettyName).join('、') + (mv.length > 3 ? ' 等' : '');
        return 'Vendors › Model Mapping' + (who ? '（' + who + '）' : '');
      }
      if (s === 'pricing') {  // 拆到各 vendor 子页签：点名有改动的 vendor
        var pv = modelTabs().filter(pricingVendorDirty);
        return sectionLabel(s) + (pv.length ? ' › ' + pv.slice(0, 3).map(modelTabLabel).join('、') + (pv.length > 3 ? ' 等 ' + pv.length + ' 个' : '') : '');
      }
      if (s !== 'vendors') return sectionLabel(s);
      var seen = {};
      var vs = (S.base.vendors || []).concat(S.work.vendors || []).map(function (v) { return v.vendor; })
        .filter(function (t) { return !seen[t] && (seen[t] = true) && vendorDirty(t); });
      activeOps(S.ops).forEach(function (p) { var m = /^vendors\.([^.]+)\./.exec(p); if (m && vs.indexOf(m[1]) < 0) vs.push(m[1]); });
      return vs.length ? 'Vendors › ' + vs.slice(0, 3).map(prettyName).join('、') + (vs.length > 3 ? ' 等 ' + vs.length + ' 个' : '') : 'Vendors';
    }).join('、');
  }
  function renderSaveBar() { var bar = h('div', { class: 'cfg-savebar', role: 'region', 'aria-label': 'Save changes' }); fillSaveBar(bar); return bar; }
  // 保存栏是唯一的保存结果反馈面（顶部 Banner 只留模式类提示）；结果不自动消失，由用户关闭或在下一次编辑时清除
  function fillSaveBar(bar) {
    var dirty = isDirty(), n = countChangedFields(S.base, S.work, S.ops);
    var hadFocus = !!(document.activeElement && bar.contains && bar.contains(document.activeElement));
    bar.hidden = !dirty && !S.errors.length && !S.notice && !S.undo;
    bar.className = 'cfg-savebar' + (S.notice ? ' cfg-savebar-' + S.notice.kind : '');
    clear(bar);
    var msg = h('div', { class: 'cfg-savebar-msg' });
    if (S.notice) {
      msg.appendChild(h('div', { class: 'cfg-result', tabindex: '-1' }, [h('span', { class: 'cfg-result-dot', 'aria-hidden': 'true' }), h('span', { text: S.notice.text })]
        .concat((S.notice.lines || []).map(function (l) { return h('div', { class: 'cfg-note cfg-trunc', text: l, title: l }); }))));
    }
    if (S.undo) msg.appendChild(h('div', { class: 'cfg-undo' }, [h('span', { class: 'cfg-trunc', text: S.undo.label, title: S.undo.label }), h('button', { type: 'button', class: 'cfg-link', text: '撤销', onclick: undoLast, disabled: S.saving })]));
    if (dirty) msg.appendChild(h('div', { class: 'cfg-scope', text: '待保存：' + scopeText() + '（' + n + ' 处）' }));
    if (S.errors.length) {
      msg.appendChild(h('ul', { class: 'cfg-savebar-errors' }, S.errors.slice(0, 8).map(function (e) {
        var p = locToPath(e.loc);
        return h('li', { class: 'cfg-trunc' }, h('button', { type: 'button', class: 'cfg-link', text: (p ? labelOf(p) : '<root>') + '：' + e.msg, title: p, onclick: function () { focusError(p); } }));
      }).concat(S.errors.length > 8 ? [h('li', { text: '…共 ' + S.errors.length + ' 个错误' })] : [])));
    }
    var acts = [];
    if (S.notice && !dirty) acts.push(btn('关闭', function () { S.notice = null; updateDirty(); }, 'cfg-btn-sm'));
    if (dirty || S.errors.length) {
      acts.push(btn('放弃修改', discard, '', { disabled: !dirty || S.saving }));
      acts.push(btn(S.confirming ? '等待确认…' : S.saving ? '保存中…' : '保存', onSave, 'cfg-btn-primary', { disabled: !dirty || S.saving || S.readonly }));
    }
    add(bar, [msg].concat(acts));
    // 保存栏每次整体重建：原先落在栏内的焦点（通常是「保存」按钮）跟着回来；
    // 栏里已没有可聚焦控件（如点「关闭」后隐藏）时落到当前激活的 pill，而不是掉回 body
    if (hadFocus) {
      var b = bar.querySelector('.cfg-btn-primary') || bar.querySelector('.cfg-btn');
      if (b && b.focus) b.focus();
      else if (S.root) { var p = S.root.querySelector('.cfg-pills .range-btn.active'); if (p && p.focus) p.focus(); }
    }
  }
  function discard() {
    askConfirm({ title: '放弃修改？', body: '将丢弃全部未保存的修改，已保存的配置不受影响。', confirmText: '放弃修改', danger: true }, function () {
      EDITABLE.forEach(function (s) { S.work[s] = clone(S.base[s]); });
      S.ops = {};
      S.errors = [];
      S.undo = null;
      S.focusTo = function () { return S.root.querySelector('.cfg-pills .range-btn.active'); };
      rerender();
    });
  }
  // 撤销快照指向工作副本里的位置：重载替换了它所在的 section 就作废
  function clearUndo(sections) {
    if (S.undo && (!sections || sections.indexOf(S.undo.section) >= 0)) S.undo = null;
  }
  // 单级撤销：只恢复被移除的对象本身并插回原位，不影响其后的其它编辑
  function undoLast() {
    var u = S.undo;
    if (!u || S.saving) return; // 保存进行中载荷已定稿，此时撤销会被随后的重载覆盖
    S.undo = null;
    if (u.kind === 'row') {
      var a = getIn(S.work, u.parts);
      if (!Array.isArray(a)) { a = []; setIn(S.work, u.parts, a); }
      a.splice(Math.min(u.index, a.length), 0, clone(u.item));
      if (typeof S.expanded[u.key] === 'number' && S.expanded[u.key] >= u.index) S.expanded[u.key] += 1; // 展开行跟着后移
      S.focusTo = function () {
        var rs = S.root.querySelectorAll('.ft-table-wrap[data-path="' + u.parts.join('.') + '"] .cfg-list-row');
        var r = rs[Math.min(u.index, rs.length - 1)];
      return r ? r.querySelector('.cfg-btn-sm') : false;
      };
    } else if (u.kind === 'fn') {
      u.run();
      S.focusTo = function () { return S.root.querySelector('.cfg-row[data-path="' + u.path + '"] [data-map-add]'); };
    } else if (u.kind === 'vendor') {
      if (findVendor(S.work.vendors, u.vendor.vendor)) { changed(); rerender(); return; } // 期间已重新添加，不再插入
      S.work.vendors = S.work.vendors || [];
      S.work.vendors.splice(Math.min(u.index, S.work.vendors.length), 0, clone(u.vendor));
      if (u.tierIndex >= 0 && Array.isArray(S.work.tiers) && S.work.tiers.indexOf(u.vendor.vendor) < 0) S.work.tiers.splice(Math.min(u.tierIndex, S.work.tiers.length), 0, u.vendor.vendor);
      S.focusTo = function () { return S.root.querySelector('.cfg-subpills .range-btn[data-vendor="' + u.vendor.vendor + '"]'); };
    }
    changed();
    rerender();
  }
  // 错误路径 → 所属三级页签（定位到出错模块）；无对应页签返回 null 走默认首个
  function secForPath(path) {
    var p = String(path || '').split('.');
    if (p[0] === 'model_mapping') return 'model_mapping';
    if (p[0] === 'session_policies') return { policies: 'policies', bindable_models: 'bindable', title_vendor_bindings: 'bindings', title_exempt_prefixes: 'exempt' }[p[1]] || null;
    if (p[0] === 'native_api' && p[1]) return p[1];
    if (['server', 'logging', 'database', 'auth'].indexOf(p[0]) >= 0) return p[0];
    if (p[0] === 'vendors' && p[1]) { S.vendor = p[1]; return vendorSecOfPath(p.slice(2).join('.')); }
    return null;
  }
  function focusError(path) {
    S.pill = pillOf(path);
    var parts = path.split('.');
    if (parts[0] === 'vendors' && parts[1]) S.vendor = parts[1];
    S.sec = secForPath(path);
    if (/^\d+$/.test(parts[1])) S.expanded[parts[0]] = Number(parts[1]);
    if (parts[0] === 'session_policies' && /^\d+$/.test(parts[2])) S.expanded[parts[1] === 'policies' ? 'policies' : 'bindings'] = Number(parts[2]);
    // 定位行按 vendor 拆表：先切到该行 vendor 的子页签，展开下标是过滤视图内的下标（隐藏已下线会遮住出错行，先恢复显示）
    if (parts[0] === 'pricing' && /^\d+$/.test(parts[1])) {
      var row = (S.work.pricing || S.base.pricing || [])[Number(parts[1])];
      if (row) {
        var v = String(row.vendor || '');
        if (modelTabs().indexOf(v) < 0) v = null;
        if (S.hideOffline && row.online === false) setHideOffline(false);
        S.modelVendor = v || modelTabs()[0] || null;
        var view = (S.work.pricing || []).filter(function (r) { return String(r.vendor || '') === S.modelVendor && (!S.hideOffline || r.online !== false); });
        S.expanded['pricing@' + S.modelVendor] = view.indexOf(row);
        delete S.expanded.pricing;
      }
    }
    rerender();
    var el = S.root.querySelector('.cfg-invalid');
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'center' });
  }
  function applyErrors() {
    var nodes = {};
    Array.prototype.forEach.call(S.root.querySelectorAll('[data-path]'), function (el) { nodes[el.getAttribute('data-path')] = el; });
    S.errors.forEach(function (e) {
      var path = locToPath(e.loc), cands = pathCandidates(path);
      for (var i = 0; i < cands.length; i++) {
        var el = nodes[cands[i]];
        if (!el) continue;
        el.classList.add('cfg-invalid');
        // 表单行：错误写在控件下方；表格行仅标红；容器（section / 表格）：带路径置顶
        var card = el.tagName === 'TR' && el.nextElementSibling && el.nextElementSibling.querySelector('.cfg-detail');
        if (el.classList.contains('cfg-row')) el.querySelector('.cfg-control').appendChild(h('div', { class: 'cfg-err', text: e.msg }));
        else if (card) card.insertBefore(h('div', { class: 'cfg-err', text: e.msg }), card.firstChild);
        else if (el.tagName !== 'TR') el.insertBefore(h('div', { class: 'cfg-err', text: path + '：' + e.msg }), el.firstChild);
        return;
      }
    });
  }
  function fetchStatus() {
    return fetch('/api/status', { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }
  // 具体路径 → 注册表 spec（vendors 的 vendor 段与列表下标泛化为 *）
  function specFor(path) {
    var parts = String(path).split('.');
    if (S.specMap[path]) return S.specMap[path];
    for (var i = 1; i < parts.length; i++) {
      if (parts[0] === 'vendors' ? i !== 1 : !/^\d+$/.test(parts[i])) continue;
      var hit = S.specMap[parts.slice(0, i).concat(['*'], parts.slice(i + 1)).join('.')];
      if (hit) return hit;
    }
    return null;
  }
  function labelOf(path) {
    var parts = String(path).split('.'), sp = specFor(path);
    if (parts[0] === 'vendors') return (sp ? sp.label : parts[parts.length - 1]) + '（' + prettyName(parts[1]) + '）';
    return sp ? sp.label : parts[parts.length - 1];
  }
  function rowTitleOf(sec, row) {
    var ks = ROW_KEY[sec] || [], sub = sec.split('.').slice(1);
    return (sub.length ? sub.join(' › ') + ' › ' : '') + (ks.length ? ks.map(function (k) { return k === 'vendor' ? prettyName(row[k]) : String(row[k]); }).join(' / ') : fmtVal(row));
  }
  // 保存后果清单：每一项都来自可预判的运行时状态或本次载荷；非空才弹确认框
  function saveImpactList(payload, status) {
    var secretFields = {};
    S.specs.forEach(function (sp) {
      if (sp.widget !== 'secret' || !sp.vendors) return;
      sp.vendors.forEach(function (t) { (secretFields[t] = secretFields[t] || []).push(sp.path.split('.').pop()); });
    });
    var cleared = predictClearedSecrets({
      base: S.base, work: S.work, defaults: S.view.defaults, secrets: S.view.secrets, ops: S.ops, secretFields: secretFields,
      targetDefaults: { base_url: dflt('vendors.*.base_url'), token_url: dflt('vendors.*.token_url') },
    });
    return saveImpact({ payload: payload, base: S.base, work: S.work, view: S.view, status: status, cleared: cleared, chain: enabledChain() });
  }
  function impactLines(impact, payload) {
    var l = function (a) { return a.join('、'); };
    return impact.map(function (it) {
      if (it.code === 'secrets') return '密钥：' + l(it.paths.map(function (p) { var op = payload.secret_ops[p]; return op.op === 'set' ? '设置 ' + labelOf(p) : op.op === 'clear' ? '清空 ' + labelOf(p) : labelOf(p) + ' 改用环境变量 ' + ((S.view.secrets[p] || {}).default_env || ''); }));
      if (it.code === 'cleared') return '目标地址已变更，保存后将清空密钥（需重新设置）：' + l(it.paths.map(labelOf));
      if (it.code === 'inflight') return it.n + ' 个请求正在进行，会在旧实例上完成后切到新配置';
      if (it.code === 'breaker') return '熔断状态将重置：' + l(it.names.map(prettyName));
      if (it.code === 'ratelimit') return '限流状态将重置：' + l(it.names.map(prettyName));
      if (it.code === 'quota') return '配额超限状态将按用量数据库重建：' + l(it.names.map(prettyName));
      if (it.code === 'tiers') return '运行中的优先级与保存的 Tiers 不同，保存后以 Tiers 为准';
      if (it.code === 'pending') return '上次保存后尚未生效的 section 会一并生效：' + l(it.sections.map(sectionLabel));
      if (it.code === 'removed') return '移除 vendor（同时移出 Tiers 链路）：' + l(it.vendors.map(prettyName));
      return it.code;
    });
  }
  function diffBlock(groups) {
    var rows = [];
    groups.forEach(function (g) {
      rows.push(h('div', { class: 'cfg-diff-group-title', text: g.title }));
      g.rows.forEach(function (r) {
        rows.push(h('div', { class: 'cfg-diff-row' }, [h('span', { class: 'cfg-diff-label cfg-trunc', text: r.label, title: r.label }),
          h('span', { class: 'cfg-diff-val' }, r.added ? [h('ins', { text: '新增' })] : r.removed ? [h('del', { text: '移除' })] : [h('del', { text: r.before }), ' → ', h('ins', { text: r.after })])]));
      });
    });
    var block = h('div', { class: 'cfg-dialog-block cfg-dialog-diff' }, [h('div', { class: 'cfg-group-title', text: '将保存的修改' })]);
    if (rows.length > 8) block.appendChild(h('details', {}, [h('summary', { text: '共 ' + groups.reduce(function (n, g) { return n + g.rows.length; }, 0) + ' 处，展开查看' })].concat(rows)));
    else rows.forEach(function (r) { block.appendChild(r); });
    return block;
  }
  // 页面内确认框；不支持 <dialog> 的环境回退到 window.confirm 并同步执行
  function askConfirm(o, onOk, onCancel) {
    if (typeof window.HTMLDialogElement !== 'function') {
      var text = o.title + (o.body ? '\n\n' + o.body : '') + (o.impacts && o.impacts.length ? '\n\n保存后会发生：\n- ' + o.impacts.join('\n- ') : '');
      if (window.confirm(text)) onOk(); else if (onCancel) onCancel();
      return;
    }
    var bodyId = 'cfg-dlg-' + (++uid) + '-body', impactId = 'cfg-dlg-' + uid + '-impact';
    var described = [o.body ? bodyId : null, o.impacts && o.impacts.length ? impactId : null].filter(Boolean).join(' ');
    // 破坏性确认用 alertdialog；正文与后果清单挂到 aria-describedby，焦点落在「取消」时也会被读出
    var opener = document.activeElement, dlg = h('dialog', { class: 'cfg-dialog', 'aria-label': o.title, role: o.danger ? 'alertdialog' : null, 'aria-describedby': described || null });
    var close = function (ok) {
      dlg.close(); dlg.remove();
      if (ok) onOk();
      else if (onCancel) onCancel();
      else if (opener && opener.focus) opener.focus();
    };
    var kids = [h('div', { class: 'cfg-section-title', text: o.title })];
    if (o.body) kids.push(h('p', { class: 'cfg-dialog-text', id: bodyId, text: o.body }));
    if (o.impacts && o.impacts.length) kids.push(h('div', { class: 'cfg-dialog-block cfg-dialog-impact', id: impactId }, [h('div', { class: 'cfg-group-title', text: '保存后会发生' }),
      h('ul', {}, o.impacts.map(function (l) { return h('li', { text: l }); }))]));
    if (o.diff && o.diff.length) kids.push(diffBlock(o.diff));
    kids.push(h('div', { class: 'cfg-actions' }, [btn('取消', function () { close(false); }),
      btn(o.confirmText || '确认', function () { close(true); }, 'cfg-btn-primary' + (o.danger ? ' cfg-btn-danger-solid' : ''))]));
    add(dlg, kids);
    dlg.addEventListener('cancel', function (e) { e.preventDefault(); close(false); });
    document.body.appendChild(dlg);
    dlg.showModal();
    // 初始焦点放在「取消」：不可逆操作把焦点放在破坏性最小的一项上
    var cancel = dlg.querySelector('.cfg-actions .cfg-btn');
    if (cancel && cancel.focus) cancel.focus();
  }
  function askConfirmP(o) {
    return new Promise(function (resolve) { askConfirm(o, function () { resolve(true); }, function () { resolve(false); }); });
  }
  function confirmSave(payload, status) {
    var impact = saveImpactList(payload, status);
    if (!impact.length) return Promise.resolve(true);
    return askConfirmP({
      title: impact.some(function (it) { return it.danger; }) ? '保存并应用这些变更？' : '确认保存？',
      impacts: impactLines(impact, payload),
      diff: changedRows(S.base, S.work, {
        label: function (path) { var sp = specFor(path); return sp ? sp.label : String(path).split('.').pop(); },
        skip: function (path) { var sp = specFor(path); return !!(sp && sp.widget === 'secret'); },
        sectionLabel: sectionLabel, rowTitle: rowTitleOf,
      }),
      danger: impact.some(function (it) { return it.danger; }),
      confirmText: '确认保存',
    });
  }
  function onSave() {
    if (S.saving || S.readonly || !isDirty()) return;
    var payload = buildPayload(S.view.revisions, S.base, S.work, S.ops);
    var empty = Object.keys(payload.secret_ops).filter(function (p) { var o = payload.secret_ops[p]; return o.op === 'set' && !o.value.trim(); });
    if (empty.length) {
      S.errors = empty.map(function (p) { return { loc: ['secret_ops', p], msg: '请输入新值，或选择「撤销更改」' }; });
      rerender();
      return;
    }
    S.saving = true; S.confirming = true;
    updateDirty();
    fetchStatus().then(function (status) { S.confirming = false; return confirmSave(payload, status); }).then(function (ok) {
      S.confirming = false;
      if (!ok) { S.saving = false; updateDirty(); focusSaveButton(); return null; }
      updateDirty();
      return request('PUT', payload).then(function (r) { return handleSave(r, payload); });
    }).catch(function () {
      S.confirming = false;
      S.saving = false;
      S.notice = { kind: 'err', text: '保存请求失败：网络错误' };
      rerender();
      reportResult();
    });
  }
  function focusSaveButton() {
    var b = S.root && S.root.querySelector('.cfg-savebar .cfg-btn-primary');
    if (b && b.focus) b.focus();
  }
  // 常驻播报节点：rerender 整体重建 #config-root，带 aria-live 的新节点不保证被朗读
  function ensureLive() {
    if (S.live || !S.root || !S.root.parentNode) return;
    S.live = h('div', { class: 'cfg-live', role: 'status', 'aria-live': 'polite' });
    S.root.parentNode.insertBefore(S.live, S.root.nextSibling);
  }
  function reportResult() {
    ensureLive();
    if (!S.live || !S.notice) return;
    S.live.textContent = '';
    // 回调里现读：409 之后的重载失败会把提示换成另一段，不能提前拼好
    setTimeout(function () { if (S.live && S.notice) S.live.textContent = [S.notice.text].concat(S.notice.lines || []).join('。'); }, 0);
    var res = S.root && S.root.querySelector('.cfg-result');
    if (res && res.focus) { try { res.focus({ preventScroll: true }); } catch (e) { res.focus(); } }
  }
  // PUT 成功即在本地落定：已提交 section 并入 base，丢弃密钥明文；随后重载失败也不残留 dirty / 明文
  function commitSaved(payload, revisions) {
    Object.keys(payload.sections).forEach(function (s) { S.base[s] = clone(payload.sections[s]); S.work[s] = clone(payload.sections[s]); });
    [payload.secret_ops, S.ops].forEach(function (ops) { Object.keys(ops).forEach(function (p) { if (ops[p]) delete ops[p].value; }); });
    S.ops = {};
    S.errors = [];
    S.undo = null;
    if (isObj(revisions)) Object.keys(revisions).forEach(function (s) { S.view.revisions[s] = revisions[s]; });
  }
  // 重载完成前保持冻结：重载会覆盖工作副本；'locked'（已渲染解锁界面）不叠 fatal 视图
  function reloadAfterSave(only) {
    return load(only).then(function (ok) {
      S.saving = false;
      updateDirty();
      if (ok === false && only) conflictReloadFailed(only);
      reportResult();
    });
  }

  // 409 冲突 section 定向重载失败：不得保留「已重新加载 / 其余保留」的承诺；
  // 重试按钮限定为仅重载冲突 section（保住其余 section 的本地修改）
  function conflictReloadFailed(secs) {
    S.notice = {
      kind: 'err',
      text: '以下 section 已被其他会话或 CLI 修改，但重新加载失败：' + secs.join(', ') +
        '。其中的本地修改已丢弃，其余修改仍保留在本地；请点击「重试」仅重新加载上述 section。',
    };
    S.retryOnly = secs;
    renderFatal(S.fatalText);
  }
  function handleSave(r, payload) {
    var d = r.data;
    if (r.status === 200) {
      commitSaved(payload, d.revisions);
      var lines = [];
      if ((d.cleared_secrets || []).length) lines.push('目标地址变更，已清空密钥：' + d.cleared_secrets.join('、'));
      if ((d.reset_runtime || []).length) lines.push('已重置的运行时状态：' + d.reset_runtime.join('；'));
      // auth.google_client_secret 只被 CLI 登录流程读取，运行中的代理不受其影响
      var cliOps = Object.keys(payload.secret_ops).filter(function (p) { return pillOf(p) === 'system'; });
      var cliOnly = cliOps.length > 0 && cliOps.length === Object.keys(payload.secret_ops).length && !Object.keys(payload.sections).length;
      if (cliOps.length) lines.push('Google Secret 仅用于 CLI 登录流程（auth login、start 自动登录），不影响运行中的代理');
      S.notice = d.applied
        ? { kind: 'ok', text: cliOnly ? '已保存' : '已保存并生效', lines: lines }
        : { kind: 'warn', text: '已保存，尚未生效：' + (d.apply_error === 'restart required' ? '需重启 coding-proxy' : d.apply_error || '未知原因'), lines: lines };
      return reloadAfterSave();
    }
    if (r.status === 409) {
      var secs = d.sections || [];
      S.errors = [];
      S.notice = { kind: 'warn', text: '以下 section 已被其他会话或 CLI 修改，已重新加载（其中的本地修改已丢弃）：' + secs.join(', ') + '。其余修改保留，请确认后重新保存。' };
      return reloadAfterSave(secs);
    }
    S.saving = false;
    if (r.status === 422) {
      S.errors = (d.errors || []).slice();
      if (S.errors.length) focusError(locToPath(S.errors[0].loc));
      else rerender();
      return null;
    }
    if (r.status === 401) { forgetToken(); renderLocked('管理 token 无效或已更换，请重新解锁（未保存的修改已丢失）'); return null; }
    if (r.status === 423) { S.readonly = true; S.notice = { kind: 'err', text: errText(d) || MODE_TEXT.legacy_readonly }; }
    else S.notice = { kind: 'err', text: '保存失败（HTTP ' + r.status + '）' + (errText(d) ? '：' + errText(d) : '') };
    rerender();
    reportResult();
    return null;
  }

  // ── 入口 ──────────────────────────────────────────────────
  // 截断时补 title（Config 与 Sessions 表格共用；仅 scrollWidth 溢出时出现）
  function truncTitle(e) {
    var el = e.target && e.target.closest && e.target.closest(TRUNC_SEL);
    if (!el || (el.title && !el.getAttribute('data-auto-title'))) return; // 显式 title 优先
    if (el.scrollWidth > el.clientWidth) { el.title = el.textContent; el.setAttribute('data-auto-title', '1'); }
    else if (el.getAttribute('data-auto-title')) { el.removeAttribute('title'); el.removeAttribute('data-auto-title'); }
  }
  // 表格与列表中会被截断的节点：Config 的 .cfg-trunc，Sessions 表的 th / td（Model Bind 单元格除外，见 truncTitle）
  var TRUNC_SEL = '.cfg-trunc, .session-table th, .session-table tr[data-row] > td:not(.cell-bind)';
  // 为被截断的文本补 title（原先只在鼠标移入时懒补，键盘与触屏拿不到）；scope 缺省为 Config 根，
  // fitColumns 传入表格容器（含 Sessions 表）：列宽变化后立即同步，不等悬停。
  // 只在 scrollWidth 溢出时出现；不再溢出时撤掉自动补的 title；显式 title 优先
  function syncTruncTitles(scope) {
    scope = scope || S.root;
    if (!scope || !scope.querySelectorAll) return;
    Array.prototype.forEach.call(scope.querySelectorAll(TRUNC_SEL), function (el) {
      if (el.title && !el.getAttribute('data-auto-title')) return;
      if (el.scrollWidth > el.clientWidth) { el.title = el.textContent; el.setAttribute('data-auto-title', '1'); }
      else if (el.getAttribute('data-auto-title')) { el.removeAttribute('title'); el.removeAttribute('data-auto-title'); }
    });
  }
  function readSchemaDefaults() {
    var el = document.getElementById('config-schema-defaults');
    try { return el ? JSON.parse(el.textContent) : { fields: {}, groups: {} }; } catch (e) { return { fields: {}, groups: {} }; }
  }
  function mount(el) {
    if (!el || S.root === el) return;
    S.root = el;
    ensureLive();
    S.schema = readSchemaDefaults();
    readUrlSection();
    bindListDnd();
    clear(el);
    el.appendChild(h('div', { class: 'card empty', text: '切换到 Config 页时加载配置…' }));
  }
  function refresh(force) {
    if (!S.root) mount(document.getElementById('config-root'));
    if (S.saving) return Promise.resolve(); // 保存结束后自行重载
    if (!force && isDirty()) {
      return askConfirmP({ title: '重新加载？', body: '将放弃全部未保存的修改，并重新加载服务器上的配置。', confirmText: '放弃并重新加载', danger: true })
        .then(function (ok) { return ok ? load() : undefined; });
    }
    return load();
  }

  captureFragmentToken();
  document.addEventListener('mouseover', truncTitle);
  document.addEventListener('focusin', truncTitle);
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !S.root) return;
    Array.prototype.forEach.call(S.root.querySelectorAll('.cfg-info-wrap'), function (w) { w.classList.add('cfg-tip-off'); });
  });
  window.addEventListener('beforeunload', function (e) { if (isDirty()) { e.preventDefault(); e.returnValue = ''; } });
  mount(document.getElementById('config-root'));
  // fitColumns 供 Dashboard 内联脚本给 Sessions 表复用（config.js 先于内联脚本加载）
  window.ConfigTab = { mount: mount, refresh: refresh, isDirty: isDirty, fitColumns: fitColumns };
})();
