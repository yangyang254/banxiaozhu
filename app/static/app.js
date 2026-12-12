/**
 * app.js —— 前端全部逻辑（原生 JS，没有框架、没有构建步骤）
 *
 * 只有 4 个页面，每个页面对应几个函数，读起来顺序就是：
 *   api()      统一发请求
 *   登录       谁在用
 *   解析       贴通知 → 显示卡片
 *   待办       列表 + 打勾 + 编辑/删除
 *   问答       提问 → 答案
 *   班委       录知识库（新增 / 编辑 / 删除）
 *   提醒       每 30 秒问一次后端：有没有新提醒
 */

// ==================== 0. 小工具 ====================

const $ = (id) => document.getElementById(id);

/** 统一发请求：自动带 JSON 头、自动带登录 token、自动把后端的错误信息抛出来
 *
 *  token 放 localStorage：刷新页面不用重新输名字。
 *  401 说明 token 过期或被注销，这里顺手清掉本地身份，让用户重新进入——
 *  否则页面会一直拿着一个无效 token 空转，看起来像“点什么都没反应”。
 */
async function api(path, options = {}) {
  // 传文件（截图）时不能用 JSON 头：multipart 的 boundary 必须让浏览器自己生成，
  // 手写 Content-Type 会把 boundary 冲掉，后端就解析不出文件了。
  const isForm = typeof FormData !== 'undefined' && options.body instanceof FormData;
  const headers = isForm ? {} : { 'Content-Type': 'application/json' };
  const token = store.token;
  if (token) headers.Authorization = 'Bearer ' + token;
  const res = await fetch(path, { ...options, headers: { ...headers, ...(options.headers || {}) } });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (res.status === 401) {
    store.token = '';
    store.user = null;
    currentUser = null;
    try { renderWho(); } catch {}
    throw new Error((data && data.detail) || '登录已过期，请重新输入名字进入');
  }
  if (!res.ok) {
    throw new Error((data && data.detail) || `请求失败（${res.status}）`);
  }
  return data;
}

