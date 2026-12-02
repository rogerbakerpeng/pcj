"""交易系统共用前置数据（产品基线和项目用例都可直接使用）。"""
import pytest

from common import samples

# 三家投标人各用一份正常投标文件，样本登记在 samples/index.yaml（id: bid_normal_01～03）
NORMAL_BID_IDS = {"bidder_1": "bid_normal_01", "bidder_2": "bid_normal_02", "bidder_3": "bid_normal_03"}


def normal_bid_files():
    try:
        return {role: str(samples.file(sid)) for role, sid in NORMAL_BID_IDS.items()}
    except samples.SampleMissing as e:
        pytest.skip(f"缺少投标文件样本：{e}")


@pytest.fixture(scope="module")
def opened_section(login_as, db, env):
    """已开标完成的标段（① 评标取数、② 获取评标结果、③ 主动推送的共同前置）"""
    from flows.project_flow import ProjectFlow
    return ProjectFlow(login_as, db, env).finish_open_bid(normal_bid_files())


@pytest.fixture(scope="module")
def noticed_section(login_as, db, env):
    """公告已发布、未开标的标段（验证开标前取数、推送被拒绝）"""
    from flows.project_flow import ProjectFlow
    return ProjectFlow(login_as, db, env).publish_notice()


@pytest.fixture(scope="session")
def dataset_store(env):
    """造好的数据跨轮复用（common/datasets.py）：dataset_store.get(名称, build=..., valid=...)。"""
    from common.datasets import DatasetStore
    return DatasetStore(env.get("_name", "local"))


@pytest.fixture(scope="session")
def section_at(request, login_as, env, dataset_store):
    """返回函数 section_at("<阶段>", shared=True) -> 造到该阶段的标段（阶段见 flows/project_flow.py 的 STAGES）。

    shared=True（默认）：**跨轮复用**——第一轮造好后记下来，之后每轮先检查还有效（ProjectFlow.still_valid）就直接用，
        不再重走页面链路；只读的用例共用这一份
    shared=False：给会改变状态的用例（提交、审核、撤回）单独一份：优先用 ProjectFlow.clone 从共用那份复制，
        没实现 clone 才重新造
        def test_中标公示(section_at):
            ctx = section_at("已定标")
    强制重造：ZTB_FRESH_DATA=all（run_req.py --fresh-data）

    测试环境也能用：没有数据库时 db 为 None，流程只走页面和接口（写库快进的那一步会明确报错，改成页面走通或用专用数据）。
    只有 create_data: false 的环境才跳过造数。
    """
    from flows.project_flow import ProjectFlow
    if env.get("create_data", True) is False:
        pytest.skip(f"环境 {env.get('_name')} 不允许新建数据（create_data: false），请用 test_data 登记的专用数据")
    database = request.getfixturevalue("db") if env.get("db") else None   # 测试环境不配数据库：只走页面造数

    def _flow():
        page_as = lambda role, **kw: request.getfixturevalue("flow_page_as")(role, **kw)  # noqa: E731 用到页面时才启动浏览器
        return ProjectFlow(login_as, database, env, page_as=page_as)

    def _shared(stage):
        flow = _flow()
        return dataset_store.get(stage, build=lambda: flow.reach(stage, sample_files=normal_bid_files()),
                                 valid=flow.still_valid)

    def _get(stage, shared=True):
        if shared:
            return _shared(stage)
        flow = _flow()
        try:
            return flow.clone(_shared(stage))
        except NotImplementedError:
            return flow.reach(stage, sample_files=normal_bid_files())

    return _get
