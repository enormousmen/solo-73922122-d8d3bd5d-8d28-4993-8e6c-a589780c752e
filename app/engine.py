# -*- coding: utf-8 -*-
"""VLAN 换号演练模拟引擎。

拓扑：
    终端(接入端口) -- [交换机 A] == 干线 Trunk1 == [交换机 B] -- 终端(接入端口)

三条业务网：
    red   红网（参与换号，VLAN 10 -> 20）
    blue  蓝网（参与换号，VLAN 20 -> 10）
    green 绿网（不参与换号，始终 VLAN 30）

引擎只维护“配置状态”，不做真实网络通信；换帧函数严格按
接入端口 -> 干线标签 -> 对端干线映射 -> 接入端口 的路径推演。
"""
from __future__ import annotations

import copy
import threading

# ---- 静态拓扑 -----------------------------------------------------------

SWITCHES = ("A", "B")
TRUNK_PORT = "Trunk1"
TEMP_VLAN = 99

NETWORKS = {
    "red": {
        "label": "红网",
        "initial_vlan": 10,
        "target_vlan": 20,
        "swap": True,
    },
    "blue": {
        "label": "蓝网",
        "initial_vlan": 20,
        "target_vlan": 10,
        "swap": True,
    },
    "green": {
        "label": "绿网",
        "initial_vlan": 30,
        "target_vlan": 30,
        "swap": False,
    },
}
NET_ORDER = ("red", "blue", "green")

# 每台交换机上各业务网的接入端口
ACCESS_PORTS = {
    "A": {"red": "Eth1/1", "blue": "Eth1/2", "green": "Eth1/3"},
    "B": {"red": "Eth2/1", "blue": "Eth2/2", "green": "Eth2/3"},
}
# 每台交换机上的终端名
TERMINALS = {
    "A": {"red": "A-红终端", "blue": "A-蓝终端", "green": "A-绿终端"},
    "B": {"red": "B-红终端", "blue": "B-蓝终端", "green": "B-绿终端"},
}


class EngineError(Exception):
    """操作前置条件不满足（真实的配置错误，与“模拟失败”不同）。"""


# ---- 初始配置 / 计划 ----------------------------------------------------

def _initial_switch():
    return {
        "vlans": {10: "红网", 20: "蓝网", 30: "绿网"},
        # net -> 接入端口当前所属 VLAN（与 vlans 保持一致，便于查询）
        "access": {"red": 10, "blue": 20, "green": 30},
        "trunk_allowed": [10, 20, 30],
    }


