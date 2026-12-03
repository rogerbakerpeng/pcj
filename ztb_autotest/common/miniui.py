"""EPOINT / MiniUI 页面的通用操作（框架层）：限时取值、一次读全表单、按 id 填表、自动处理确认框、从列表页回读数据。

一次测试环境造数中，AI 一个表单要来回 5～10 次（读控件 → 填 → 点 → 看弹窗 → 再点），
页面取值没有超时、一卡 5 分钟，确认框每次都要现场摸。这里把这些做成现成方法，造数脚本直接用：

    from common import miniui
    fr = miniui.find_frame(page, has="mini.get('projectname')")        # 找到表单所在的 frame（限时）
    print(miniui.dump_form(fr))                                         # 一次读全：控件、必填、下拉选项、按钮、弹窗
    miniui.fill_form(fr, {"projectname": "AUTO_xxx", "caigoufs": ("4", "框架协议")})
    msgs = miniui.click_and_settle(page, fr, "保存")                    # 点按钮，自动点掉确认框/提示框，返回提示文字
    row = miniui.wait_row(page, "/zfcg/xx/xx_list", {"projectname": "AUTO_xxx"})   # 无库环境从列表页确认结果

确认框处理规则（settle）：
- 浏览器原生 alert/confirm：自动接受，文字记下
- MiniUI 询问框（「确定要提交吗？」）、成功提示（「保存成功」）：点「确定/是/提交/OK」，文字记下
- 校验失败、报错类提示（含「失败」「错误」「请填写」「不能为空」「必须」「异常」等）：记下文字后关掉，抛 PageRejected，
  **不盲点过去**——这是业务在拒绝，要看原因
- 审批意见窗口等项目特有弹窗：用 register_handler 注册一次（写在 pages/ 里），之后所有造数步骤自动处理
"""
import json
import re
import time

DEFAULT_TIMEOUT = 15000
REJECT_WORDS = re.compile(r"失败|错误|请填写|请选择|请先|不能为空|不能|必须|异常|不允许|无权|未通过|有误|超出|重复")
CONFIRM_BUTTONS = ("确定", "是", "确认", "提交", "OK", "Ok", "继续", "我知道了", "关闭")

_handlers = []   # [(名称, 判断函数(frame) -> bool, 处理函数(page, frame) -> 文字)]


class PageRejected(Exception):
    """页面给出了校验失败或报错提示。"""


def register_handler(name, match, handle):
    """注册项目特有弹窗的处理方式（如审批意见窗口）。match(frame) 判断是不是它，handle(page, frame) 处理并返回说明文字。
    在 pages/ 里注册一次，之后 settle 会自动处理。"""
    _handlers[:] = [h for h in _handlers if h[0] != name]
    _handlers.append((name, match, handle))


def opinion_handler(url_key="handlesign", text="同意", buttons=("确定", "提交", "确认", "保存")):
    """常见的「办理/审批意见」窗口：frame 地址含 url_key 时，填意见并点提交。项目在 pages/ 里注册：

        miniui.register_handler("办理意见", *miniui.opinion_handler("commonoperationhandlesign"))

    意见框支持：contenteditable（如 #opinion-text）、textarea、id 含 opinion 的 MiniUI 文本框。"""
    def match(fr):
        return url_key in (fr.url or "") and try_eval(fr, "() => document.readyState === 'complete'", timeout=1500)

    def handle(page, fr):
        js = r"""([text, buttons]) => {
          const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
          let filled = '';
          const ce = [...document.querySelectorAll('[contenteditable=true], #opinion-text')].find(vis);
          if (ce) { ce.innerText = text; ce.dispatchEvent(new Event('input', {bubbles: true})); filled = 'contenteditable'; }
          if (!filled && typeof mini !== 'undefined') {
            const c = [...document.querySelectorAll('[id]')].map(e => mini.get(e.id)).find(c => c && /opinion/i.test(c.id || '') && c.setValue);
            if (c) { c.setValue(text); filled = 'mini:' + c.id; }
          }
          if (!filled) { const ta = [...document.querySelectorAll('textarea')].find(vis); if (ta) { ta.value = text; filled = 'textarea'; } }
          const b = [...document.querySelectorAll('.mini-button, a, button, input[type=button]')].filter(vis)
              .find(e => buttons.includes((e.innerText || e.value || '').trim()));
          if (b) setTimeout(() => b.click(), 300);   // 异步点：窗口关闭会销毁 frame，先把结果返回
          return {filled, clicked: b ? (b.innerText || b.value || '').trim() : ''};
        }"""
        r = eval_js(fr, js, [text, list(buttons)])
        if not r["clicked"]:
            raise PageRejected(f"意见窗口里没找到提交按钮（{buttons}），意见框：{r['filled'] or '没找到'}")
        return f"填意见（{r['filled'] or '无意见框'}）并点「{r['clicked']}」"

    return match, handle


