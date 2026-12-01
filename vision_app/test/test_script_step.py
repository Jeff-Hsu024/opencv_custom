"""Script step tests: builder compilation, runtime dispatch, proof, runner."""
import json

import pytest

from vision_app.definition_core import legacy_proof
from vision_app.mcp_server import VisionMcpServer
from vision_app.recorder import Recorder
from vision_app.runtime import WorkflowRuntime
from vision_app.scripts import ScriptError, SubprocessScriptRunner, put_script
from vision_app.store import FrameStore
from vision_app.workflow import WorkflowBuilder, WorkflowError
from test_workflow import Platform, call

PROFILE = {"package": "com.example.app", "version_code": 1, "rotation": 1,
           "locale": "zh-Hant-TW", "ui_mode": "0x21"}
RID = "run_" + "b" * 32
SCRIPT_SOURCE = b"import json,sys\nprint(json.dumps({'status':'completed','detail':{}}))\n"


@pytest.fixture
def recorded_mixed(tmp_path):
    """Two-page session: click a->b recorded; a PASS annotation also on the
    page-A snapshot so a script step b->a can be compiled."""
    platform = Platform()
    server = VisionMcpServer(tmp_path, platform_factory=lambda _: platform)
    rec = Recorder(server.store)
    sid = rec.start("explore", "two pages", "dev")["session_id"]

    def op(tool, **args):
        r = call(server, tool, session_id=sid, **args)
        assert r["ok"], r
        return r

    a = op("snapshot", device="dev")
    fid = a["frame"]["frame_id"]
    op("assets_register", name="button", frame_id=fid, region=[80, 60, 100, 80])
    find = op("find", frame_id=fid, target="button", all=True, threshold=0.98)
    click = op("click", device="dev", ref=find["matches"][0]["ref_id"], max_age_seconds=15)
    wait = op("wait", device="dev", mode="changed", baseline_frame_id=fid, timeout=5)
    z = op("snapshot", device="dev")
    ann_b = rec.annotate(sid, z["event_id"],
                         {"state": "page B", "observation": "page B visible", "verification": "PASS"})
    ann_a = rec.annotate(sid, a["event_id"],
                         {"state": "page A", "observation": "page A visible", "verification": "PASS"})
    rec.transition(sid, "stop")
    sha = put_script(server.store, SCRIPT_SOURCE)["sha256"]
    states = [{"id": "a", "label": "page A", "event_id": a["event_id"], "region": [2, 2, 35, 30], "threshold": 0.98},
              {"id": "b", "label": "page B", "event_id": z["event_id"], "region": [2, 2, 35, 30], "threshold": 0.98}]
    click_step = {"from": "a", "to": "b", "pre_event_id": a["event_id"], "find_event_id": find["event_id"],
                  "action_event_id": click["event_id"], "wait_event_id": wait["event_id"],
                  "post_event_id": z["event_id"], "annotation_id": ann_b["annotation_id"]}
    script_step = {"from": "b", "to": "a",
                   "script": {"name": "go-back", "sha256": sha, "timeout_seconds": 60,
                              "post_timeout_seconds": 30},
                   "annotation_id": ann_a["annotation_id"]}
    mixed = {"name": "mixed", "goal": "click then script back", "states": states,
             "steps": [click_step, script_step], "excluded_actions": []}
    script_only = {"name": "script only", "goal": "script drives", "states": states,
                   "steps": [{"from": "a", "to": "b",
                              "script": {"name": "go-fwd", "sha256": sha, "timeout_seconds": 60,
                                         "post_timeout_seconds": 30},
                              "annotation_id": ann_b["annotation_id"]}],
                   "excluded_actions": [{"event_id": click["event_id"], "reason": "script drives instead"}]}
    return server, platform, sid, mixed, script_only, sha


def _runtime(server, platform, script_runner):
    platform.state = 0
    clock = [0.]
    return WorkflowRuntime(server.store, observation=server.obs, actions=server.actions,
                           probe=lambda device, package: dict(PROFILE),
                           clock=lambda: clock[0], sleep=lambda dt: clock.__setitem__(0, clock[0] + dt),
                           script_runner=script_runner)


def _flip_runner(platform, status="completed"):
    def runner(store_dir, sha, ctx, timeout):
        platform.state = 1 - platform.state
        return {"status": status, "detail": {}, "exit_code": 0, "duration_ms": 1,
                "stdout_tail": "", "stderr_tail": ""}
    return runner


# ---------------------------------------------------------------- store
def test_put_script_validates_and_is_idempotent(tmp_path):
    store = FrameStore(tmp_path)
    one = put_script(store, SCRIPT_SOURCE)
    two = put_script(store, SCRIPT_SOURCE)
    assert one == two and len(one["sha256"]) == 64
    with pytest.raises(ScriptError):
        put_script(store, b"def broken(:\n")
    with pytest.raises(ScriptError):
        put_script(store, b"")
    bom = put_script(store, b"\xef\xbb\xbf" + SCRIPT_SOURCE)
    assert bom["sha256"] != one["sha256"]


def test_script_put_mcp_tool(recorded_mixed):
    server, *_ = recorded_mixed
    r = call(server, "script_put", source=SCRIPT_SOURCE.decode())
    assert r["ok"] and len(r["result"]["sha256"]) == 64