def _plan():
    """6 步换号计划，每步只操作一台交换机。"""
    return [
        {
            "id": 1,
            "switch": "A",
            "title": "交换机 A：创建临时 VLAN 99 并放上干线",
            "actions": [
                {"op": "create_vlan", "vlan": TEMP_VLAN, "name": "临时号"},
                {"op": "trunk_add", "vlan": TEMP_VLAN},
            ],
        },
        {
            "id": 2,
            "switch": "B",
            "title": "交换机 B：创建临时 VLAN 99 并放上干线",
            "actions": [
                {"op": "create_vlan", "vlan": TEMP_VLAN, "name": "临时号"},
                {"op": "trunk_add", "vlan": TEMP_VLAN},
            ],
        },
        {
            "id": 3,
            "switch": "A",
            "title": "交换机 A：红/蓝迁入临时号 99，干线屏蔽旧号 10/20，再落到新号",
            "actions": [
                {"op": "move_net", "net": "red", "vlan": TEMP_VLAN},
                {"op": "move_net", "net": "blue", "vlan": TEMP_VLAN},
                {"op": "trunk_remove", "vlan": 10},
                {"op": "trunk_remove", "vlan": 20},
                {"op": "move_net", "net": "blue", "vlan": 10},
                {"op": "move_net", "net": "red", "vlan": 20},
                {"op": "rename_vlan", "vlan": 10, "name": "蓝网"},
                {"op": "rename_vlan", "vlan": 20, "name": "红网"},
            ],
        },
        {
            "id": 4,
            "switch": "B",
            "title": "交换机 B：红/蓝迁入临时号 99，干线屏蔽旧号 10/20，再落到新号",
            "actions": [
                {"op": "move_net", "net": "red", "vlan": TEMP_VLAN},
                {"op": "move_net", "net": "blue", "vlan": TEMP_VLAN},
                {"op": "trunk_remove", "vlan": 10},
                {"op": "trunk_remove", "vlan": 20},
                {"op": "move_net", "net": "blue", "vlan": 10},
                {"op": "move_net", "net": "red", "vlan": 20},
                {"op": "rename_vlan", "vlan": 10, "name": "蓝网"},
                {"op": "rename_vlan", "vlan": 20, "name": "红网"},
            ],
        },
        {
            "id": 5,
            "switch": "A",
            "title": "交换机 A：干线放行新号 10/20，删除临时 VLAN 99",
            "actions": [
                {"op": "trunk_add", "vlan": 20},
                {"op": "trunk_add", "vlan": 10},
                {"op": "trunk_remove", "vlan": TEMP_VLAN},
                {"op": "delete_vlan", "vlan": TEMP_VLAN},
            ],
        },
        {
            "id": 6,
            "switch": "B",
            "title": "交换机 B：干线放行新号 10/20，删除临时 VLAN 99",
            "actions": [
                {"op": "trunk_add", "vlan": 20},
                {"op": "trunk_add", "vlan": 10},
                {"op": "trunk_remove", "vlan": TEMP_VLAN},
                {"op": "delete_vlan", "vlan": TEMP_VLAN},
            ],
        },
    ]


# ---- 单条配置原语（在传入的 switch dict 上原地修改） ---------------------

def _apply_action(sw_name, sw, action):
    op = action["op"]
    if op == "create_vlan":
        vlan = action["vlan"]
        if vlan in sw["vlans"]:
            raise EngineError("VLAN %s 已存在，不能重复创建" % vlan)
        sw["vlans"][vlan] = action.get("name", "VLAN%s" % vlan)
    elif op == "delete_vlan":
        vlan = action["vlan"]
        if vlan not in sw["vlans"]:
            raise EngineError("VLAN %s 不存在，不能删除" % vlan)
        for net, used in sw["access"].items():
            if used == vlan:
                raise EngineError(
                    "VLAN %s 仍被%s接入端口 %s 占用，不能删除"
                    % (vlan, NETWORKS[net]["label"], ACCESS_PORTS[sw_name][net])
                )
        if vlan in sw["trunk_allowed"]:
            raise EngineError("VLAN %s 仍在干线放行表中，应先移出再删除" % vlan)
        del sw["vlans"][vlan]
    elif op == "trunk_add":
        vlan = action["vlan"]
        if vlan not in sw["vlans"]:
            raise EngineError("VLAN %s 尚未在本机创建，不能放上干线" % vlan)
        if vlan not in sw["trunk_allowed"]:
            sw["trunk_allowed"].append(vlan)
            sw["trunk_allowed"].sort()
    elif op == "trunk_remove":
        vlan = action["vlan"]
        if vlan not in sw["trunk_allowed"]:
            raise EngineError("VLAN %s 本就不在干线放行表中" % vlan)
        sw["trunk_allowed"].remove(vlan)
    elif op == "move_net":
        net = action["net"]
        vlan = action["vlan"]
        if net not in sw["access"]:
            raise EngineError("未知业务网 %s" % net)
        if vlan not in sw["vlans"]:
            raise EngineError("目标 VLAN %s 尚未创建，不能把 %s 迁入" % (vlan, net))
        sw["access"][net] = vlan
    elif op == "rename_vlan":
        vlan = action["vlan"]
        if vlan not in sw["vlans"]:
            raise EngineError("VLAN %s 不存在，不能改名" % vlan)
        sw["vlans"][vlan] = action["name"]
    else:
        raise EngineError("未知操作 %s" % op)


