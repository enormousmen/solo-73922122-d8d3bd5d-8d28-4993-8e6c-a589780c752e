# -*- coding: utf-8 -*-
"""Flask 演练页：VLAN 换号（红网/蓝网互换，绿网不动）。"""
from __future__ import annotations

import os

from flask import Flask, jsonify, request, send_from_directory

try:  # 包方式导入（容器内 gunicorn app.app:app）
    from .engine import EngineError, NET_ORDER, NETWORKS, SWITCHES, DrillState
except ImportError:  # 脚本方式直跑（python app/app.py）
    from engine import EngineError, NET_ORDER, NETWORKS, SWITCHES, DrillState


def create_app():
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    state = DrillState()

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/api/state")
    def get_state():
        return jsonify(state.snapshot())

    @app.post("/api/reset")
    def reset():
        state.reset()
        return jsonify({"ok": True, "state": state.snapshot()})

    @app.post("/api/step")
    def apply_step():
        payload = request.get_json(silent=True) or {}
        simulate_failure = bool(payload.get("simulate_failure", False))
        try:
            result = state.apply_step(simulate_failure=simulate_failure)
        except EngineError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"result": result, "state": state.snapshot()})

    @app.post("/api/frame")
    def send_frame():
        payload = request.get_json(silent=True) or {}
        src = payload.get("src_switch")
        net = payload.get("network")
        if src not in SWITCHES:
            return jsonify({"ok": False,
                            "error": "src_switch 必须是 A 或 B"}), 400
        if net not in NETWORKS:
            return jsonify({"ok": False,
                            "error": "network 必须是 %s 之一" % "/".join(NET_ORDER)}), 400
        result = state.send_frame(src, net)
        return jsonify({"result": result, "state": state.snapshot()})

    @app.post("/api/sampling")
    def set_sampling():
        payload = request.get_json(silent=True) or {}
        if "enabled" not in payload or not isinstance(payload["enabled"], bool):
            return jsonify({"ok": False, "error": "enabled 必须是布尔值"}), 400
        result = state.set_sampling(payload["enabled"])
        return jsonify({"result": result, "state": state.snapshot()})

    @app.post("/api/mirror/read")
    def read_mirror():
        try:
            copy = state.read_mirror()
        except EngineError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "copy": copy, "state": state.snapshot()})

    @app.errorhandler(404)
    def not_found(_err):
        return jsonify({"ok": False, "error": "not found"}), 404

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
