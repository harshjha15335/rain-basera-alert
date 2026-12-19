"""Static checks on statemachine/dispatch.asl.json: graph, escalation and token handling."""

from __future__ import annotations

import json
import re

from rb_shared.models import MIN_VOLUNTEERS

from .conftest import ROOT

ASL_TEXT = (ROOT / "statemachine" / "dispatch.asl.json").read_text(encoding="utf-8")
ASL = json.loads(ASL_TEXT)
STATES = ASL["States"]


def _targets(state: dict) -> set[str]:
    out = {state[k] for k in ("Next", "Default") if k in state}
    out |= {c["Next"] for c in state.get("Catch", [])}
    out |= {c["Next"] for c in state.get("Choices", [])}
    return out


def _reachable(start: str) -> set[str]:
    seen, todo = set(), [start]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(_targets(STATES[name]))
    return seen


def test_every_transition_targets_a_real_state_and_nothing_is_orphaned():
    for name, state in STATES.items():
        assert _targets(state) <= set(STATES), name
    assert _reachable(ASL["StartAt"]) == set(STATES)


def test_every_path_ends_in_done():
    for name, state in STATES.items():
        if state["Type"] in ("Succeed", "Fail"):
            continue
        assert _targets(state), f"{name} is a dead end"
        assert "Done" in _reachable(name), name


def test_substitutions_match_the_template():
    used = set(re.findall(r"\$\{(\w+)\}", ASL_TEXT))
    template = (ROOT / "template.yaml").read_text(encoding="utf-8")
    block = template.split("DefinitionSubstitutions:", 1)[1].split("Tracing:", 1)[0]
    assert used == set(re.findall(r"^\s+(\w+):", block, re.M))


def test_ack_waits_for_a_task_token_with_the_cfg_timeout():
    ack = STATES["AwaitAck"]
    assert ack["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
    assert ack["TimeoutSecondsPath"] == "$.cfg.ackTimeoutSeconds"
    assert ack["Parameters"]["Payload"]["taskToken.$"] == "$$.Task.Token"
    assert ack["Parameters"]["Payload"]["stage"] == "ACK"
    caught = {e for c in ack["Catch"] for e in c["ErrorEquals"]}
    assert {"States.Timeout", "Declined", "Undeliverable"} <= caught
    assert {c["Next"] for c in ack["Catch"]} == {"NextVolunteer"}


def test_escalation_tries_each_volunteer_then_the_coordinator():
    choice = STATES["HaveMoreVolunteers"]
    (rule,) = choice["Choices"]
    assert (rule["Variable"], rule["NumericLessThan"], rule["Next"]) == (
        "$.attempt",
        MIN_VOLUNTEERS,
        "PickVolunteer",
    )
    assert choice["Default"] == "MarkUnclaimed"
    assert STATES["MarkUnclaimed"]["Next"] == "AlertCoordinator"
    assert STATES["AlertCoordinator"]["Parameters"]["Payload"]["stage"] == "COORDINATOR"
    assert "taskToken.$" not in STATES["AlertCoordinator"]["Parameters"]["Payload"]
    assert "States.MathAdd($.attempt, 1)" in json.dumps(STATES["NextVolunteer"])
    assert "States.ArrayGetItem($.cfg.volunteers, $.attempt)" in json.dumps(STATES["PickVolunteer"])


def test_delivery_waits_with_its_own_timeout_and_marks_overdue():
    deliver = STATES["AwaitDelivered"]
    assert deliver["Resource"].endswith("waitForTaskToken")
    assert deliver["TimeoutSecondsPath"] == "$.cfg.deliverTimeoutSeconds"
    assert {c["Next"] for c in deliver["Catch"]} == {"MarkOverdue"}


def test_bedrock_failure_falls_back_to_a_static_brief():
    brief = STATES["GenerateBrief"]
    assert (
        brief["Catch"][0]["ErrorEquals"] == ["States.ALL"] and brief["Catch"][0]["Next"] == "UseStaticBrief"
    )
    assert STATES["UseStaticBrief"]["Next"] == STATES["GenerateBrief"]["Next"]


def test_the_state_machine_never_writes_a_task_token_to_dynamodb():
    """Only NotifyVolunteerFn stores tokens; the state machine never puts one in an item or a log."""
    for name, state in STATES.items():
        if state.get("Resource", "").startswith("arn:aws:states:::dynamodb"):
            assert "Task.Token" not in json.dumps(state), name


def test_final_statuses_are_written():
    written = {
        name: state["Parameters"]["ExpressionAttributeValues"][":s"]["S"]
        for name, state in STATES.items()
        if state.get("Resource") == "arn:aws:states:::dynamodb:updateItem"
    }
    assert written == {
        "MarkDispatching": "DISPATCHING",
        "MarkUnclaimed": "ESCALATED_UNCLAIMED",
        "MarkAcked": "ACKED",
        "MarkDelivered": "DELIVERED",
        "MarkOverdue": "DELIVERY_OVERDUE",
    }