/** 把 < > & 转义，防止用户输入把页面结构搞乱（XSS） */
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** 现在时间，用于判断“是不是快到期了” */
function fmtDue(iso) {
  if (!iso) return '无截止时间';
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function isSoon(iso) {
  if (!iso) return false;
  const d = new Date(iso);
  if (isNaN(d)) return false;
  const hours = (d - new Date()) / 36e5;
  return hours >= 0 && hours <= 24;
}

// 记住谁在用（刷新页面不用重新输入）
// user 和 token 分开存：user 只是显示用的（名字/角色），token 才是真正能不能调接口的凭据
const store = {
  get user() {
    try { return JSON.parse(localStorage.getItem('bxz_user') || 'null'); } catch { return null; }
  },
  set user(v) {
    if (v) localStorage.setItem('bxz_user', JSON.stringify(v));
    else localStorage.removeItem('bxz_user');
  },
  get token() {
    return localStorage.getItem('bxz_token') || '';
  },
  set token(v) {
    if (v) localStorage.setItem('bxz_token', v);
    else localStorage.removeItem('bxz_token');
  },
};

let currentUser = store.user; // 刷新页面后从 localStorage 恢复，不用重新输入
let lastResult = null; // 最近一次解析结果，供“去待办”等按钮用
let lastRawText = ''; // 这张卡片对应的原文，行内修正后要重绘黄色出处

// 字段 key → 中文名（纠错统计、提示文案都要显示中文）
const FIELD_CN = { title: '事项', deadline: '截止时间', location: '地点', materials: '所需材料', action: '要做的事' };

/* 已经弹过的提醒 id。
   气泡 15 秒后只是“视觉上”消失，服务端仍然是未读，30 秒轮询会把它再下发一遍——
   用户不点 ✕ 就会被每 30 秒骚扰一次（beta 修的就是这个）。
   这里记一份，同一会话内同一条只弹一次；存进 sessionStorage，刷新页面也不重复。
   点 ✕ 会调 ack 接口，服务端就不再下发。 */
const seenReminders = (() => {
  try { return new Set(JSON.parse(sessionStorage.getItem('bxz_seen_rm') || '[]')); }
  catch { return new Set(); }
})();

function markReminderSeen(id) {
  seenReminders.add(id);
  try { sessionStorage.setItem('bxz_seen_rm', JSON.stringify([...seenReminders])); } catch {}
}

function clearReminderSeen() {
  seenReminders.clear();
  try { sessionStorage.removeItem('bxz_seen_rm'); } catch {}
}

// ==================== 1. 登录 ====================

async function doLogin() {
  const name = $('nameInput').value.trim();
  const role = $('roleSelect').value;
  const codeEl = $('codeInput');
  const code = codeEl ? codeEl.value.trim() : '';
  if (!name) { $('nameInput').focus(); return; }
  try {
    const data = await api('/api/login', {
      method: 'POST',
      body: JSON.stringify({ name, role, code }),
    });
    store.token = data.token; // 之后的每个请求都带它
    const user = { id: data.id, name: data.name, role: data.role };
    if (!currentUser || currentUser.id !== user.id) clearReminderSeen(); // 换人了，提醒重新计
    currentUser = user;
    store.user = user;
    // 后端说改不了角色（邀请码没填对）时，明确告诉用户，别让人以为自己是班委
    if (role !== user.role) {
      alert(user.role === 'committee'
        ? '已按班委身份进入'
        : '班委身份需要邀请码，已按「同学」身份进入');
    }
    renderWho();
    await loadTodos();
    await pollReminders();
  } catch (e) {
    alert('进入失败：' + e.message);
  }
}

function isCommittee() {
  return !!currentUser && currentUser.role === 'committee';
}

/** 按角色收口「班委发布」入口：同学看不到页签，也不能直接跳进去。
 *  注意：这只是前端遮挡，真正的权限校验在后端（beta 的鉴权任务）。 */
function applyRole() {
  const tab = document.querySelector('.tab[data-page="admin"]');
  if (tab) tab.classList.toggle('hidden', !isCommittee());
  if (!isCommittee() && $('page-admin').classList.contains('active')) switchPage('parse');
}

/** 邀请码输入框只在选“班委”时出现：同学不该被一个看不懂的框拦住 */
function syncCodeField() {
  const box = $('codeInput');
  const sel = $('roleSelect');
  if (!box || !sel) return;
  box.classList.toggle('hidden', sel.value !== 'committee');
}

function renderWho() {
  if (!currentUser) {
    $('whoami').textContent = '';
    applyRole();
    syncCodeField();
    return;
  }
  $('whoami').textContent = `${currentUser.name}（${currentUser.role === 'committee' ? '班委' : '同学'}）`;
  $('nameInput').value = currentUser.name;
  $('roleSelect').value = currentUser.role;
  applyRole();
  syncCodeField();
}

function requireUser() {
  if (!currentUser) {
    alert('先在右上角输入名字，点「进入」');
    return false;
  }
  return true;
}

// ==================== 2. 通知解析 ====================

const SAMPLE = `@全体成员 【紧急】奖学金材料收集
请国家励志奖学金申请同学，于11月8日18:00前，把以下材料交到实验楼A302办公室李明老师处：
1. 成绩单（教务系统打印）
2. 家庭经济困难证明
3. 个人申请书（800字以内）
逾期不再受理，谢谢配合！`;

/** 解析中的骨架屏：把版面占住，用户不会以为页面卡住了 */
function showSkeleton() {
  $('resultEmpty').classList.add('hidden');
  $('resultBox').classList.add('hidden');
  $('resultSkeleton').classList.remove('hidden');
}

function hideSkeleton() {
  $('resultSkeleton').classList.add('hidden');
}

// ---------- 截图识别（先识文、再解析，两步走） ----------
//
// 为什么是两步而不是一步出卡片：
//   出处校验的基准是「识别出来的文字」。如果模型把 11月4日 读成 11月14日，
//   文字和字段是自洽的，后台校验发现不了——这是这条链路唯一挡不住的错。
//   让人扫一眼原文、能改错字，是唯一的补救办法。
//   顺带的好处：传截图和手动粘贴汇成同一条路（都填进同一个输入框），
//   用户改完点「解析成卡片」，后面的行为完全一致，不用维护两套解析逻辑。

const MAX_IMG_MB = 5; // 与后端 main.MAX_IMAGE_BYTES 保持一致，改一处要改两处

/** 显示识图状态。传进来的必须是**已经转义过**的 HTML（成功提示里会带 <b>） */
function setOcrMsg(safeHtml, cls) {
  const panel = $('ocrPanel');
  const el = $('ocrMsg');
  if (!panel || !el) return;
  panel.classList.remove('hidden');
  // 底色也跟着状态走（失败时整块淡红）。不用 CSS :has()，老一点的浏览器还不支持
  panel.className = 'ocr-panel' + (cls ? ' ' + cls : '');
  el.className = 'ocr-msg' + (cls ? ' ' + cls : '');
  el.innerHTML = safeHtml;
}

/** 从粘贴/拖拽事件里捞出图片文件；没有图片返回 null（纯文字粘贴要放行给浏览器） */
function imageFromEvent(e) {
  const items = (e.clipboardData && e.clipboardData.items) || [];
  for (const it of items) {
    if (it.type && it.type.indexOf('image/') === 0 && it.getAsFile) {
      const f = it.getAsFile();
      if (f) return f;
    }
  }
  const files = (e.dataTransfer && e.dataTransfer.files) || [];
  for (const f of files) {
    if (f.type && f.type.indexOf('image/') === 0) return f;
  }
  return null;
}

async function doOcr(file) {
  if (!file || !requireUser()) return;

  // 前置校验放前端：大图传上去再被 413 打回来，用户白等一次往返
  if (!/^image\/(png|jpeg|webp|gif)$/.test(file.type || '')) {
    const isHeic = /heic|heif/i.test(file.type || '') || /\.(heic|heif)$/i.test(file.name || '');
    setOcrMsg(isHeic
      ? 'iPhone 的 HEIC 格式识别不了，请先在相册里转成 JPG，或者直接截图后再传。'
      : `只认 PNG / JPG / WebP / GIF 四种图片（这张是 ${esc(file.type || '未知格式')}）。`, 'err');
    return;
  }
  if (file.size > MAX_IMG_MB * 1024 * 1024) {
    setOcrMsg(`这张图 ${(file.size / 1024 / 1024).toFixed(1)} MB，超过 ${MAX_IMG_MB} MB 上限，`
      + '请压缩一下，或者只截通知那一块。', 'err');
    return;
  }

  const btn = $('pickImgBtn');
  const state = $('parseState');
  btn.disabled = true;
  state.textContent = '正在识别图片……';
  state.className = 'state';
  setOcrMsg('正在识别图片里的文字，通常 2–5 秒……');

  const fd = new FormData();
  fd.append('file', file, file.name || 'screenshot.png');
  fd.append('ocr_only', 'true'); // 只要文字，先不解析：等用户核对完再走 /api/parse

  try {
    const data = await api('/api/parse-image', { method: 'POST', body: fd });
    if (data.degraded) {
      // 识别失败 / 图里没字：不动输入框里已有的内容，只把原因说清楚
      setOcrMsg(esc(data.message || '识别失败，请直接粘贴文字。'), 'err');
      state.textContent = '识别没成功，可以手动粘贴';
      state.className = 'state err';
      return;
    }
    // 填进输入框、光标跟到末尾，而不是直接弹卡片——要让人能改错字
    $('rawText').value = data.ocr_text;
    $('rawText').focus();
    $('rawText').scrollTop = $('rawText').scrollHeight;
    setOcrMsg(`已识别 <b>${data.chars || data.ocr_text.length}</b> 字，填进上面的输入框了。`
      + '请核对日期、地点和材料名，改完点「解析成卡片」。', 'ok');
    state.textContent = '识别完成，核对后点「解析成卡片」';
    state.className = 'state ok';
  } catch (e) {
    setOcrMsg('识别失败：' + esc(e.message), 'err');
    state.textContent = '识别失败';
    state.className = 'state err';
  } finally {
    btn.disabled = false;
    $('imgFile').value = ''; // 清空，否则再选同一张图不会触发 change
  }
}

/** 三个入口：点按钮选文件、在输入框里 Ctrl+V、把图拖进输入框 */
function bindImageInput() {
  const ta = $('rawText');
  const fileEl = $('imgFile');
  if (!ta || !fileEl) return;

  $('pickImgBtn').onclick = () => {
    if (!requireUser()) return;
    fileEl.click();
  };
  fileEl.onchange = () => doOcr(fileEl.files && fileEl.files[0]);

  // 微信里截完图直接 Ctrl+V：最顺手的一条路，也是演示最出彩的一个动作
  ta.addEventListener('paste', (e) => {
    const img = imageFromEvent(e);
    if (!img) return; // 纯文字：放行，让浏览器照常粘进去
    e.preventDefault(); // 有图时不要再把一坨二进制插进输入框
    doOcr(img);
  });

  ta.addEventListener('dragover', (e) => e.preventDefault());
  ta.addEventListener('drop', (e) => {
    const img = imageFromEvent(e);
    if (!img) return;
    e.preventDefault();
    doOcr(img);
  });
}

async function doParse() {
  if (!requireUser()) return;
  const text = $('rawText').value.trim();
  if (text.length < 4) {
    $('parseState').textContent = '通知太短了，至少贴一句话';
    $('parseState').className = 'state err';
    return;
  }
  const btn = $('parseBtn');
  btn.disabled = true;
  $('sampleBtn').disabled = true;
  showSkeleton();
  $('parseState').textContent = '模型正在解析……';
  $('parseState').className = 'state';
  try {
    const data = await api('/api/parse', {
      method: 'POST',
      body: JSON.stringify({ text, user_id: currentUser.id }),
    });
    data.edited_count = 0; // 新一轮解析，人工修正计数清零
    lastResult = data;
    renderResult(data, text);
    $('parseState').textContent = '解析完成，需要的话点右边“加入我的待办”';
    $('parseState').className = 'state';
  } catch (e) {
    hideSkeleton();
    // 失败时不要留一张空版面：有上一张卡片就还原它，没有就回到空状态
    if (lastResult) renderResult(lastResult, lastRawText);
    else $('resultEmpty').classList.remove('hidden');
    $('parseState').textContent = '解析失败：' + e.message;
    $('parseState').className = 'state err';
  } finally {
    btn.disabled = false;
    $('sampleBtn').disabled = false;
  }
}

function renderResult(data, rawText) {
  hideSkeleton();
  lastRawText = rawText;
  $('resultEmpty').classList.add('hidden');
  $('resultBox').classList.remove('hidden');

  // 每次新解析，把“加入待办”按钮恢复成可点、状态清空
  $('addTaskBtn').disabled = false;
  $('addTaskState').textContent = '';
  $('addTaskState').className = 'state';

  $('modelInfo').textContent = `解析模型：${data.model}　｜　置信度低于 75% 的字段会自动标黄，点右侧「改」可就地修正`;
  renderFields();
  recalcOverall();
}

/** 置信度标识：已修正 > 待确认 > 可信 */
function fieldTag(f) {
  if (f.edited) return { cls: 'tag ok', txt: '已修正' };
  if (f.value == null) return { cls: 'tag warn', txt: '未抽取' };
  if (f.need_confirm || f.confidence < 0.75) return { cls: 'tag warn', txt: '待确认' };
  return { cls: 'tag ok', txt: '可信' };
}

/** 只重绘字段表：行内修正后调用，不动“加入待办”那一行的状态 */
function renderFields() {
  const tbody = $('fieldRows');
  tbody.innerHTML = '';
  lastResult.fields.forEach((f, i) => {
    const tr = document.createElement('tr');
    if (f.need_confirm && !f.edited) tr.className = 'low';
    const tag = fieldTag(f);
    tr.innerHTML = `
      <td class="field-name">${esc(f.label)}</td>
      <td>
        <span class="fix" data-act="fix" title="直接修正这个字段">改</span>
        ${f.value == null ? '<span class="muted">原文里没有</span>' : esc(f.value)}
        <span class="${tag.cls}">${tag.txt} ${Math.round((f.confidence || 0) * 100)}%</span>
      </td>
      <td class="ev">${f.evidence ? '「' + esc(f.evidence) + '」' : '—'}</td>`;
    // 点这一行，就在右侧原文里高亮对应片段；点「改」或正在改的这一格不触发
    tr.onclick = (e) => {
      if (e.target.dataset.act === 'fix') return;
      if (e.target.closest('.cell-edit')) return;
      highlight(lastRawText, f.evidence);
    };
    tr.querySelector('[data-act="fix"]').onclick = () => startEditField(i);
    tbody.appendChild(tr);
  });
  renderRaw(lastRawText, lastResult.fields.map((f) => f.evidence).filter(Boolean));
}

/** 点「改」：这一格变成输入框，回车/保存即生效（不刷新整张卡片） */
function startEditField(i) {
  const f = lastResult && lastResult.fields[i];
  if (!f) return;
  const tr = $('fieldRows').children[i];
  if (!tr) return;
  const cell = tr.children[1];
  const multi = f.key === 'materials' || String(f.value || '').length > 26;
  cell.innerHTML = `
    <div class="cell-edit">
      ${multi
        ? `<textarea class="e-val" rows="2">${esc(f.value || '')}</textarea>`
        : `<input class="e-val" type="text" value="${esc(f.value || '')}" />`}
      <button class="btn primary sm" data-act="save">保存</button>
      <button class="btn ghost sm" data-act="cancel">取消</button>
    </div>`;
  const input = cell.querySelector('.e-val');
  input.focus();
  if (!multi) input.select();
  cell.querySelector('[data-act="save"]').onclick = () => saveFieldEdit(i, input.value);
  cell.querySelector('[data-act="cancel"]').onclick = () => renderFields();
  input.onkeydown = (e) => {
    if (e.key === 'Enter' && !multi) { e.preventDefault(); saveFieldEdit(i, input.value); }
    if (e.key === 'Escape') { e.preventDefault(); renderFields(); }
  };
}

/** 保存一处人工修正：**先落库，再以服务端返回的值为准**。
 *
 *  为什么要落库：改完只在前端生效的话，「加入我的待办」用的是人改过的值，
 *  通知台账里却还是模型的错值，纠错样本也无从积累——这条断头路就是 beta 要接上的。
 *  PUT /api/notices/{id}/fields 会顺手记一条纠错样本（值没变则不记）。
 */
async function saveFieldEdit(i, raw) {
  const f = lastResult && lastResult.fields[i];
  if (!f) return;
  const val = String(raw == null ? '' : raw).trim();
  const hint = $('editHint');
  hint.classList.remove('hidden');

  // 截止时间先归一化成 ISO：库里存的是 2026-11-09T20:30，直接存“11月9日20:30”后端会拒
  let toStore = val || null;
  if (f.key === 'deadline' && val) {
    toStore = normalizeDue(val);
    if (!toStore) {
      hint.className = 'foot err';
      hint.textContent = '这个时间看不懂，写成「11月9日20:30」或「2026-11-09T20:30」再保存';
      return;
    }
  }

  hint.className = 'foot';
  hint.textContent = '正在保存这处修正……';
  try {
    const r = await api(`/api/notices/${lastResult.notice_id}/fields`, {
      method: 'PUT',
      body: JSON.stringify({ fields: { [f.key]: toStore } }),
    });
    applyServerNotice(r.notice || {});
    f.confidence = f.value ? 1 : 0; // 人改过就算 100% 可信：模型错了，人说了算
    f.need_confirm = !f.value;
    f.edited = true;
    if (!f.value) f.evidence = null; // 清空字段时出处也一起作废
    if (f.key === 'title' && f.value) lastResult.suggest.title = f.value;
    if (f.key === 'deadline') lastResult.suggest.due_at = f.value || null;

    lastResult.edited_count = (lastResult.edited_count || 0) + 1;
    hint.textContent = `已修正 ${lastResult.edited_count} 处，改动已回流数据库（纠错样本 +1）`;
    renderFields();
    recalcOverall();
  } catch (e) {
    // 没存上就不改显示：宁可让人知道“没保存”，也不要给出一个假的成功状态
    hint.className = 'foot err';
    hint.textContent = '这处修正没保存：' + e.message;
    renderFields();
  }
}

/** 用服务端返回的通知覆盖字段显示值（时间被归一化、材料被去重，以库里为准） */
function applyServerNotice(n) {
  lastResult.fields.forEach((x) => {
    let v = n[x.key];
    if (x.key === 'materials') v = (n.materials && n.materials.length) ? n.materials.join('、') : null;
    x.value = (v === undefined || v === null || v === '') ? null : String(v);
  });
}

/** 把“11月8日18:00”这类写法尽量转成 2026-11-08T18:00，转不出来就返回 null */
function normalizeDue(v) {
  const s = String(v == null ? '' : v).trim();
  if (!s) return null;
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(s)) return s;
  const m = s.match(/(\d{1,2})\s*[-月/]\s*(\d{1,2})\s*日?\s*(\d{1,2})?\s*[:：时点]?\s*(\d{1,2})?/);
  if (!m) return null;
  const pad = (n) => String(n).padStart(2, '0');
  const year = new Date().getFullYear();
  return `${year}-${pad(m[1])}-${pad(m[2])}T${pad(m[3] || 23)}:${pad(m[4] || 0)}`;
}

