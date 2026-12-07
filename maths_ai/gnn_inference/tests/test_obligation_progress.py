"""Controlled conjunction searches on pinned Lean, with an optional native Pantograph run."""
import asyncio
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from pantograph_async import CertificateReceipt, CertificationResult, StartedGoal

from maths_ai.gnn_inference.tests.snapshot_fake import FakeSnapshotScope, Spec, Step
from maths_ai.hybrid_reasoner.mcts_diagnostics import ScriptedSearchReasoner
from maths_ai.hybrid_reasoner.obligation_progress import capture_progress
from maths_ai.hybrid_reasoner.pantograph_model_sexpr import create_model_sexpr_client
from maths_ai.lean_replay import render_replay, seed_from_text

LOCALS = (("P", "Prop"), ("Q", "Prop"), ("hp", "P"), ("hq", "Q"))
BINDERS = " ".join(f"({name} : {ty})" for name, ty in LOCALS)
PIN = (Path(__file__).resolve().parents[3] / "lean_project/lean-toolchain").read_text().strip()
NAMESPACE = "progress/fr-1/attempt-1"


def lean(source):
    run = subprocess.run(["lean", "--stdin"], input=source, text=True, capture_output=True, timeout=30,
                         env={**os.environ, "ELAN_TOOLCHAIN": PIN})
    return run.returncode, run.stdout + run.stderr


def checked_proof(target, commands):
    script = "\n  ".join(commands)
    source = f"theorem progressProof {BINDERS} : {target} := by\n  {script}\n#print axioms progressProof\n"
    code, message = lean(source)
    assert not code and "does not depend on any axioms" in message, (source, message)
    return source


@cache
def transition(target, command):
    observer = """import Lean
open Lean Elab Tactic Meta
elab "observe " cmd:tactic : tactic => do
  evalTactic cmd
  let targets ← (← getGoals).mapM fun g => g.withContext do
    return (← ppExpr (← g.getType)).pretty
  logInfo m!"CHILDREN {(toJson targets).compress}"
"""
    source = (observer + f"example {BINDERS} : {target} := by\n  observe {command}\n"
              "  all_goals first | assumption | constructor <;> assumption\n")
    code, output = lean(source)
    if code:
        return None
    record, = [line[9:] for line in output.splitlines() if line.startswith("CHILDREN ")]
    return Step(children=tuple(Spec(child) for child in json.loads(record)))


class LeanScope(FakeSnapshotScope):
    """Test transport for these independent propositional goals. Lean executes all tactics."""
    def __init__(self, seed, target):
        super().__init__(lambda spec, command: transition(spec.target, command),
                         roots={render_replay(seed).expression: Spec(target, LOCALS)})
        self.target = target
        self.paths = {}

    async def apply_tactic(self, state, tactic, *, goal_index=0):
        result = await super().apply_tactic(state, tactic, goal_index=goal_index)
        path = self.paths.get(state.handle.state_id, ())
        self.paths[result.handle.state_id] = path if isinstance(state, StartedGoal) else (*path, tactic)
        return result

    async def certify(self, state, *, max_heartbeats=None):
        if state.goals:
            return CertificationResult("incomplete", "remaining goals", None)
        source = checked_proof(self.target, self.paths[state.handle.state_id])
        digest = lambda text: hashlib.sha256(text.encode()).hexdigest()
        receipt = CertificateReceipt(self._snapshot(state).root, (), digest(self.target), digest(source),
                                     digest(PIN), PIN, (), ())
        return CertificationResult("certified", None, receipt)


class LeanClient:
    pid = None

    def __init__(self, seed, target):
        self.seed, self.target = seed, target

    def state_scope(self):
        return LeanScope(self.seed, self.target)

    async def aclose(self):
        pass  # Every Lean subprocess exits before its transition returns.


class ControlledSearch(ScriptedSearchReasoner):
    # This fixture's CLI transport does not use the production companion REPL.
    def _environment(self, result):
        if isinstance(self.executor.server, LeanClient):
            return {"lean": PIN, "transport": "controlled-lean-cli"}
        return super()._environment(result)