# ---------------------------------------------------------------- builder
def test_build_mixed_plan_with_script_step(recorded_mixed):
    server, platform, sid, mixed, _, sha = recorded_mixed
    item = WorkflowBuilder(server.store).build(sid, mixed)
    d = item["definition"]
    assert d["validation"]["status"] == "offline_pass"
    action = d["steps"][1]["action"]
    assert action["kind"] == "script" and action["script_sha256"] == sha
    assert action["name"] == "go-back" and action["timeout_seconds"] == 60
    assert d["steps"][1]["postcondition"]["kind"] == "state_guard"
    assert any("Script steps execute external code" in line for line in d["limitations"])
    # Rebuild is deterministic: same plan -> same workflow id.
    again = WorkflowBuilder(server.store).build(sid, mixed)
    assert again["workflow_id"] == item["workflow_id"]


def test_build_script_only_plan(recorded_mixed):
    server, platform, sid, _, script_only, sha = recorded_mixed
    item = WorkflowBuilder(server.store).build(sid, script_only)
    d = item["definition"]
    assert d["validation"]["status"] == "offline_pass"
    assert d["steps"][0]["action"]["kind"] == "script"
    assert d["initial_state"] == "a" and d["final_state"] == "b"


def test_build_rejects_unknown_script(recorded_mixed):
    server, platform, sid, mixed, _, _ = recorded_mixed
    mixed["steps"][1]["script"]["sha256"] = "0" * 64
    with pytest.raises(WorkflowError):
        WorkflowBuilder(server.store).build(sid, mixed)


def test_build_rejects_missing_annotation(recorded_mixed):
    server, platform, sid, mixed, _, _ = recorded_mixed
    mixed["steps"][1]["annotation_id"] = "ann_missing"
    with pytest.raises(WorkflowError):
        WorkflowBuilder(server.store).build(sid, mixed)


# ---------------------------------------------------------------- runtime
def test_run_mixed_workflow_and_proof(recorded_mixed):
    server, platform, sid, mixed, _, _ = recorded_mixed
    wid = WorkflowBuilder(server.store).build(sid, mixed)["workflow_id"]
    rt = _runtime(server, platform, _flip_runner(platform))
    binding = rt.qualify(wid, "dev", PROFILE)
    result = rt.run(binding["binding_id"], RID)
    assert result["status"] == "completed" and result["completed_steps"] == 2, result
    step = result["steps"][1]
    assert step["status"] == "verified" and step["target"] is None
    receipt = step["action_receipt"]
    assert receipt["action"] == "script" and receipt["source"]["mode"] == "script"
    assert receipt["verified"] is False
    proof, run, _ = legacy_proof(rt, wid, RID)
    assert proof["run_id"] == RID


def test_run_script_first_step_qualify_and_proof(recorded_mixed):
    server, platform, sid, _, script_only, _ = recorded_mixed
    wid = WorkflowBuilder(server.store).build(sid, script_only)["workflow_id"]
    rt = _runtime(server, platform, _flip_runner(platform))
    binding = rt.qualify(wid, "dev", PROFILE)
    assert binding["first_target_score"] is None
    result = rt.run(binding["binding_id"], RID)
    assert result["status"] == "completed" and result["completed_steps"] == 1, result
    proof, run, _ = legacy_proof(rt, wid, RID)
    assert proof["run_id"] == RID


def test_run_script_needs_agent(recorded_mixed):
    server, platform, sid, _, script_only, _ = recorded_mixed
    wid = WorkflowBuilder(server.store).build(sid, script_only)["workflow_id"]
    rt = _runtime(server, platform, _flip_runner(platform, status="needs_agent"))
    binding = rt.qualify(wid, "dev", PROFILE)
    result = rt.run(binding["binding_id"], RID)
    assert result["status"] == "needs_agent"
    assert result["reason"]["code"] == "SCRIPT_NEEDS_AGENT", result


def test_run_script_wrong_destination_times_out(recorded_mixed):
    server, platform, sid, _, script_only, _ = recorded_mixed
    wid = WorkflowBuilder(server.store).build(sid, script_only)["workflow_id"]

    def lazy_runner(store_dir, sha, ctx, timeout):
        return {"status": "completed", "detail": {}, "exit_code": 0, "duration_ms": 1,
                "stdout_tail": "", "stderr_tail": ""}

    rt = _runtime(server, platform, lazy_runner)
    binding = rt.qualify(wid, "dev", PROFILE)
    result = rt.run(binding["binding_id"], RID)
    assert result["status"] == "needs_agent"
    assert result["reason"]["code"] == "POSTCONDITION_TIMEOUT", result


# ---------------------------------------------------------------- runner
def test_subprocess_runner_completed(tmp_path):
    store = FrameStore(tmp_path)
    sha = put_script(store, SCRIPT_SOURCE)["sha256"]
    out = SubprocessScriptRunner()(tmp_path, sha, {"device": "dev"}, 30)
    assert out["status"] == "completed" and out["exit_code"] == 0


def test_subprocess_runner_timeout(tmp_path):
    store = FrameStore(tmp_path)
    sha = put_script(store, b"import time\ntime.sleep(30)\n")["sha256"]
    out = SubprocessScriptRunner()(tmp_path, sha, {"device": "dev"}, 1)
    assert out["status"] == "failed" and out["detail"]["code"] == "SCRIPT_TIMEOUT"


def test_subprocess_runner_protocol_and_exit(tmp_path):
    store = FrameStore(tmp_path)
    garbage = put_script(store, b"print('hello')\n")["sha256"]
    out = SubprocessScriptRunner()(tmp_path, garbage, {"device": "dev"}, 30)
    assert out["status"] == "failed" and out["detail"]["code"] == "SCRIPT_PROTOCOL"
    boom = put_script(store, b"import sys\nsys.exit(3)\n")["sha256"]
    out = SubprocessScriptRunner()(tmp_path, boom, {"device": "dev"}, 30)
    assert out["status"] == "failed" and out["detail"]["code"] == "SCRIPT_EXIT_NONZERO"