/** 整体置信度取关键三项（事项/截止/地点）的平均值，和首页算法保持一致 */
function recalcOverall() {
  if (!lastResult) return;
  const keys = ['title', 'deadline', 'location'];
  const sum = keys.reduce((acc, k) => {
    const f = lastResult.fields.find((x) => x.key === k);
    return acc + (f && f.confidence ? f.confidence : 0);
  }, 0);
  const overall = Math.round((sum / keys.length) * 100) / 100;
  lastResult.overall_confidence = overall;
  $('overallConf').textContent = Math.round(overall * 100) + '%';
  $('needConfirmTag').classList.toggle('hidden', overall >= 0.75);
}

/** 把原文渲染到 <pre>，并把哪些“出处片段”用黄色标出来 */
function renderRaw(rawText, evidences) {
  let html = esc(rawText);
  evidences.forEach((ev) => {
    const safe = esc(ev);
    if (safe && html.includes(safe)) {
      html = html.replace(safe, `<mark data-ev="1">${safe}</mark>`);
    }
  });
  $('rawEcho').innerHTML = html;
}

/** 只高亮某一段（点字段行时用） */
function highlight(rawText, ev) {
  renderRaw(rawText, []);
  if (!ev) return;
  const safe = esc(ev);
  const html = esc(rawText).replace(safe, `<mark data-ev="1">${safe}</mark>`);
  $('rawEcho').innerHTML = html;
}

