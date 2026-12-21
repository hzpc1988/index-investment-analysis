# -*- coding: utf-8 -*-
"""v409：WorkBuddy 固定总开关按序执行、失败即停、preflight提示码2可继续。"""
import workbuddy_gate as G


def test_gate_runs_full_sequence_and_accepts_preflight_warning():
    calls = []
    def runner(args):
        calls.append(args)
        if args[0] == "preflight.py":
            return 2, "仅提示", ""
        return 0, "ok", ""
    res = G.run_gate(runner=runner, quiet=True)
    assert res["ok"] is True
    assert [s["name"] for s in res["steps"]] == [
        "update", "install", "release_verify", "preflight"]
    assert [c[0] for c in calls] == [
        "workbuddy_update.py", "install.py", "release_verify.py", "preflight.py"]
    assert calls[1] == ["install.py", "--register-only"]


def test_gate_stops_immediately_on_failure_and_returns_nonzero_state():
    calls = []
    def runner(args):
        calls.append(args[0])
        return (1, "boom-stdout", "boom-stderr") if args[0] == "install.py" else (0, "", "")
    res = G.run_gate(runner=runner, quiet=True)
    assert res["ok"] is False
    assert calls == ["workbuddy_update.py", "install.py"]
    assert [s["name"] for s in res["steps"]] == ["update", "install"]
    assert res["steps"][-1]["ok"] is False


def test_gate_token_restore_and_hk_probe_order():
    steps = G.build_steps(token_file="C:/private/token.txt", hk=True)
    names = [s["name"] for s in steps]
    assert names == ["update", "install", "release_verify", "token_restore", "preflight", "hk_probe"]
    assert steps[3]["args"][:2] == ["token_restore.py", "--from-file"]
    assert steps[-1]["args"] == ["token_probe.py", "--area", "hk"]


def test_gate_hk_failure_stops_after_gate_passes():
    calls = []
    def runner(args):
        calls.append(args[0])
        return (403, "", "无港股额度") if args[0] == "token_probe.py" else (0, "", "")
    res = G.run_gate(hk=True, runner=runner, quiet=True)
    assert res["ok"] is False
    assert calls[-1] == "token_probe.py"


def test_gate_json_mode_preserves_failure_diagnostics_and_warnings():
    def fail(args):
        return 1, "raw-out", "raw-err"
    res = G.run_gate(runner=fail, quiet=True)
    assert res["ok"] is False
    assert res["steps"][0]["stdout"] == "raw-out"
    assert res["steps"][0]["stderr"] == "raw-err"
    def warn(args):
        return (2, "only-warning", "") if args[0] == "preflight.py" else (0, "", "")
    res2 = G.run_gate(runner=warn, quiet=True)
    assert res2["ok"] is True
    assert "only-warning" in res2["steps"][-1]["warnings"]
