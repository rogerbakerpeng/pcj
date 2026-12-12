"""新点（EPOINT）框架 / MiniUI 页面的通用操作（框架层）。招投标、政府采购这些系统都是这套前端，造数脚本直接复用。

    from common import miniui
    fr = miniui.open_list(page, base + "/zfcg/xx/xx_list")                       # 打开列表页，等表格有数据
    miniui.print_form(page)                                                       # 一次读全：控件、必填、下拉选项、表格、按钮、弹窗
    dlg = miniui.find_frame(page, url="xx_workflow", has="mini.get('xxname')", ready=miniui.XHR_QUIET)   # 等弹窗初始化完
    miniui.fill_form(dlg, {"xxname": "AUTO_xxx", "caigoufs": ("4", "框架协议")})  # 按 id 填表 + epoint.validate()
    ok, msgs = miniui.save_and_wait(page, dlg, "修改保存", "xxaction/btnSave_Click", "xx_workflow")   # 确认真存上了
    handle = miniui.press_workflow_button(page, wf, "提交采购人分包")             # 工作流按钮 → 办理窗口
    miniui.sign_and_submit(page, handle)                                          # 填意见 → 确认提交 → 处理提示框
    row = miniui.wait_row(page, base + "/zfcg/xx/xx_list", {"xxname": "AUTO_xxx"})   # 无库环境从列表页确认结果
    rows = miniui.search_list(fr, {"bdno": "CZ2026-0012-001", "rblAuditstatus": ""})  # 查询并确认条件没被自动刷新冲掉
    miniui.row_action(fr, {"bdno": "CZ2026-0012-001"}, "编辑")                     # 操作列精确点按钮，灰的直接报原因
    miniui.pick_row(dlg, {"biaoduanno": "CZ2026-0012-001"}, confirm="确认选择")    # 挑选弹窗：选中并校验后再确认

这些方法都是在测试环境实跑踩坑后沉淀的（2026-12-03 框架协议全链，见 docs/新点页面经验.md），写新流程前先读那份文档。
最要紧的几条：
- 等待一律 miniui.sleep(page, 秒)（page.wait_for_timeout），**不用 time.sleep**：同步接口在 time.sleep 期间不处理浏览器事件，
  新弹窗不会出现在 page.frames 里，会误判成「点了没反应」
- 弹窗出现 ≠ 能填：page_load 回调会重置表单，用 ready=XHR_QUIET 等初始化结束再填
- 点保存「没请求、没提示、弹窗不关」= epoint.validate() 没过（MiniUI 校验失败只标红不弹框），看 errors(frame)
- 点了会关窗的按钮报 Frame was detached = 已经点了，回读确认，不要重点
- 编辑页用列表行按钮里的地址做**顶层导航**（edit_url），不要只换 iframe 地址

确认框处理（settle）：原生 alert/confirm 自动接受；MiniUI 询问框、成功提示点「确定」；校验失败、报错类提示抛 PageRejected，不盲点过去。
"""
import json
import re
import time
from urllib.parse import urljoin

DEFAULT_TIMEOUT = 15000
REJECT_WORDS = re.compile(r"失败|错误|请填写|请选择|请先|不能为空|不能|必须|异常|不允许|无权|未通过|有误|超出|重复")
CONFIRM_BUTTONS = ("确定", "是", "确认", "提交", "OK", "Ok", "继续", "我知道了", "关闭")
OPINION = "AUTO_自动化造数：资料齐全，同意。"

# 弹窗自己的初始化已结束：<xxxaction>/page_load 已返回（没返回时它的回调会把表单重置），且 600ms 内没有新请求结束。
# 只用于 iframe 弹窗，不用于会轮询的顶层页面；页面不发 page_load 时会等到超时，改用 has= 条件
XHR_QUIET = """() => {
    if (document.readyState !== 'complete') return false;
    const xs = performance.getEntriesByType('resource').filter(e => /^(xmlhttprequest|fetch)$/.test(e.initiatorType));
    if (!xs.some(e => /\\/page_load(?:\\?|$)/.test(e.name))) return false;
    const last = xs.reduce((m, e) => Math.max(m, e.responseEnd), 0);
    return performance.now() - last > 600;
}"""
# 工作流办理窗口（commonoperationhandle）的「确认提交」已渲染
HANDLE_READY = "() => document.readyState === 'complete' && !!document.getElementById('btnsubmit')"
# 菜单「统一流程 → 高级工作流 → 流程监控」；不同产品版本 moduleGuid 可能不同，用 flow_chart(monitor_url=...) 覆盖
MONITOR_URL = "/frame/pages/epointworkflow/client/processversioninstancelist?moduleGuid=a6a9b0b1-b90f-4fcf-b43e-4a0d697a831c"

_handlers = []   # [(名称, 判断函数(frame) -> bool, 处理函数(page, frame) -> 文字)]


class PageRejected(Exception):
    """页面给出了校验失败或报错提示，或者页面没有按预期响应。消息里带页面上看到的原文。"""


def _is_detached_error(e):
    return "detached" in str(e).lower() or "target closed" in str(e).lower()


def _page_of(target):
    return target.page if hasattr(target, "page") and not hasattr(target, "frames") else target


def sleep(target, seconds):
    """页面侧的等待：page.wait_for_timeout，让新弹窗、请求结果等浏览器事件正常送达。造数代码里不要用 time.sleep。"""
    try:
        _page_of(target).wait_for_timeout(int(seconds * 1000))
    except Exception:  # noqa: BLE001  页面已关闭
        time.sleep(seconds)


# ---------------- 限时取值（frame.evaluate 本身没有超时，页面在跳转时会一直挂住） ----------------

def eval_js(frame, js, arg=None, timeout=DEFAULT_TIMEOUT):
    """在 frame 里执行同步的 JS 函数并取回结果，最多等 timeout 毫秒。js 形如 "(arg) => ..." 或 "() => ..."。"""
    wrapped = f"(arg) => {{ const r = ({js})(arg); return {{v: r === undefined ? null : r}}; }}"
    handle = frame.wait_for_function(wrapped, arg=arg, timeout=timeout)
    try:
        return handle.json_value()["v"]
    finally:
        try:
            handle.dispose()
        except Exception:  # noqa: BLE001
            pass