# ---------------- 限时取值（frame.evaluate 本身没有超时，页面在跳转时会一直挂住） ----------------

def eval_js(frame, js, arg=None, timeout=DEFAULT_TIMEOUT):
    """在 frame 里执行同步的 JS 函数并取回结果，最多等 timeout 毫秒。js 形如 "(arg) => ..." 或 "() => ..."。"""
    wrapped = f"(arg) => {{ const r = ({js})(arg); return {{v: r === undefined ? null : r}}; }}"
    handle = frame.wait_for_function(wrapped, arg=arg, timeout=timeout)
    try:
        return handle.json_value()["v"]
    finally:
        handle.dispose()


def try_eval(frame, js, arg=None, timeout=3000, default=None):
    try:
        return eval_js(frame, js, arg, timeout)
    except Exception:  # noqa: BLE001  frame 已销毁、在跳转、超时
        return default


def find_frame(page, has=None, url=None, timeout=DEFAULT_TIMEOUT):
    """找到满足条件的 frame：has 是 JS 表达式（如 "mini.get('datagrid')"），url 是地址关键字。找不到抛 TimeoutError。"""
    check = f"() => {{ try {{ return typeof mini !== 'undefined' && !!({has}); }} catch (e) {{ return false; }} }}" if has else None
    end = time.time() + timeout / 1000
    while time.time() < end:
        for fr in reversed(page.frames):
            if url and url not in (fr.url or ""):
                continue
            if check is None or try_eval(fr, check, timeout=1500):
                return fr
        time.sleep(0.5)
    raise TimeoutError(f"{timeout // 1000} 秒内没找到 frame（has={has!r}, url={url!r}）。现有：{[f.url[:80] for f in page.frames]}")


def goto(page, url, timeout=45000):
    """打开页面：只等 DOM 加载，超时不抛错（EPOINT 页面常有加载不完的资源），返回是否在限时内完成。"""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------- 一次读全表单 ----------------

_DUMP_JS = r"""() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));
  const out = {url: location.href.slice(0, 160), controls: [], buttons: [], grids: [], boxes: []};
  if (typeof mini === 'undefined') { out.mini = false; return out; }
  document.querySelectorAll('[id]').forEach(el => {
    let c; try { c = mini.get(el.id); } catch (e) { return; }
    if (!c || c.el !== el) return;
    const cls = c.uiCls || '';
    if (/mini-(datagrid|treegrid)/.test(cls)) {
      let rows = []; try { rows = c.getData() || []; } catch (e) {}
      out.grids.push({id: el.id, rows: rows.length, cols: (c.columns || []).map(x => x.field).filter(Boolean).slice(0, 30),
                      multi: !!c.multiSelect, sample: rows.slice(0, 2)});
      return;
    }
    if (/mini-(button|panel|window|layout|splitter|tabs|toolbar|fit|form)/.test(cls)) return;
    const item = {id: el.id, type: cls.replace('mini-', ''), required: !!c.required, visible: vis(el),
                  enabled: c.enabled !== false, value: null, text: null};
    try { item.value = c.getValue(); } catch (e) {}
    try { if (c.getText) item.text = c.getText(); } catch (e) {}
    try { if (c.getData) { const d = c.getData() || []; item.options = d.slice(0, 20).map(o => [o[c.valueField || 'id'], o[c.textField || 'text']]); item.optionCount = d.length; } } catch (e) {}
    const lab = el.closest('td') && el.closest('td').previousElementSibling;
    if (lab) item.label = (lab.innerText || '').replace(/\s+/g, '').slice(0, 20);
    out.controls.push(item);
  });
  document.querySelectorAll('.mini-button, a.mini-button, input[type=button], button').forEach(b => {
    if (vis(b)) out.buttons.push({text: (b.innerText || b.value || '').trim(), id: b.id || ''});
  });
  document.querySelectorAll('.mini-messagebox, .mini-window').forEach(w => {
    if (vis(w)) out.boxes.push((w.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200));
  });
  return out;
}"""


