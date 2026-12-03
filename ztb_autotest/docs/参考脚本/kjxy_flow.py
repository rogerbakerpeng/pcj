"""框架协议采购征集（测试环境，纯页面造数）：采购计划 → 负责人分配 → 立项/分包 → 征集文件 → 场地 → 征集公告。

    python tools/make_data.py --env test --flow kjxy --stage 立项审核通过
    python tools/make_data.py --env test --flow kjxy --stage 征集公告已发布 --set 框架协议采购形式=2
    中途失败修好后加 --resume 接着走

与 flows/project_flow.py 的区别：那条链靠查库确认每一步，只在本地能跑；这条不连库，
每一步用列表页回读确认（common.miniui.wait_row），给没有数据库的测试环境用。
页面控件、码值的依据见 flows/造数能力.md 第四节的 test 列。

2026-12-03 在 test 上从零造通三条，都到征集公告已发布：AUTO_KJXY_1203_102224（计划 CGJH202612007 → 项目
K4401002026000001）、AUTO_KJXY_1203_142156（计划 CGJH202612008 → 项目 K4401002026000002）、
AUTO_KJXY_1203_172705（计划 CGJH202612009 → 项目 K4401002026000003）。
九个阶段里，「征集文件已制作」在第二条上第一次由 flow 做完（新增征集文件 → 招标工具 → 生成，44 秒）；
公告「点击生成 → 保存文件」第一次实跑时保存是成功的，但当时的判定顺序写反了（见下面第 6 条），
改后的写法（保存 → 等提示 → 关弹窗 → 等附件区刷新）在第三条上实跑通过。开放式（框架协议采购形式=2）走的是同一套页面，
还没单独跑过；三条都是分几次运行（--resume）跑完的，一条命令不停跑完还没实测过。

六个容易误判的地方：
1. 等新弹窗（iframe）时，循环里必须用 page.wait_for_timeout，不能用 time.sleep：Playwright 同步接口在
   time.sleep 期间不处理浏览器事件，新开的弹窗不会出现在 page.frames 里，会被误判成「点了没反应 / 弹窗很慢」
   （2026-12-03 实测：点击「新增品目」到弹窗可操作 0.35 秒；之前以为的「30 秒才出来」全是这个测量假象）。
   common/miniui.find_frame 带 url= 条件时有同样的问题，所以这里等弹窗一律用自己的 _wait_frame。
2. test 与本地的默认值不同：电话要带横线（020-88888888）、区划是 440100（本地 440101）、
   立项提交按钮叫「提交采购人分包」（本地「采购中心审核」）。
3. 弹窗里的控件一出来就能填，但它的 page_load 回调还在路上，回调里会重置表单，之后点保存就静默不发包。
   品目弹窗实测（2026-12-03）：控件可操作后约 0.28 秒 page_load 回调才执行，回调里
   mini.get('mulucode').setText(mini.get('itemname').getValue()) 把品目显示文本清空（新增时 itemname 为空）；
   而保存函数 btnAddClose 只在 epoint.validate() 通过时才发 btnSave_Click，校验失败只标红控件、没有提示框，
   于是「点了保存、没请求、没提示、弹窗不关」。所以弹窗一律等 ready_js=XHR_QUIET（自己的 page_load 已返回，
   且 600ms 没有新请求）再填表，点保存后用 _wait_saved 确认请求发出、弹窗关闭，不靠猜。
   只看「静默 600ms」不够：弹窗先发 isExistUserRoleName、隔 600ms 以上才发 page_load 时，中间的空档会被当成
   初始化结束，填好的表单随后被 page_load 回调清空（2026-12-03 17:27 第 1 个品目五个必填全空、validate=false）。
4. 页面上「没反应、没请求、没提示」的按钮，先查 epoint.validate()：征集公告的「点击生成」「公告预览」都是
   validate 通过才往下走。公告在新增时能存草稿，但编辑模式下「征集人联系人」是必填，重新打开后不补就卡在这里。
5. 点一个会让所在窗口关闭的按钮（办理窗口的「确认提交」、选房间弹窗的「确认选择」等），窗口是同步关闭的：
   取点击结果会报 Frame was detached，但点击已经发出。2026-12-03 实测 test 的「提交采购人分包」「征集文件送下一步」
   「挑选开标室」都是这样，报错后回读，动作其实已经生效。所以点击一律走 _click_js / _fire_id，detached 当「已点击」
   接着走，成败由调用方的列表回读判定；看到 Frame was detached 先回读状态，别当成没点去重新点。
6. 公告「点击生成」开的是两层弹窗（模板列表 → 交易公告在线编辑器），附件区的刷新写在「模板列表」的关闭回调里：
   要先「保存文件」、再把弹窗关掉，ZFCG189 才会从「原稿尚未上传」变成文件名，盯着不关的弹窗等 .doc 永远等不到。
   原稿在打开编辑器时就已按模板入库；「保存文件」是 webofficeaction/saveFile，结果用原生提示框给出（成功「保存成功」）。
"""
import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from urllib.parse import urljoin

from common import miniui

# 阶段表只挂在流程类上：make_data 用「模块里有 STAGES」找流程类时，模块级的表会让它取到字母序第一个类（Ctx）
_STAGE_LIST = [
    ("计划已审核", "plan_audited"),
    ("计划负责人已分配", "plan_owner_assigned"),
    ("立项已提交", "project_submitted"),
    ("立项审核通过", "project_confirmed"),
    ("征集文件已制作", "file_made"),
    ("征集文件已审核", "file_approved"),
    ("场地已预约", "room_booked"),
    ("征集公告已提交", "notice_submitted"),
    ("征集公告已发布", "notice_published"),
]

DEFAULTS = {
    # 一份能跑通的表单数据；品目预算之和 = 分包预算 = 最高限价
    "品目": [
        {"mulucode": "A05010201", "muluname": "办公桌", "biaodiname": "AUTO_办公桌", "singprice": 1000, "caigousl": 2, "units": "张"},
        {"mulucode": "A05010202", "muluname": "会议桌", "biaodiname": "AUTO_会议桌", "singprice": 2000, "caigousl": 1, "units": "张"},
    ],
    "框架协议采购形式": "1",                                  # 1 封闭式 / 2 开放式
    "负责人": ["45f0c5f9-cad2-49e6-887d-b38dfcbc23de", "系统管理员"],   # 采购计划负责人 = 当前登录的 admin
    "第二阶段成交方式": ["1", "直接选定"],                      # 征集文件必填；1 直接选定 / 2 二次竞价 / 3 顺序轮候
    "范本": ["GZCGZGRWFB", "广州采购资格入围范本"],               # 不选「无范本模板」：评标办法会挑不出办法
    # 征集文件「抽取条件」必填的人数；总人数 = 采购人代表 + 专家。专家人数记在「广东省政府采购专家库」这一项：
    # 记到「综合评标评审专家库」会要求下面的专家技术要求表按专业设人数（提醒：人数与专业设置人数不匹配）
    "抽取条件": {"pingweitotalnum": "3", "yzpingweitotalnum": "1", "pingweinum_gdzfcg": "2"},
    "开标日期偏移天": 22,          # 公告要求「公告开始到投标截止 ≥ 20 日」，投标截止由场地预约的开标时间带出
}

LIST_PLAN = "/zfcg/jihuashouliforitem/jihuashouliitem_list"
LIST_PROJECT = "/zfcg/jhprojectreg/jhproject_list"
LIST_OWNER = "/zfcg/cgjhfuzerenzhiding/cgjhfuzerenzhiding_list"
LIST_ZBFILE = "/zfcg/zbfilereg/zbfile_list"
LIST_BOOKING = "/zfcg/fieldbooking/fieldbooking_list"
LIST_NOTICE = "/zfcg/zhaobiaogginfo/zbgg_list"
# 菜单「统一流程 → 高级工作流 → 流程监控」（编码 9991001600040002）；流程图里每个节点的 detail 才是活动办理详情的真实地址
LIST_MONITOR = "/frame/pages/epointworkflow/client/processversioninstancelist?moduleGuid=a6a9b0b1-b90f-4fcf-b43e-4a0d697a831c"
ADMIN_GUID = "45f0c5f9-cad2-49e6-887d-b38dfcbc23de"
OPINION = "AUTO_自动化造数：资料齐全，同意。"
HANDLE_READY = "() => document.readyState === 'complete' && !!document.getElementById('btnsubmit')"   # 办理窗口的「确认提交」已渲染
# 弹窗自己的初始化请求已经结束：page_load 已经返回（没返回时它的回调会把表单重置），且 600ms 内没有新的请求结束；
# 只用于 iframe 弹窗，不用于会轮询的顶层页面。用到的页面都发 <xxxaction>/page_load，不发的话这里会等到超时
XHR_QUIET = """() => {
    if (document.readyState !== 'complete') return false;
    const xs = performance.getEntriesByType('resource').filter(e => /^(xmlhttprequest|fetch)$/.test(e.initiatorType));
    if (!xs.some(e => /\\/page_load(?:\\?|$)/.test(e.name))) return false;
    const last = xs.reduce((m, e) => Math.max(m, e.responseEnd), 0);
    return performance.now() - last > 600;
}"""


# 工作流页「处理历史」表格：[步骤, 操作]
EVENT_HISTORY_JS = r"""() => { const g = mini.get('workitemlist1_workitemlist'); return g ? (g.getData() || []).map(r => [r.activityName, r.operationname].join('/')) : []; }"""


# WPS 在线编辑器外壳页的「保存文件」是个 span（不是 button / a）
SAVE_FILE_VISIBLE = r"""() => [...document.querySelectorAll('button,.mini-button,a,span')].some(e => (e.innerText || '').trim() === '保存文件' && e.offsetParent !== null)"""
SAVE_FILE_CLICK = r"""() => { const el = [...document.querySelectorAll('button,.mini-button,a,span')].find(e => (e.innerText || '').trim() === '保存文件' && e.offsetParent !== null);
    if (!el) return false; el.click(); return true; }"""
SENSITIVE_CLICK = r"""() => { const el = [...document.querySelectorAll('.mini-button,button')].find(e => (e.innerText || '').trim() === '敏感词校验' && e.offsetParent !== null);
    if (!el) return false; el.click(); return true; }"""


class KjxyError(RuntimeError):
    """造数失败。消息里写明失败的步骤和当时看到的页面状态。"""


@dataclass
class Ctx:
    tag: str = ""                   # 本次造数的标记，名称都带它
    # 采购计划
    plan_name: str = ""
    plan_guid: str = ""
    plan_no: str = ""               # 审核通过后生成的受理编号（CGJH…）
    plan_pvi: str = ""
    plan_budget: str = ""
    owner_assigned: bool = False
    # 立项
    project_guid: str = ""
    project_pvi: str = ""
    project_no: str = ""            # 立项审核通过后生成
    project_status: str = ""        # auditstatus：1 编辑中 / 2 待审核 / 3 审核通过
    section_guid: str = ""
    section_code: str = ""          # 分包编号（如 K4401002026000001-001），征集文件列表里才有，到那一步回读
    # 征集文件
    file_guid: str = ""
    file_pvi: str = ""
    file_status: str = ""           # auditstatus：1 编辑中 / 2 审核中 / 3 审核通过
    # 场地预约、征集公告
    booking_guid: str = ""
    booking_pvi: str = ""
    booking_status: str = ""
    notice_guid: str = ""
    notice_pvi: str = ""
    notice_status: str = ""
    log: list = field(default_factory=list)


