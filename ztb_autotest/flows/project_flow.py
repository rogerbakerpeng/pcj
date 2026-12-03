"""业务流程层：造出某个阶段的标段，供后续用例做前置（规则见 AGENTS.md「长流程的前置数据」）。

    ctx = ProjectFlow(login_as, db, env).reach("已定标", sample_files=...)

每一步也可以单独调用：测「澄清」就停在公告发布，测 ①② 就造到开标完成，测标后就造到定标。
每一步按情况选做法：本系统无外部依赖的走业务接口；外部系统的结果由脚本扮演对方回写；
走不通的（CA 解密、等时间）只对这一步写库快进，并在 flows/造数能力.md 登记绕过了什么。
被测环节本身不在这里造，必须走真实业务。新阶段接在 STAGES 末尾补。

造数脚本的写法（页面造数，本地和测试环境共用一份；规则见 AGENTS.md「造数沉淀成脚本」）：

    class FrameprotocolFlow:
        STAGES = [("计划已审核", "plan_audited"), ("立项已提交", "project_submitted"), ...]
        DEFAULTS = {"预算": 3000, "品目数": 2, "采购人": "xxx"}     # 一份能跑通的表单数据；make_data.py --set 只改几项

        def plan_audited(self, ctx=None):
            ctx = ctx or Ctx()
            if ctx.plan_guid:                                       # 已做过（--resume）就跳过
                return ctx
            page = self.page_as("agent")
            miniui.goto(page, base + LIST_URL)
            fr = miniui.find_frame(page, has="mini.get('datagrid')")
            miniui.click_and_settle(page, fr, "新增")
            form = miniui.find_frame(page, url="jihuashouli_add")
            miniui.fill_form(form, {"shouliname": name, "yusuanprice": self.data["预算"], "caigoufs": ("4", "框架协议")})
            miniui.click_and_settle(page, form, "保存")          # 确认框、成功提示自动点掉，报错会抛 PageRejected
            ctx.plan_guid = self.confirm_row(LIST_URL, {"shouliname": name}, "cg_caigoujh", "shouliname")["rowguid"]
            self.on_step("计划已审核", ctx)
            return ctx

        def confirm_row(self, list_url, match, table, key):
            # 每一步的结果确认：有数据库（本地）查库；没有数据库（测试环境）从列表页回读
            if self.db is not None:
                return self.db.query_one(f"SELECT * FROM {table} WHERE {key} = :v", v=match[key])
            return miniui.wait_row(self.page_as("agent"), base + list_url, match)
"""
import time
from dataclasses import dataclass, field

from api.plan_api import PlanApi
from api.notice_api import NoticeApi
from api.bid_api import BidApi
from api.open_bid_api import OpenBidApi


@dataclass
class SectionContext:
    plan_id: str = ""
    notice_id: str = ""
    section_id: str = ""
    section_code: str = ""
    bidders: list = field(default_factory=list)


# 流程阶段，按顺序；reach() 依次执行到目标阶段。新阶段加在末尾，并在 flows/造数能力.md 登记
STAGES = [
    ("已审核的招标计划", "create_audited_plan"),
    ("已发布公告", "publish_notice"),
    ("已提交投标文件", "submit_bids"),
    ("已开标", "finish_open_bid"),
    ("已出评标结果", "receive_eval_result"),
    ("已定标", "confirm_winner"),
]