# ---- 换帧推演 -----------------------------------------------------------

def simulate_frame(switches, src_switch, net):
    """从 src_switch 上 net 业务网的接入端口发一帧，推演到对端的结果。

    返回 dict：
      delivered        是否送达对端接入端口
      network          送达的业务网（送达时）
      src_network      帧所属业务网（恒等于 net）
      wrong_delivery   是否送错网（送达了别的业务网——本方案设计上永不出现）
      egress_tag       本端干线出口标签（被丢弃则为 None）
      ingress_mapping  对端干线入口把标签映射到的业务网（无法映射则 None）
      reason           丢弃原因（丢弃时）
      trace            逐跳明细，供页面展示
    """
    if src_switch not in SWITCHES:
        raise EngineError("未知交换机 %s" % src_switch)
    if net not in NETWORKS:
        raise EngineError("未知业务网 %s" % net)
    peer = "B" if src_switch == "A" else "A"
    src = switches[src_switch]
    dst = switches[peer]
    trace = []

    # 第 1 跳：接入端口入站，打上本端为该业务网配置的 VLAN 标签
    tag = src["access"][net]
    trace.append(
        "%s %s 从接入端口 %s 入站，打标签 VLAN %s"
        % (src_switch, TERMINALS[src_switch][net],
           ACCESS_PORTS[src_switch][net], tag)
    )

    # 第 2 跳：干线出口——标签必须在放行表中，且 VLAN 仍存在
    if tag not in src["vlans"]:
        reason = "出口标签 VLAN %s 在本机已被删除，帧在干线出口丢弃" % tag
        trace.append("本端干线 %s 出口：%s" % (TRUNK_PORT, reason))
        return _drop(net, None, None, reason, trace)
    if tag not in src["trunk_allowed"]:
        reason = "VLAN %s 不在本端干线放行表中，帧在干线出口丢弃（暂时断流）" % tag
        trace.append("本端干线 %s 出口：%s" % (TRUNK_PORT, reason))
        return _drop(net, None, None, reason, trace)
    trace.append(
        "本端干线 %s 出口放行，带标签 VLAN %s 发往交换机 %s"
        % (TRUNK_PORT, tag, peer)
    )

    # 第 3 跳：对端干线入口——对端必须也放行且存在该 VLAN
    if tag not in dst["vlans"]:
        reason = "对端交换机 %s 上 VLAN %s 已不存在，入口无法映射，帧丢弃" % (peer, tag)
        trace.append("对端干线 %s 入口：%s" % (TRUNK_PORT, reason))
        return _drop(net, tag, None, reason, trace)
    if tag not in dst["trunk_allowed"]:
        reason = "VLAN %s 不在对端干线放行表中，对端入口拒绝，帧丢弃（暂时断流）" % tag
        trace.append("对端干线 %s 入口：%s" % (TRUNK_PORT, reason))
        return _drop(net, tag, None, reason, trace)

    # 第 4 跳：对端把标签映射回业务网（哪个接入端口当前是这个 VLAN）
    mapped_nets = [n for n, v in dst["access"].items() if v == tag]
    if not mapped_nets:
        reason = "对端 VLAN %s 没有任何接入端口承载，入口无法映射，帧丢弃" % tag
        trace.append("对端干线 %s 入口：%s" % (TRUNK_PORT, reason))
        return _drop(net, tag, None, reason, trace)
    if len(mapped_nets) > 1:
        # 配置不变量：一个 VLAN 最多被一个业务网承载
        reason = "对端 VLAN %s 同时映射到多个业务网 %s，配置异常，帧丢弃" % (
            tag, mapped_nets)
        trace.append("对端干线 %s 入口：%s" % (TRUNK_PORT, reason))
        return _drop(net, tag, None, reason, trace)

    mapped_net = mapped_nets[0]
    trace.append(
        "对端干线 %s 入口把 VLAN %s 映射到 %s，交接入端口 %s 的 %s"
        % (TRUNK_PORT, tag, NETWORKS[mapped_net]["label"],
           ACCESS_PORTS[peer][mapped_net], TERMINALS[peer][mapped_net])
    )
    wrong = mapped_net != net
    if wrong:
        trace.append(
            "⚠ 送错网：发帧方属于%s，却被送到%s"
            % (NETWORKS[net]["label"], NETWORKS[mapped_net]["label"])
        )
    return {
        "delivered": True,
        "wrong_delivery": wrong,
        "network": mapped_net,
        "src_network": net,
        "egress_tag": tag,
        "ingress_mapping": mapped_net,
        "reason": None,
        "trace": trace,
    }


