"""Generate Task 6 qualification evidence with the formal service and pinned Lean CLI.

The companion checkout consumes this test driver when regenerating its offline fixtures.
"""
import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from maths_ai.formal.admission import admit_goal
from maths_ai.formal.artifacts import ArtifactStore
from maths_ai.formal.backends import VerifyOutcome, mcts_outcome
from maths_ai.formal.contract import FormalSearchRequest, FormalReplayRequest
from maths_ai.formal.deployments import DeploymentRegistry
from maths_ai.formal.service import FormalService, environment_hash
from maths_ai.formal.progress_artifacts import progress_snapshot
from maths_ai.formal.tests.test_formal_api import REGISTRY, _request
from maths_ai.gnn_inference.tests.test_obligation_progress import LOCALS, PIN, conjunction, lean
from maths_ai.hybrid_reasoner.search_results import record_view


class ControlledBackend:
    supports_universes = False

    def ready(self):
        return True

    def imports(self):
        return ["Init"]

    def environment_manifest(self):
        return {"toolchain": PIN, "transport": "controlled-lean-cli", "imports": self.imports()}

    async def settled(self):
        pass

    async def run(self, task, *, profile, selection, max_steps, timeout_s):
        target = task.display_goal
        graph = await conjunction(max_steps, target=target, alternatives=target == "P ∧ P")
        record = SimpleNamespace(outcome="solved" if graph.is_solved() else "unsolved", worker_id=0,
                                 queue_wait_s=0, search_s=0, exception_category=None, resource=None,
                                 failure=None, result=SimpleNamespace(graph=graph, observations=(), draws=lambda: 0))
        view = record_view(record)
        pages = ArtifactStore(Path(task.progress_directory), max_bytes=512 if target == "P ∧ P" else 8192)
        view.update(progress_snapshot(graph, task.progress_namespace, pages, pages.max_bytes))
        return mcts_outcome(view)

    async def verify(self, certificate, *, statement, max_steps, timeout_s):
        artifact = certificate["artifact"]
        assert artifact["statement"]["expression"] == statement["expression"]
        steps = artifact["steps"]
        assert 0 < len(steps) <= max_steps
        # Controlled fixtures use these complete commands; enforce the allowlist
        # before embedding any text in an independent Lean file.
        allowed = {"constructor", "apply And.intro", "exact hp", "exact hq"}
        commands = [step["tactic"] for step in steps]
        assert all(cmd in allowed for cmd in commands)
        script = "\n  ".join(["intro " + " ".join(statement["local_names"]), *commands])
        source = f"theorem offlineReplay : {statement['expression']} := by\n  {script}\n#print axioms offlineReplay\n"
        code, message = lean(source)
        passed = not code and "does not depend on any axioms" in message
        return VerifyOutcome("verified" if passed else "rejected", None if passed else message,
                             len(steps), self.environment_manifest(),
                             {"session": "fresh-controlled-lean-cli", "sorry_detected": False,
                              "source": source, "kernel_output": message, "exit_code": code})


async def generate(mode, folder, spec):
    backend = ControlledBackend()
    service = FormalService(registry=DeploymentRegistry.from_dict(REGISTRY), state_dir=folder,
                            backends={"mcts-actor-critic": backend})
    env_id = "mathlib-4.10-rc1"
    env_hash = environment_hash(env_id, backend.environment_manifest())
    try:
        if mode == "replay":
            return await service.replay(FormalReplayRequest.model_validate(spec))
        target = spec["target"]
        request = _request(env_hash, input={"kind": "goal", "goal_text": target, "universe_levels": [],
                                            "hypotheses": [f"{n} : {t}" for n,t in LOCALS]},
                           budget={"max_steps": spec["steps"], "wall_clock_ms": 20000},
                           **spec.get("lease", {}))
        model = FormalSearchRequest.model_validate(request)
        if mode == "prepare":
            task = admit_goal(model.input, store=service.artifacts, imports=backend.imports(),
                              environment={"environment_hash": env_hash, "environment_id": env_id})
            return {"request": request, "source": service.artifacts.get(task.source_artifact_hash).hex()}
        await service.start(model)
        await service._tasks[model.run_id]
        snapshot = service.get(model.run_id)
        assert snapshot["disposition"] in ("budget-exhausted", "proved-pending-replay"), snapshot
        root = service.artifacts.root
        return {"binding": {"format": "persistent-atp-formal-v2-binding-v1", "request": request,
                            "snapshot": snapshot},
                "artifacts": {"sha256:" + path.name: path.read_bytes().hex()
                              for path in root.glob("*/*") if path.is_file()}}
    finally:
        await service.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "search", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("spec", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = asyncio.run(generate(args.mode, args.folder, json.loads(args.spec.read_text())))
    args.output.write_text(json.dumps(result, ensure_ascii=False))