// ==================== 3. 我的待办 ====================

/** "2026-11-08T18:00" → <input type="datetime-local"> 认得的形状 */
function toDateTimeInput(iso) {
  if (!iso) return '';
  return String(iso).slice(0, 16);
}

async function loadTodos() {
  if (!currentUser) return;
  let items;
  try {
    items = await api('/api/tasks?user_id=' + currentUser.id);
  } catch (e) {
    return; // 401 时 api() 已清掉本地身份，这里静默退出即可
  }
  const list = $('todoList');
  list.innerHTML = '';
  const undone = items.filter((t) => t.status !== 'done');
  $('todoBadge').textContent = undone.length;
  $('todoBadge').classList.toggle('hidden', undone.length === 0);
  $('todoEmpty').classList.toggle('hidden', items.length > 0);

  items.forEach((t) => list.appendChild(todoNode(t)));
}

/** 一条待办 = 勾选框 + 标题/截止 + 编辑/删除 */
function todoNode(t) {
  const li = document.createElement('li');
  li.className = 'todo-item' + (t.status === 'done' ? ' done' : '');
  const soon = isSoon(t.due_at) && t.status !== 'done';
  li.innerHTML = `
    <input type="checkbox" ${t.status === 'done' ? 'checked' : ''} />
    <div class="t-main">
      <div class="t-title">${esc(t.title)}</div>
      <div class="t-due ${soon ? 'due-soon' : ''}">
        ${soon ? '⏰ 快到期：' : '截止：'}${fmtDue(t.due_at)}
      </div>
    </div>
    <div class="t-ops">
      <button class="mini" data-act="edit">编辑</button>
      <button class="mini danger" data-act="del">删除</button>
    </div>`;
  li.querySelector('input').onchange = async (e) => {
    if (e.target.checked) {
      await api(`/api/tasks/${t.id}/done`, { method: 'POST' });
      await loadTodos();
    }
  };
  li.querySelector('[data-act="edit"]').onclick = () => editTodo(li, t);
  li.querySelector('[data-act="del"]').onclick = () => deleteTodo(t);
  return li;
}