async def conjunction(steps, *, target="P ∧ Q", client=None, alternatives=False):
    seed = seed_from_text(goal=target, hypotheses=[f"{name} : {ty}" for name, ty in LOCALS])
    script = {target: [("constructor", 0.7)], "P": [("exact hp", 1.0)], "Q": [("exact hq", 1.0)]}
    if alternatives:
        script[target].append(("apply And.intro", 0.3))
    reasoner = ControlledSearch(client or LeanClient(seed, target), script, selection_policy="puct",
                                num_simulations=20, sim_batch_size=1, top_k_tactics=2)
    return await reasoner.prove(seed, max_tactic_steps=steps)


async def check_conjunction(client=None):
    partial = await conjunction(3, client=client)
    doc = capture_progress(partial, NAMESPACE)
    root, left, right = doc["goals"]
    split, leaf = doc["applications"]
    assert [(c["slot"], c["goal"]) for c in split["children"]] == [(0, left["id"]), (1, right["id"])]
    assert [g["target"] for g in (left, right)] == ["P", "Q"]
    assert all(g["hypotheses"] == root["hypotheses"] for g in (left, right))
    assert left["selected_application"] == leaf["id"] and leaf["command"] == "exact hp"
    assert root["selected_application"] is right["selected_application"] is doc["replay"] is None
    assert partial.end_reason.value == "step_budget"
    complete = capture_progress(await conjunction(16, client=client), NAMESPACE)
    assert [s["command"] for s in complete["replay"]["steps"]] == ["constructor", "exact hp", "exact hq"]
    repeated = capture_progress(await conjunction(20, target="P ∧ P", alternatives=True, client=client), NAMESPACE)
    root_apps = [a for a in repeated["applications"] if a["source"] == repeated["root"]]
    assert len(root_apps) == 2
    children = [c["goal"] for app in root_apps for c in app["children"]]
    assert len(set(children)) == 4
    chosen, *leaves = repeated["replay"]["steps"]
    split = next(a for a in root_apps if a["id"] == chosen["application"])
    assert [s["goal"] for s in leaves] == [c["goal"] for c in split["children"]]


def test_controlled_progress_with_pinned_lean():
    asyncio.run(check_conjunction())


def test_cancelled_search_retains_only_its_observed_children(tmp_path):
    from maths_ai.api.runtime_backend import LiveBackend

    class Interrupted(ControlledSearch):
        async def _propose_observable(self, graph, nodes, draws):
            if graph.edges:
                raise asyncio.CancelledError()
            return await super()._propose_observable(graph, nodes, draws)

    seed = seed_from_text(goal="P ∧ Q", hypotheses=[f"{n} : {t}" for n, t in LOCALS])
    reasoner = Interrupted(LeanClient(seed, "P ∧ Q"), {"P ∧ Q": [("constructor", 1.)]},
                           selection_policy="puct", num_simulations=12, sim_batch_size=1)
    retained = []
    reasoner._progress_observer = retained.append
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(reasoner.prove(seed, max_tactic_steps=10))
    graph, = retained
    backend = SimpleNamespace(_progress_graph=graph, config=SimpleNamespace(limits=SimpleNamespace(max_message_bytes=65536)))
    request = {"progress_namespace": NAMESPACE, "progress_directory": tmp_path}
    snapshot = LiveBackend.progress_snapshot(backend, request)
    assert snapshot["nodes"] == 3 and snapshot["edges"] == 1
    assert all(g["selected_application"] is None for g in snapshot["obligation_progress"]["goals"])
    assert LiveBackend.progress_snapshot(backend, request) == {}


@pytest.mark.pantograph_live
def test_controlled_progress_with_companion(live_env):
    async def run():
        async with await create_model_sexpr_client(live_env) as client:
            await check_conjunction(client)
    asyncio.run(run())