def try_eval(frame, js, arg=None, timeout=3000, default=None):
    try:
        return eval_js(frame, js, arg, timeout)
    except Exception:  # noqa: BLE001  frame 已销毁、在跳转、超时
        return default


def click_js(frame, js, arg=None):
    """执行一段「点按钮」的 JS 并返回结果。按钮所在窗口被同步关掉时（办理窗口的「确认提交」、选择弹窗的「确认选择」）
    取结果会报 Frame was detached，但点击已经发出：按已点击返回 True，成败由调用方回读判定。"""
    try:
        return eval_js(frame, js, arg)
    except Exception as e:  # noqa: BLE001
        if _is_detached_error(e):
            return True
        raise


def find_frame(page, has=None, url=None, ready=None, timeout=DEFAULT_TIMEOUT):
    """等一个窗口 / iframe 出现并就绪：url 是地址关键字，has 是 JS 表达式（如 "mini.get('datagrid')"），
    ready 是就绪判断（如 XHR_QUIET、HANDLE_READY）。超时抛 TimeoutError，并区分「没出现」和「出现了但没就绪」。"""
    check = f"() => {{ try {{ return typeof mini !== 'undefined' && !!({has}); }} catch (e) {{ return false; }} }}" if has else None
    end = time.time() + timeout / 1000
    seen = False
    while time.time() < end:
        for fr in reversed(page.frames):
            try:
                if fr.is_detached() or (url and url not in (fr.url or "")):
                    continue
                if check and not try_eval(fr, check, timeout=1500):
                    continue
                seen = True
                if ready and not try_eval(fr, ready, timeout=1500):
                    continue
                return fr
            except Exception:  # noqa: BLE001  frame 在跳转中
                continue
        sleep(page, 0.2)
    if seen:
        raise TimeoutError(f"窗口（url={url!r}, has={has!r}）出现了，但 {timeout // 1000} 秒内没就绪（{(ready or '')[:60]}）；"
                           f"最近请求：{requests_log(page)[-10:]}")
    raise TimeoutError(f"{timeout // 1000} 秒内没出现窗口（url={url!r}, has={has!r}）。现有：{[f.url[-80:] for f in page.frames]}")


def find_frame_with_buttons(page, buttons):
    """找可见按钮里同时有 buttons 这几个的 frame（如编辑页工具栏 ("修改保存", "提交信息")）；没有返回 None。"""
    js = """(ids) => { if (typeof mini === 'undefined') return false;
        const t = [...document.querySelectorAll('.mini-button')].filter(e => e.offsetWidth || e.offsetHeight).map(e => (e.innerText || '').trim());
        return ids.every(x => t.includes(x)); }"""
    for fr in list(page.frames):
        try:
            if not fr.is_detached() and try_eval(fr, js, list(buttons), timeout=2000):
                return fr
        except Exception:  # noqa: BLE001
            continue
    return None


def goto(page, url, timeout=45000):
    """打开页面：只等 DOM 加载，超时不抛错（EPOINT 页面常有加载不完的资源），返回是否在限时内完成。"""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------- 请求记录：确认保存/提交请求是不是真的发出了 ----------------

def requests_log(page):
    """本页面发过的后台请求 [(时间, 路径)]（/rest/ 之后的部分），第一次调用时开始记录。"""
    log = getattr(page, "_ztb_requests", None)
    if log is None:
        log = page._ztb_requests = []

        def on_request(r):
            if "/rest/" in r.url:
                log.append((time.strftime("%H:%M:%S"), re.sub(r"^.*?/rest/", "", r.url).split("?")[0]))
        page.on("request", on_request)
    return log


# ---------------- 一次读全表单 ----------------

_DUMP_JS = r"""() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));
  const out = {url: location.href.slice(0, 160), controls: [], buttons: [], grids: [], boxes: [], uploads: 0};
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
    const box = el.closest('[role="control"]');
    const lab = (box && box.getAttribute('label')) || (el.closest('td') && el.closest('td').previousElementSibling && el.closest('td').previousElementSibling.innerText) || '';
    if (lab) item.label = lab.replace(/\s+/g, '').slice(0, 20);
    out.controls.push(item);
  });
  document.querySelectorAll('.mini-button, a.mini-button, input[type=button], button').forEach(b => {
    if (vis(b)) out.buttons.push({text: (b.innerText || b.value || '').trim(), id: b.id || ''});
  });
  document.querySelectorAll('.mini-messagebox, .mini-window').forEach(w => {
    if (vis(w)) out.boxes.push((w.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200));
  });
  out.uploads = document.querySelectorAll('input.webuploader-element-invisible, input[type=file]').length;
  try { out.validate = (typeof epoint !== 'undefined' && epoint.validate) ? String(epoint.validate()) : null; } catch (e) { out.validate = 'ERR'; }
  return out;
}"""


def dump_form(target, timeout=DEFAULT_TIMEOUT):
    """一次读全页面（或 frame）里的 MiniUI 控件：id、类型、是否必填、当前值、下拉选项、标签文字，以及表格、按钮、弹窗、
    上传控件个数、epoint.validate() 结果。传 page 时读所有 frame。摸新表单时先调这一次，再写完整的一步。"""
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
        print(f"== frame {info['url']}  validate={info.get('validate')}  上传控件={info.get('uploads')}")
        for c in info["controls"]:
            flag = ("*" if c["required"] else " ") + ("" if c["visible"] else "(隐藏)")
            opts = f" 选项{c.get('optionCount')}: {c.get('options')[:6]}" if c.get("options") else ""
            print(f"  {flag}{c['id']:<24} {c['type']:<12} {c.get('label') or '':<12} 值={c['value']!r} 文本={c['text']!r}{opts}")
        for g in info["grids"]:
            print(f"  [表格] {g['id']} 行数={g['rows']} 多选={g['multi']} 列={g['cols'][:12]}")
        print(f"  [按钮] {[b['text'] or '#' + b['id'] for b in info['buttons'] if b['text'] or b['id']]}")
        if info["boxes"]:
            print(f"  [弹窗] {info['boxes']}")