/** 把一条待办就地变成编辑表单 */
function editTodo(li, t) {
  li.classList.add('editing');
  li.innerHTML = `
    <div class="edit-form">
      <input class="e-title" type="text" value="${esc(t.title)}" placeholder="待办标题" />
      <input class="e-due" type="datetime-local" value="${toDateTimeInput(t.due_at)}" />
      <div class="row">
        <button class="btn primary sm" data-act="save">保存</button>
        <button class="btn ghost sm" data-act="cancel">取消</button>
        <button class="btn ghost sm" data-act="clear">清空时间</button>
      </div>
      <p class="hint">时间留空 = 不提醒；改了时间，旧的提醒会作废、按新时间重算。</p>
    </div>`;
  const titleInput = li.querySelector('.e-title');
  const dueInput = li.querySelector('.e-due');
  titleInput.focus();
  li.querySelector('[data-act="clear"]').onclick = () => { dueInput.value = ''; };
  li.querySelector('[data-act="cancel"]').onclick = () => loadTodos();
  li.querySelector('[data-act="save"]').onclick = async () => {
    const title = titleInput.value.trim();
    if (!title) { alert('待办标题不能为空'); return; }
    try {
      await api(`/api/tasks/${t.id}`, {
        method: 'PUT',
        body: JSON.stringify({ title, due_at: dueInput.value || null }),
      });
      await loadTodos();
    } catch (e) {
      alert('保存失败：' + e.message);
    }
  };
}

