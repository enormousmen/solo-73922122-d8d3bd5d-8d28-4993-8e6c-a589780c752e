# -*- coding: utf-8 -*-
"""引擎级单元测试：直接驱动 DrillState，不依赖 HTTP。

运行：python3 -I tests/test_engine.py
"""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from engine import DrillState, EngineError, NET_ORDER, SWITCHES, TEMP_VLAN  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print("[%s] %s %s" % (status, name, detail))
    if not cond:
        FAILURES.append(name)


def flows(st):
    """返回 {(src, net): row}。"""
    return {(m["src_switch"], m["network"]): m for m in st.snapshot()["matrix"]}


def assert_no_wrong_delivery(st, tag):
    bad = [m for m in st.snapshot()["matrix"] if m["wrong_delivery"]]
    check("%s：不存在任何送错网的帧" % tag, not bad, str([(m["src_switch"], m["network"]) for m in bad]))


def assert_green_ok(st, tag):
    rows = flows(st)
    ok = all(rows[(s, "green")]["delivered"] and not rows[(s, "green")]["wrong_delivery"]
             for s in SWITCHES)
    check("%s：绿网双向始终通行" % tag, ok)


def assert_red_blue_only_original(st, tag):
    """红/蓝帧：要么断流，要么送达原业务网。"""
    rows = flows(st)
    ok = True
    for s in SWITCHES:
        for net in ("red", "blue"):
            r = rows[(s, net)]
            if r["delivered"] and r["delivered_network"] != net:
                ok = False
    check("%s：红/蓝帧只可能断流或送达原业务网" % tag, ok)