def dump_form(target, timeout=DEFAULT_TIMEOUT):
    """一次读全当前页面（或 frame）的 MiniUI 控件：id、类型、是否必填、当前值、下拉选项、标签文字，以及表格、按钮、弹窗。
    传 page 时读所有 frame。摸新表单时先调这一次，再写完整的填表步骤，不要一个控件一个控件地试。"""
    frames = target.frames if hasattr(target, "frames") else [target]
    out = []
    for fr in frames:
        info = try_eval(fr, _DUMP_JS, timeout=timeout)
        if info and info.get("mini") is not False and (info["controls"] or info["grids"] or info["buttons"]):
            out.append(info)
    return out


def print_form(target):
    """dump_form 的易读输出，探针里用。"""
    for info in dump_form(target):
        print(f"== frame {info['url']}")
        for c in info["controls"]:
            flag = ("*" if c["required"] else " ") + ("" if c["visible"] else "(隐藏)")
            opts = f" 选项{c.get('optionCount')}: {c.get('options')[:6]}" if c.get("options") else ""
            print(f"  {flag}{c['id']:<24} {c['type']:<12} {c.get('label') or '':<12} 值={c['value']!r} 文本={c['text']!r}{opts}")
        for g in info["grids"]:
            print(f"  [表格] {g['id']} 行数={g['rows']} 多选={g['multi']} 列={g['cols'][:12]}")
        print(f"  [按钮] {[b['text'] for b in info['buttons'] if b['text']]}")
        if info["boxes"]:
            print(f"  [弹窗] {info['boxes']}")


# ---------------- 填表 ----------------

_FILL_JS = r"""(values) => {
  const res = {};
  for (const [id, v] of Object.entries(values)) {
    const c = mini.get(id);
    if (!c) { res[id] = 'NO_CTRL'; continue; }
    const [val, text] = Array.isArray(v) ? v : [v, null];
    try { c.setValue(val); if (text !== null && c.setText) c.setText(text); c.doValueChanged && c.doValueChanged(); res[id] = String(c.getValue()); }
    catch (e) { res[id] = 'ERR:' + e.message; }
  }
  return res;
}"""

_VALIDATE_JS = r"""() => {
  let ok = null;
  try { ok = (typeof epoint !== 'undefined' && epoint.validate) ? epoint.validate() : null; } catch (e) {}
  if (ok === null) { try { const f = new mini.Form(document.body); f.validate(); ok = f.isValid(); } catch (e) {} }
  const errs = [];
  document.querySelectorAll('.mini-error, .mini-invalid').forEach(e => {
    const t = e.getAttribute('data-tooltip') || e.title || e.id || ''; if (t) errs.push(t.slice(0, 60));
  });
  return {ok, errs: errs.slice(0, 20)};
}"""


def fill_form(frame, values, validate=True):
    """按控件 id 填表：values = {id: 值} 或 {id: (值, 显示文字)}（下拉、弹出选择框要同时给显示文字）。
    返回 {id: 填后的值}；validate=True 时顺带做页面校验，不通过抛 PageRejected 并列出未通过的控件。"""
    res = eval_js(frame, _FILL_JS, {k: list(v) if isinstance(v, tuple) else v for k, v in values.items()})
    missing = [k for k, v in res.items() if v == "NO_CTRL" or str(v).startswith("ERR:")]
    if missing:
        raise PageRejected(f"这些控件填不进去：{ {k: res[k] for k in missing} }（先用 miniui.print_form 看实际 id）")
    if validate:
        v = eval_js(frame, _VALIDATE_JS)
        if v.get("ok") is False:
            raise PageRejected(f"页面校验未通过：{v.get('errs')}")
    return res