def buttons(frame):
    """frame 里可见按钮的文字。"""
    return try_eval(frame, r"""() => [...document.querySelectorAll('.mini-button, button, a')]
        .filter(e => e.offsetWidth || e.offsetHeight).map(e => (e.innerText || e.value || '').trim()).filter(t => t && t.length <= 16)""", default=[])


def errors(frame):
    """校验没过的控件（id + 表单上的 label）。MiniUI 校验失败只标红不弹框，排查「点了没反应」靠它。"""
    return try_eval(frame, r"""() => [...document.querySelectorAll('.mini-error, .mini-invalid')].map(e => {
        const id = e.getAttribute('data-tooltip') || e.title || e.id || '';
        const box = e.closest ? e.closest('[role="control"]') : null;
        const label = box ? (box.getAttribute('label') || '') : '';
        return id + (label ? '(' + label + ')' : '');
    }).filter(s => s && s !== '(').slice(0, 20)""", default=[])


def validate(frame, what="表单"):
    """执行 epoint.validate()（没有时用 mini.Form 校验），不通过抛 PageRejected 并列出没过的控件。"""
    js = r"""() => {
      try { if (typeof epoint !== 'undefined' && epoint.validate) return String(epoint.validate()); } catch (e) { return 'ERR:' + e.message; }
      try { const f = new mini.Form(document.body); f.validate(); return String(f.isValid()); } catch (e) { return 'NA'; }
    }"""
    ok = eval_js(frame, js)
    if ok not in ("true", "NA"):
        raise PageRejected(f"{what}校验未通过（validate={ok}）：{errors(frame)}")
    return True


# ---------------- 填表 / 选择 ----------------

_FILL_JS = r"""(values) => {
  const res = {};
  for (const [id, v] of Object.entries(values)) {
    const c = mini.get(id);
    if (!c) { res[id] = 'NO_CTRL'; continue; }
    let [val, text] = Array.isArray(v) ? v : [v, null];
    // 日期控件给字符串 '2026-01-31'（或带时间）时转成 Date：有的页面 setValue 字符串不生效，必填校验会报「xx必填」
    if (/date/i.test(c.type || '') && typeof val === 'string' && /^\d{4}-\d{1,2}-\d{1,2}/.test(val)) val = new Date(val.replace(/-/g, '/'));
    try { c.setValue(val); if (text !== null && c.setText) c.setText(text); c.doValueChanged && c.doValueChanged(); res[id] = String(c.getValue()); }
    catch (e) { res[id] = 'ERR:' + e.message; }
  }
  return res;
}"""


def fill_form(frame, values, check=True, validate=None):
    """按控件 id 填表：values = {id: 值} 或 {id: (值, 显示文字)}（下拉、弹出选择框要同时给显示文字）。
    日期控件直接给 '2026-01-31' 字符串，自动转成日期；**一张表的所有控件（含日期）放在一次调用里**，填完才校验，
    不要先填文本再单独填日期——先填的那次会因为日期还空着报「xx必填」。
    注意 setValue 不触发 onblur：页面靠 onblur 计算的字段（如 单价×数量=金额）要自己算好一起填。
    check=True 时顺带 validate()，不通过抛 PageRejected。返回 {id: 填后的值}。"""
    res = eval_js(frame, _FILL_JS, {k: list(v) if isinstance(v, tuple) else v for k, v in values.items()})
    bad = {k: v for k, v in res.items() if v == "NO_CTRL" or str(v).startswith("ERR:")}
    if bad:
        raise PageRejected(f"这些控件填不进去：{bad}（先用 miniui.print_form 看实际 id）")
    if validate is not None:          # 旧参数名，兼容 2026.12.03 写的脚本
        check = validate
    if check:
        _validate(frame)
    return res


def wait_options(frame, ctrl_id, timeout=25):
    """等下拉框的数据加载出来（很多下拉按上一个选择异步加载，不等直接填会拿到空数据），返回选项个数。"""
    end = time.time() + timeout
    while time.time() < end:
        n = try_eval(frame, "(id) => { const c = mini.get(id); return c && c.getData ? (c.getData() || []).length : -1; }", ctrl_id)
        if n and n > 0:
            return n
        sleep(frame, 0.8)
    raise PageRejected(f"下拉 {ctrl_id} {timeout} 秒内没有数据")


def pick_tree_node(frame, ctrl_id, node_id, name="", timeout=60):
    """在树形选择控件（如选人弹窗的 tabstreeselect）里按节点 id 选中，返回选中的值。"""
    js = r"""([cid, nid, name]) => {
        const t = mini.get(cid); if (!t) return 'NO_CTRL';
        const find = arr => { for (const x of (arr || [])) { if ((x.id || x.objectid) === nid) return x; if (x.children) { const r = find(x.children); if (r) return r; } } return null; };
        const node = find(t.getData()); if (!node) return 'NO_NODE';
        t.setSelectedNodes && t.setSelectedNodes([node]); t.setValue(nid); t.setText && t.setText(node.text || name);
        return String(t.getValue());
    }"""
    end, got = time.time() + timeout, None
    while time.time() < end:
        got = try_eval(frame, js, [ctrl_id, node_id, name])
        if got == node_id:
            return got
        sleep(frame, 1)
    raise PageRejected(f"树 {ctrl_id} 里没选中 {name or node_id}：{got}")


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


def upload(frame, files, expect_names=None, timeout=60):
    """往页面的上传控件（webuploader）依次传文件：files = [路径, ...]，按页面上上传控件出现的顺序对应。
    传完等页面上出现文件名才返回；页面上已经有这些文件名就跳过（续跑时不重复传）。
    上传后附件组件要重新加载页面才把文件读进校验状态：之后要点「新增」「提交」的，先 page.reload 再 validate。"""
    names = expect_names or [str(f).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0] for f in files]
    text = try_eval(frame, "() => document.body.innerText || ''", default="") or ""
    if all(n in text for n in names):
        return "已存在"
    inputs = frame.locator("input.webuploader-element-invisible, input[type=file]")
    if inputs.count() < len(files):
        raise PageRejected(f"页面只有 {inputs.count()} 个上传控件，少于要传的 {len(files)} 个文件")
    for idx, f in enumerate(files):
        inputs.nth(idx).set_input_files(str(f), timeout=90000)
        sleep(frame, 2.5)
    end = time.time() + timeout
    while time.time() < end:
        text = try_eval(frame, "() => document.body.innerText || ''", default="") or ""
        if all(n in text for n in names):
            return "已上传"
        sleep(frame, 2)
    raise PageRejected(f"上传后 {timeout} 秒内页面没出现文件名 {names}")