def main():
    # ---- 初始状态 ----
    st = DrillState()
    snap = st.snapshot()
    check("初始：A/B 红=VLAN10 蓝=VLAN20 绿=VLAN30",
          all(st.switches[x]["access"] == {"red": 10, "blue": 20, "green": 30}
              for x in SWITCHES))
    check("初始：干线放行 10/20/30",
          st.switches["A"]["trunk_allowed"] == [10, 20, 30]
          and st.switches["B"]["trunk_allowed"] == [10, 20, 30])
    rows = flows(st)
    check("初始：6 条流向全部通行", all(r["delivered"] for r in rows.values()))
    check("初始：全部送达原业务网",
          all(r["delivered_network"] == r["network"] for r in rows.values()))
    check("初始：临时 VLAN 99 不存在",
          all(99 not in st.switches[x]["vlans"] for x in SWITCHES))
    assert_no_wrong_delivery(st, "初始")
    assert_green_ok(st, "初始")

    # ---- 逐步执行，每一步都校验不变量 ----
    for expected in range(1, 7):
        res = st.apply_step()
        check("第 %d 步返回成功且步数推进" % expected,
              res["ok"] and st.current_step == expected)
        assert_no_wrong_delivery(st, "第%d步后" % expected)
        assert_green_ok(st, "第%d步后" % expected)
        assert_red_blue_only_original(st, "第%d步后" % expected)

    # ---- 最终状态 ----
    snap = st.snapshot()
    check("结束：红网使用 VLAN20",
          all(st.switches[x]["access"]["red"] == 20 for x in SWITCHES))
    check("结束：蓝网使用 VLAN10",
          all(st.switches[x]["access"]["blue"] == 10 for x in SWITCHES))
    check("结束：绿网仍是 VLAN30",
          all(st.switches[x]["access"]["green"] == 30 for x in SWITCHES))
    check("结束：临时 VLAN99 已从两台交换机释放",
          all(99 not in st.switches[x]["vlans"]
              and 99 not in st.switches[x]["trunk_allowed"]
              for x in SWITCHES))
    check("结束：干线放行表恢复为 10/20/30",
          all(st.switches[x]["trunk_allowed"] == [10, 20, 30] for x in SWITCHES))
    check("结束：VLAN 库名称与承载业务网一致（20=红网、10=蓝网、30=绿网）",
          all(st.switches[x]["vlans"] == {20: "红网", 10: "蓝网", 30: "绿网"}
              for x in SWITCHES))
    rows = flows(st)
    check("结束：6 条流向全部恢复通行", all(r["delivered"] for r in rows.values()))
    check("结束：红帧到红网、蓝帧到蓝网、绿帧到绿网（新号双向通行）",
          all(r["delivered_network"] == r["network"] for r in rows.values()))
    check("结束：演练标记 finished", snap["finished"])

    # ---- 换号期间确实存在断流窗口（步骤 3/4 之后）----
    st2 = DrillState()
    st2.apply_step(); st2.apply_step(); st2.apply_step()  # 到第 3 步后
    rows = flows(st2)
    cut = [k for k, r in rows.items() if k[1] in ("red", "blue") and not r["delivered"]]
    check("第3步后：红/蓝存在断流窗口（至少一条）", len(cut) >= 1, str(cut))
    check("第3步后：绿网仍双向通行",
          all(rows[(s, "green")]["delivered"] for s in SWITCHES))
    st2.apply_step()  # 第 4 步
    rows = flows(st2)
    cut = [k for k, r in rows.items() if k[1] in ("red", "blue") and not r["delivered"]]
    check("第4步后：两端配置未对齐期间红/蓝仍断流", len(cut) >= 1, str(cut))
    check("第4步后：绿网仍双向通行",
          all(rows[(s, "green")]["delivered"] for s in SWITCHES))
    st2.apply_step(); st2.apply_step()
    check("第6步后：红/蓝全部恢复",
          all(rows_["delivered"] for k, rows_ in flows(st2).items() if k[1] != "green"))

    # ---- 模拟失败：配置回滚并可重试 ----
    st3 = DrillState()
    st3.apply_step()  # 第 1 步完成
    before = {x: dict(st3.switches[x]["vlans"]) for x in SWITCHES}
    before_allowed = {x: list(st3.switches[x]["trunk_allowed"]) for x in SWITCHES}
    fail_res = st3.apply_step(simulate_failure=True)
    check("模拟失败返回 simulated_failure",
          (not fail_res["ok"]) and fail_res["simulated_failure"])
    check("模拟失败后步数不推进", st3.current_step == 1)
    check("模拟失败后配置与本步开始前完全一致（VLAN 库）",
          all(st3.switches[x]["vlans"] == before[x] for x in SWITCHES))
    check("模拟失败后配置与本步开始前完全一致（干线放行表）",
          all(st3.switches[x]["trunk_allowed"] == before_allowed[x] for x in SWITCHES))
    check("模拟失败记录了 last_failure", st3.last_failure is not None)
    retry = st3.apply_step()
    check("重试成功并推进到第 2 步", retry["ok"] and st3.current_step == 2)
    check("重试后 VLAN99 已在 B 创建", 99 in st3.switches["B"]["vlans"])
    # 把剩余步骤走完（再注入一次失败，验证每一步都可失败重试）
    for i in range(3, 7):
        f = st3.apply_step(simulate_failure=True)
        check("第%d步可模拟失败并回滚" % i, f["simulated_failure"] and st3.current_step == i - 1)
        r = st3.apply_step()
        check("第%d步重试成功" % i, r["ok"] and st3.current_step == i)
    check("失败重试路线最终也达到目标配置",
          st3.switches["A"]["access"] == {"red": 20, "blue": 10, "green": 30}
          and st3.switches["B"]["access"] == {"red": 20, "blue": 10, "green": 30})

    # ---- 真实前置校验（与模拟失败区分）----
    st4 = DrillState()
    try:
        st4.apply_step()
        st4.apply_step()  # 1、2 完成后 99 已存在于 A/B
        # 手工制造非法原语验证保护
        from engine import _apply_action
        try:
            _apply_action("A", st4.switches["A"], {"op": "create_vlan", "vlan": 99, "name": "x"})
            check("重复创建 VLAN 被拒绝", False)
        except EngineError:
            check("重复创建 VLAN 被拒绝", True)
        try:
            _apply_action("A", st4.switches["A"], {"op": "delete_vlan", "vlan": 99})
            check("删除仍在干线中的 VLAN 被拒绝", False)
        except EngineError:
            check("删除仍在干线中的 VLAN 被拒绝", True)
    except Exception as exc:  # noqa: BLE001
        check("前置校验测试无异常", False, repr(exc))

    # ---- 全部完成后再执行应报错 ----
    try:
        st.apply_step()
        check("完成后再执行被拒绝", False)
    except EngineError:
        check("完成后再执行被拒绝", True)

    print()
    if FAILURES:
        print("引擎测试 %d 项失败：%s" % (len(FAILURES), FAILURES))
        sys.exit(1)
    print("引擎测试全部通过")


if __name__ == "__main__":
    main()