def _drop(net, egress_tag, ingress_mapping, reason, trace):
    return {
        "delivered": False,
        "wrong_delivery": False,
        "network": None,
        "src_network": net,
        "egress_tag": egress_tag,
        "ingress_mapping": ingress_mapping,
        "reason": reason,
        "trace": trace,
    }


def connectivity_matrix(switches):
    """六条流向（2 端 × 3 网）的当前通断与送达业务网。"""
    matrix = []
    for src in SWITCHES:
        for net in NET_ORDER:
            r = simulate_frame(switches, src, net)
            matrix.append({
                "src_switch": src,
                "network": net,
                "network_label": NETWORKS[net]["label"],
                "terminal": TERMINALS[src][net],
                "delivered": r["delivered"],
                "wrong_delivery": r["wrong_delivery"],
                "delivered_network": r["network"],
                "delivered_network_label":
                    NETWORKS[r["network"]]["label"] if r["network"] else None,
                "egress_tag": r["egress_tag"],
                "ingress_mapping": r["ingress_mapping"],
                "reason": r["reason"],
            })
    return matrix


# ---- 演练总状态 ---------------------------------------------------------

class DrillState:
    def __init__(self):
        self._lock = threading.RLock()
        self.reset()

    def reset(self):
        with self._lock:
            self.switches = {"A": _initial_switch(), "B": _initial_switch()}
            self.plan = _plan()
            self._validate_plan()
            self.current_step = 0          # 已完成的步数
            self.logs = []                 # 事件日志
            self.last_failure = None       # 最近一次模拟失败信息
            self._add_log("演练初始化：红网 VLAN10、蓝网 VLAN20、绿网 VLAN30")

    def _validate_plan(self):
        """启动时自检：每个动作的字段必须完整、每步只操作一台交换机。"""
        switches_seen = set()
        for step in self.plan:
            switches_seen.add(step["switch"])
            for action in step["actions"]:
                op = action["op"]
                if op in ("create_vlan", "delete_vlan", "trunk_add", "trunk_remove",
                          "rename_vlan"):
                    assert isinstance(action.get("vlan"), int), action
                    if op == "create_vlan" or op == "rename_vlan":
                        assert action.get("name"), action
                elif op == "move_net":
                    assert action.get("net") in NETWORKS, action
                    assert isinstance(action.get("vlan"), int), action
                else:
                    raise AssertionError("未知计划动作 %r" % action)
        assert switches_seen == set(SWITCHES)

    def _add_log(self, msg):
        self.logs.append({"seq": len(self.logs) + 1, "message": msg})

    # ---- 快照 ----
    def snapshot(self):
        with self._lock:
            matrix = connectivity_matrix(self.switches)
            interrupted = sorted({
                (m["src_switch"], m["network"])
                for m in matrix
                if not m["delivered"]
            })
            steps = []
            for st in self.plan:
                steps.append({
                    "id": st["id"],
                    "switch": st["switch"],
                    "title": st["title"],
                    "actions": [_describe_action(a) for a in st["actions"]],
                    "status": ("done" if st["id"] <= self.current_step
                               else "current" if st["id"] == self.current_step + 1
                               else "pending"),
                })
            return {
                "switches": copy.deepcopy(self.switches),
                "access_ports": ACCESS_PORTS,
                "terminals": TERMINALS,
                "networks": NETWORKS,
                "net_order": list(NET_ORDER),
                "trunk_port": TRUNK_PORT,
                "temp_vlan": TEMP_VLAN,
                "steps": steps,
                "current_step": self.current_step,
                "total_steps": len(self.plan),
                "finished": self.current_step >= len(self.plan),
                "matrix": matrix,
                "interrupted_flows": [
                    {"src_switch": s, "network": n,
                     "network_label": NETWORKS[n]["label"]}
                    for s, n in interrupted
                ],
                "logs": list(self.logs),
                "last_failure": copy.deepcopy(self.last_failure),
            }

    # ---- 执行下一步 ----
    def apply_step(self, simulate_failure=False):
        with self._lock:
            if self.current_step >= len(self.plan):
                raise EngineError("全部步骤已完成，请先重置演练")
            step = self.plan[self.current_step]
            sw_name = step["switch"]

            # 先在副本上执行，模拟失败则整步回滚（丢弃副本），
            # 正式状态保持本步开始前的配置不变
            trial = copy.deepcopy(self.switches)
            try:
                for action in step["actions"]:
                    _apply_action(sw_name, trial[sw_name], action)
            except EngineError as exc:
                self._add_log("第 %d 步前置校验失败：%s（配置未改动）"
                              % (step["id"], exc))
                raise

            if simulate_failure:
                self.last_failure = {
                    "step_id": step["id"],
                    "switch": sw_name,
                    "title": step["title"],
                    "message": "模拟本步下发失败：配置已回滚到本步开始前，可重试本步",
                }
                self._add_log("第 %d 步（交换机 %s）模拟失败，已保留本步开始前配置，等待重试"
                              % (step["id"], sw_name))
                return {
                    "ok": False,
                    "simulated_failure": True,
                    "step_id": step["id"],
                    "message": self.last_failure["message"],
                }

            self.switches = trial
            self.current_step += 1
            self.last_failure = None
            self._add_log("第 %d 步完成（交换机 %s）：%s"
                          % (step["id"], sw_name, step["title"]))
            if self.current_step == len(self.plan):
                self._add_log("换号完成：红网使用 VLAN20、蓝网使用 VLAN10，临时号 99 已释放")
            return {
                "ok": True,
                "simulated_failure": False,
                "step_id": step["id"],
                "message": "第 %d 步执行成功" % step["id"],
            }

    # ---- 试发帧 ----
    def send_frame(self, src_switch, net):
        with self._lock:
            result = simulate_frame(self.switches, src_switch, net)
            self._add_log(
                "试发帧：%s %s -> 对端；%s"
                % (src_switch, TERMINALS[src_switch][net],
                   ("送达%s" % NETWORKS[result["network"]]["label"])
                   if result["delivered"] else "丢弃（%s）" % result["reason"])
            )
            return result


def _describe_action(action):
    op = action["op"]
    vlan = action.get("vlan")
    if op == "create_vlan":
        return "创建 VLAN %s（%s）" % (vlan, action.get("name", ""))
    if op == "delete_vlan":
        return "删除 VLAN %s" % vlan
    if op == "trunk_add":
        return "干线 %s 放行 VLAN %s" % (TRUNK_PORT, vlan)
    if op == "trunk_remove":
        return "干线 %s 移出 VLAN %s" % (TRUNK_PORT, vlan)
    if op == "rename_vlan":
        return "VLAN %s 改名为「%s」" % (vlan, action.get("name", ""))
    if op == "move_net":
        return "%s 接入端口改属 VLAN %s" % (
            NETWORKS[action["net"]]["label"], vlan)
    return str(action)