class FrameprotocolSeedFlow:
    STAGES = _STAGE_LIST
    DEFAULTS = DEFAULTS

    def __init__(self, login_as=None, db=None, env=None, page_as=None):
        self.env = env or {}
        self.base = (self.env.get("trade") or {}).get("base_url", "").rstrip("/")
        self.db = db
        self.page_as = page_as
        self.data = dict(DEFAULTS)
        self.page = None
        self.on_step = lambda step, ctx: None

    # ------------------------------------------------------------------ 入口

    def reach(self, stage, ctx=None):
        if isinstance(ctx, dict):                               # make_data --resume 读回来的是 dict
            ctx = Ctx(**{k: v for k, v in ctx.items() if k in Ctx.__dataclass_fields__})
        ctx = ctx or Ctx()
        if not ctx.tag:
            ctx.tag = time.strftime("AUTO_KJXY_%m%d_%H%M%S")
        names = [n for n, _ in self.STAGES]
        if stage not in names:
            raise KjxyError(f"没有阶段「{stage}」，可用：{names}")
        self.page = self.page_as("agent")
        self.note(ctx, f"造数标记 {ctx.tag}，目标阶段「{stage}」")
        name = names[0]
        try:
            for name, method in self.STAGES:
                getattr(self, method)(ctx)
                self.on_step(name, ctx)
                if name == stage:
                    break
        except Exception as e:
            # 失败也把进度和现场留下来：--resume 从断点接着走，不在测试环境留下半截的孤儿数据
            self.on_step(f"中断于「{name}」", ctx)
            self._capture(name, e)
            raise
        return ctx

    def _capture(self, stage, e):
        """make_data 在页面上下文里接住了异常，不会走到探针的自动取证，这里自己存一份现场。"""
        try:
            from common import evidence
            path = evidence.capture(f"kjxy_{time.strftime('%m%d_%H%M%S')}", [self.page],
                                    f"阶段「{stage}」：{type(e).__name__}: {str(e)[:800]}")
            if path:
                print(f"  失败现场：{path}（截图、页面结构、弹窗、请求）", flush=True)
        except Exception:  # noqa: BLE001  取证失败不影响报错
            pass

    def to_dict(self, ctx):
        return asdict(ctx)

    def note(self, ctx, msg):
        line = time.strftime("%H:%M:%S ") + msg
        if ctx is not None:
            ctx.log.append(line)
        print(line, flush=True)

    # ------------------------------------------------------------------ 阶段 1：采购计划

    def plan_audited(self, ctx):
        """新增计划受理 → 传两个必传附件 → 加品目 → 提交备案（test 上提交备案即办结）。
        中断后接着做：草稿已保存（有 rowguid）就不再新增，回列表取编辑入口继续。"""
        if ctx.plan_guid and ctx.plan_no:
            return ctx
        page = self.page
        if not ctx.plan_guid:
            self._create_plan_draft(ctx)
        # ---- 回列表：拿这一行的编辑入口和状态
        row = self._wait_row("计划列表", LIST_PLAN, {"rowguid": ctx.plan_guid},
                             ["rowguid", "shoulibh", "auditstatus", "auditstatus_code", "btnEdit", "pvi_guid", "yusuanprice"])
        ctx.plan_pvi = row.get("pvi_guid") or ctx.plan_pvi
        if str(row.get("auditstatus_code")) == "3" and row.get("shoulibh"):
            ctx.plan_no = row["shoulibh"]
            return ctx
        self.note(ctx, f"计划 {ctx.plan_name} rowguid={ctx.plan_guid}，当前状态 {row.get('auditstatus')}")

        # ---- 从列表行的编辑按钮进入编辑页（工作流工具栏只在这一路径下渲染），传附件
        self._open_edit(row["btnEdit"], ("修改保存", "提交信息"), "计划编辑页")
        self._upload_plan_attachments()
        ef = self._open_edit_from_current()       # 上传后必须重新加载编辑页，附件组件才把文件读进页面状态
        ctx.plan_budget = self._budget(ef)

        # ---- 加品目：每加一条回详情核对，test 上出现过「加 2 条只存 1 条」
        # （原因见文件头说明 3：弹窗没初始化完就保存不发包，并不是页面慢）
        items = self.data["品目"]
        for idx, it in enumerate(items, 1):
            for attempt in range(3):
                if self._item_count() >= idx:
                    break
                self._add_plan_item(idx, it, reload_first=(idx > 1 or attempt > 0))
            if self._item_count() < idx:
                raise KjxyError(f"第 {idx} 个品目三次都没存上：{self._items()}")

        # ---- 提交备案
        ef = self._edit_frame(("修改保存", "提交信息"))
        if not miniui.click(ef, "提交信息"):
            raise KjxyError("计划编辑页找不到「提交信息」")
        miniui.settle(page, wait=6, accept_reject=True)
        self._sign_and_submit("计划提交备案")
        row = miniui.wait_row(page, self.base + LIST_PLAN, {"rowguid": ctx.plan_guid}, timeout=90,
                              fields=["rowguid", "shoulibh", "auditstatus", "auditstatus_code", "pvi_guid", "yusuanprice"],
                              until=lambda r: str(r.get("auditstatus_code")) == "3")
        ctx.plan_no, ctx.plan_pvi = row.get("shoulibh") or "", row.get("pvi_guid") or ctx.plan_pvi
        self.note(ctx, f"计划已审核通过：{ctx.plan_no}")
        return ctx

    # ------------------------------------------------------------------ 阶段 2：采购计划负责人分配

    def _create_plan_draft(self, ctx):
        """新增计划受理并「修改保存」，回读 rowguid。附件、品目、提交都在后面的编辑页里做。"""
        page = self.page
        name = ctx.plan_name or ctx.tag
        ctx.plan_name = name
        fr = self._open_list(LIST_PLAN)
        if not miniui.click(fr, "新增计划受理"):
            raise KjxyError(f"计划受理列表找不到「新增计划受理」；可见按钮：{self._buttons(fr)}")
        df = self._wait_frame("jihuashouliitem_workflow", has="mini.get('yezhudanweiguid')", timeout=60, ready_js=XHR_QUIET)
        self.note(ctx, "新增计划受理弹窗已打开")
        self._pick_owner(df)

        # ---- 填必填（test 的有效码值，见文件头说明 2）
        values = miniui.eval_js(df, r"""([name, dateJson]) => {
            const m = mini, out = {};
            const set = (id, v, text) => {
                const c = m.get(id); if (!c) { out[id] = 'NO_CTRL'; return; }
                c.setValue(v); if (text !== undefined && c.setText) c.setText(text);
                out[id] = String(c.getValue());
            };
            set('shouliname', name);
            const lx = m.get('lianxiuserguid'); const lxd = lx ? (lx.getData() || []) : [];
            if (lxd.length) { const d = lxd[0]; lx.setValue(d.userguid || d.value || d.id); if (lx.setText) lx.setText(d.displayname || d.text || ''); }
            out.lianxiren = lxd.length;
            set('lianxitel', '020-88888888');
            set('lianximobile', '13800138000');
            const wd = m.get('weituodate'); if (wd) wd.setValue(new Date(dateJson));
            set('xiangmulbcode', 'A', '货物类');
            set('planexecuteway', '3');
            set('caigoufs', '框架');
            set('yusuanxiaqucode', '03', '市本级预算');
            set('yusuanxiaquname', '市本级预算');
            set('xiaqucode', '440100', '广州市');
            return out;
        }""", [name, int(time.time() * 1000)])
        bad = [k for k, v in values.items() if v in ("", "NO_CTRL")]
        if bad or not values.get("lianxiren"):
            raise KjxyError(f"新增计划受理表单没填上：{values}")
        self._validate(df, "新增计划受理")

        # ---- 修改保存（这一步会弹附件未传的提醒，不阻断）
        if not miniui.click(df, "修改保存"):
            raise KjxyError("新增计划受理弹窗里找不到「修改保存」")
        msgs = miniui.settle(page, wait=6, accept_reject=True)
        self.note(ctx, f"计划已保存，提示：{msgs}")

        # ---- 回列表拿 rowguid（保存落库有延迟）
        row = self._wait_row("计划列表（新保存的计划）", LIST_PLAN, {"shouliname": name},
                             ["rowguid", "shoulibh", "auditstatus", "auditstatus_code", "pvi_guid"])
        ctx.plan_guid, ctx.plan_pvi = row["rowguid"], row.get("pvi_guid") or ""

    # ------------------------------------------------------------------ 阶段 2：采购计划负责人分配

    def plan_owner_assigned(self, ctx):
        """把 admin 分派为这条计划的采购计划负责人；分派后征集文件页才出现「制作」入口。
        页面：负责人表格 personGridModel 按姓名搜索 → 行内「分派」(页面函数 assignFzr) → 确认框。"""
        if ctx.owner_assigned:
            return ctx
        page = self.page
        user_guid, user_name = self.data["负责人"]
        fields = ["rowguid", "shouliname", "shoulibh", "jihuafzrname"]
        try:    # 已经分派过（续跑）就直接过
            miniui.wait_row(page, self.base + LIST_OWNER, {"rowguid": ctx.plan_guid}, fields=fields, timeout=20,
                            until=lambda r: bool(r.get("jihuafzrname")))
            ctx.owner_assigned = True
            return ctx
        except TimeoutError:
            pass

        miniui.goto(page, self.base + f"/zfcg/cgjhfuzerenzhiding/cgjhfuzerenzhiding_workflow?RowGuid={ctx.plan_guid}")
        fr = self._wait_frame(has="mini.get('personGridModel')", timeout=60)
        self._wait_grid(fr, "personGridModel")
        miniui.fill_form(fr, {"displayname": user_name}, validate=False)
        miniui.click(fr, "搜索")
        end = time.time() + 30
        while time.time() < end:
            hit = miniui.grid_rows(fr, {"userguid": user_guid}, "personGridModel", ["userguid", "displayname", "currentassigned"])
            if hit:
                break
            self._sleep(1)
        else:
            raise KjxyError(f"负责人列表里按「{user_name}」搜索，30 秒内没找到 userguid={user_guid} 的行")
        if str(hit[0].get("currentassigned")).lower() != "true":
            miniui.eval_js(fr, "([g, n]) => { assignFzr(g, n); return true; }", [user_guid, user_name])
            msgs = miniui.settle(page, wait=10, accept_reject=True)
            self.note(ctx, f"分派「{user_name}」，提示：{msgs}")
        row = self._wait_row("负责人分配列表（回读采购计划负责人）", LIST_OWNER, {"rowguid": ctx.plan_guid}, fields,
                             until=lambda r: bool(r.get("jihuafzrname")), timeout=45)
        ctx.owner_assigned = True
        self.note(ctx, f"采购计划负责人已分派：{row.get('jihuafzrname')}")
        return ctx

    # ------------------------------------------------------------------ 阶段 3：立项 + 分包 + 提交

    def project_submitted(self, ctx):
        if ctx.project_guid and ctx.project_status == "2":
            return ctx
        page = self.page
        if not ctx.project_guid:
            # ---- 新增项目 → 挑选这条已审核的计划
            fr = self._open_list(LIST_PROJECT)
            if not miniui.click(fr, "新增项目"):
                raise KjxyError(f"立项列表找不到「新增项目」；可见按钮：{self._buttons(fr)}")
            dlg = self._wait_frame("caigoujh_list", has="mini.get('datagrid')", timeout=60, ready_js=XHR_QUIET)
            self._wait_grid(dlg)
            picked = miniui.eval_js(dlg, r"""(no) => {
                const g = mini.get('datagrid'); const row = (g.getData() || []).find(r => String(r.shoulibh) === String(no));
                if (!row) return null;
                g.clearSelect(); g.setSelected(row);
                return {row_id: row.row_id, name: row.shouliname};
            }""", ctx.plan_no)
            if not picked:
                raise KjxyError(f"「新增项目」的挑选列表里没有计划 {ctx.plan_no}（可能已被别的项目选用，或不在第一页）")
            if not miniui.click(dlg, "确认选择"):
                raise KjxyError("挑选计划弹窗找不到「确认选择」")
            wf = self._wait_frame("jhproject_workflow", has="mini.get('projectname')", timeout=60, ready_js=XHR_QUIET)
            self._wait_project_form(wf)
            self.note(ctx, f"立项页已打开，选中计划 {ctx.plan_no}")

            # ---- 填必填
            filled = miniui.eval_js(wf, r"""(agreementType) => {
                const m = mini, out = {};
                const pick = (id, fallback) => {
                    const c = m.get(id); if (!c) { out[id] = 'NO_CTRL'; return; }
                    if (String(c.getValue())) { out[id] = String(c.getValue()); return; }
                    const d = c.getData() || []; let v = fallback;
                    if (d.length) { const x = d[0]; v = x.id !== undefined ? x.id : (x.value !== undefined ? x.value : x.code); }
                    if (v === undefined || v === null) { out[id] = 'NO_DATA'; return; }
                    c.setValue(v); out[id] = String(c.getValue());
                };
                pick('agreementpurchasetype', agreementType);
                pick('caigouleixing'); pick('yewubumen');
                const rm = m.get('projectremark'); if (rm && !rm.getValue()) rm.setValue('AUTO_自动化造数：框架协议采购');
                return out;
            }""", str(self.data["框架协议采购形式"]))
            bad = [k for k, v in filled.items() if v in ("", "NO_CTRL", "NO_DATA")]
            if bad:
                raise KjxyError(f"立项表单以下必填没填上：{filled}")
            self._validate(wf, "立项")
            self._fire(wf, "修改保存")
            miniui.settle(page, wait=6, accept_reject=True)
            m = re.search(r"RowGuid=([0-9A-Za-z-]{36})", wf.url or "")
            ctx.project_guid = m.group(1) if m else ""
            if not ctx.project_guid:
                row = miniui.wait_row(page, self.base + LIST_PROJECT, {"projectname": ctx.plan_name}, timeout=60, fields=["rowguid", "pvi_guid"])
                ctx.project_guid = row["rowguid"]
            self.note(ctx, f"立项已保存 rowguid={ctx.project_guid}")

        # ---- 组建分包（分包预算 = 勾选品目预算之和）
        if not ctx.section_guid:
            ctx.section_guid = self._add_section(ctx)

        # ---- 提交采购人分包（test 的按钮文案；本地是「采购中心审核」）
        row = self._project_row(ctx)
        if str(row.get("auditstatus_code")) in ("2", "3"):      # 已提交过（待采购人分包，或已经确认分包）就不重复提交
            ctx.project_status, ctx.project_pvi = str(row.get("auditstatus_code")), row.get("pvi_guid") or ""
            return ctx
        wf = self._open_workflow(f"/zfcg/jhprojectreg/jhproject_workflow?RowGuid={ctx.project_guid}", has="mini.get('projectname')")
        self._wait_project_form(wf)
        self._validate(wf, "立项")
        self._press_workflow_button(wf, "提交采购人分包")
        self._sign_and_submit("立项提交")
        row = miniui.wait_row(page, self.base + LIST_PROJECT, {"rowguid": ctx.project_guid}, timeout=90,
                              fields=["rowguid", "projectno", "auditstatus", "auditstatus_code", "pvi_guid"],
                              until=lambda r: str(r.get("auditstatus_code")) == "2")
        ctx.project_status, ctx.project_pvi = "2", row.get("pvi_guid") or ""
        self.note(ctx, "立项已提交，当前节点「采购人分包」")
        return ctx

    # ------------------------------------------------------------------ 阶段 4：采购人分包确认

    def project_confirmed(self, ctx):
        """「采购人分包」节点确认：admin 不是处理人时先加为处理人，再点确认类按钮。"""
        row = self._project_row(ctx)
        if str(row.get("auditstatus_code")) == "3" and row.get("projectno"):
            return self._finish_project(ctx, row)
        page = self.page
        wf = self._open_workflow(f"/zfcg/jhprojectreg/jhproject_workflow?RowGuid={ctx.project_guid}", has="mini.get('projectname')")
        self._wait_project_form(wf)
        text = self._find_confirm_button(wf)
        if not text:
            # 当前账号不是这个节点的处理人：走「流程监控 → 流程图 → 节点 → 活动办理详情」把 admin 加进去
            detail = self._activity_detail_url(ctx.project_pvi, "采购人分包")
            self._add_handler(detail, "采购人分包")
            wf = self._open_workflow(f"/zfcg/jhprojectreg/jhproject_workflow?RowGuid={ctx.project_guid}", has="mini.get('projectname')")
            self._wait_project_form(wf)
            text = self._find_confirm_button(wf)
            if not text:
                raise KjxyError(f"加了处理人后立项页仍没有确认类按钮；可见按钮：{self._buttons(wf)}")
        self.note(ctx, f"采购人分包节点，点「{text}」")
        self._press_workflow_button(wf, text)
        self._sign_and_submit("采购人分包确认")
        row = miniui.wait_row(page, self.base + LIST_PROJECT, {"rowguid": ctx.project_guid}, timeout=90,
                              fields=["rowguid", "projectno", "auditstatus", "auditstatus_code", "pvi_guid"],
                              until=lambda r: str(r.get("auditstatus_code")) == "3")
        return self._finish_project(ctx, row)

    def _finish_project(self, ctx, row):
        ctx.project_status, ctx.project_no, ctx.project_pvi = "3", row.get("projectno") or "", row.get("pvi_guid") or ctx.project_pvi
        if not ctx.project_no:
            raise KjxyError(f"立项审核通过但没有生成项目编号：{row}")
        # 分包从立项详情页回读。这个表格没有「分包编号」列（只有名称 / 联系人 / 类别 / 预算 / 状态），
        # 分包编号（项目编号-001 这种）到征集文件那一步的列表里才有，那里再回读填 section_code
        miniui.goto(self.page, self.base + f"/zfcg/jhprojectreg/jhproject_detail?RowGuid={ctx.project_guid}")
        fr = self._wait_frame(has="mini.get('datagridbd')", timeout=60)
        end, rows = time.time() + 30, []
        while time.time() < end:
            rows = miniui.grid_rows(fr, {}, "datagridbd", ["rowguid", "biaoduanname", "touzigusuan", "statuscode"]) or []
            hit = next((r for r in rows if r.get("rowguid") and str(r.get("statuscode")) == "3"), None)
            if hit:
                ctx.section_guid = hit["rowguid"]
                break
            self._sleep(1.5)
        if not ctx.section_guid:
            raise KjxyError(f"立项详情页 30 秒内没有审核通过的分包行：{rows}")
        self.note(ctx, f"立项审核通过：项目 {ctx.project_no}，分包 {hit['biaoduanname']}（预算 {hit.get('touzigusuan')}，rowguid {ctx.section_guid}）")
        return ctx

    # ------------------------------------------------------------------ 阶段 5：征集文件制作（招标工具）

    def file_made(self, ctx):
        """新增采购文件（挑选分包）→ 填必填 →「制作」→ 选范本 → 评标办法 5 项选否 → 转换 → 生成 → J070 出现 GZCGZF。
        中断后接着做：J070 里已有 .GZCGZF 就不再进招标工具。
        招标工具是另开的标签页；生成卡住时保留窗口、不重试（用户定的规矩）。"""
        row = self._file_row(ctx)
        if row is not None and str(row.get("auditstatus_code")) != "1":
            self._finish_file(ctx, row)
            self.note(ctx, f"征集文件已不在编辑中（{row.get('auditstatus')}），不用再制作")
            return ctx
        if row is not None:
            j070 = self._j070(row)
            if ".GZCGZF" in j070.upper():
                self._finish_file(ctx, row)
                self.note(ctx, f"征集文件已制作过：{j070[:90]}")
                return ctx
        tool = self._open_tool(ctx, row)
        done = False
        try:
            if "ZBMBFile_JY_List" in (tool.url or ""):
                self._pick_template(ctx, tool)
            self._pbbf_five(ctx, tool)
            self._convert(tool)
            self._generate(tool)
            done = True
        finally:
            if done:
                tool.close()
        row = self._file_row(ctx)
        if row is None:
            raise KjxyError("生成招标文件后，征集文件列表里还是没有这个项目")
        j070 = self._j070(row)
        if ".GZCGZF" not in j070.upper():
            raise KjxyError(f"招标工具里生成成功，但征集文件 J070 里没有 GZCGZF：{j070[:300]}")
        self._finish_file(ctx, row)
        self.note(ctx, f"征集文件已制作：{j070[:120]}")
        return ctx

    def _finish_file(self, ctx, row):
        ctx.file_guid, ctx.file_pvi = row["rowguid"], row.get("pvi_guid") or ""
        ctx.file_status = str(row.get("auditstatus_code") or "")
        ctx.section_code = ctx.section_code or str(row.get("showdbno") or "")

    def _file_row(self, ctx, timeout=60):
        """征集文件列表里这个项目的行（按项目编号搜）；没有返回 None。"""
        page = self.page
        miniui.goto(page, self.base + LIST_ZBFILE)
        fr = self._wait_frame(has="mini.get('datagrid')", timeout=60)
        miniui.eval_js(fr, r"""(v) => { mini.get('projectno').setValue(v); if (typeof ztb !== 'undefined' && ztb.refresh) ztb.refresh(); else epoint.refresh(); }""", ctx.project_no)
        end, rows = time.time() + timeout, []
        while time.time() < end:
            self._sleep(1.5)
            rows = miniui.grid_rows(fr, {"projectno": ctx.project_no}, "datagrid",
                                    ["rowguid", "projectno", "showdbno", "showdbname", "auditstatus", "auditstatus_code", "pvi_guid", "btnEdit"])
            if rows:
                return rows[0]
        return None

    def _open_zbfile_edit(self, row):
        """打开征集文件编辑页。列表行里的编辑入口是相对列表页目录的地址（./zbfile_workflow?…），要按列表页解析。"""
        url = urljoin(self.base + LIST_ZBFILE, self._url_of(row["btnEdit"]))
        miniui.goto(self.page, url)
        fr = self._wait_frame(has="mini.get('seconddonetype')", timeout=60)
        end = time.time() + 60
        while time.time() < end and not miniui.try_eval(fr, "() => document.readyState === 'complete' && typeof epoint !== 'undefined' && [...document.querySelectorAll('.mini-button')].some(b => /送下一步|修改保存/.test(b.innerText || ''))", timeout=2000):
            self._sleep(1)
        self._sleep(2)
        return fr

    _J070_JS = r"""() => [...document.querySelectorAll('ul.file-lists[filecode="J070"] li')]
        .map(li => (li.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean)"""

    def _j070(self, row):
        """征集文件编辑页上 J070（征集文件）电子件的文字；还没生成时是「无电子件」。"""
        fr = self._open_zbfile_edit(row)
        end, items = time.time() + 30, []
        while time.time() < end:
            items = miniui.eval_js(fr, self._J070_JS)
            if any(".GZCGZF" in t.upper() for t in items):
                break
            self._sleep(2)
        return " / ".join(items)

    def _open_tool(self, ctx, row):
        """进招标工具（新标签）。没有征集文件记录就先「新增采购文件」挑选分包并填必填；然后点「制作」
        （页面函数 openfile：先保存再打开工具）。返回工具标签页。"""
        page = self.page
        if row is None:
            fr = self._open_list(LIST_ZBFILE)
            if not self._fire_id(fr, "btnAdd"):
                raise KjxyError(f"征集文件列表找不到「新增采购文件」；可见按钮：{self._buttons(fr)}")
            dlg = self._wait_frame("zfcgbiaoduanselect", has="mini.get('datagrid')", timeout=60, ready_js=XHR_QUIET)
            miniui.eval_js(dlg, r"""(v) => { mini.get('biaoduanno').setValue(v); if (typeof ztb !== 'undefined' && ztb.refresh) ztb.refresh(); else epoint.refresh(); }""", ctx.project_no)
            end, rows = time.time() + 40, []
            while time.time() < end:
                self._sleep(1)
                rows = miniui.grid_rows(dlg, {"biaoduanno": ctx.project_no}, "datagrid", ["row_id", "biaoduanno", "biaoduanname", "statuscode_code"])
                if rows:
                    break
            if not rows:
                raise KjxyError(f"挑选分包弹窗里没有项目 {ctx.project_no} 的分包")
            ctx.section_code = str(rows[0]["biaoduanno"])
            if str(rows[0].get("statuscode_code")) != "3":
                raise KjxyError(f"分包 {ctx.section_code} 还没审核通过：{rows[0]}")
            miniui.eval_js(dlg, r"""(no) => { const g = mini.get('datagrid'); const r = (g.getData() || []).find(x => String(x.biaoduanno) === String(no));
                g.clearSelect(); g.setSelected(r); return g.getSelecteds().length; }""", ctx.section_code)
            self._fire_id(dlg, "btnOk")
            ef = self._wait_frame("zbfile_workflow", has="mini.get('seconddonetype')", timeout=60, ready_js=XHR_QUIET)
            # 必填「第二阶段成交方式」；不填的话「制作」(openfile) 校验不过，静默什么都不做
            miniui.eval_js(ef, r"""([v, t]) => { const c = mini.get('seconddonetype'); c.setValue(v); if (c.setText) c.setText(t); return String(c.getText()); }""", self.data["第二阶段成交方式"])
            self.note(ctx, f"新增征集文件：分包 {ctx.section_code}，第二阶段成交方式 {miniui.eval_js(ef, "() => String(mini.get('seconddonetype').getText())")}")
        else:
            ef = self._open_zbfile_edit(row)
        self._validate(ef, "征集文件")
        try:
            with page.expect_popup(timeout=90000) as pop:
                miniui.eval_js(ef, "() => { openfile(); return true; }")
        except TimeoutError:
            msgs = miniui.settle(page, wait=4, accept_reject=True)
            raise KjxyError(f"点「制作」后 90 秒没打开招标工具；页面提示：{msgs}；请求：{self._requests()[-10:]}") from None
        tool = pop.value
        tool.set_default_timeout(30000)
        tool.on("dialog", lambda d: d.accept())
        tool.wait_for_load_state("domcontentloaded")
        self.note(ctx, f"招标工具已打开：…{tool.url[-90:]}")
        return tool

    def _wait_tool_frame(self, tool, has, url_key=None, timeout=60):
        """在工具标签页里等某个 frame 满足条件（招标工具是三层 iframe：导航 / 步骤条 / 内容区）。"""
        check = f"() => {{ try {{ return document.readyState === 'complete' && !!({has}); }} catch (e) {{ return false; }} }}"
        end = time.time() + timeout
        while time.time() < end:
            for fr in list(tool.frames):
                try:
                    if fr.is_detached() or (url_key and url_key not in (fr.url or "")):
                        continue
                    if miniui.try_eval(fr, check, timeout=800):
                        return fr
                except Exception:  # noqa: BLE001  frame 在跳转中
                    continue
            self._sleep(0.5)
        raise KjxyError(f"招标工具里 {timeout} 秒没等到页面（{url_key or ''} {has[:60]}）；现有 frame：{[(f.url or '')[-60:] for f in tool.frames]}")

    def _tool_nav(self, tool, text):
        """点工具左侧导航（真实点击）。"""
        tool.locator("span.acc-nav-text").filter(has_text=text).first.click(timeout=30000)

    def _pick_template(self, ctx, tool):
        """选范本：按编码搜 → 选中 → 确认选择 → 制作信息「确定」→ 等工具左侧导航出现。"""
        code, name = self.data["范本"]
        fr = self._wait_tool_frame(tool, "mini.get('datagrid') && mini.get('usezbtempcode')", timeout=90)
        self._sleep(1.5)
        miniui.eval_js(fr, r"""([c, n]) => { mini.get('usezbtempcode').setValue(c); mini.get('usezbtempname').setValue(n);
            if (typeof ztb !== 'undefined' && ztb.refresh) ztb.refresh(); else epoint.refresh(); }""", [code, name])
        end, rows = time.time() + 40, []
        while time.time() < end:
            self._sleep(1)
            rows = miniui.grid_rows(fr, {"usezbtempcode": code}, "datagrid", ["usezbtempcode", "usezbtempname"])
            if rows:
                break
        if not rows:
            raise KjxyError(f"招标模板列表里搜不到范本 {code} {name}")
        miniui.eval_js(fr, r"""(code) => { const g = mini.get('datagrid'); const r = (g.getData() || []).find(x => String(x.usezbtempcode) === code);
            g.clearSelect(); g.setSelected(r); return g.getSelecteds().length; }""", code)
        self._fire_id(fr, "btnOk")
        det = self._wait_tool_frame(tool, "!!document.getElementById('btnSure')", "ZBMBFile_JY_Detail", timeout=60)
        self._sleep(1.5)
        self._fire_id(det, "btnSure")
        nav = r"""() => [...document.querySelectorAll('span.acc-nav-text')].some(e => (e.innerText || '').trim() === '评标办法' && (e.offsetWidth || e.offsetHeight))"""
        end = time.time() + 90
        while time.time() < end and not miniui.try_eval(tool, nav, timeout=1500):
            self._sleep(1)
        if not miniui.try_eval(tool, nav, timeout=1500):
            raise KjxyError(f"选范本 {name} 后 90 秒工具左侧导航没出现；工具地址 …{tool.url[-120:]}")
        self.note(ctx, f"范本已选：{rows[0]['usezbtempname']}（{code}）")

    PBBF_ITEMS = ["sjbgcp", "mxzxwqy", "isneededjnhb", "ycdjsc", "needzhxyf"]     # 5 个必填「是否」，全部选否；needzhxyf 保存后会刷新页面，放最后
    _PBBF_READ = r"""() => Object.fromEntries(['needzhxyf','sjbgcp','mxzxwqy','isneededjnhb','ycdjsc'].map(id => [id, String(mini.get(id).getValue())]))"""

    def _pbbf_five(self, ctx, tool):
        """评标办法配置：5 个必填「是否」全部选「否」。保存走页面自己的逻辑（extinfochange），做完回读。"""
        self._tool_nav(tool, "评标办法")
        fr = self._wait_tool_frame(tool, "mini.get('pbbfcombobox') && mini.get('needzhxyf')", "frame_canshusz", timeout=60)
        self._sleep(2)
        name = miniui.eval_js(fr, "() => String(mini.get('pbbfcombobox').getText())")
        if not name:
            raise KjxyError(f"选范本后评标办法没有自动带出（模板选错会是空）；范本：{self.data['范本']}")
        hits = []
        handler = lambda r: hits.append(r.status) if "extinfochange" in r.url else None      # noqa: E731
        tool.on("response", handler)
        try:
            for cid in self.PBBF_ITEMS:
                n0 = len(hits)
                miniui.eval_js(fr, r"""(id) => { mini.get(id).setValue('0'); epoint.execute('extinfochange', null, [id, '0'], function() {}); return true; }""", cid)
                end = time.time() + 30
                while time.time() < end and len(hits) == n0:
                    self._sleep(0.3)
                if len(hits) == n0:
                    raise KjxyError(f"评标办法「{cid}」选否后 30 秒保存请求没发出")
                if hits[-1] != 200:
                    raise KjxyError(f"评标办法「{cid}」保存返回 HTTP {hits[-1]}")
        finally:
            tool.remove_listener("response", handler)
        self._sleep(6)           # needzhxyf 保存后这一页会重新加载
        fr = self._wait_tool_frame(tool, "mini.get('pbbfcombobox') && mini.get('needzhxyf')", "frame_canshusz", timeout=60)
        vals = miniui.eval_js(fr, self._PBBF_READ)
        if any(v != "0" for v in vals.values()):
            raise KjxyError(f"评标办法 5 项保存后回读不是全部为否：{vals}")
        self.note(ctx, f"评标办法 {name}：5 个必填项已全部选否")

    def _convert(self, tool):
        """「生成招标文件」第 1 步：招标正文还没生成 PDF 就点行内「转换」，等「正文转换成功」后页面自动进到签章 / 文件生成。"""
        self._tool_nav(tool, "生成招标文件")
        g = self._wait_tool_frame(tool, "(document.body.innerText || '').indexOf('是否已生成PDF文件') >= 0 || !!document.getElementById('btnSG')", timeout=90)
        self._sleep(2)
        text = miniui.eval_js(g, "() => (document.body.innerText || '').replace(/\\s+/g, ' ')")
        if "是否已生成PDF文件" in text and " 否 " in text.replace("\xa0", " "):
            clicked = miniui.eval_js(g, r"""() => { const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
                const el = [...document.querySelectorAll('.mini-button')].filter(e => vis(e) && (e.innerText || '').trim() === '转换');
                if (!el.length) return false; const w = mini.get(el[el.length - 1]); if (w && w.fire) w.fire('click'); else el[el.length - 1].click(); return true; }""")
            if not clicked:
                raise KjxyError(f"文件转换页找不到行内「转换」按钮：{text[:200]}")
            end, done = time.time() + 180, False
            while time.time() < end and not done:
                msgs = miniui.settle(tool, wait=1.0, quiet=0.5, accept_reject=True)
                bad = [m for m in msgs if m.startswith("[拒绝]") or "失败" in m]
                if bad:
                    raise KjxyError(f"招标正文转换失败：{bad}")
                done = any("转换成功" in m for m in msgs)
                self._sleep(1)
            if not done:
                raise KjxyError("招标正文转换 180 秒没出结果（工具窗口保留，不重试）")
            self.note(None, "招标正文已转换")
        self._wait_tool_frame(tool, "!!document.getElementById('btnSG')", timeout=120)

    def _generate(self, tool):
        """文件生成：「生成」→ 信息确认向导（下一步 → 确认生成文件）→ 等「生成成功」。任何一步等不到就停，不重试。"""
        g = self._wait_tool_frame(tool, "!!document.getElementById('btnSG')", timeout=60)
        self._fire_id(g, "btnSG")
        w = self._wait_tool_frame(tool, "!!document.getElementById('next')", "shengchengconfirm", timeout=90)
        self._sleep(2)
        self._fire_id(w, "next")
        w = self._wait_tool_frame(tool, "!!document.getElementById('finish')", "shengchengconfirm", timeout=60)
        self._sleep(1)
        self._fire_id(w, "finish")
        end, result = time.time() + 240, ""
        while time.time() < end and not result:
            self._sleep(2)
            miniui.settle(tool, wait=0.5, quiet=0.4, accept_reject=True)
            for x in list(tool.frames):
                t = miniui.try_eval(x, r"""() => (document.body.innerText || '').replace(/\s+/g, ' ')""", timeout=800, default="")
                if "生成成功" in t:
                    result = "成功"
                    break
                if "生成失败" in t:
                    result = "失败：" + t[:300]
                    break
        if not result:
            raise KjxyError("招标文件生成 240 秒没出结果（工具窗口保留，不重试）")
        if result != "成功":
            raise KjxyError(f"招标文件生成失败：{result}")
        for x in list(tool.frames):
            miniui.try_eval(x, r"""() => { const vis = e => !!(e && (e.offsetWidth || e.offsetHeight)); const el = [...document.querySelectorAll('.mini-button, button, a, span, div')]
                .filter(z => vis(z) && z.children.length <= 2 && (z.innerText || '').trim() === '确定'); if (!el.length) return false; el[el.length - 1].click(); return true; }""", timeout=800, default=False)
        self.note(None, "招标文件生成成功 100%")

    # ------------------------------------------------------------------ 阶段 6：征集文件送审、审批

    FILE_NODES = ("经办人处理", "采购人初审", "质监部审核", "部长审核", "主任查阅", "采购人终审")
    # 征集文件页的办理按钮（各节点文案不同）；「收回」「退回经办人」「修改保存」不算
    HANDLE_BUTTONS = ("送下一步", "送主任查阅", "初审通过", "部长审核", "终审通过")

    def file_approved(self, ctx):
        """征集文件送审并逐节点办理到审核通过（auditstatus=3）。
        经办人处理（送下一步，选「采购人初审」）→ 采购人初审 → 质监部审核 → 部长审核（先送主任查阅，再送下一步回「经办人处理」）
        → 主任查阅 / 经办人处理（送下一步，选「采购人终审」）→ 采购人终审（先传「采购文件确认书」）。
        当前账号不是节点处理人时，按「流程监控 → 流程图 → 节点 → 活动办理详情」把 admin 加为处理人。"""
        for rnd in range(14):
            row = self._file_row(ctx)
            if row is None:
                raise KjxyError("征集文件列表里找不到这个项目")
            self._finish_file(ctx, row)
            if ctx.file_status == "3":
                self.note(ctx, f"征集文件审核通过：{row.get('showdbno')} {row.get('showdbname')}")
                return ctx
            nodes = self._flow_nodes(ctx.file_pvi)
            cur = [n["name"] for n in nodes if n["status"] == "2" and n["name"] in self.FILE_NODES]
            done = [n["name"] for n in nodes if n["status"] == "3" and n["name"] in self.FILE_NODES]
            if not cur and "结束" in [n["name"] for n in nodes if n["status"] in ("2", "3")]:
                raise KjxyError(f"征集文件流程已到「结束」但列表状态还是 {row.get('auditstatus')}：{nodes}")
            wf = self._open_zbfile_edit(row)
            act = [b for b in self._toolbar(wf) if b in self.HANDLE_BUTTONS]      # 只认办理按钮；「收回」之类不算
            if not act and cur:
                for name in cur:        # 当前账号不是处理人：逐个当前节点把 admin 加进去，加完一个就回页面看按钮
                    self._add_handler(self._activity_detail_url(ctx.file_pvi, name), name)
                    wf = self._open_zbfile_edit(row)
                    act = [b for b in self._toolbar(wf) if b in self.HANDLE_BUTTONS]
                    if act:
                        break
            self.note(ctx, f"第 {rnd + 1} 轮：当前节点 {cur}，已完成 {done}，文件状态「{row.get('auditstatus')}」，办理按钮 {act}")
            self.note(None, f"  工具栏全部按钮 {self._toolbar(wf)}；处理历史 {miniui.eval_js(wf, EVENT_HISTORY_JS)}")
            if not act:
                raise KjxyError(f"征集文件页没有办理按钮（当前账号 {cur}）；工具栏：{self._toolbar(wf)}；流程节点：{nodes}")
            # 部长审核是并行分支：先「送主任查阅」，这一轮办完部长审核节点还挂着（等另一分支），所以用处理历史判断送过没有
            hist = miniui.eval_js(wf, "() => { const g = mini.get('workitemlist1_workitemlist'); return g ? (g.getData() || []).map(r => [r.activityName, r.operationname].join('/')) : []; }")
            zhuren_done = any(h.startswith("部长审核") and "主任" in h for h in hist)
            if "送主任查阅" in act and not zhuren_done:
                self._handle_pass(wf, "送主任查阅", "", OPINION)
            elif "部长审核" in cur and "送下一步" in act:
                self._handle_pass(wf, "送下一步", "经办人处理", OPINION)
            elif "送下一步" in act:
                if "主任查阅" in cur:
                    self._handle_pass(wf, "送下一步", "采购人终审", OPINION)
                elif "经办人处理" in cur:
                    if not done:                                # 首次送审：先把「抽取条件」的人数填上
                        self._fill_extract_terms(wf)
                    # 每一级审核通过后流程都回到经办人处理，由经办人送下一级：按「还没完成的第一个步骤」往下送，
                    # 三级都过了就送采购人终审
                    step = next((x for x in ("采购人初审", "质监部审核", "部长审核") if x not in done), "采购人终审")
                    self._handle_pass(wf, "送下一步", step, OPINION)
                elif "采购人终审" in cur:
                    self._upload_confirm_book(wf)
                    self._handle_pass(wf, "送下一步", "", "AUTO_自动化造数：采购文件确认书已收到，终审通过。")
                elif any(n in cur for n in ("采购人初审", "质监部审核")):
                    name = next(n for n in ("采购人初审", "质监部审核") if n in cur)
                    self._handle_pass(wf, "送下一步", "", f"AUTO_自动化造数：{name}通过。")
                else:
                    raise KjxyError(f"有「送下一步」但不认识当前节点 {cur}；流程节点：{nodes}")
            elif "终审通过" in act:
                self._upload_confirm_book(wf)
                self._handle_pass(wf, "终审通过", "", "AUTO_自动化造数：采购文件确认书已收到，终审通过。")
            elif "初审通过" in act:
                self._handle_pass(wf, "初审通过", "", "AUTO_自动化造数：采购人初审通过。")
            elif "部长审核" in act:                             # 质监部审核节点的按钮叫「部长审核」，意思是送部长审核
                self._handle_pass(wf, "部长审核", "", "AUTO_自动化造数：质监部审核通过，送部长审核。")
            else:
                raise KjxyError(f"办理按钮不认识：{act}（当前节点 {cur}）；流程节点：{nodes}")
            self._sleep(3)
        raise KjxyError("征集文件审批走了 14 轮还没到审核通过")

    @staticmethod
    def _toolbar(wf):
        """工作流页工具栏上的办理按钮文字（不含「修改保存」）。"""
        return miniui.try_eval(wf, r"""() => [...document.querySelectorAll('#handlecontrols_btnlst .mini-button')].filter(e => e.offsetWidth || e.offsetHeight)
            .map(e => (e.innerText || '').trim()).filter(t => t && t !== '修改保存')""", default=[]) or []

    def _handle_pass(self, wf, button, step_name, opinion, what="征集文件"):
        """点工作流页的办理按钮（征集文件的送下一步 / 送主任查阅，征集公告的同意），按弹出的办理窗口类型办理：
        handlesign 只填意见；pass / passopinion 要等步骤列表（有 step_name 就选它）、等处理人带出，再填意见 → 确认提交。"""
        if not self._fire(wf, button):
            raise KjxyError(f"{what}页找不到按钮「{button}」；可见按钮：{self._buttons(wf)}")
        # 点下去后先看有没有被页面的提醒框拦住（如「评标委员会总人数必须大于0」），有就不干等办理窗口
        page, end, msgs, handle = self.page, time.time() + 8, [], None
        while time.time() < end:
            msgs += miniui.settle(page, wait=1.0, quiet=0.5, accept_reject=True)
            handle = next((f for f in page.frames if "commonoperationhandle" in (f.url or "") and miniui.try_eval(f, HANDLE_READY, timeout=800)), None)
            if handle or msgs:
                break
            self._sleep(0.3)
        if not handle and msgs:
            raise KjxyError(f"{what}页点「{button}」被页面提醒拦住：{msgs}")
        handle = handle or self._wait_frame("commonoperationhandle", timeout=60, ready_js=HANDLE_READY)
        kind = next((k for k in ("passopinion", "handlesign", "pass") if "commonoperationhandle" + k in (handle.url or "")), "")
        if kind in ("pass", "passopinion"):
            self._wait_steps(handle)
            if step_name:
                self._pick_step(handle, step_name)
            self._wait_handlers()
        self._fill_and_submit(handle, f"{what}「{button}」{'→' + step_name if step_name else ''}", opinion)

    def _fill_extract_terms(self, wf):
        """征集文件「抽取条件」的人数（必填，都是 0 时「送下一步」会提醒「评标委员会总人数必须大于0」）。只在没填过时填。"""
        total = miniui.eval_js(wf, "() => { const c = mini.get('pingweitotalnum'); return c ? String(c.getValue()) : 'NO_CTRL'; }")
        if total not in ("", "0", "NO_CTRL"):
            self.note(None, f"抽取条件人数已填过（评标委员会总人数 {total}）")
            return
        res = miniui.eval_js(wf, r"""(d) => { const out = {}; for (const [id, v] of Object.entries(d)) { const c = mini.get(id); if (!c) { out[id] = 'NO_CTRL'; continue; } c.setValue(v); out[id] = String(c.getValue()); } return out; }""",
                            self.data["抽取条件"])
        self._sleep(1.5)
        self.note(None, f"抽取条件人数已填：{res}")

    def _wait_steps(self, handle):
        end = time.time() + 60
        while time.time() < end and not miniui.try_eval(handle, "() => ((document.getElementById('steplist') || {}).innerText || '').trim()", timeout=1500):
            self._sleep(1)
        if not miniui.try_eval(handle, "() => ((document.getElementById('steplist') || {}).innerText || '').trim()", timeout=1500):
            raise KjxyError("办理窗口 60 秒内没有加载出步骤选择")

    def _pick_step(self, handle, step_name):
        ok = miniui.eval_js(handle, r"""(name) => { const li = [...document.querySelectorAll('#steplist li.step-item')].find(e => e.getAttribute('data-name') === name);
            const sn = li && li.querySelector('.step-name'); if (!sn) return false; sn.click(); return true; }""", step_name)
        if not ok:
            steps = miniui.eval_js(handle, "() => [...document.querySelectorAll('#steplist li.step-item')].map(e => e.getAttribute('data-name'))")
            raise KjxyError(f"办理窗口里没有步骤「{step_name}」，可选：{steps}")
        self._sleep(3.5)

    def _wait_handlers(self):
        """等当前步骤的人员选择子页把处理人带出来（否则确认提交会被拒）。"""
        ready = "() => { try { const x = getDealData(); const h = JSON.stringify(x.handlerlist || null); return !!h && h !== 'null' && h !== '[]'; } catch (e) { return false; } }"
        end = time.time() + 60
        while time.time() < end:
            if any("dlguser/getalluser" in (f.url or "") and miniui.try_eval(f, ready, timeout=800) for f in list(self.page.frames)):
                return
            self._sleep(1.5)
        raise KjxyError("办理窗口的人员选择 60 秒内没有带出处理人")

    def _upload_confirm_book(self, wf):
        """采购人终审前必传「采购文件确认书」（电子件 ZFCG003，PDF）。"""
        from common import samples
        read = r"""() => { const u = document.querySelector('ul.file-lists[filecode="ZFCG003"]'); return u ? (u.innerText || '').replace(/\s+/g, ' ').trim() : 'NO_LIST'; }"""
        state = miniui.eval_js(wf, read)
        if state != "NO_LIST" and state and "无电子件" not in state and "尚未上传" not in state:
            self.note(None, f"采购文件确认书已上传：{state[:60]}")
            return
        inputs = wf.locator("input[type=file]")
        if not inputs.count():
            raise KjxyError(f"采购人终审页没有上传控件（确认书状态：{state}）")
        path = str(samples.file("doc_plan_demand"))
        inputs.first.set_input_files(path, timeout=90000)
        end = time.time() + 90
        while time.time() < end:
            self._sleep(2)
            miniui.settle(self.page, wait=1.0, quiet=0.5, accept_reject=True)
            state = miniui.try_eval(wf, read, default="")
            if state and state != "NO_LIST" and "无电子件" not in state and "尚未上传" not in state:
                self.note(None, f"采购文件确认书已上传：{state[:60]}")
                return
        raise KjxyError(f"采购文件确认书 90 秒内没有上传成功（状态：{state}）")

    # ------------------------------------------------------------------ 阶段 7：场地预约

    BOOKING_FIELDS = ["rowguid", "pvi_guid", "auditstatus", "auditstatus_code", "showbiaoduanno", "yudingtitle", "showusedate", "showkaibiaoroom"]

    def room_booked(self, ctx):
        """新增场地预约并提交（test 上提交后直接审核通过）。
        开标日期 = 今天 + N 天（默认 22）；开标 09:00–10:00、评标 10:30–11:30、采购人集合 08:30；开标室 / 评标室各选第一个可用房间。"""
        row = self._booking_row(ctx, timeout=20)
        if row is not None and str(row.get("auditstatus_code")) == "3":
            self._finish_booking(ctx, row)
            self.note(ctx, f"场地预约已审核通过：{row.get('yudingtitle')}，{row.get('showusedate')}，{row.get('showkaibiaoroom')}")
            return ctx
        if row is None:
            wf = self._open_new_booking(ctx)
            self._fill_booking(wf, ctx)
            self._pick_room(wf, "showkaibiaoroom", "开标室")
            self._pick_room(wf, "showpingbiaoroom", "评标室")
            self._fire(wf, "修改保存")
            end, ok = time.time() + 60, False
            while time.time() < end and not ok:
                msgs = miniui.settle(self.page, wait=1.0, quiet=0.5, accept_reject=True)
                bad = [m for m in msgs if m.startswith("[拒绝]")]
                if bad:
                    raise KjxyError(f"场地预约保存被拒：{bad}")
                ok = any("保存成功" in m for m in msgs)
                self._sleep(1)
            if not ok:
                raise KjxyError(f"场地预约保存 60 秒内没看到「保存成功」；校验提示：{self._errors(wf)}")
            row = self._booking_row(ctx)
            if row is None:
                raise KjxyError(f"保存后在场地预约列表里找不到分包 {ctx.section_code} 的预约")
        self._finish_booking(ctx, row)
        if ctx.booking_status != "1":
            self.note(ctx, f"场地预约已提交：状态「{row.get('auditstatus')}」")
            return ctx
        wf = self._open_booking_edit(ctx)
        self._press_workflow_button(wf, "提交信息")
        self._sign_and_submit("场地预约提交", "AUTO_自动化造数：场地已预约，提交。")
        row = self._wait_row("场地预约列表（提交后）", LIST_BOOKING, {"rowguid": ctx.booking_guid}, self.BOOKING_FIELDS,
                             search={"biaoduanno": ctx.section_code}, timeout=90, until=lambda r: str(r.get("auditstatus_code")) in ("2", "3"))
        self._finish_booking(ctx, row)
        self.note(ctx, f"场地预约已提交：状态「{row.get('auditstatus')}」，{row.get('showusedate')}，{row.get('showkaibiaoroom')}")
        return ctx

    def _finish_booking(self, ctx, row):
        ctx.booking_guid, ctx.booking_pvi = row["rowguid"], row.get("pvi_guid") or ""
        ctx.booking_status = str(row.get("auditstatus_code") or "")

    def _booking_row(self, ctx, timeout=60):
        """场地预约列表里这个分包的预约行；没有返回 None。"""
        try:
            return self._wait_row("场地预约列表", LIST_BOOKING, {"showbiaoduanno": ctx.section_code}, self.BOOKING_FIELDS,
                                  search={"biaoduanno": ctx.section_code}, timeout=timeout)
        except KjxyError:
            return None

    def _open_new_booking(self, ctx):
        """场地预约列表 →「新增场地预约」→ 分包选择弹窗（按分包编号搜 → 选中 → 确认选择）→ 等预约表单把分包带出来。"""
        fr = self._open_list(LIST_BOOKING)
        if not miniui.click(fr, "新增场地预约"):
            raise KjxyError(f"场地预约列表找不到「新增场地预约」；可见按钮：{self._buttons(fr)}")
        sel = self._wait_frame("zfcgbiaoduanselect", has="mini.get('datagrid')", timeout=60, ready_js=XHR_QUIET)
        self._pick_section(sel, ctx.section_code, "场地预约的分包选择弹窗")
        self._fire_id(sel, "btnOk")
        wf = self._wait_frame("fieldbooking_workflow", has="mini.get('kaibiaofromdate')", timeout=90)
        # 页面 initPage 是异步的：控件出现不等于默认数据已带出，太早填会被初始化回调重置。
        # 分包信息是卡片控件 jsgcbdlist1（隐藏域 jsgcbdlist1_rowid 带着分包 row_id），没有 showbiaoduanno 文本框
        ready = "() => { const l = document.querySelector('.page-loading'); const r = mini.get('jsgcbdlist1_rowid'); return (!l || getComputedStyle(l).display === 'none') && !!r && !!String(r.getValue()); }"
        end = time.time() + 90
        while time.time() < end and not miniui.try_eval(wf, ready, timeout=2000):
            self._sleep(1)
        if not miniui.try_eval(wf, ready, timeout=2000):
            raise KjxyError("场地预约表单 90 秒内没有带出分包信息")
        self._sleep(3)
        return wf

    def _pick_section(self, sel, code, what):
        """分包选择弹窗（zfcgbiaoduanselect）：按分包编号搜索并选中。列表分页，必须先搜。"""
        miniui.eval_js(sel, r"""(v) => { const c = mini.get('biaoduanno'); if (c) { c.setValue(v); if (typeof ztb !== 'undefined' && ztb.refresh) ztb.refresh(); else epoint.refresh(); } }""", code)
        end, rows = time.time() + 60, []
        while time.time() < end:
            self._sleep(1)
            rows = miniui.grid_rows(sel, {"biaoduanno": code}, "datagrid", ["row_id", "biaoduanno", "biaoduanname", "statuscode_code"])
            if rows:
                break
        if not rows:
            raise KjxyError(f"{what}里没有分包 {code}（需要已确认分包，且没被占用）")
        miniui.eval_js(sel, r"""(no) => { const g = mini.get('datagrid'); const r = (g.getData() || []).find(x => String(x.biaoduanno) === String(no));
            g.clearSelect(); g.setSelected(r); return g.getSelecteds().length; }""", code)
        return rows

    _BOOKING_FILL = r"""(a) => { const [kbf, kbt, pbf, pbt, cgt] = a; const out = [];
        const setv = (id, v) => { const c = mini.get(id); if (!c) { out.push(id + ':NO'); return; }
            try { c.setValue(v); out.push(id + '=' + c.getText()); } catch (e) { out.push(id + ':ERR:' + e.message); } };
        setv('kaibiaofromdate', kbf); setv('kaibiaotodate', kbt); setv('pingbiaofromdate', pbf); setv('pingbiaotodate', pbt); setv('cgrjhtime', cgt);
        const pw = mini.get('pwnum'); if (pw) { pw.setValue('3'); out.push('pwnum=' + pw.getValue()); }
        // 是否有采购人评委：选「是」，否则采购人集合时间被隐藏
        const isc = mini.get('iscgrpw'); if (isc) { isc.setValue('1'); if (isc.fire) isc.fire('valuechanged', {value: '1'}); out.push('iscgrpw=' + isc.getValue()); }
        return out; }"""
    _BOOKING_READ = "() => ['kaibiaofromdate','kaibiaotodate','pingbiaofromdate','pingbiaotodate','cgrjhtime'].map(id => { const c = mini.get(id); return c ? (c.getText() || '') : ''; })"

    def _fill_booking(self, wf, ctx):
        start = datetime.combine(date.today() + timedelta(days=int(self.data["开标日期偏移天"])), datetime.min.time()).replace(hour=9)
        fmt = "%Y-%m-%d %H:%M:%S"
        args = [start.strftime(fmt), start.replace(hour=10).strftime(fmt), start.replace(hour=10, minute=30).strftime(fmt),
                start.replace(hour=11, minute=30).strftime(fmt), start.replace(hour=8, minute=30).strftime(fmt)]
        texts = []
        for _ in range(3):           # 页面初始化回调可能把刚填的时间重置；回读为空就重填
            res = miniui.eval_js(wf, self._BOOKING_FILL, args)
            bad = [r for r in res if ":NO" in r or ":ERR" in r or r.endswith("=")]
            if bad:
                raise KjxyError(f"场地预约表单填写失败：{bad}")
            self._sleep(2)
            texts = miniui.eval_js(wf, self._BOOKING_READ)
            if all(texts):
                self.note(ctx, f"场地预约时间已填：开标 {texts[0]} ~ {texts[1]}，评标 {texts[2]} ~ {texts[3]}，采购人集合 {texts[4]}")
                return
        raise KjxyError(f"场地预约时间填写后回读为空（页面初始化可能重置了表单）：{texts}")

    def _pick_room(self, wf, ctrl, what):
        """挑选开标室 / 评标室：点选择按钮打开 site_select，选第一个可用房间并确认，等房间回填到表单。"""
        page = self.page
        before = {f.url for f in page.frames if "/zfcg/rooms/site_select/" in (f.url or "")}
        miniui.eval_js(wf, "(id) => { const c = mini.get(id); if (c && c.fire) c.fire('buttonclick'); return true; }", ctrl)
        ss, end = None, time.time() + 60
        while time.time() < end and ss is None:
            self._sleep(0.5)
            ss = next((f for f in page.frames if "/zfcg/rooms/site_select/site_select" in (f.url or "") and f.url not in before), None)
        if ss is None:
            raise KjxyError(f"挑选{what}的弹窗 60 秒内没有打开")
        free = "() => document.querySelectorAll(\".room[data-status='1']\").length"
        end = time.time() + 90
        while time.time() < end and not miniui.try_eval(ss, free, timeout=1500):
            self._sleep(1.5)
        floors = miniui.try_eval(ss, r"""() => [...document.querySelectorAll('#floors > div')].map(e => (e.innerText||'').replace(/\s+/g,' '))""", default=[])
        self._sleep(5)                # 页面初始化会再拉一次房间列表（内部会清空已选），等它稳定再点
        for _ in range(4):
            picked = miniui.eval_js(ss, r"""() => { const el = document.querySelector('.room[data-status="1"]'); if (!el) return null; el.click();
                return {id: el.getAttribute('data-id'), name: (el.querySelector('.name') || {}).innerText || ''}; }""")
            if not picked:
                raise KjxyError(f"挑选{what}的弹窗里没有可用房间（时间可能被占用）；楼层：{floors}")
            self._sleep(0.8)
            if not self._click_js(ss, "() => { const e = document.getElementById('confirm'); if (!e) return false; e.click(); return true; }",
                                   what=f"挑选{what}弹窗的「确认选择」"):
                raise KjxyError(f"挑选{what}的弹窗找不到「确认选择」")
            self._sleep(3)
            tip = miniui.try_eval(ss, "() => { const el = document.querySelector('.layui-layer-content, .layui-layer-msg'); return el ? (el.innerText || '').trim() : ''; }", default="")
            if "请选择场地" in tip or "最多只能选择" in tip:       # 没选中或超数量时弹窗会给提示，重选
                self._sleep(1.5)
                continue
            break
        end = time.time() + 60
        read = "(id) => { const c = mini.get(id); return c ? (c.getText() || '') : ''; }"
        while time.time() < end and not miniui.eval_js(wf, read, ctrl):
            self._sleep(1)
        name = miniui.eval_js(wf, read, ctrl)
        if not name:
            raise KjxyError(f"{what}选择后没有回填到场地预约表单")
        self.note(None, f"{what}：{name}")
        end = time.time() + 20        # 等挑选弹窗真正关掉，避免下一个房间弹窗拿到旧 frame
        while time.time() < end and any("/zfcg/rooms/site_select/site_select" in (f.url or "") for f in page.frames):
            self._sleep(1)

    def _open_booking_edit(self, ctx):
        miniui.goto(self.page, self.base + f"/zfcg/fieldbooking/fieldbooking_workflow?ProjectJYType=M&RowGuid={ctx.booking_guid}&ProcessVersionInstanceGuid={ctx.booking_pvi}")
        fr = self._wait_frame(has="mini.get('kaibiaofromdate')", timeout=60)
        # 控件解析出来时工具栏还没渲染（这时页面还是空白），要等「提交信息」真正出现
        ready = "() => document.readyState === 'complete' && [...document.querySelectorAll('#handlecontrols_btnlst .mini-button')].some(b => (b.innerText || '').trim() === '提交信息')"
        end = time.time() + 60
        while time.time() < end and not miniui.try_eval(fr, ready, timeout=2000):
            self._sleep(1)
        if not miniui.try_eval(fr, ready, timeout=2000):
            raise KjxyError(f"场地预约编辑页 60 秒内没出现「提交信息」；工具栏：{self._toolbar(fr)}")
        self._sleep(2)
        return fr

    # ------------------------------------------------------------------ 阶段 8：征集公告草稿、正文、提交

    NOTICE_FIELDS = ["rowguid", "pvi_guid", "gonggaotitle", "auditstatus", "auditstatus_code", "statuscode", "showbiaoduanno", "projectname", "projectno", "ggsenderdate", "btnEdit"]
    NOTICE_MODULE = {"1": "cb2f4bbb-f14b-4a10-8855-542c41ecd6b2", "2": "f73d4841-fb31-4360-a3f4-e5dfd01fb1e9"}   # 封闭式 / 开放式

    def notice_submitted(self, ctx):
        """新增征集公告 → 填表保存草稿 → 生成公告 Word（点击生成 → 在线编辑器「保存文件」）→「公告预览」生成正文
        → 敏感词校验 → 提交信息。分包必须已完成场地预约，否则分包选择列表里没有它。"""
        row = self._notice_row(ctx, timeout=20)
        if row is not None and str(row.get("auditstatus_code")) in ("2", "3"):
            self._finish_notice(ctx, row)
            self.note(ctx, f"征集公告已提交过：状态「{row.get('auditstatus')}」")
            return ctx
        if row is None:
            wf = self._open_new_notice(ctx)
            self._fill_notice(wf, ctx)
            self._save_notice(wf)
            row = self._notice_row(ctx)
            if row is None:
                raise KjxyError(f"保存后在公告列表里找不到分包 {ctx.section_code} 的公告")
            self.note(ctx, f"征集公告草稿已保存：{row.get('gonggaotitle')}")
        self._finish_notice(ctx, row)
        wf = self._open_notice_edit(ctx)
        self._fill_notice(wf, ctx)       # 编辑模式下「征集人联系人」等是必填：新增时能存草稿，但重新打开后不补就过不了「点击生成」前的校验
        self._gen_notice_word(wf, ctx)
        self._gen_notice_content(wf, ctx)
        self._fill_notice(wf, ctx)
        self._sensitive_check(wf)
        self._press_workflow_button(wf, "提交信息")
        self._sign_and_submit("征集公告提交", "AUTO_自动化造数：征集公告已生成，提交发布。")
        row = self._wait_row("公告列表（提交后）", LIST_NOTICE, {"rowguid": ctx.notice_guid}, self.NOTICE_FIELDS,
                             search=self._notice_search(ctx), timeout=90, until=lambda r: str(r.get("auditstatus_code")) in ("2", "3"))
        self._finish_notice(ctx, row)
        self.note(ctx, f"征集公告已提交：状态「{row.get('auditstatus')}」，标题 {row.get('gonggaotitle')}")
        return ctx

    # ------------------------------------------------------------------ 阶段 9：征集公告审批到发布

    def notice_published(self, ctx):
        """征集公告逐节点审批到发布（auditstatus=3）。test 上是「采购人审核 → 经办人确认」两个节点，按钮都是「同意」；
        当前账号不是处理人时，按「流程监控 → 流程图 → 节点 → 活动办理详情」把 admin 加为处理人。"""
        for rnd in range(8):
            row = self._notice_row(ctx)
            if row is None:
                raise KjxyError("公告列表里找不到这个分包的公告")
            self._finish_notice(ctx, row)
            if ctx.notice_status == "3":
                self.note(ctx, f"征集公告已发布：{row.get('gonggaotitle')}，发布时间 {row.get('ggsenderdate') or '--'}")
                return ctx
            nodes = self._flow_nodes(ctx.notice_pvi)
            cur = [n["name"] for n in nodes if n["status"] == "2" and n["name"] not in ("浏览", "开始", "结束")]
            wf = self._open_notice_edit(ctx)
            act = [b for b in self._toolbar(wf) if b == "同意"]
            if not act and cur:
                for name in cur:
                    self._add_handler(self._activity_detail_url(ctx.notice_pvi, name), name)
                    wf = self._open_notice_edit(ctx)
                    act = [b for b in self._toolbar(wf) if b == "同意"]
                    if act:
                        break
            hist = miniui.try_eval(wf, EVENT_HISTORY_JS, default=[]) or []
            self.note(ctx, f"第 {rnd + 1} 轮：当前节点 {cur}，状态「{row.get('auditstatus')}」，工具栏 {self._toolbar(wf)}，处理历史 {hist}")
            if not act:
                raise KjxyError(f"公告页没有「同意」按钮（当前节点 {cur}）；流程节点：{nodes}")
            self._handle_pass(wf, "同意", "", OPINION, what="征集公告")
            self._sleep(3)
        raise KjxyError("征集公告审批走了 8 轮还没到发布")

    def _finish_notice(self, ctx, row):
        ctx.notice_guid, ctx.notice_pvi = row["rowguid"], row.get("pvi_guid") or ""
        ctx.notice_status = str(row.get("auditstatus_code") or "")

    def _notice_row(self, ctx, timeout=60):
        """公告列表里这个分包的公告行；没有返回 None。"""
        try:
            return self._wait_row("公告列表", LIST_NOTICE, {"showbiaoduanno": ctx.section_code}, self.NOTICE_FIELDS,
                                  search=self._notice_search(ctx), timeout=timeout)
        except KjxyError:
            return None

    def _notice_search(self, ctx):
        return {"projectno": ctx.project_no}

    def _open_new_notice(self, ctx):
        """公告列表 →「新增交易公告」→ 分包选择弹窗 → 自己带 moduleGuid 打开公告编辑页（前端打开的不带，会 403）。"""
        fr = self._open_list(LIST_NOTICE)
        if not miniui.click(fr, "新增交易公告"):
            raise KjxyError(f"公告列表找不到「新增交易公告」；可见按钮：{self._buttons(fr)}")
        sel = self._wait_frame("zfcgbiaoduanselect", has="mini.get('datagrid')", timeout=60, ready_js=XHR_QUIET)
        rows = self._pick_section(sel, ctx.section_code, "公告的分包选择弹窗")
        self._fire_id(sel, "btnOk")
        miniui.settle(self.page, wait=3, accept_reject=True)
        sec_row = rows[0].get("row_id")
        if not sec_row:
            raise KjxyError(f"分包选择弹窗的行里没有 row_id：{rows[0]}")
        miniui.goto(self.page, self.base + f"/zfcg/zhaobiaogginfo/zbgg_workflow?SelectRowID={sec_row}&moduleGuid={self.NOTICE_MODULE[str(self.data['框架协议采购形式'])]}")
        return self._wait_notice_ready()

    def _open_notice_edit(self, ctx):
        url = f"/zfcg/zhaobiaogginfo/zbgg_workflow?RowGuid={ctx.notice_guid}&ProcessVersionInstanceGuid={ctx.notice_pvi}&moduleGuid={self.NOTICE_MODULE[str(self.data['框架协议采购形式'])]}"
        miniui.goto(self.page, self.base + url)
        return self._wait_notice_ready()

    def _wait_notice_ready(self):
        """等公告表单把默认数据带出来（公告标题有值），再多等几秒让其余默认值 / 分包表格渲染完。"""
        has = "mini.get('gonggaotitle')"
        fr = self._wait_frame(has=has, timeout=60)
        end = time.time() + 90
        while time.time() < end and not miniui.try_eval(fr, "() => { const e = document.getElementById('gonggaotitle$text'); return !!e && !!e.value; }", timeout=2000):
            self._sleep(1)
        if not miniui.try_eval(fr, "() => { const e = document.getElementById('gonggaotitle$text'); return !!e && !!e.value; }", timeout=2000):
            raise KjxyError("公告表单 90 秒内没有带出默认数据（公告标题为空）")
        self._sleep(4)
        return fr

    _NOTICE_FILL = r"""(a) => { const [startDay, startDay2, lqFrom, lqTo] = a; const out = [];
        const setv = (id, v) => { const c = mini.get(id); if (!c) { out.push(id + ':NO'); return; }
            try { c.setValue(v); out.push(id + '=' + (c.getText ? c.getText() : c.getValue())); } catch (e) { out.push(id + ':ERR:' + e.message); } };
        const setText = (id, v) => { const c = mini.get(id); if (!c) { out.push(id + ':NO'); return; }
            try { c.setValue(v); out.push(id + '=' + c.getValue()); } catch (e) { out.push(id + ':ERR:' + e.message); } };
        // 公告开始时间；交易文件领取时间（配置精确到时分时可见控件是 -withhour）
        setv('gonggaostart', new Date(startDay));
        setv('gonggaodaterangepicker', {startDate: new Date(startDay), endDate: new Date(startDay2)});
        setv('zbfilelqdaterangepicker', {startDate: new Date(lqFrom), endDate: new Date(lqTo)});
        setv('zbfilelqdaterangepicker-withhour', {startDate: new Date(lqFrom), endDate: new Date(lqTo)});
        setText('toubiaoyouxiaoqi', '90'); setText('zbfileprice', '0'); setText('tbrprerequisites', '满足采购需求');
        setText('hetonglvyue', '合同签订后30日内'); setText('jiafaaddress', '广州市天河区天润路445号');
        setText('daililianxiren', '系统管理员'); setText('daililixitel', '020-12345678');
        setText('jiafalianxiren', '系统管理员');
        // 是否发国网 = 否、是否缴纳保证金 = 否、是否签订框架协议 = 否
        setText('issendgw', '0'); setText('ispaybzj', '0'); setText('Issignframeworkagreement', '0');
        // 投标截止时间：通常由场地预约的开标时间带出；带不出时补未来日期，否则提交时会被「投标截止时间必填」拦住
        const bm = mini.get('baomingto'); if (bm && !bm.getValue()) { setv('baomingto', new Date(startDay2)); setText('pmto', '09:00'); }
        return out; }"""

    def _fill_notice(self, wf, ctx):
        """补全公告必填项。日期要传 Date 对象（否则只改显示不写入实体）。投标截止时间不改：由场地预约的开标时间带出，
        服务端要求「公告开始到投标截止 ≥ 20 日」且「投标截止不得晚于开标时间」。"""
        today = date.today()
        end = today + timedelta(days=int(self.data["开标日期偏移天"]) - 1)
        args = [today.isoformat(), end.isoformat(), today.isoformat(), end.isoformat()]
        res = miniui.eval_js(wf, self._NOTICE_FILL, args)
        bad = [r for r in res if ":NO" in r or ":ERR" in r]
        if bad:
            raise KjxyError(f"公告表单填写失败（控件不存在 / 异常）：{bad}")
        self._sleep(1.5)
        empty = miniui.eval_js(wf, r"""() => ['toubiaoyouxiaoqi$text','hetonglvyue$text','jiafaaddress$text','daililixitel$text',
            'gonggaodaterangepicker$text','zbfilelqdaterangepicker-withhour$text'].filter(id => { const e = document.getElementById(id); return !e || !e.value; })""")
        if empty:
            raise KjxyError(f"公告表单填写后回读为空：{empty}")

    def _save_notice(self, wf):
        self._fire(wf, "修改保存")
        end, ok = time.time() + 60, False
        while time.time() < end and not ok:
            msgs = miniui.settle(self.page, wait=1.0, quiet=0.5, accept_reject=True)
            bad = [m for m in msgs if m.startswith("[拒绝]")]
            if bad:
                raise KjxyError(f"公告保存被拒：{bad}")
            ok = any("保存成功" in m for m in msgs)
            self._sleep(1)
        if not ok:
            raise KjxyError(f"公告保存 60 秒内没看到「保存成功」；校验提示：{self._errors(wf)}")

    def _close_top_dialogs(self):
        """关掉最上层的弹窗（在线编辑器、预览、敏感词检测结果），不然后面的按钮会被挡住。"""
        for _ in range(5):
            try:
                win = self.page.locator(".mini-window:visible .mini-tools-close")
                if win.count():
                    win.last.click(timeout=5000)
            except Exception:  # noqa: BLE001  弹窗正在关闭
                pass
            self._sleep(0.5)

    _NOTICE_WORD_JS = r"""() => { const u = document.querySelector('ul.file-lists[filecode="ZFCG189"]'); if (!u) return 'NO_LIST';
        const items = [...u.querySelectorAll('li')].map(li => (li.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
        return items.length ? items.join(' / ') : (u.innerText || '').replace(/\s+/g, ' ').trim() || 'EMPTY'; }"""

    def _gen_notice_word(self, wf, ctx):
        """生成公告 Word：附件区「点击生成」→ WPS 在线编辑器「保存文件」→ 关弹窗 → 附件 ZFCG189 出现文件。已有附件就跳过。
        「点击生成」先过 epoint.validate() 再保存并打开编辑器，校验不过时既不发请求也不提示；编辑器约 5 秒出现在弹窗 iframe 里。
        弹窗是两层：模板列表 → 交易公告（编辑器）。附件区的刷新写在「模板列表」的关闭回调里，所以要等「保存文件」
        做完、把弹窗关掉，附件区才会从「原稿尚未上传」变成文件名；盯着不关的弹窗等 .doc 永远等不到（2026-12-03 实测）。"""
        state = miniui.eval_js(wf, self._NOTICE_WORD_JS)
        if ".doc" in state.lower():
            self.note(ctx, f"公告 Word 已存在：{state[:80]}")
            return
        if not miniui.eval_js(wf, "() => epoint.validate()"):
            raise KjxyError(f"点「点击生成」前表单校验不过：{self._errors(wf)}")
        wf.locator(".chosetem").first.click(timeout=15000)
        editor = None
        end = time.time() + 120
        while time.time() < end and editor is None:
            self._sleep(0.5)
            editor = next((f for f in self.page.frames if f is not self.page.main_frame and miniui.try_eval(f, SAVE_FILE_VISIBLE, timeout=800)), None)
        if editor is None:
            raise KjxyError("「点击生成」后 120 秒内没有出现 Word 在线编辑器（保存文件按钮）")
        self._sleep(4)
        # 「保存文件」→ webofficeaction/saveFile，结果用原生提示框给出：成功「保存成功」，失败是原因
        dialogs = self._watch_dialogs()
        seen = len(dialogs)
        if not self._click_js(editor, SAVE_FILE_CLICK, what="在线编辑器「保存文件」"):
            raise KjxyError("Word 在线编辑器里找不到「保存文件」")
        end, tip = time.time() + 120, ""
        while time.time() < end and not tip:
            self._sleep(1)
            miniui.settle(self.page, wait=0.5, quiet=0.4, accept_reject=True)
            tip = next((m for m in dialogs[seen:] if m), "")
        if tip and "保存成功" not in tip:
            raise KjxyError(f"在线编辑器点「保存文件」被拒：{tip[:300]}")
        self._close_top_dialogs()        # 关「交易公告」→「模板列表」随之关闭 → 附件区刷新
        end, state = time.time() + 60, ""
        while time.time() < end:
            state = miniui.try_eval(wf, self._NOTICE_WORD_JS, default="")
            if ".doc" in state.lower():
                self.note(ctx, f"公告 Word 已生成：{state[:80]}（保存提示：{tip or '没有捕获到'}）")
                return
            self._sleep(1.5)
        raise KjxyError(f"关掉在线编辑器后 60 秒内附件区 ZFCG189 没有出现 Word（状态：{state}；保存提示：{tip or '没有捕获到'}）")

    def _watch_dialogs(self):
        """记录页面冒出的原生提示框（alert / confirm）的文字并自动接受，返回记录列表（挂在 page 上，整个流程只注册一次）。"""
        log = getattr(self.page, "_kjxy_dialogs", None)
        if log is None:
            log = []

            def on_dialog(d):
                log.append((d.message or "").strip())
                try:
                    d.accept()
                except Exception:  # noqa: BLE001
                    pass
            self.page.on("dialog", on_dialog)
            self.page._kjxy_dialogs = log      # noqa: SLF001
        return log

    def _gen_notice_content(self, wf, ctx):
        """「公告预览」：预览窗（标题「公示内容」）加载时服务端把 Word 转成公告正文。
        要等正文出来再关预览窗——窗关早了转换就中断；正文长度在另一个只读标签里读详情页，主标签留在编辑页接着提交。"""
        btn = miniui.eval_js(wf, "() => { const c = mini.get('previewGongGaoBtn'); if (!c) return 'NO'; return c.getEnabled() ? 'ON' : 'OFF'; }")
        if btn != "ON":
            raise KjxyError(f"公告编辑页的「公告预览」不可用（{btn}）")
        wf.locator("#previewGongGaoBtn").click(timeout=15000)
        url = f"/zfcg/zhaobiaogginfo/zbgg_detail?RowGuid={ctx.notice_guid}&moduleGuid={self.NOTICE_MODULE[str(self.data['框架协议采购形式'])]}"
        end, n = time.time() + 90, 0
        while time.time() < end and not n:
            self._sleep(3)
            n = self._notice_content_length(url)
        if not n:
            raise KjxyError("点「公告预览」后 90 秒内公告正文仍为空（确认公告 Word 已生成、服务端 Word 转 HTML 正常）")
        self._sleep(2)
        self._close_top_dialogs()
        self.note(ctx, f"公告正文已生成：{n} 字")

    def _notice_content_length(self, path):
        """另开一个只读标签读公告详情页的正文长度（#gonggaocontent），读完关掉。"""
        tab = self.page.context.new_page()
        try:
            miniui.goto(tab, self.base + path)
            self._sleep(6)
            n = miniui.try_eval(tab, "() => { const e = document.getElementById('gonggaocontent'); return e ? (e.innerText || '').length : 0; }", timeout=8000, default=0)
            return int(n or 0)
        finally:
            tab.close()

    def _sensitive_check(self, wf):
        """点「敏感词校验」并关掉检测结果弹窗。提交时服务端会校验是否做过敏感词检测。"""
        if not miniui.eval_js(wf, SENSITIVE_CLICK):
            self.note(None, "公告页没有「敏感词校验」按钮，跳过")
            return
        end = time.time() + 90
        while time.time() < end:
            self._sleep(1.5)
            if any("sensitivecheck" in (f.url or "") for f in self.page.frames):
                self._close_top_dialogs()
                self._sleep(1)
                self.note(None, "敏感词校验已做")
                return
            msgs = miniui.settle(self.page, wait=0.5, quiet=0.4, accept_reject=True)
            for m in msgs:
                if "敏感" in m and ("通过" in m or "完成" in m):
                    self.note(None, f"敏感词校验：{m}")
                    return
                if "保存成功" in m:
                    continue
                if m.startswith("[拒绝]"):
                    raise KjxyError(f"敏感词校验被拒：{m}")
        raise KjxyError("点「敏感词校验」后 90 秒内没有结果（弹窗或提示）")

    # ------------------------------------------------------------------ 通用：页面

    def _open_list(self, path):
        """URL 直达列表页（test 的菜单会改版，不靠菜单名），等到表格有数据。"""
        miniui.goto(self.page, self.base + path)
        fr = self._wait_frame(has="mini.get('datagrid')", timeout=60)
        self._wait_grid(fr)
        return fr

    def _wait_grid(self, fr, grid="datagrid", timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            n = miniui.try_eval(fr, f"() => (mini.get('{grid}').getData() || []).length", timeout=3000)
            if n:
                return n
            self._sleep(1)
        raise KjxyError(f"表格 {grid} {timeout} 秒内没有数据")

    def _open_workflow(self, path, has):
        miniui.goto(self.page, self.base + path)
        fr = self._wait_frame(has=has, timeout=60)
        self._sleep(2)
        return fr

    def _wait_project_form(self, wf, timeout=60):
        """等立项表单把选中的计划带出来（projectname 有值）。这里不等校验通过：新增时框架协议采购形式等必填还没填。"""
        end = time.time() + timeout
        while time.time() < end:
            if miniui.try_eval(wf, "() => { try { const c = mini.get('projectname'); return !!(c && String(c.getValue())); } catch (e) { return false; } }", timeout=3000):
                return
            self._sleep(0.5)
        raise KjxyError(f"立项工作流页 {timeout} 秒内表单没加载完（projectname 没值）；校验提示：{self._errors(wf)}")

    def _buttons(self, fr):
        return miniui.try_eval(fr, r"""() => [...document.querySelectorAll('.mini-button, button, a')]
            .filter(e => e.offsetWidth || e.offsetHeight).map(e => (e.innerText || e.value || '').trim()).filter(t => t && t.length <= 16)""", default=[])

    def _errors(self, fr):
        """校验不过的控件（id + 表单上的 label）。MiniUI 校验失败只标红不弹框，排查静默失败时靠它。"""
        return miniui.try_eval(fr, r"""() => [...document.querySelectorAll('.mini-error, .mini-invalid')].map(e => {
            const id = e.getAttribute('data-tooltip') || e.title || e.id || '';
            const box = e.closest ? e.closest('[role="control"]') : null;
            const label = box ? (box.getAttribute('label') || '') : '';
            return id + (label ? '(' + label + ')' : '');
        }).filter(s => s && s !== '(').slice(0, 20)""", default=[])

    def _validate(self, fr, what):
        ok = miniui.eval_js(fr, "() => { try { return String(epoint.validate()); } catch (e) { return 'ERR:' + e.message; } }")
        if ok != "true":
            raise KjxyError(f"{what}表单校验未通过（validate={ok}）：{self._errors(fr)}")

    def _fire(self, fr, text):
        """工作流按钮是 miniUI 控件：优先用控件自己的 fire('click')（本地与 test 都验证过）。"""
        how = miniui.eval_js(fr, r"""(text) => {
            const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
            const el = [...document.querySelectorAll('.mini-button')].find(e => (e.innerText || '').trim() === text && vis(e));
            if (!el) return '';
            const w = (typeof mini !== 'undefined') ? mini.get(el) : null;
            if (w && w.fire) { w.fire('click'); return 'fire'; }
            el.click(); return 'click';
        }""", text)
        if not how:
            raise KjxyError(f"页面里找不到按钮「{text}」；可见按钮：{self._buttons(fr)}")
        return how

    def _wait_frame(self, url_key=None, has=None, timeout=60, ready_js=None):
        """等一个窗口 / iframe 出现：地址关键字 + 可选的控件（has）和就绪条件（ready_js）。
        循环里必须用 page.wait_for_timeout（见文件头说明 1），否则新开的弹窗永远等不到。"""
        end = time.time() + timeout
        check = (f"() => {{ try {{ return typeof mini !== 'undefined' && !!({has}); }} catch (e) {{ return false; }}}}""" if has else None)
        seen = False          # 窗口出现过但就绪条件一直不满足时，报错要能区分这两种情况
        while time.time() < end:
            for fr in list(self.page.frames):
                try:
                    if fr.is_detached() or (url_key and url_key not in (fr.url or "")):
                        continue
                    if check and not miniui.try_eval(fr, check, timeout=1500):
                        continue
                    seen = True
                    if ready_js and not miniui.try_eval(fr, ready_js, timeout=1500):
                        continue
                    return fr
                except Exception:  # noqa: BLE001  frame 在跳转中
                    continue
            self._sleep(0.2)
        if seen:
            raise KjxyError(f"地址含「{url_key}」的窗口出现了，但 {timeout} 秒内就绪条件没满足（{ready_js}）；请求：{self._requests()[-12:]}")
        raise KjxyError(f"{timeout} 秒内没有出现地址含「{url_key}」的窗口（控件 {has}）；现有窗口：{[f.url[-70:] for f in self.page.frames]}")

    def _sleep(self, seconds):
        """页面侧的等待：用 wait_for_timeout 而不是 time.sleep，让浏览器事件（新弹窗、请求结果）正常送达。"""
        self.page.wait_for_timeout(int(seconds * 1000))

    def _requests(self):
        """本页面发过的后台请求 [(时间, 路径)]，一直累积；用来确认某个保存/提交请求是不是真的发出了。"""
        log = getattr(self.page, "_kjxy_requests", None)
        if log is None:
            log = self.page._kjxy_requests = []      # noqa: SLF001  挂在 page 上，整个流程只注册一次监听
            self.page.on("request", lambda r: log.append((time.strftime("%H:%M:%S"), re.sub(r"^https?://[^/]+/rest/", "", r.url).split("?")[0]))
                         if "/rest/" in r.url else None)
        return log

    def _wait_saved(self, req_key, frame_key, timeout=15):
        """点保存后等它真的完成：保存请求发出（req_key 是请求路径的片段）、弹窗关闭（frame_key 是弹窗地址片段），
        期间冒出的提示框顺手处理掉。返回 (是否完成, 处理过的提示文字)；有拒绝类提示直接抛错，提示原文在消息里。"""
        page, log = self.page, self._requests()
        n0, msgs, end = len(log), [], time.time() + timeout
        while time.time() < end:
            msgs += miniui.settle(page, wait=1.0, quiet=0.5, accept_reject=True)
            gone = not any(frame_key in (f.url or "") for f in page.frames)
            if gone or any("成功" in m for m in msgs):
                self._sleep(0.8)        # 让主页面的刷新（表格、合计金额）跑完再返回
                return True, msgs
            self._sleep(0.3)
        return False, msgs


    # ------------------------------------------------------------------ 通用：工作流办理

    def _press_workflow_button(self, wf, text):
        """点工作流的提交 / 确认按钮，然后等办理窗口（办理窗口自身不再发保存请求，就绪条件只看「确认提交」渲染出来）。"""
        self._fire(wf, text)
        return self._wait_frame("commonoperationhandle", timeout=60, ready_js=HANDLE_READY)

    def _find_confirm_button(self, wf):
        """工作流页上往前走的那个操作按钮（如「确认分包」）；没有返回 ''（多半是当前账号不是处理人）。
        同一节点常有「确认分包」「退回修改」两个按钮：取「确认 / 通过 / 同意 / 提交」类，退回类不要；分不清（多个同类）时返回 ''。"""
        btns = miniui.try_eval(wf, r"""() => {
            const vis = e => !!(e && (e.offsetWidth || e.offsetHeight));
            return [...document.querySelectorAll('#handlecontrols_btnlst .mini-button')].filter(vis)
                .map(e => (e.innerText || '').trim()).filter(t => t && t !== '修改保存' && !/退回|驳回/.test(t));
        }""", default=[]) or []
        fwd = [b for b in btns if re.search(r"确认|通过|同意|提交", b)]
        if len(fwd) == 1:
            return fwd[0]
        return btns[0] if len(btns) == 1 else ""

    def _sign_and_submit(self, what, opinion=OPINION):
        """办理窗口：填意见 → 确认提交 → 处理随后冒出的提示框。"""
        self._fill_and_submit(self._wait_frame("commonoperationhandle", timeout=60, ready_js=HANDLE_READY), what, opinion)

    # 办理窗口里的意见框：各工作流页面用的控件不一样，逐个试，最后兜底所有 textarea
    _OPINION_JS = r"""(text) => {
        const put = el => { if (!el) return; el.value = text; el.innerText = text;
            el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); };
        for (const id of ['commonopinionlist$value', 'smscontent$text', 'opinion-text']) put(document.getElementById(id));
        for (const ta of document.querySelectorAll('textarea')) put(ta);
    }"""

    def _put_opinion(self, handle, what, opinion):
        """在办理窗口里填意见，返回填好的窗口；窗口已经关了返回 None。
        窗口有时在刚打开时被重建一次（它的首个 page_load 被中止），填意见撞上重建会报 Frame was detached：重新找到再填。"""
        try:
            miniui.eval_js(handle, self._OPINION_JS, opinion)
            return handle
        except Exception as e:  # noqa: BLE001
            if "detached" not in str(e).lower():
                raise
        try:
            handle = self._wait_frame("commonoperationhandle", timeout=5, ready_js=HANDLE_READY)
        except KjxyError:
            self.note(None, f"{what}：填意见时办理窗口已关闭、没有再出现，按已提交处理（结果以回读为准）")
            return None
        miniui.eval_js(handle, self._OPINION_JS, opinion)
        self.note(None, f"{what}：办理窗口刚打开时重建了一次，重新找到后已填意见")
        return handle

    def _fill_and_submit(self, handle, what, opinion):
        """在已经打开的办理窗口里：填意见 → 确认提交 → 处理随后冒出的提示框。
        窗口中途没了不算失败，成没成由调用方的列表回读判定（2026-12-03 实测 test）：点「确认提交」后窗口是
        同步关闭的，取点击结果时报 Frame was detached，而提交已经发出（提交采购人分包、征集文件送下一步都是这样，
        回读列表状态已是待审核）。"""
        page = self.page
        handle = self._put_opinion(handle, what, opinion)
        if handle is not None and not self._fire_id(handle, "btnsubmit"):
            raise KjxyError(f"{what}：办理窗口里找不到「确认提交」(#btnsubmit)；可见按钮：{self._buttons(handle)}")
        msgs = miniui.settle(page, wait=10, accept_reject=True)
        rejected = [m for m in msgs if m.startswith("[拒绝]")]
        if rejected:
            raise KjxyError(f"{what}：确认提交后被页面拒绝：{rejected}（全部提示：{msgs}）")
        self.note(None, f"{what}：已填意见并确认提交，提示：{msgs}")

    def _click_js(self, fr, js, arg=None, what="点击"):
        """执行一段「点按钮」的 JS 并返回它的结果。按钮点下去，所在窗口常常是同步关闭的（办理窗口的「确认提交」、
        选房间弹窗的「确认选择」），取结果时报 Frame was detached，但点击已经发出：这时按已点击处理，结果由调用方回读。"""
        try:
            return miniui.eval_js(fr, js, arg)
        except Exception as e:  # noqa: BLE001
            if "detached" not in str(e).lower():
                raise
            self.note(None, f"{what}：点下去后窗口随即关闭，按已点击处理（结果以回读为准）")
            return True

    def _fire_id(self, fr, element_id):
        """按控件 id 触发 miniUI 按钮（办理窗口的「确认提交」是工作流按钮，DOM click 不一定触发）。"""
        return bool(self._click_js(fr, """(id) => {
            const el = document.getElementById(id); if (!el) return false;
            const w = (typeof mini !== 'undefined') ? mini.get(el) : null;
            if (w && w.fire) { w.fire('click'); return true; }
            el.click(); return true;
        }""", element_id, f"#{element_id}"))

    def _open_flow_chart(self, pvi):
        """流程监控列表 → 这条流程那一行「流程监控」列的放大镜 → 流程图（GoJS）frame，之后从 myDiagram.model 读节点。"""
        page = self.page
        miniui.goto(page, self.base + LIST_MONITOR)
        fr = self._wait_frame(has="mini.get('datagrid')", timeout=60)
        # 流程监控有一万多条，先按 pviguid 过滤
        miniui.eval_js(fr, r"""(pvi) => { const c = mini.get('pviguid'); if (c) { c.setValue(pvi); epoint.refresh(); } return !!c; }""", pvi)
        idx, end, first = None, time.time() + 60, []
        while time.time() < end and idx is None:
            idx = miniui.try_eval(fr, "(pvi) => (mini.get('datagrid').getData() || []).findIndex(r => String(r.processVersionInstanceGuid) === pvi)", pvi, timeout=3000, default=None)
            first = miniui.grid_rows(fr, {}, "datagrid", ["pviName", "processVersionInstanceGuid"])[:1]
            if idx is None or idx < 0:
                idx = None
                self._sleep(1)
        if idx is None:
            raise KjxyError(f"流程监控里 60 秒没找到流程 {pvi}；当前第一行：{first}")
        # 放大镜绑定的是 onmouseup，必须真实点击：DOM 的 el.click() 不会触发它
        icon = fr.locator(".mini-grid-row").nth(idx).locator(".mini-grid-cell").last.locator("i.action-icon")
        try:
            icon.click(timeout=8000)
        except Exception:  # noqa: BLE001  被遮挡时退回直接派发事件
            icon.dispatch_event("mouseup")
        return self._wait_frame("simplebrower", has="typeof myDiagram !== 'undefined' && !!(myDiagram.model && (myDiagram.model.nodeDataArray || []).length)", timeout=60)

    def _flow_nodes(self, pvi):
        """流程图节点 [{name, status, detail}]；status 2=当前待办、3=已完成、1=未开始。
        注意并行流程里没激活的分支也可能显示 2，真正的待办要结合业务页面上有没有办理按钮来判断。"""
        chart = self._open_flow_chart(pvi)
        return miniui.eval_js(chart, r"""() => myDiagram.model.nodeDataArray.filter(n => n.name !== '浏览')
            .map(n => ({name: n.name, status: String(n.status), detail: n.detail}))""") or []

    def _activity_detail_url(self, pvi, node_name):
        """「活动办理详情」页的地址：流程图里该节点的 detail。
        这个页面要的是活动实例 guid；业务页「处理历史」里的 activityguid 是流程定义的节点 guid（每条流程都一样），
        拿它当 activityInstanceGuid 去打开，后台查不到实例直接 500（2026-12-03 踩过）。"""
        chart = self._open_flow_chart(pvi)
        detail = miniui.eval_js(chart, r"""(name) => { const n = myDiagram.model.nodeDataArray.find(x => x.name === name); return n ? n.detail : null; }""", node_name)
        if not detail:
            raise KjxyError(f"流程图里没有「{node_name}」节点；节点：{miniui.eval_js(chart, '() => myDiagram.model.nodeDataArray.map(n => n.name)')}")
        data = detail if isinstance(detail, dict) else json.loads(detail)     # 流程图不同时刻给的是对象或 JSON 字符串
        return urljoin(chart.url, data["url"])                                 # detail 里是相对流程图页面的地址

    def _handlers(self, fr):
        """活动办理详情页处理人表格里「处理人员」列（username）。别拿整行文本判断：行里还有「提交人员」(sendusername)。"""
        return miniui.try_eval(fr, "() => (mini.get('aci_datagrid').getData() || []).map(r => String(r.username || ''))", default=[]) or []

    def _add_handler(self, detail_url, node_name):
        """当前账号不是节点处理人时：在「活动办理详情」页点「新增处理人」→ 选 admin，再回读处理人表格确认加上了。只改流程的处理人。"""
        page = self.page
        admin = self.data["负责人"][1]
        miniui.goto(page, detail_url)
        fr = self._wait_frame("activityinstanceinfomanage", has="document.getElementById('add')", timeout=60, ready_js=XHR_QUIET)
        err = miniui.try_eval(fr, r"""() => [...document.querySelectorAll('.mini-messagebox')].filter(e => e.offsetWidth || e.offsetHeight)
            .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim()).join(' | ')""", default="")
        if err:
            raise KjxyError(f"活动办理详情页报错：{err}；地址 …{detail_url[-160:]}")
        if admin in self._handlers(fr):
            self.note(None, f"「{node_name}」节点处理人里已有 {admin}：{self._handlers(fr)}")
            return
        if not miniui.eval_js(fr, "() => { const e = document.getElementById('add'); if (!e || !e.offsetWidth) return false; e.click(); return true; }"):
            raise KjxyError(f"活动办理详情页没有可点的「新增处理人」：{self._handlers(fr)}")
        su = self._wait_frame("selectuser", has="mini.get('tabstreeselect')", timeout=60)
        end = time.time() + 60
        while time.time() < end:
            got = miniui.try_eval(su, r"""([guid, name]) => {
                const t = mini.get('tabstreeselect'); if (!t) return 'NO_CTRL';
                const find = arr => { for (const x of (arr || [])) { if ((x.id || x.objectid) === guid) return x; if (x.children) { const r = find(x.children); if (r) return r; } } return null; };
                const node = find(t.getData()); if (!node) return 'NO_NODE';
                t.setSelectedNodes([node]); t.setValue(guid); t.setText(node.text || name);
                return String(t.getValue());
            }""", [ADMIN_GUID, admin], timeout=3000)
            if got == ADMIN_GUID:
                break
            self._sleep(1)
        else:
            raise KjxyError(f"选择处理人弹窗里没选中 {admin}：{got}")
        # 选人弹窗的「确定」用控件自己的 fire('click')（test 上验证过的做法）
        if not miniui.eval_js(su, "() => { const e = document.getElementById('addClose'); if (!e) return false; const w = mini.get(e); if (w && w.fire) w.fire('click'); else e.click(); return true; }"):
            raise KjxyError("选择处理人弹窗里找不到「确定」(#addClose)")
        end = time.time() + 40
        while time.time() < end:
            msgs = miniui.settle(page, wait=1.0, quiet=0.5, accept_reject=True)
            bad = [m for m in msgs if m.startswith("[拒绝]")]
            if bad:
                raise KjxyError(f"新增处理人被页面拒绝：{bad}；请求：{[r for r in self._requests() if 'processoa9manage' in r[1]][-6:]}")
            rows = self._handlers(fr)
            if admin in rows:
                self.note(None, f"已把 {admin} 加为「{node_name}」节点处理人：{rows}")
                return
            self._sleep(0.5)
        raise KjxyError(f"点「确定」后 40 秒内处理人表格里没有出现 {admin}：{self._handlers(fr)}；"
                        f"请求：{[r for r in self._requests() if 'processoa9manage' in r[1]][-8:]}")

    # ------------------------------------------------------------------ 通用：回读

    def _wait_row(self, what, path, match, fields, until=None, timeout=60, search=None):
        """列表页回读（测试环境没有数据库）；超时转成带上下文的造数错误，提示里带上看到的行。
        search：{控件id: 值}，列表分页时必须给，先填搜索条件再查。"""
        try:
            return miniui.wait_row(self.page, self.base + path, match, fields=fields, until=until, timeout=timeout, search=search)
        except TimeoutError as e:
            raise KjxyError(f"{what}：{timeout} 秒内没回读到预期结果。{str(e)[:700]}") from None

    def _project_row(self, ctx):
        return miniui.wait_row(self.page, self.base + LIST_PROJECT, {"rowguid": ctx.project_guid}, timeout=60,
                               fields=["rowguid", "row_id", "projectno", "projectname", "auditstatus", "auditstatus_code", "pvi_guid", "btnEdit"]) or {}

    # ------------------------------------------------------------------ 计划受理的页面细节

    def _pick_owner(self, df):
        """采购人必须在弹窗里选：点按钮 → 挑选窗首行末格的图标；选中后联系人下拉才会异步加载。"""
        page = self.page
        for attempt in range(6):
            try:
                df.locator("#yezhudanweiguid .mini-buttonedit-button").first.click(force=True, timeout=8000)
            except Exception:  # noqa: BLE001  偶发不弹窗，重试
                pass
            end = time.time() + 12
            pk = None
            while time.time() < end and not pk:
                pk = next((f for f in page.frames if "caigoudanwei_dialog_list" in (f.url or "")), None)
                if not pk:
                    self._sleep(1)
            if pk is None:
                continue
            try:
                pk.locator(".mini-grid-row").first.locator(".mini-grid-cell").last.locator("i").first.click(force=True, timeout=8000)
            except Exception:  # noqa: BLE001
                continue
            # 联系人下拉按业主单位异步加载，不等它直接填会拿到空数据
            end = time.time() + 25
            while time.time() < end:
                n = miniui.try_eval(df, "() => { const c = mini.get('lianxiuserguid'); return c ? (c.getData() || []).length : -1; }", timeout=3000)
                if n and n > 0:
                    return
                self._sleep(0.8)
        raise KjxyError("采购人弹窗 6 次都没选中（联系人下拉一直没有数据）")

    def _open_edit(self, btn_edit, buttons, what):
        """用列表行编辑按钮里的地址做顶层导航（不要只换业务页 iframe：附件绑定和校验依赖顶层页面脚本），
        等工具栏和表单数据都就绪、必填校验通过。工具栏先于数据渲染，不能一看到按钮就操作。"""
        url = self._url_of(btn_edit)
        miniui.goto(self.page, self.base + "/" + url.lstrip("/"))
        end = time.time() + 75
        while time.time() < end:
            fr = self._edit_frame(buttons, quiet=True)
            if fr and miniui.try_eval(fr, "() => { try { return !!String(mini.get('shouliname').getValue()) && String(epoint.validate()) === 'true'; } catch (e) { return false; } }", timeout=3000):
                return fr
            self._sleep(1)
        fr = self._edit_frame(buttons, quiet=True)
        detail = (f"页面校验未通过：{self._errors(fr)}" if fr else f"工具栏「{'/'.join(buttons)}」没出现；可见按钮：{self._buttons(self.page)}")
        raise KjxyError(f"{what} 75 秒内没就绪。地址：{self.page.url[-110:]}；{detail}")

    @staticmethod
    def _url_of(btn_json):
        try:
            data = json.loads(btn_json) if isinstance(btn_json, str) else (btn_json or {})
        except ValueError:
            data = {}
        for value in data.values():
            if isinstance(value, dict) and value.get("Url"):
                return value["Url"]
        raise KjxyError(f"列表行的编辑按钮里没有 Url：{btn_json!r}")

    def _edit_frame(self, buttons, quiet=False):
        for fr in list(self.page.frames):
            try:
                if fr.is_detached():
                    continue
                ok = miniui.try_eval(fr, "(ids) => { if (typeof mini === 'undefined') return false; const t = [...document.querySelectorAll('.mini-button')].filter(e => e.offsetWidth || e.offsetHeight).map(e => (e.innerText || '').trim()); return ids.every(x => t.includes(x)); }", list(buttons), timeout=2000)
                if ok:
                    return fr
            except Exception:  # noqa: BLE001
                continue
        if quiet:
            return None
        raise KjxyError(f"找不到带工具栏「{'/'.join(buttons)}」的编辑页")

    def _upload_plan_attachments(self):
        """两个必传电子件（采购需求 ZFCGJH001、计划采购附件 Z185），上传控件按这个顺序出现。
        上传后由调用方重新加载编辑页：附件组件把已上传文件读进页面状态后，epoint.validate() 才会通过；
        不重新加载就点「新增品目」，校验不过时点了完全没有反应。"""
        from common import samples
        names = [str(samples.file(sid)).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
                 for sid in ("doc_plan_demand", "doc_plan_attachment")]
        ef = self._edit_frame(("修改保存", "提交信息"))
        text = miniui.try_eval(ef, "() => document.body.innerText || ''", timeout=3000) or ""
        if all(n in text for n in names):      # 中断后接着做：上一次传的已经挂在这条计划下，不重复传
            self.note(None, f"附件已存在，不重复上传：{names}")
            return
        inputs = ef.locator("input.webuploader-element-invisible")
        if inputs.count() < 2:
            raise KjxyError(f"计划编辑页只有 {inputs.count()} 个上传控件，少于要传的 2 个附件")
        for idx, sid in enumerate(("doc_plan_demand", "doc_plan_attachment")):
            inputs.nth(idx).set_input_files(str(samples.file(sid)), timeout=90000)
            self._sleep(2.5)
        end = time.time() + 60
        while time.time() < end:
            text = miniui.try_eval(ef, "() => document.body.innerText || ''", timeout=3000) or ""
            if all(n in text for n in names):
                break
            self._sleep(2)
        else:
            forms = miniui.dump_form(ef)
            raise KjxyError(f"附件上传后页面没出现文件名 {names}；可见弹窗：{forms[0].get('boxes') if forms else []}")
        self.note(None, f"附件已上传：{names}")

    def _budget(self, ef):
        return str(miniui.try_eval(ef, "() => { const c = mini.get('yusuanprice'); return c ? c.getValue() : ''; }", default=""))

    def _items(self):
        """计划编辑页里已保存的品目（按唯一的控件 shouliname 找编辑页，避免误读分包弹窗里的同名表格）。"""
        for fr in list(self.page.frames):
            try:
                if fr.is_detached():
                    continue
                if not miniui.try_eval(fr, "() => typeof mini !== 'undefined' && !!mini.get('shouliname')", timeout=1500):
                    continue
                return miniui.try_eval(fr, "() => { const g = mini.get('defaultModel'); return g ? (g.getData() || []).map(r => ({biaodiname: r.biaodiname, yusuanprice: r.yusuanprice})) : []; }", timeout=2500, default=[]) or []
            except Exception:  # noqa: BLE001
                continue
        return []

    def _item_count(self):
        return len(self._items())

    def _close_item_dialog(self):
        """关掉残留的新增品目弹窗，避免下一次「新增」复用旧表单变成更新同一条记录。"""
        self.page.evaluate("""() => {
            for (const w of document.querySelectorAll('.mini-window')) {
                const src = w.querySelector('iframe') ? (w.querySelector('iframe').src || '') : '';
                if (!/caigouitem_workflow/i.test(src)) continue;
                const mw = (typeof mini !== 'undefined') ? mini.get(w.id) : null;
                if (mw && mw.hide) mw.hide(); else w.style.display = 'none';
            }
        }""")
        self._sleep(0.8)

    def _add_plan_item(self, idx, item, reload_first=True):
        page = self.page
        if reload_first:      # 上一条品目保存后页面上的品目表格可能没刷新，重新加载再看
            self._open_edit_from_current()
        ef = self._edit_frame(("修改保存", "提交信息"))
        self._close_item_dialog()
        self._validate(ef, f"第 {idx} 个品目前")
        if not miniui.eval_js(ef, "() => { const el = document.getElementById('btnAddRecord'); if (!el) return false; el.click(); return true; }"):
            raise KjxyError("计划编辑页找不到「新增品目」(#btnAddRecord)")
        dlg = self._wait_frame("caigouitem_workflow", has="mini.get('biaodiname')", timeout=60, ready_js=XHR_QUIET)
        res = miniui.eval_js(dlg, r"""(d) => {
            const m = mini, out = {};
            const set = (id, v, text) => { const c = m.get(id); if (!c) { out[id] = 'NO_CTRL'; return; } c.setValue(v); if (text && c.setText) c.setText(text); out[id] = String(c.getValue()); };
            set('mulucode', d.mulucode, d.muluname);
            set('muluname', d.muluname);
            set('biaodiname', d.biaodiname);
            set('iscore', '0', '否');
            set('singprice', d.singprice);
            set('caigousl', d.caigousl);
            // 页面的 calc() 绑在 onblur 上，直接 setValue 不会触发；手工算好金额，否则计划总预算是 0
            set('yusuanprice', (Number(d.singprice) * Number(d.caigousl)).toFixed(2));
            set('units', d.units);
            return out;
        }""", item)
        missing = [k for k, v in res.items() if v in ("", "NO_CTRL")]
        if missing:
            raise KjxyError(f"品目表单以下控件没填上：{missing}（返回 {res}）")
        self._validate(dlg, f"第 {idx} 个品目")
        # 点「修改保存」后确认它真的存了（见文件头说明 3）；没生效就等一会儿再点，最多三次
        saved = False
        for n in range(3):
            if not miniui.click(dlg, "修改保存"):
                raise KjxyError(f"新增采购品目弹窗里找不到「修改保存」；可见按钮：{self._buttons(dlg)}")
            saved, msgs = self._wait_saved("caigouitemworkflowaction/btnSave_Click", "caigouitem_workflow")
            if saved:
                break
            self.note(None, f"第 {idx} 个品目第 {n + 1} 次点「修改保存」没生效：校验错误 {self._errors(dlg)}，提示 {msgs}，"
                            f"请求 {[r for r in self._requests() if 'caigouitem' in r[1]][-6:]}")
            self._sleep(2)
        if not saved:
            raise KjxyError(f"第 {idx} 个品目点「修改保存」三次都没存上：提示 {msgs}，请求 {[r for r in self._requests() if 'caigouitem' in r[1]][-8:]}")
        self._close_item_dialog()
        # 重新打开编辑页核对行数：加完就在当前页看，会看到没刷新的旧数据
        self._open_edit_from_current()
        self.note(None, f"品目 {item['biaodiname']} 已加，当前 {self._item_count()} 条")

    def _open_edit_from_current(self):
        """重新加载当前的计划编辑页（顶层导航），等工具栏和数据都就绪。"""
        ef = self._edit_frame(("修改保存", "提交信息"), quiet=True)
        if ef is None:
            raise KjxyError("当前不在计划编辑页，没法重新加载")
        self.page.reload(wait_until="domcontentloaded")
        end = time.time() + 60
        while time.time() < end:
            fr = self._edit_frame(("修改保存", "提交信息"), quiet=True)
            if fr and miniui.try_eval(fr, "() => { try { return !!String(mini.get('shouliname').getValue()) && String(epoint.validate()) === 'true'; } catch (e) { return false; } }", timeout=3000):
                return fr
            self._sleep(1)
        raise KjxyError("计划编辑页重新加载后 60 秒内没通过必填校验")

    # ------------------------------------------------------------------ 组建分包

    def _add_section(self, ctx):
        page = self.page
        budget = sum(float(it["singprice"]) * float(it["caigousl"]) for it in self.data["品目"])
        miniui.goto(page, self.base + f"/zfcg/jhprojectreg/jhproject_detail?RowGuid={ctx.project_guid}")
        detail = self._wait_frame(has="mini.get('projectname')", timeout=60)
        # 直接点「组建分包」时 window.rowguid 还没值，弹窗地址会带 ProjectGuid=undefined（服务端 500）
        end = time.time() + 60
        while time.time() < end and not miniui.try_eval(detail, "() => !!window.rowguid", timeout=2000):
            self._sleep(1)
        miniui.eval_js(detail, "() => { const e = document.getElementById('btnAddRecord'); if (!e) return false; e.click(); return true; }")
        dlg = self._wait_frame("jhbiaoduan_workflow", has="mini.get('biaoduanname')", timeout=60, ready_js=XHR_QUIET)
        end = time.time() + 60
        while time.time() < end:
            ready = miniui.try_eval(dlg, "() => { const b = mini.get('baojiafangshi'); return !!(mini.get('biaoduanname') && b && (b.getData() || []).length); }", timeout=2500)
            if ready:
                break
            self._sleep(1)
        else:
            raise KjxyError("分包弹窗 60 秒内没加载出下拉数据")
        res = miniui.eval_js(dlg, r"""(budget) => {
            const m = mini, out = {};
            const set = (id, v, text) => { const c = m.get(id); if (!c) { out[id] = 'NO_CTRL'; return; } c.setValue(v); if (text !== undefined && c.setText) c.setText(text); out[id] = String(c.getValue()); };
            const pick = (id, fallback) => {
                const c = m.get(id); if (!c) { out[id] = 'NO_CTRL'; return; }
                const d = c.getData() || []; let v = fallback;
                if (d.length) { const x = d[0]; v = x.id !== undefined ? x.id : (x.value !== undefined ? x.value : x.code); }
                if (v === undefined || v === null) { out[id] = 'NO_DATA'; return; }
                c.setValue(v); out[id] = String(c.getValue());
            };
            const name = m.get('biaoduanname');
            if (name && !String(name.getValue())) set('biaoduanname', 'AUTO_采购包1');
            set('caigoulxuser', '系统管理员');
            set('caigoulxtel', '020-88888888');
            set('caigounum', 1);
            set('yusuantotalprice', budget);
            set('highprice', budget);
            pick('xiangmulbcode', 'A'); pick('caigoudwguid'); pick('zhifufangshi', '2'); pick('isusewebztbModal', '1');
            set('baojiafangshi', '1');
            for (const id of ['isallowhtfb', 'isallowjk', 'gonggaoattribute', 'istigongyangpin', 'isyanshi', 'isjiangjie', 'isforsmallenterprise']) {
                const c = m.get(id);
                if (!c) { out[id] = 'NO_CTRL'; continue; }
                const d = c.getData() || []; const x = d.find(o => String(o.id === undefined ? o.value : o.id) === '0') || d[0];
                c.setValue(x ? (x.id !== undefined ? x.id : x.value) : '0'); if (c.setText && x) c.setText(x.text || '');
                out[id] = String(c.getValue());
            }
            // 关联计划条目是多选表格：全选后 getSelected() 可能为空，必须逐行 select
            const g = m.get('defaultModel'); const rows = g ? (g.getData() || []) : [];
            if (g) rows.forEach(r => g.select(r));
            out._items = rows.length; out._selected = g ? (g.getSelecteds ? (g.getSelecteds() || []).length : ((g.getSelected() || []).length || (g.getSelected() ? 1 : 0))) : -1;
            return out;
        }""", budget)
        bad = [k for k, v in res.items() if v in ("NO_CTRL", "NO_DATA")]
        if bad or res.get("_items", 0) < 1:
            raise KjxyError(f"分包表单没填好：{res}")
        self._validate(dlg, "分包")
        if not miniui.eval_js(dlg, "() => { const e = document.getElementById('btnAdd'); if (!e) return false; e.click(); return true; }"):
            raise KjxyError("分包弹窗找不到「保存分包」(#btnAdd)")
        miniui.settle(page, wait=8, accept_reject=True)
        # 从详情页回读分包行
        miniui.goto(page, self.base + f"/zfcg/jhprojectreg/jhproject_detail?RowGuid={ctx.project_guid}")
        detail = self._wait_frame(has="mini.get('datagridbd')", timeout=60)
        end = time.time() + 45
        while time.time() < end:
            rows = miniui.grid_rows(detail, {}, "datagridbd", ["rowguid", "biaoduanno", "biaoduanname", "touzigusuan", "yusuantotalprice"]) or []
            if rows:
                self.note(ctx, f"分包已组建：{rows[0].get('biaoduanname')} 预算 {rows[0].get('touzigusuan') or rows[0].get('yusuantotalprice')}")
                return rows[0]["rowguid"]
            self._sleep(1.5)
        raise KjxyError("保存分包后 45 秒内立项详情页没有分包行（保存可能被校验拦下）")