def select_rows(frame, grid_id, match=None):
    """勾选表格里的行：match = {字段: 值}，None 表示全选。返回选中行数。"""
    js = r"""([gid, match]) => {
      const g = mini.get(gid); if (!g) return -1;
      const rows = (g.getData() || []).filter(r => !match || Object.entries(match).every(([k, v]) => String(r[k]) === String(v)));
      if (g.multiSelect) g.selects(rows); else if (rows[0]) g.select(rows[0]);
      const s = g.getSelecteds ? g.getSelecteds() : [g.getSelected()];
      return (s || []).filter(Boolean).length;
    }"""
    return eval_js(frame, js, [grid_id, match])


# ---------------- 点按钮 + 自动处理确认框 ----------------

def click(frame, text=None, element_id=None):
    """点 MiniUI 按钮（按文字或 id）。用 DOM 点击，按钮被遮罩挡住时也能点到。返回是否点到。"""
    js = r"""([text, id]) => {
      const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
      let el = id ? document.getElementById(id) : null;
      if (!el && text) el = [...document.querySelectorAll('.mini-button, a, button, input[type=button], span')]
          .find(e => vis(e) && (e.innerText || e.value || '').trim() === text);
      if (!el) return false;
      setTimeout(() => el.click(), 300); return true;   // 异步点：点击引起跳转或关窗时不让取值挂住
    }"""
    return bool(eval_js(frame, js, [text, element_id]))


_BOX_JS = r"""(buttons) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const boxes = [...document.querySelectorAll('.mini-messagebox')].filter(vis);
  if (!boxes.length) return null;
  const box = boxes[boxes.length - 1];
  const text = (box.querySelector('.mini-messagebox-content') || box).innerText.replace(/\s+/g, ' ').trim();
  const btns = [...box.querySelectorAll('.mini-button, a, button, input[type=button]')].filter(vis);
  return {text, buttons: btns.map(b => (b.innerText || b.value || '').trim())};
}"""

_BOX_CLICK_JS = r"""(name) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const boxes = [...document.querySelectorAll('.mini-messagebox')].filter(vis);
  if (!boxes.length) return false;
  const box = boxes[boxes.length - 1];
  const b = [...box.querySelectorAll('.mini-button, a, button, input[type=button]')].filter(vis)
      .find(e => (e.innerText || e.value || '').trim() === name);
  if (b) { b.click(); return true; }
  const close = box.querySelector('.mini-tools-close, .mini-panel-close'); if (close) { close.click(); return true; }
  return false;
}"""


def _native_dialogs(page):
    """给页面挂一次原生对话框自动接受，返回记录列表。"""
    log = getattr(page, "_ztb_dialogs", None)
    if log is None:
        log = []

        def on_dialog(d):
            log.append(f"[原生{d.type}] {d.message}")
            try:
                d.accept()
            except Exception:  # noqa: BLE001
                pass
        page.on("dialog", on_dialog)
        page._ztb_dialogs = log
    return log