# ---------------- 点按钮 ----------------

_FIRE_JS = r"""([text, id]) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  let el = id ? document.getElementById(id) : null;
  if (!el && text) el = [...document.querySelectorAll('.mini-button')].find(e => vis(e) && (e.innerText || '').trim() === text)
      || [...document.querySelectorAll('a, button, input[type=button], span')].find(e => vis(e) && (e.innerText || e.value || '').trim() === text);
  if (!el) return '';
  const w = (typeof mini !== 'undefined') ? mini.get(el) : null;
  if (w && w.fire) { w.fire('click'); return 'fire'; }
  el.click(); return 'click';
}"""


def click(frame, text=None, element_id=None):
    """点按钮（按文字或 id）。MiniUI 按钮用控件自己的 fire('click')（工作流按钮用 DOM click 不一定触发），其它元素 DOM click。
    窗口随点击关闭（Frame was detached）按已点击处理。返回是否点到。
    少数按钮绑的是 onmouseup（如流程监控的放大镜），要用 Playwright 真实点击：frame.locator(...).click()。"""
    return bool(click_js(frame, _FIRE_JS, [text, element_id]))


def close_top_windows(page, times=5):
    """关掉最上层的 mini 弹窗（在线编辑器、预览、检测结果），否则后面的按钮会被挡住。"""
    for _ in range(times):
        try:
            win = page.locator(".mini-window:visible .mini-tools-close")
            if not win.count():
                return
            win.last.click(timeout=5000)
        except Exception:  # noqa: BLE001  弹窗正在关闭
            pass
        sleep(page, 0.5)


def hide_windows(page, url_pattern):
    """隐藏残留的、内嵌地址匹配 url_pattern 的 mini 弹窗：不关掉的话下一次「新增」会复用旧表单，变成更新同一条记录。"""
    page.evaluate("""(pat) => { const re = new RegExp(pat, 'i');
        for (const w of document.querySelectorAll('.mini-window')) {
            const f = w.querySelector('iframe'); if (!f || !re.test(f.src || '')) continue;
            const mw = (typeof mini !== 'undefined') ? mini.get(w.id) : null;
            if (mw && mw.hide) mw.hide(); else w.style.display = 'none';
        } }""", url_pattern)
    sleep(page, 0.8)


# ---------------- 确认框 / 提示框 ----------------

# 提示框有两种：.mini-messagebox；以及 mini-window 形式的小提示（如编辑页保存后的「提醒 保存成功！ 确定」：
# 窗口里没有 iframe、文字很短、有「确定」按钮）。两种都认。
_BOXES_EXPR = r"""(() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const btnText = b => (b.innerText || b.value || '').trim();
  const msg = [...document.querySelectorAll('.mini-messagebox')].filter(vis);
  const win = [...document.querySelectorAll('.mini-window')].filter(w => vis(w) && !w.classList.contains('mini-messagebox')
      && !w.querySelector('iframe') && !w.querySelector('textarea, input[type=text]:not([readonly])') && (w.innerText || '').trim().length < 200
      && [...w.querySelectorAll('.mini-button, a, button, input[type=button]')].some(b => vis(b) && /^(确定|确认|知道了|我知道了|OK)$/.test(btnText(b))));
  return msg.concat(win);
})()"""
_BOX_JS = r"""() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const boxes = __BOXES__;
  if (!boxes.length) return null;
  const box = boxes[boxes.length - 1];
  const text = (box.querySelector('.mini-messagebox-content') || box.querySelector('.mini-panel-body') || box).innerText.replace(/\s+/g, ' ').trim();
  const btns = [...box.querySelectorAll('.mini-button, a, button, input[type=button]')].filter(vis);
  return {text, buttons: btns.map(b => (b.innerText || b.value || '').trim())};
}"""

_BOX_CLICK_JS = r"""(name) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const boxes = __BOXES__;
  if (!boxes.length) return false;
  const box = boxes[boxes.length - 1];
  const b = [...box.querySelectorAll('.mini-button, a, button, input[type=button]')].filter(vis)
      .find(e => (e.innerText || e.value || '').trim() === name);
  if (b) { const w = (typeof mini !== 'undefined') ? mini.get(b) : null; if (w && w.fire) w.fire('click'); else b.click(); return true; }
  const close = box.querySelector('.mini-tools-close, .mini-panel-close'); if (close) { close.click(); return true; }
  const mw = (typeof mini !== 'undefined' && box.id) ? mini.get(box.id) : null; if (mw && mw.hide) { mw.hide(); return true; }
  return false;
}"""
_BOX_JS = _BOX_JS.replace("__BOXES__", _BOXES_EXPR)
_BOX_CLICK_JS = _BOX_CLICK_JS.replace("__BOXES__", _BOXES_EXPR)


def native_dialogs(page):
    """原生 alert/confirm 自动接受，返回记录列表（文字）。整个页面只挂一次。在线编辑器「保存文件」等的结果就是原生提示框。"""
    log = getattr(page, "_ztb_dialogs", None)
    if log is None:
        log = []

        def on_dialog(d):
            log.append(f"[原生{d.type}] {(d.message or '').strip()}")
            try:
                d.accept()
            except Exception:  # noqa: BLE001
                pass
        page.on("dialog", on_dialog)
        page._ztb_dialogs = log
    return log


def register_handler(name, match, handle):
    """注册项目特有弹窗的处理方式。match(frame) 判断是不是它，handle(page, frame) 处理并返回说明文字。之后 settle 自动处理。"""
    _handlers[:] = [h for h in _handlers if h[0] != name]
    _handlers.append((name, match, handle))