class ProjectFlow:
    def __init__(self, login_as, db, env, page_as=None):
        """page_as(role) -> 已登录页面，页面造数用它；不要在流程里自己启动 Playwright。
        db 在测试环境为 None（测试环境不配数据库）：需要写库快进的步骤先调用 self.need_db("<步骤>")。"""
        self.page_as = page_as
        self.login_as = login_as
        self.db = db
        self.env = env
        self.prefix = env.get("data_prefix", "AUTO_")
        self.data = {}                                   # 表单数据（tools/make_data.py 用 DEFAULTS + --set 填）
        self.on_step = lambda step, ctx: None            # 每走完一步存进度（make_data.py 会替换）

    def _name(self, label):
        return f"{self.prefix}{label}_{int(time.time() * 1000)}"

    def create_audited_plan(self, ctx=None):
        ctx = ctx or SectionContext()
        agent = PlanApi(self.login_as("agent"))
        res = agent.add({"planNo": self._name("PLAN"), "unit": self._name("单位")})  # TODO 字段
        ctx.plan_id = res["data"]["id"]
        PlanApi(self.login_as("supervisor")).audit(ctx.plan_id)
        return ctx

    def publish_notice(self, ctx=None):
        ctx = self.create_audited_plan(ctx)
        res = NoticeApi(self.login_as("agent")).create_from_plan(ctx.plan_id, {"title": self._name("公告")})
        ctx.notice_id = res["data"]["id"]
        ctx.section_id = res["data"]["sectionId"]
        ctx.section_code = res["data"]["sectionCode"]
        NoticeApi(self.login_as("agent")).publish(ctx.notice_id)
        return ctx

    def submit_bids(self, sample_files, ctx=None):
        """sample_files: {"bidder_1": 文件路径, ...}，路径用 samples.file("bid_normal_01") 取得"""
        ctx = self.publish_notice(ctx)
        for role, path in sample_files.items():
            BidApi(self.login_as(role)).upload_bid_file(ctx.section_id, path)
            ctx.bidders.append(role)
        return ctx

    def finish_open_bid(self, sample_files, ctx=None):
        """造到“开标完成”，这是 ① 评标取数的前置状态。"""
        ctx = self.submit_bids(sample_files, ctx)
        self.move_to_open_time(ctx.section_id)
        api = OpenBidApi(self.login_as("agent"))
        api.start_open(ctx.section_id)
        for role in ctx.bidders:
            api.decrypt(ctx.section_id, role)   # TODO 投标人ID；本地没有 CA 时改为写库快进解密，依据源码里解密方法写的表，并登记绕过了什么
        api.finish_open(ctx.section_id)
        return ctx

    def move_to_open_time(self, section_id):
        """不真等开标时间：改库把投标截止/开标时间提前。TODO 表名字段名
        测试环境没有数据库：开标时间要在发布公告时就设成很近的时间（页面上填），或用专用数据。"""
        self.need_db("开标时间快进").execute(
            "UPDATE TODO_section SET open_time = NOW(), bid_end_time = NOW() WHERE id = :id",
            id=section_id,
        )

    # ---------------- 直达某个阶段 ----------------

    def reach(self, stage, sample_files=None):
        """从头造到 stage（STAGES 中的名称）。各步骤自己会先造好它的前一步。"""
        names = [n for n, _ in STAGES]
        if stage not in names:
            raise ValueError(f"未知阶段「{stage}」，已有：{names}。新阶段请加到 STAGES 末尾")
        method = getattr(self, dict(STAGES)[stage])
        needs_files = names.index(stage) >= names.index("已提交投标文件")
        return method(sample_files) if needs_files else method()

    # ---------------- 标后需求常用的阶段（项目接入或第一个标后需求时补全） ----------------

    def receive_eval_result(self, sample_files, ctx=None):
        """已出评标结果。评标是外部系统：本地由脚本扮演评标系统调用我们的回写接口（报文取自样本库）；
        产品默认由代理在「开评标情况」获取评标结果的，改为启动评标 mock 后调用我们的获取接口。"""
        ctx = self.finish_open_bid(sample_files, ctx)
        raise NotImplementedError("TODO：按本项目的评标结果回写或获取方式补全，并在 flows/造数能力.md 登记")

    def confirm_winner(self, sample_files, ctx=None):
        """已定标。本系统的步骤，走业务接口（定标、中标候选人公示等按本项目流程）。"""
        ctx = self.receive_eval_result(sample_files, ctx)
        raise NotImplementedError("TODO：按本项目的定标流程补全，并在 flows/造数能力.md 登记")

    # ---------------- 跨轮复用与复制（common/datasets.py） ----------------

    def still_valid(self, ctx):
        """复用上一轮造的数据前检查它还在、状态还对。返回 False 就会重造。
        TODO：按本项目的表补全，例如查标段还在、状态仍是目标阶段：
            row = self.db.query_one("SELECT status FROM <标段表> WHERE id = :i", i=ctx.section_id)
            return row is not None and row["status"] == <目标状态>
        没补全前只检查有标识。"""
        return bool(getattr(ctx, "section_id", "") or getattr(ctx, "plan_id", ""))

    def clone(self, ctx):
        """给会改状态的用例复制一份（比重走页面快得多）。用 common.datasets.clone_rows 按主表→子表复制，
        返回新的 SectionContext。没实现时 section_at(shared=False) 会退回重新造数。"""
        raise NotImplementedError

    def need_db(self, step):
        """写库快进的步骤在开头调用：测试环境（没有数据库）里直接说明怎么办，而不是报一个看不懂的错。"""
        if self.db is None:
            raise RuntimeError(f"「{step}」要写库快进，但环境 {self.env.get('_name')} 没有数据库（测试环境不配库）。"
                               "测试环境里这一步改为走页面；页面也走不通的，用 test_data 登记的专用数据")
        return self.db