async function deleteTodo(t) {
  if (!confirm(`确定删除「${t.title}」？\n删除后这条待办和它已生成的提醒都会消失。`)) return;
  try {
    await api(`/api/tasks/${t.id}`, { method: 'DELETE' });
    await loadTodos();
  } catch (e) {
    alert('删除失败：' + e.message);
  }
}

/** 解析结果里的“加入我的待办”：点了才建，不点就不打扰 */
async function addTaskFromResult() {
  if (!currentUser || !lastResult) return;
  const btn = $('addTaskBtn');
  const state = $('addTaskState');
  btn.disabled = true;
  state.textContent = '正在加入……';
  state.className = 'state';
  try {
    const s = lastResult.suggest || {};
    await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({
        user_id: currentUser.id,
        notice_id: lastResult.notice_id,
        title: s.title || '待办（来自通知）',
        due_at: s.due_at || null,
      }),
    });
    state.textContent = '✓ 已加入我的待办';
    state.className = 'state ok';
    await loadTodos();
  } catch (e) {
    state.textContent = '加入失败：' + e.message;
    state.className = 'state err';
    btn.disabled = false;
  }
}

// ==================== 4. 班级问答 ====================

async function doAsk() {
  const q = $('askInput').value.trim();
  if (!q) return;
  const btn = $('askBtn');
  btn.disabled = true;
  $('answerBox').classList.remove('hidden');
  $('answerBox').classList.remove('degraded');
  $('answerBox').textContent = '正在查班级资料……';
  $('sourceBox').textContent = '';
  try {
    const data = await api('/api/ask', { method: 'POST', body: JSON.stringify({ question: q }) });
    $('answerBox').textContent = data.answer;
    // 降级回答换成橙色警示样式：它不是模型结论，只是资料原文
    $('answerBox').classList.toggle('degraded', !!data.degraded);
    let foot = data.sources && data.sources.length
      ? '依据：' + data.sources.map((s) => `<b>${esc(s.question)}</b>`).join('、')
      : '依据：班级资料里没有匹配条目';
    if (data.degraded) foot = '以上为班级资料原文，<b>不是模型生成的回答</b>　｜　' + foot;
    else if (data.has_basis === false) foot += '　（模型这次没标依据，建议对照资料核对）';
    $('sourceBox').innerHTML = foot;
  } catch (e) {
    $('answerBox').textContent = '出错了：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

// ==================== 5. 班委发布知识 ====================

let kbCache = [];       // 当前资料列表（点编辑时按 id 找回原文）
let editingKbId = null; // 正在编辑哪一条；null 表示新增

/** 纠错样本汇总：让“回流”这件事看得见（班委页签顶部一行字） */
async function loadFixStats() {
  const el = $('fixStats');
  if (!el || !isCommittee()) return;
  try {
    const s = await api('/api/corrections/summary?limit=5');
    if (!s || !s.total) {
      el.textContent = '纠错样本：还没有人改过卡片。同学在解析结果里点「改」就会自动记一条。';
      return;
    }
    const byField = (s.by_field || []).map((x) => `${FIELD_CN[x.field] || x.field} ${x.n} 处`).join('、');
    el.textContent =
      `纠错样本：共 ${s.total} 处，覆盖 ${s.notices_corrected} / ${s.notices_total} 条通知`
      + `（卡片纠正率 ${Math.round((s.rate || 0) * 100)}%）　｜　最常改：${byField || '—'}`;
  } catch (e) {
    el.textContent = ''; // 拉不到就不显示，别在页面上留一行报错
  }
}

async function loadKb() {
  let items;
  try {
    items = await api('/api/kb');
  } catch (e) {
    return; // 401 时 api() 已经把本地身份清掉了，这里不再弹窗（切页签时会反复触发）
  }
  kbCache = items;
  $('kbCount').textContent = items.length;
  $('kbList').innerHTML = items
    .map(
      (i) => `<li>
        <div class="kb-body">
          <div class="q">${esc(i.question)}</div>
          <div class="a">${esc(i.answer)}</div>
        </div>
        <div class="t-ops">
          <button class="mini" data-act="kb-edit" data-id="${i.id}">编辑</button>
          <button class="mini danger" data-act="kb-del" data-id="${i.id}">删除</button>
        </div>
      </li>`
    )
    .join('');
  $('kbList').querySelectorAll('[data-act="kb-edit"]').forEach((b) => {
    b.onclick = () => startEditKb(Number(b.dataset.id));
  });
  $('kbList').querySelectorAll('[data-act="kb-del"]').forEach((b) => {
    b.onclick = () => removeKb(Number(b.dataset.id));
  });
}

/** 点「编辑」：把这条装回上面的表单，按钮变“保存修改” */
function startEditKb(id) {
  if (!isCommittee()) { alert('只有班委能维护班级资料'); return; }
  const item = kbCache.find((i) => i.id === id);
  if (!item) return;
  editingKbId = id;
  $('kbQ').value = item.question;
  $('kbA').value = item.answer;
  $('kbAddBtn').textContent = '保存修改';
  $('kbCancelBtn').classList.remove('hidden');
  $('kbState').textContent = '正在编辑这一条，改完点“保存修改”';
  $('kbState').className = 'state';
  $('kbQ').scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('kbQ').focus();
}

function cancelEditKb() {
  editingKbId = null;
  $('kbQ').value = '';
  $('kbA').value = '';
  $('kbAddBtn').textContent = '保存到班级资料';
  $('kbCancelBtn').classList.add('hidden');
  $('kbState').textContent = '';
  $('kbState').className = 'state';
}

async function addKb() {
  if (!isCommittee()) { alert('只有班委能维护班级资料'); return; }
  const question = $('kbQ').value.trim();
  const answer = $('kbA').value.trim();
  if (!question || !answer) { alert('问题和答案都要填'); return; }
  const editing = editingKbId;
  try {
    await api(editing ? `/api/kb/${editing}` : '/api/kb', {
      method: editing ? 'PUT' : 'POST',
      body: JSON.stringify({ question, answer }),
    });
  } catch (e) {
    $('kbState').textContent = '保存失败：' + e.message;
    $('kbState').className = 'state err';
    return;
  }
  cancelEditKb();
  await loadKb();
  $('kbState').textContent = editing ? '✓ 已更新，问答马上用新内容' : '✓ 已保存，问答马上就能用到';
  $('kbState').className = 'state ok';
}

async function removeKb(id) {
  if (!isCommittee()) { alert('只有班委能维护班级资料'); return; }
  const item = kbCache.find((i) => i.id === id);
  const name = item ? item.question : '第 ' + id + ' 条';
  if (!confirm(`确定删除「${name}」？\n删除后这条就从班级资料里消失了，问答也查不到。`)) return;
  try {
    await api(`/api/kb/${id}`, { method: 'DELETE' });
  } catch (e) {
    alert('删除失败：' + e.message);
    return;
  }
  if (editingKbId === id) cancelEditKb();
  await loadKb();
}

// ==================== 6. 提醒（每 30 秒轮询） ====================

async function pollReminders() {
  if (!currentUser) return;
  try {
    const items = await api('/api/reminders?user_id=' + currentUser.id);
    items.forEach((r) => showToast(r));
  } catch (e) {
    // 轮询失败静默处理，不要打扰用户
  }
}

function showToast(r) {
  // 同一条只弹一次：既挡同屏重复，也挡“15 秒淡出后下一轮轮询又弹”
  if (seenReminders.has(r.id)) return;
  if (document.querySelector(`[data-rid="${r.id}"]`)) return;
  const div = document.createElement('div');
  div.className = 'toast';
  div.dataset.rid = r.id;
  div.innerHTML = `<span class="close">✕</span><b>⏰ 提醒</b>${esc(r.content)}`;
  div.querySelector('.close').onclick = async () => {
    div.remove();
    await api(`/api/reminders/${r.id}/ack`, { method: 'POST' });
  };
  $('toasts').appendChild(div);
  markReminderSeen(r.id); // 立刻记账：自动淡出以后不再重复弹
  // 15 秒后自动淡出。服务端仍算未读，所以换一个新标签页/新会话打开时还会提示一次，
  // 同一个标签页内（含刷新）不会重复弹。
  setTimeout(() => div.remove(), 15000);
}

// ==================== 7. 页面切换 + 事件绑定 ====================

function switchPage(name) {
  if (name === 'admin' && !isCommittee()) return; // 同学没有班委入口，不许手滑跳进去
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.page === name));
  document.querySelectorAll('.page').forEach((p) => p.classList.toggle('active', p.id === 'page-' + name));
  if (name === 'todo') loadTodos();
  if (name === 'admin') { loadKb(); loadFixStats(); }
}