def settle(page, wait=8.0, quiet=1.5, accept_reject=False, since=None):
    """处理动作之后冒出来的确认框、提示框和已注册的弹窗，直到连续 quiet 秒没有新弹窗（最多 wait 秒）。
    返回处理过的提示文字列表；报错/校验类提示加「[拒绝] 」前缀并抛 PageRejected（accept_reject=True 时只记录不抛）。"""
    native = native_dialogs(page)
    seen_native = len(native) if since is None else since      # since：点按钮前的原生提示条数，点击当下弹出的也要算上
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
                    if _is_detached_error(e):
                        msgs.append(f"[{name}] 窗口已关闭（按已处理，结果以回读为准）")
                        acted = True
                        break
                    msgs.append(f"[{name}] 处理失败：{type(e).__name__}: {str(e)[:120]}")
                    raise PageRejected("；".join(msgs)) from e
            if acted:
                break
            box = try_eval(fr, _BOX_JS, timeout=1500)
            if not box:
                continue
            text, btns = box["text"], box["buttons"]
            reject = bool(REJECT_WORDS.search(text)) and not re.search(r"成功|确定要|是否|确认要", text)
            target = next((b for b in CONFIRM_BUTTONS if b in btns), None)
            try_eval(fr, _BOX_CLICK_JS, target or "", timeout=1500)
            msgs.append(("[拒绝] " if reject else "") + text)
            if reject and not accept_reject:
                raise PageRejected(f"页面提示：{text}（之前处理的提示：{msgs[:-1]}）")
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
        sleep(page, 0.4)
    return msgs


def click_and_settle(page, frame, text=None, element_id=None, wait=8.0, **kw):
    """点按钮并处理随后的确认框/提示框，返回提示文字列表。按钮没找到抛 PageRejected（带当前可见按钮）。"""
    n0 = len(native_dialogs(page))
    if not click(frame, text, element_id):
        raise PageRejected(f"没找到按钮「{text or element_id}」；可见按钮：{buttons(frame)}")
    return settle(page, wait=wait, since=n0, **kw)


def save_and_wait(page, frame, button, req_key, frame_key, timeout=15, tries=3):
    """点保存并确认真的存上了：保存请求（路径含 req_key）发出、且弹窗（地址含 frame_key）关闭或出现「成功」提示。
    没生效就等 2 秒再点，最多 tries 次；仍不行抛 PageRejected，带校验错误、提示和相关请求。返回提示文字列表。
    「点了保存、没请求、没提示、弹窗不关」几乎都是 epoint.validate() 没过，或 page_load 回调把表单重置了（见 XHR_QUIET）。"""
    log, msgs = requests_log(page), []
    for _ in range(tries):
        n0, d0 = len(log), len(native_dialogs(page))
        if not click(frame, button):
            raise PageRejected(f"没找到按钮「{button}」；可见按钮：{buttons(frame)}")
        end = time.time() + timeout
        while time.time() < end:
            msgs += settle(page, wait=1.0, quiet=0.5, accept_reject=True, since=d0)
            d0 = len(native_dialogs(page))
            rejected = [m for m in msgs if m.startswith("[拒绝]")]
            if rejected:
                raise PageRejected(f"点「{button}」后页面拒绝：{rejected}")
            sent = any(req_key in r[1] for r in log[n0:])
            gone = not any(frame_key in (f.url or "") for f in page.frames)
            if sent and (gone or any("成功" in m for m in msgs)):
                sleep(page, 0.8)        # 让主页面的刷新（表格、合计金额）跑完
                return msgs
            sleep(page, 0.3)
        sleep(page, 2)
    raise PageRejected(f"点「{button}」{tries} 次都没存上：校验错误 {errors(frame) if not frame.is_detached() else '窗口已关'}，"
                       f"提示 {msgs}，相关请求 {[r for r in log if req_key.split('/')[0] in r[1]][-6:]}")


# ---------------- 工作流：提交、办理意见、确认 ----------------

_OPINION_JS = r"""(text) => {
    const put = el => { if (!el) return 0; el.value = text; el.innerText = text;
        el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); return 1; };
    let n = 0;
    for (const id of ['commonopinionlist$value', 'smscontent$text', 'opinion-text']) n += put(document.getElementById(id));
    for (const ta of document.querySelectorAll('textarea')) n += put(ta);
    for (const e of document.querySelectorAll('[contenteditable=true]')) n += put(e);
    return n;
}"""


def press_workflow_button(page, wf, text, timeout=60):
    """点工作流页的提交/确认按钮（如「提交采购人分包」「确认分包」），等办理窗口（commonoperationhandle）就绪并返回它。"""
    native_dialogs(page)
    if not click(wf, text):
        raise PageRejected(f"工作流页里找不到按钮「{text}」；可见按钮：{buttons(wf)}")
    return find_frame(page, url="commonoperationhandle", ready=HANDLE_READY, timeout=timeout * 1000)


def find_forward_button(wf):
    """工作流页上往前走的那个按钮（「确认分包」「审核通过」之类，排除退回/驳回/修改保存）；分不清或没有返回 ''（多半当前账号不是处理人）。"""
    btns = try_eval(wf, r"""() => {
        const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
        return [...document.querySelectorAll('#handlecontrols_btnlst .mini-button')].filter(vis)
            .map(e => (e.innerText || '').trim()).filter(t => t && t !== '修改保存' && !/退回|驳回/.test(t));
    }""", default=[]) or []
    fwd = [b for b in btns if re.search(r"确认|通过|同意|提交", b)]
    if len(fwd) == 1:
        return fwd[0]
    return btns[0] if len(btns) == 1 else ""


def sign_and_submit(page, handle=None, opinion=OPINION, timeout=60):
    """办理窗口：填意见 → 「确认提交」(#btnsubmit) → 处理随后的提示框；被拒抛 PageRejected，返回提示文字。
    办理窗口刚打开时可能重建一次，填意见撞上会 detached：重新找到再填。点提交后窗口同步关闭属正常，成败以回读为准。"""
    handle = handle or find_frame(page, url="commonoperationhandle", ready=HANDLE_READY, timeout=timeout * 1000)
    try:
        eval_js(handle, _OPINION_JS, opinion)
    except Exception as e:  # noqa: BLE001
        if not _is_detached_error(e):
            raise
        try:
            handle = find_frame(page, url="commonoperationhandle", ready=HANDLE_READY, timeout=5000)
            eval_js(handle, _OPINION_JS, opinion)
        except TimeoutError:
            return ["办理窗口已关闭（按已提交处理，结果以回读为准）"]
    if not click(handle, element_id="btnsubmit"):
        raise PageRejected(f"办理窗口里找不到「确认提交」(#btnsubmit)；可见按钮：{buttons(handle)}")
    msgs = settle(page, wait=10, accept_reject=True)
    rejected = [m for m in msgs if m.startswith("[拒绝]")]
    if rejected:
        raise PageRejected(f"确认提交后被页面拒绝：{rejected}（全部提示：{msgs}）")
    return msgs