def settle(page, wait=8.0, quiet=1.5, accept_reject=False):
    """处理动作之后冒出来的确认框、提示框和已注册的项目弹窗，直到连续 quiet 秒没有新弹窗（最多 wait 秒）。
    返回处理过的提示文字列表。遇到报错/校验类提示抛 PageRejected（accept_reject=True 时只记录不抛）。"""
    native = _native_dialogs(page)
    seen_native = len(native)
    msgs, end, calm_since, done_frames = [], time.time() + wait, time.time(), set()
    while time.time() < end:
        acted = False
        for fr in list(page.frames):
            for name, match, handle in _handlers:
                try:
                    if id(fr) not in done_frames and not fr.is_detached() and match(fr):
                        done_frames.add(id(fr))
                        msgs.append(f"[{name}] {handle(page, fr) or ''}".strip())
                        acted = True
                        break
                except Exception as e:  # noqa: BLE001
                    msgs.append(f"[{name}] 处理失败：{type(e).__name__}: {str(e)[:120]}")
                    raise PageRejected("；".join(msgs)) from e
            if acted:
                break
            box = try_eval(fr, _BOX_JS, CONFIRM_BUTTONS, timeout=1500)
            if not box:
                continue
            text, buttons = box["text"], box["buttons"]
            reject = bool(REJECT_WORDS.search(text)) and not re.search(r"成功|确定要|是否|确认要", text)
            target = next((b for b in CONFIRM_BUTTONS if b in buttons), None)
            try_eval(fr, _BOX_CLICK_JS, target or "", timeout=1500)
            msgs.append(("[拒绝] " if reject else "") + text)
            if reject and not accept_reject:
                raise PageRejected(f"页面提示：{text}（已处理的提示：{msgs[:-1]}）")
            acted = True
            break
        if len(native) > seen_native:
            msgs.extend(native[seen_native:])
            seen_native = len(native)
            acted = True
        if acted:
            calm_since = time.time()
            end = max(end, time.time() + quiet)
        elif time.time() - calm_since >= quiet:
            break
        time.sleep(0.4)
    return msgs


def click_and_settle(page, frame, text=None, element_id=None, wait=8.0, **kw):
    """点按钮并处理随后的确认框/提示框，返回提示文字列表。按钮没找到抛 PageRejected。"""
    _native_dialogs(page)
    if not click(frame, text, element_id):
        raise PageRejected(f"没找到按钮「{text or element_id}」（用 miniui.print_form 看当前可见按钮）")
    return settle(page, wait=wait, **kw)


# ---------------- 从列表页回读（测试环境没有数据库时，用它确认每一步的结果） ----------------

_GRID_JS = r"""([gid, match, fields]) => {
  const g = mini.get(gid); if (!g) return null;
  const rows = (g.getData() || []).filter(r => Object.entries(match).every(([k, v]) => String(r[k] ?? '').includes(String(v))));
  return rows.map(r => fields ? Object.fromEntries(fields.map(f => [f, r[f]])) : r);
}"""


def grid_rows(frame, match, grid_id="datagrid", fields=None):
    """当前表格里满足 match（{字段: 包含的值}）的行。"""
    return eval_js(frame, _GRID_JS, [grid_id, match, fields]) or []


def wait_row(page, list_url, match, grid_id="datagrid", fields=None, search=None, timeout=60, until=None):
    """在**新标签**里打开列表页，找到满足 match 的行并返回（dict）；找不到就隔几秒刷新再找，超时抛 TimeoutError。
    - 测试环境没有数据库：造数每一步保存/提交后用它确认结果（取 rowguid、编号、状态），代替查库
    - search：{控件id: 值}，先填搜索条件再查（列表分页时必须给，否则新数据可能不在第一页）
    - until：对行的额外判断，如 lambda r: r["auditstatus"] == "3"
    用完关闭这个标签，不影响原页面。"""
    tab = page.context.new_page()
    _native_dialogs(tab)
    try:
        end = time.time() + timeout
        last = []
        while time.time() < end:
            goto(tab, list_url)
            try:
                fr = find_frame(tab, has=f"mini.get('{grid_id}')", timeout=20000)
            except TimeoutError:
                continue
            if search:
                fill_form(fr, search, validate=False)
                click(fr, "搜索") or click(fr, "查询")
            for _ in range(10):   # 表格数据异步加载
                time.sleep(1)
                if try_eval(fr, f"() => !mini.get('{grid_id}').isLoading || !mini.get('{grid_id}').isLoading()", default=True):
                    break
            last = grid_rows(fr, match, grid_id, fields)
            hits = [r for r in last if until is None or until(r)]
            if hits:
                return hits[0]
            time.sleep(3)
        raise TimeoutError(f"{timeout} 秒内列表 {list_url} 里没找到 {match}"
                           + (f"（找到 {len(last)} 行但状态不符：{json.dumps(last[:2], ensure_ascii=False)[:300]}）" if last else ""))
    finally:
        tab.close()