function bindEvents() {
  document.querySelectorAll('.tab').forEach((t) => {
    t.onclick = () => switchPage(t.dataset.page);
  });
  $('loginBtn').onclick = doLogin;
  $('nameInput').onkeydown = (e) => { if (e.key === 'Enter') doLogin(); };
  if ($('roleSelect')) $('roleSelect').onchange = syncCodeField;
  if ($('codeInput')) $('codeInput').onkeydown = (e) => { if (e.key === 'Enter') doLogin(); };
  syncCodeField();

  $('parseBtn').onclick = doParse;
  $('sampleBtn').onclick = () => { $('rawText').value = SAMPLE; $('rawText').focus(); };
  bindImageInput();
  $('gotoTodoBtn').onclick = () => switchPage('todo');
  $('addTaskBtn').onclick = addTaskFromResult;

  $('askBtn').onclick = doAsk;
  $('askInput').onkeydown = (e) => { if (e.key === 'Enter') doAsk(); };
  document.querySelectorAll('.chip').forEach((c) => {
    c.onclick = () => { $('askInput').value = c.dataset.q; doAsk(); };
  });

  $('kbAddBtn').onclick = addKb;
  $('kbCancelBtn').onclick = cancelEditKb;
}

// ==================== 8. 启动 ====================

bindEvents();
renderWho();
if (currentUser) {
  loadTodos();
  pollReminders();
}
setInterval(pollReminders, 30000); // 30 秒问一次有没有新提醒