def opinion_handler(url_key="commonoperationhandle", text=OPINION):
    """注册给 settle 自动处理的办理窗口（填意见 → 确认提交）。流程里已显式调用 sign_and_submit 的就不要再注册，免得提交两次：

        miniui.register_handler("办理意见", *miniui.opinion_handler())
    """
    def match(fr):
        return url_key in (fr.url or "") and try_eval(
            fr, "() => document.readyState === 'complete' && !!document.querySelector('#btnsubmit, textarea, [contenteditable=true]')", timeout=1500)

    def handle(page, fr):
        n = eval_js(fr, _OPINION_JS, text)
        if not click(fr, element_id="btnsubmit") and not any(click(fr, b) for b in ("确认提交", "确定", "提交")):
            raise PageRejected(f"办理窗口里没找到提交按钮；可见按钮：{buttons(fr)}")
        return f"填意见（{n} 处）并确认提交"

    return match, handle


# ---------------- 列表页：打开、回读（测试环境没有数据库时用它确认每一步） ----------------

_GRID_JS = r"""([gid, match, fields]) => {
  const g = mini.get(gid); if (!g) return null;
  const rows = (g.getData() || []).filter(r => Object.entries(match).every(([k, v]) => String(r[k] ?? '').includes(String(v))));
  return rows.map(r => fields ? Object.fromEntries(fields.map(f => [f, r[f]])) : r);
}"""


def grid_rows(frame, match, grid_id="datagrid", fields=None):
    """当前表格里满足 match（{字段: 包含的值}）的行。"""
    return eval_js(frame, _GRID_JS, [grid_id, match, fields]) or []


def wait_grid(frame, grid_id="datagrid", timeout=90):
    """等表格有数据，返回行数。"""
    end = time.time() + timeout
    while time.time() < end:
        n = try_eval(frame, f"() => (mini.get('{grid_id}').getData() || []).length")
        if n:
            return n
        sleep(frame, 1)
    raise TimeoutError(f"表格 {grid_id} {timeout} 秒内没有数据")


_BUSY_JS = r"""(gid) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
  const mask = [...document.querySelectorAll('.mini-mask, .mini-mask-loading, .mini-mask-background, .page-loading')].some(vis);
  let loading = false;
  try { const g = gid && mini.get(gid); loading = !!(g && g.isLoading && g.isLoading()); } catch (e) {}
  return mask || loading;
}"""


def wait_idle(frame, grid_id="datagrid", timeout=30, settle_ms=600):
    """等加载遮罩消失、表格不在加载，并且连续 settle_ms 毫秒保持空闲（列表常有先后两次刷新，只等第一次不够）。
    超时返回 False，不抛错，由调用方决定重载还是报错。"""
    end, calm = time.time() + timeout, None
    while time.time() < end:
        busy = try_eval(frame, _BUSY_JS, grid_id, timeout=2000, default=True)
        if busy:
            calm = None
        elif calm is None:
            calm = time.time()
        elif (time.time() - calm) * 1000 >= settle_ms:
            return True
        sleep(frame, 0.2)
    return False


def open_list(page, url, grid_id="datagrid", timeout=60, need_rows=True):
    """地址直达列表页（菜单会改版，不靠菜单名），等页面空闲（遮罩消失）且表格有数据，返回表格所在 frame。
    列表页偶发初始化卡住（遮罩 30 秒不消失、列表请求没发出）时自动重载一次。"""
    for attempt in range(2):
        goto(page, url)
        fr = find_frame(page, has=f"mini.get('{grid_id}')", timeout=timeout * 1000)
        if wait_idle(fr, grid_id, timeout=30):
            break
        if attempt == 0:
            print(f"[miniui] 列表页 30 秒没加载完（遮罩不消失），重载一次：{url}")
    else:
        raise PageRejected(f"列表页两次加载都卡住（遮罩不消失）：{url}；最近请求：{requests_log(page)[-8:]}")
    if need_rows:
        wait_grid(fr, grid_id, timeout)
    return fr


def search_list(frame, values, grid_id="datagrid", buttons=("搜索", "查询"), tries=3):
    """填查询条件并刷新列表，确认条件没被页面自己的刷新冲掉，返回当前表格数据（一次性读取）。
    - 关弹窗后列表常会自己刷新一次并重置查询条件，所以：先等空闲 → 填 → 点搜索 → 等空闲 → 回读条件，被重置就重来
    - 列表的审核状态等单选默认常是「待审核」，查草稿要把它一起放进 values（如 {"rblAuditstatus": ""} 表示所有，按 print_form 看值）"""
    for _ in range(tries):
        wait_idle(frame, grid_id)
        fill_form(frame, values, check=False)
        if not any(click(frame, b) for b in buttons):
            try_eval(frame, "(gid) => { const g = mini.get(gid); if (g && g.reload) g.reload(); return true; }", grid_id)
        wait_idle(frame, grid_id)
        now = eval_js(frame, "(ids) => Object.fromEntries(ids.map(i => [i, mini.get(i) ? String(mini.get(i).getValue()) : null]))", list(values))
        want = {k: str(v[0] if isinstance(v, (tuple, list)) else v) for k, v in values.items()}
        if all(now.get(k) == v for k, v in want.items()):
            return eval_js(frame, "(gid) => mini.get(gid).getData() || []", grid_id)
        sleep(frame, 1)
    raise PageRejected(f"查询条件 {tries} 次都被页面刷新冲掉了：想要 {want}，实际 {now}")


