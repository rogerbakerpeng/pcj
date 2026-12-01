"""造数冒烟：自测前确认本需求要用的流程阶段都造得出来（由 preflight.py --stages 调用，不单独使用）。

造出来的数据会记进数据集缓存（common/datasets.py），后面跑用例直接复用，这一步的时间不会白花。
造不出来就在这里失败并留下现场证据：这是造数链的问题，要作为单独的任务修好，不要带进用例的自测循环。
"""
import os
import time

import pytest

STAGES = [s.strip() for s in os.getenv("ZTB_SMOKE_STAGES", "").split(",") if s.strip()]


@pytest.mark.parametrize("stage", STAGES or ["（未指定阶段）"])
def test_造数冒烟(stage, section_at):
    if not STAGES:
        pytest.skip("没有指定阶段：preflight.py --stages 已开标,已定标")
    started = time.time()
    ctx = section_at(stage)
    assert ctx, f"阶段「{stage}」没有造出数据"
    print(f"[造数冒烟] {stage}：可用（{time.time() - started:.0f} 秒）")
