# -*- coding: utf-8 -*-
"""HTTP 端到端测试：启动真实 Flask 服务，通过 REST API 完整演练。

用法：
  python3 -I tests/test_api.py [base_url]
默认 http://127.0.0.1:5000
仅使用标准库。
"""
import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5000"
FAILURES = []


def call(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("PASS" if cond else "FAIL", name, detail))
    if not cond:
        FAILURES.append(name)


def matrix_map(state):
    return {(m["src_switch"], m["network"]): m for m in state["matrix"]}


def main():
    # 测试自行重置，避免上一次运行残留的状态影响断言
    reset_status, reset_body = call("POST", "/api/reset", {})
    check("测试开始前重置成功",
          reset_status == 200 and reset_body["state"]["current_step"] == 0)
    status, body = call("GET", "/api/state")
    check("GET /api/state 返回 200", status == 200)
    check("初始共 6 个步骤", body["total_steps"] == 6)
    check("初始 6 条流向全通",
          all(m["delivered"] for m in body["matrix"]))
    check("初始无送错网",
          all(not m["wrong_delivery"] for m in body["matrix"]))

    # 页面静态资源可访问
    try:
        with urllib.request.urlopen(BASE + "/", timeout=10) as resp:
            html = resp.read().decode()
        check("GET / 返回演练页面", resp.status == 200 and "VLAN 换号演练" in html)
    except Exception as exc:  # noqa: BLE001
        check("GET / 返回演练页面", False, repr(exc))

    # 试发帧：初始红帧 A->B
    status, body = call("POST", "/api/frame",
                        {"src_switch": "A", "network": "red"})
    r = body["result"]
    check("初始试发红帧：出口标签 VLAN10", r["egress_tag"] == 10)
    check("初始试发红帧：对端映射红网并送达",
          r["delivered"] and r["ingress_mapping"] == "red")

    # 参数校验
    status, body = call("POST", "/api/frame", {"src_switch": "C", "network": "red"})
    check("非法发送端返回 400", status == 400)

    # 第 1 步：模拟失败 -> 回滚 -> 重试成功
    _, before = call("GET", "/api/state")
    status, body = call("POST", "/api/step", {"simulate_failure": True})
    check("模拟失败接口返回 ok=false",
          status == 200 and body["result"]["ok"] is False
          and body["result"]["simulated_failure"] is True)
    check("模拟失败后步数仍为 0", body["state"]["current_step"] == 0)
    check("模拟失败后 VLAN 库与失败前一致",
          body["state"]["switches"] == before["switches"])
    check("模拟失败后 last_failure 有提示",
          body["state"]["last_failure"] is not None)
    status, body = call("POST", "/api/step", {"simulate_failure": False})
    check("重试成功，步数推进到 1",
          body["result"]["ok"] and body["state"]["current_step"] == 1)
    check("第1步后 A 存在 VLAN99 且干线放行 99",
          "99" in body["state"]["switches"]["A"]["vlans"]
          and 99 in body["state"]["switches"]["A"]["trunk_allowed"])
    check("第1步后 B 未被改动（每步只改一台）",
          "99" not in body["state"]["switches"]["B"]["vlans"])

    # 第 2 步正常执行
    status, body = call("POST", "/api/step", {})
    check("第2步成功，步数推进到 2",
          body["state"]["current_step"] == 2)
    check("第2步只改 B：B 出现 VLAN99，A 不变",
          "99" in body["state"]["switches"]["B"]["vlans"]
          and "99" in body["state"]["switches"]["A"]["vlans"])

    # 第 3 步后：红/蓝出现断流，绿网通行，且无送错
    status, body = call("POST", "/api/step", {})
    st = body["state"]
    mm = matrix_map(st)
    check("第3步后绿网双向通行",
          all(mm[(s, "green")]["delivered"] for s in ("A", "B")))
    check("第3步后无任何送错网",
          all(not m["wrong_delivery"] for m in st["matrix"]))
    check("第3步后红/蓝至少一条断流",
          any(not mm[(s, n)]["delivered"]
              for s in ("A", "B") for n in ("red", "blue")))
    # 断流帧的原因可展示
    dropped = [m for m in st["matrix"] if not m["delivered"]]
    check("断流帧带丢弃原因", all(m["reason"] for m in dropped))

    # 第 3 步状态下试发一帧，验证 trace 结构
    status, body = call("POST", "/api/frame",
                        {"src_switch": "A", "network": "red"})
    r = body["result"]
    check("断流期试发红帧被丢弃且带逐跳 trace",
          (not r["delivered"]) and len(r["trace"]) >= 2 and r["reason"])

    # 第 4 步：再来一次失败+重试
    status, body = call("POST", "/api/step", {"simulate_failure": True})
    check("第4步模拟失败步数保持 3", body["state"]["current_step"] == 3)
    status, body = call("POST", "/api/step", {})
    check("第4步重试成功，步数 4", body["state"]["current_step"] == 4)

    # 第 5、6 步
    call("POST", "/api/step", {})
    status, body = call("POST", "/api/step", {})
    st = body["state"]
    check("第6步后 finished", st["finished"] and st["current_step"] == 6)
    check("第6步后红=VLAN20、蓝=VLAN10（两端）",
          all(st["switches"][x]["access"] == {"red": 20, "blue": 10, "green": 30}
              for x in ("A", "B")))
    check("第6步后临时号 99 完全释放",
          all("99" not in st["switches"][x]["vlans"]
              and 99 not in st["switches"][x]["trunk_allowed"]
              for x in ("A", "B")))
    check("第6步后 6 条流向全通且无送错",
          all(m["delivered"] and not m["wrong_delivery"] for m in st["matrix"]))
    mm = matrix_map(st)
    check("新号双向通行：红帧到红网、蓝帧到蓝网",
          all(mm[(s, n)]["delivered_network"] == n
              for s in ("A", "B") for n in ("red", "blue", "green")))

    # 新号下试帧：红帧出口标签应为 VLAN20
    status, body = call("POST", "/api/frame",
                        {"src_switch": "B", "network": "red"})
    r = body["result"]
    check("换号后 B 侧红帧出口标签为 VLAN20、映射回红网",
          r["delivered"] and r["egress_tag"] == 20
          and r["ingress_mapping"] == "red")
    status, body = call("POST", "/api/frame",
                        {"src_switch": "A", "network": "blue"})
    r = body["result"]
    check("换号后 A 侧蓝帧出口标签为 VLAN10、映射回蓝网",
          r["delivered"] and r["egress_tag"] == 10
          and r["ingress_mapping"] == "blue")

    # 完成后再执行报错
    status, body = call("POST", "/api/step", {})
    check("完成后再执行返回 400", status == 400 and "error" in body)

    # ---- 干线镜像采样（HTTP 端到端）----
    status, body = call("POST", "/api/reset", {})
    check("重置后回到初始配置",
          body["state"]["current_step"] == 0
          and body["state"]["switches"]["A"]["access"] ==
          {"red": 10, "blue": 20, "green": 30})
    check("重置后采样关闭、缓存为空、丢样归零",
          body["state"]["sampling"]["enabled"] is False
          and body["state"]["sampling"]["cached"] == 0
          and body["state"]["sampling"]["lost"] == 0)

    status, body = call("POST", "/api/sampling", {"enabled": "yes"})
    check("采样开关参数非法返回 400",
          status == 400 and "error" in body)
    status, body = call("POST", "/api/sampling", {"enabled": True})
    check("开启干线镜像采样", status == 200 and body["result"]["enabled"])

    # 沿用试发按钮：自动编号，换号前红帧取 2 份副本
    status, body = call("POST", "/api/frame", {"src_switch": "A", "network": "red"})
    r = body["result"]
    check("试发帧自动编号 #1", r["attempt"] == 1)
    check("开启采样后帧照常送达原业务网",
          r["delivered"] and r["ingress_mapping"] == "red")
    check("送达帧取两份副本（出口 + 入口）",
          r["frame"]["copies"] == ["M001", "M002"], str(r["frame"]))
    st = body["state"]
    check("缓存 2/4、丢样 0",
          st["sampling"]["cached"] == 2 and st["sampling"]["lost"] == 0)
    check("副本标注观测点与 VLAN",
          {c["point"] for c in st["sampling"]["copies"]} == {"egress", "ingress"}
          and all(c["vlan"] == 10 for c in st["sampling"]["copies"]))
    check("未读副本前该编号为证据不足",
          st["sampling"]["frames"][0]["status"] == "insufficient")

    # 期间照常换号
    for _ in range(6):
        call("POST", "/api/step", {})
    _, st = call("GET", "/api/state")
    check("采样开启时换号照常完成", st["finished"] and st["current_step"] == 6)

    # 换号后读旧副本：仍按观测时配置解释
    status, body = call("POST", "/api/mirror/read", {})
    c = body["copy"]
    check("读出换号前的出口副本",
          status == 200 and c["copy_id"] == "M001" and c["vlan"] == 10
          and c["step_at_capture"] == 0)
    check("读出时已换号：进度 6、同编号此刻 VLAN 20，但旧副本仍是 VLAN 10",
          c["current_step_at_read"] == 6 and c["vlan_at_read"] == 20)
    status, body = call("POST", "/api/mirror/read", {})
    c2 = body["copy"]
    check("读出换号前的入口副本，观测时映射回红网",
          c2["copy_id"] == "M002" and c2["point"] == "ingress"
          and c2["mapped_network_at_capture"] == "red")
    _, st = call("GET", "/api/state")
    check("读到副本后按副本标为送达",
          st["sampling"]["frames"][0]["status"] == "delivered"
          and st["sampling"]["frames"][0]["basis"] == ["M001", "M002"])
    check("读出两份后缓存清空",
          st["sampling"]["cached"] == 0
          and [v["copy_id"] for v in st["sampling"]["read_copies"]]
          == ["M001", "M002"])

    # 缓存溢出：容量 4，有空间就收、满了舍弃并累计丢样，原帧照常转发
    for _ in range(3):
        status, body = call("POST", "/api/frame",
                            {"src_switch": "B", "network": "green"})
        frames = body["state"]["sampling"]["frames"]
    st = body["state"]
    check("缓存再次填满 4 份", st["sampling"]["cached"] == 4)
    check("缓存满后第 3 次试发的副本被舍弃、丢样计数 2",
          st["sampling"]["lost"] == 2
          and [f for f in st["sampling"]["frames"] if f["attempt"] == 4][0]["copies"]
          == [], str(st["sampling"]["lost"]))
    status, body = call("POST", "/api/frame", {"src_switch": "A", "network": "red"})
    check("溢出时原帧照常转发（新号 VLAN20 送达）",
          body["result"]["delivered"] and body["result"]["egress_tag"] == 20)
    check("溢出时页面丢样总数继续累计",
          body["state"]["sampling"]["lost"] == 4)

    status, body = call("POST", "/api/mirror/read", {})
    check("每次只取出一份副本", status == 200 and body["copy"]["copy_id"] == "M003")
    for _ in range(3):
        status, body = call("POST", "/api/mirror/read", {})
    check("取完剩余副本后缓存清空", status == 200 and body["state"]["sampling"]["cached"] == 0)
    status, body = call("POST", "/api/mirror/read", {})
    check("缓存空后读取返回 400",
          status == 400 and "error" in body)

    # 关闭采样后试发不再取副本
    status, body = call("POST", "/api/sampling", {"enabled": False})
    check("关闭干线镜像采样", body["state"]["sampling"]["enabled"] is False)
    status, body = call("POST", "/api/frame", {"src_switch": "A", "network": "blue"})
    before = body["state"]["sampling"]["cached"]
    check("关闭采样后试发不取副本",
          body["result"]["frame"]["sampled"] is False
          and body["state"]["sampling"]["cached"] == before)

    print()
    if FAILURES:
        print("API 测试 %d 项失败：%s" % (len(FAILURES), FAILURES))
        sys.exit(1)
    print("API 端到端测试全部通过")


if __name__ == "__main__":
    main()