def pick_row(frame, match, grid_id="datagrid", confirm="确认选择", search=None, tries=3):
    """挑选弹窗里选一行并确认：(可选)先按 search 查询 → 等空闲 → 用表格接口选中 → 校验 getSelecteds() 确实有它 → 点确认。
    选中后被迟到的刷新冲掉（页面提示「尚未选择…」）时重来。返回选中的行数据。"""
    for _ in range(tries):
        if search:
            search_list(frame, search, grid_id)
        else:
            wait_idle(frame, grid_id)
        rows = grid_rows(frame, match, grid_id)
        if not rows:
            sleep(frame, 1)
            continue
        select_rows(frame, grid_id, match)
        sel = eval_js(frame, "(gid) => { const g = mini.get(gid); return (g.getSelecteds ? g.getSelecteds() : [g.getSelected()]).filter(Boolean); }", grid_id)
        if not any(all(str(r.get(k, "")).find(str(v)) >= 0 for k, v in match.items()) for r in sel):
            sleep(frame, 0.5)
            continue
        if not confirm:
            return rows[0]
        page = frame.page
        msgs = click_and_settle(page, frame, confirm, wait=3, accept_reject=True)
        if any("尚未选择" in m or "请选择" in m for m in msgs):
            continue
        return rows[0]
    raise PageRejected(f"挑选弹窗里没能选中 {match}（{tries} 次）；可见行：{grid_rows(frame, {}, grid_id)[:3]}")


_ROW_ACTION_JS = r"""([gid, match, action]) => {
  const g = mini.get(gid); if (!g) return {err: 'NO_GRID'};
  const data = g.getData() || [];
  const idx = data.findIndex(r => Object.entries(match).every(([k, v]) => String(r[k] ?? '').includes(String(v))));
  if (idx < 0) return {err: 'NO_ROW', rows: data.length};
  const rowEl = g.getRowEl ? g.getRowEl(data[idx]) : null;
  const row = rowEl || g.el.querySelectorAll('.mini-grid-row')[idx];
  if (!row) return {err: 'NO_ROW_EL'};
  const acts = [...row.querySelectorAll('td.mini-actioncolumn-cell .action-text, td.mini-actioncolumn-cell a, td.mini-actioncolumn-cell [data-tooltip]')];
  const el = acts.find(e => (e.innerText || e.getAttribute('data-tooltip') || '').trim() === action);
  if (!el) return {err: 'NO_ACTION', actions: acts.map(e => (e.innerText || e.getAttribute('data-tooltip') || '').trim())};
  if (el.classList.contains('mini-disabled') || el.closest('.mini-disabled') || el.getAttribute('disabled') !== null) return {err: 'DISABLED'};
  el.click();
  return {ok: true, row: data[idx]};
}"""


def row_action(frame, match, action, grid_id="datagrid"):
    """点列表某一行操作列里的按钮（「编辑」「查看」「删除」…）：按行数据定位行，操作列里按文字**精确**匹配
    （按文字模糊找会先命中状态列的「编辑中」）。按钮是灰的抛 PageRejected——多半是当前状态不允许这个操作
    （例：有编辑权限的人在「编辑中」状态「查看」是灰的，「审核通过」状态「编辑」是灰的）。返回该行数据。"""
    r = click_js(frame, _ROW_ACTION_JS, [grid_id, match, action])
    if r is True:
        return {}
    if r.get("err") == "DISABLED":
        raise PageRejected(f"行 {match} 的「{action}」是灰的：当前状态不允许这个操作，检查数据状态而不是重试")
    if r.get("err"):
        raise PageRejected(f"行操作「{action}」失败：{r}")
    return r["row"]


def edit_url(btn_json):
    """列表行里编辑/查看按钮字段（如 btnEdit）的 JSON 里取页面地址。编辑页要用这个地址做**顶层导航**（page.goto），
    不要只换业务 iframe 的地址：附件绑定和 epoint.validate() 依赖顶层页面脚本，只换 iframe 时校验会静默不过。"""
    try:
        data = json.loads(btn_json) if isinstance(btn_json, str) else (btn_json or {})
    except ValueError:
        data = {}
    for value in data.values():
        if isinstance(value, dict) and value.get("Url"):
            return value["Url"]
    raise PageRejected(f"按钮字段里没有 Url：{btn_json!r}")


def wait_row(page, list_url, match, grid_id="datagrid", fields=None, search=None, timeout=60, until=None):
    """在**新标签**里打开列表页，找到满足 match 的行并返回（dict）；找不到隔几秒刷新再找，超时抛 TimeoutError。
    - search：{控件id: 值}，先填搜索条件再查（列表分页时必须给，否则新数据可能不在第一页）
    - until：对行的额外判断，如 lambda r: r["auditstatus"] == "3"
    用完关闭这个标签，不影响原页面。"""
    tab = page.context.new_page()
    native_dialogs(tab)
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
                fill_form(fr, search, check=False)
                click(fr, "搜索") or click(fr, "查询")
            for _ in range(10):   # 表格数据异步加载
                sleep(tab, 1)
                if try_eval(fr, f"() => !mini.get('{grid_id}').isLoading || !mini.get('{grid_id}').isLoading()", default=True):
                    break
            last = grid_rows(fr, match, grid_id, fields)
            hits = [r for r in last if until is None or until(r)]
            if hits:
                return hits[0]
            sleep(tab, 3)
        raise TimeoutError(f"{timeout} 秒内列表 {list_url} 里没找到 {match}"
                           + (f"（找到 {len(last)} 行但状态不符：{json.dumps(last[:2], ensure_ascii=False, default=str)[:300]}）" if last else ""))
    finally:
        tab.close()


# ---------------- 流程监控：看节点、给节点加处理人 ----------------

def flow_chart(page, base, pvi, monitor_url=MONITOR_URL):
    """流程监控 → 按流程实例 guid（pvi）过滤 → 点该行的放大镜 → 返回流程图（GoJS）所在 frame。"""
    goto(page, base + monitor_url)
    fr = find_frame(page, has="mini.get('datagrid')", timeout=60000)
    eval_js(fr, "(pvi) => { const c = mini.get('pviguid'); if (c) { c.setValue(pvi); epoint.refresh(); } return !!c; }", pvi)
    idx, end = None, time.time() + 60
    while time.time() < end:
        idx = try_eval(fr, "(pvi) => (mini.get('datagrid').getData() || []).findIndex(r => String(r.processVersionInstanceGuid) === pvi)", pvi, default=-1)
        if idx is not None and idx >= 0:
            break
        sleep(page, 1)
    else:
        raise PageRejected(f"流程监控里 60 秒没找到流程 {pvi}")
    icon = fr.locator(".mini-grid-row").nth(idx).locator(".mini-grid-cell").last.locator("i.action-icon")
    try:
        icon.click(timeout=8000)            # 放大镜绑的是 onmouseup，DOM 的 el.click() 不会触发
    except Exception:  # noqa: BLE001
        icon.dispatch_event("mouseup")
    return find_frame(page, url="simplebrower",
                      has="typeof myDiagram !== 'undefined' && !!(myDiagram.model && (myDiagram.model.nodeDataArray || []).length)",
                      timeout=60000)


def flow_nodes(page, base, pvi, **kw):
    """流程图节点 [{name, status, detail}]：status 2=当前待办、3=已完成、1=未开始（并行流程里没激活的分支也可能是 2）。"""
    chart = flow_chart(page, base, pvi, **kw)
    return eval_js(chart, r"""() => myDiagram.model.nodeDataArray.filter(n => n.name !== '浏览')
        .map(n => ({name: n.name, status: String(n.status), detail: n.detail}))""") or []


def activity_detail_url(page, base, pvi, node_name, **kw):
    """节点「活动办理详情」页地址（取流程图节点的 detail）。不要拿业务页「处理历史」里的 activityguid 拼：那是流程定义的节点 guid，会 500。"""
    chart = flow_chart(page, base, pvi, **kw)
    detail = eval_js(chart, "(name) => { const n = myDiagram.model.nodeDataArray.find(x => x.name === name); return n ? n.detail : null; }", node_name)
    if not detail:
        raise PageRejected(f"流程图里没有「{node_name}」节点")
    data = detail if isinstance(detail, dict) else json.loads(detail)
    return urljoin(chart.url, data["url"])


def add_handler(page, detail_url, user_guid, user_name, timeout=40):
    """当前账号不是节点处理人时：「活动办理详情」→「新增处理人」→ 选人 → 回读处理人表格确认。只改该流程实例的处理人。"""
    native_dialogs(page)
    goto(page, detail_url)
    fr = find_frame(page, url="activityinstanceinfomanage", has="document.getElementById('add')", ready=XHR_QUIET, timeout=60000)
    handlers = lambda: try_eval(fr, "() => (mini.get('aci_datagrid').getData() || []).map(r => String(r.username || ''))", default=[]) or []  # noqa: E731
    if user_name in handlers():
        return handlers()
    if not eval_js(fr, "() => { const e = document.getElementById('add'); if (!e || !e.offsetWidth) return false; e.click(); return true; }"):
        raise PageRejected(f"活动办理详情页没有可点的「新增处理人」；当前处理人：{handlers()}")
    su = find_frame(page, url="selectuser", has="mini.get('tabstreeselect')", timeout=60000)
    pick_tree_node(su, "tabstreeselect", user_guid, user_name)
    if not click(su, element_id="addClose"):
        raise PageRejected("选择处理人弹窗里找不到「确定」(#addClose)")
    end = time.time() + timeout
    while time.time() < end:
        bad = [m for m in settle(page, wait=1.0, quiet=0.5, accept_reject=True) if m.startswith("[拒绝]")]
        if bad:
            raise PageRejected(f"新增处理人被页面拒绝：{bad}")
        if user_name in handlers():
            return handlers()
        sleep(page, 0.5)
    raise PageRejected(f"点「确定」后 {timeout} 秒内处理人里没有 {user_name}：{handlers()}")


def wait_human(page, prompt, done=None, timeout=600, poll=2):
    """需要人来做的一步（滑块/拼图验证码、短信验证码、U 盾等）：把浏览器窗口弹到前台，等人做完再继续。

        miniui.wait_human(page, "请在弹出的浏览器里完成拼图验证码",
                          done="() => !document.querySelector('.verify-box')")   # 做完的判断，JS 在各 frame 里试

    done 可以是 JS 表达式字符串（任一 frame 里返回真就算完成）或 callable(page)->bool；不给时等页面地址变化。
    人也可以在对话里说「完成」，由 AI 创建 .runtime/human/done 文件（脚本要放后台跑才能这样做）。
    无界面浏览器里人看不到页面：直接报错，提示用 ZTB_BROWSER_MODE=normal 重跑。
    这类脚本会阻塞到人做完，执行时把命令超时设长（如 10 分钟）。"""
    from pathlib import Path
    try:
        ua = page.evaluate("() => navigator.userAgent") or ""
    except Exception:  # noqa: BLE001
        ua = ""
    if "Headless" in ua:
        raise PageRejected("需要人工的这一步要在有窗口的浏览器里做：设置环境变量 ZTB_BROWSER_MODE=normal 后重跑这个脚本"
                           "（或 ztb tools/browser_session.py start --mode normal）")
    try:
        cdp = page.context.new_cdp_session(page)
        win = cdp.send("Browser.getWindowForTarget")
        cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "normal"}})
    except Exception:  # noqa: BLE001
        pass
    try:
        page.bring_to_front()
    except Exception:  # noqa: BLE001
        pass
    flag = Path(__file__).resolve().parent.parent / ".runtime" / "human" / "done"
    flag.parent.mkdir(parents=True, exist_ok=True)
    if flag.exists():
        flag.unlink()
    start_url = page.url
    print(f"[需要人工] {prompt}\n           浏览器窗口已弹到前台，做完后脚本自动继续（最多等 {timeout} 秒）。", flush=True)

    def finished():
        if flag.exists():
            return True
        if callable(done):
            return bool(done(page))
        if isinstance(done, str):
            return any(try_eval(fr, done, default=False, timeout=3000) for fr in page.frames if not fr.is_detached())
        return page.url != start_url

    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if finished():
                if flag.exists():
                    flag.unlink()
                print(f"[需要人工] 已完成（用时 {int(time.time() - t0)} 秒），继续", flush=True)
                return int(time.time() - t0)
        except Exception:  # noqa: BLE001  人操作时页面跳转，判断偶尔失败，下一轮再试
            pass
        sleep(page, poll)
    raise PageRejected(f"等人工操作超时（{timeout} 秒）：{prompt}")

_validate = validate
