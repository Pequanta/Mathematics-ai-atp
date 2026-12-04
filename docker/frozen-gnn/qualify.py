"""Run the source arm of the trained HTTP control against this container's worker."""
import argparse
import hashlib
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:8000"
DEPLOYMENT, PROFILE = "accepted-gnn-frozen", "frozen-best-first"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save_raw(path, raw):
    pending = path.with_suffix(".pending")
    pending.write_bytes(raw)
    pending.replace(path)


def http(path, data=None, *, record=None):
    content_type = "application/octet-stream"
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        content_type = "application/json"
    request = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": content_type})
    if record is not None and data is not None:
        save_raw(record.with_name(record.stem + "-request.json"), data)
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        if record is not None:
            with error:
                save_raw(record, error.read())
        raise
    if record is not None:
        save_raw(record, raw)
    return raw


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def artifact(key):
    raw = http("/formal-artifacts/" + key)
    require(digest(raw) == key, "artifact checksum differs")
    return json.loads(raw)


def qualify(evidence_dir=None):
    if evidence_dir is not None:
        evidence_dir.mkdir()

    def exchange(name, path, data=None):
        if evidence_dir is None:
            return json.loads(http(path, data))
        return json.loads(http(path, data, record=evidence_dir / name))

    caps = json.loads(http("/formal-capabilities"))
    cap = caps["deployments"][DEPLOYMENT]
    model = json.loads(Path(__file__).with_name("deployments.json").read_bytes())["deployments"][DEPLOYMENT]["model"]
    require(cap["available"] and "source" in cap["inputs"] and cap["model"] == model, "source worker/model unavailable")
    env = cap["environment_hash"]
    active = json.loads(http("/ready?include_environment=1"))["backends"]["accepted-gnn"]["formal_environment"]
    env_bytes = json.dumps({"environment_id": cap["environment_id"], "manifest": active},
                           sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    require(digest(env_bytes) == env and set(active["library"]["import_closure_sha256"]) == {"Init", "Mathlib"},
            "intake cannot bind the active Mathlib environment")
    proof = "frozen-control-" + uuid.uuid4().hex
    source = b"import Mathlib\nnamespace NativeHTTP\ntheorem goal (P : Prop) (h : P) : P := by exact DOES_NOT_EXIST\nend NativeHTTP\n"
    source_hash = json.loads(http("/formal-artifacts", source))["artifact_hash"]
    require(source_hash == digest(source), "uploaded source checksum differs")
    formal_input = {"kind": "source", "artifact_hash": source_hash, "declaration": "NativeHTTP.goal",
                    "starting_state": "binders-introduced"}
    run = proof + "/fr-1"
    request = {"protocol_version": 2, "proof_id": proof, "claim_id": proof + "/c-1",
               "formal_declaration_id": proof + "/fd-1", "run_id": run, "base_revision": 0,
               "lease_id": "frozen-control", "fencing_token": 1, "environment_id": cap["environment_id"],
               "environment_hash": env, "input": formal_input, "deployment_id": DEPLOYMENT,
               "backend": {"name": "accepted-gnn", "profile": PROFILE}, "model_bundle": {"tactic_model_artifact": model["tactic_model_artifact"]},
               "search_policy": {"deny_sorry": True}, "budget": {"max_steps": 48, "wall_clock_ms": 30000}}
    admission = exchange("admission.json", "/formal-search/start", request)
    deadline = time.monotonic() + 120
    while True:
        result = exchange("search.json", "/formal-search/" + run)
        if result["status"] in {"finished", "interrupted"}:
            break
        require(time.monotonic() < deadline, "source search timed out")
        time.sleep(.25)
    require(result["disposition"] == "proved-pending-replay", "source search ended with " + result["disposition"])
    resolved = result["resolved"]
    require(all(resolved[k] == v for k, v in dict(deployment_id=DEPLOYMENT, profile=PROFILE,
            environment_hash=env, model=model, profile_config_hash=cap["profile_config_hashes"][PROFILE]).items()),
            "source search resolution differs from selected deployment")
    manifest = artifact(result["input_artifact_hash"])
    cert_hash = result["result"]["certificate"]["artifact_hash"]
    certificate = artifact(cert_hash)
    require(result["source_artifact_hash"] == manifest["source_artifact_hash"] == source_hash
            and manifest["input"] == formal_input and manifest["environment_hash"] == env
            and manifest["native_target"]["declaration"] == formal_input["declaration"]
            and manifest["native_target"] == certificate["native_target"], "certificate targets a different declaration")
    expected = dict(run_id=run, certificate_hash=cert_hash, source_artifact_hash=source_hash,
                    input_artifact_hash=result["input_artifact_hash"], environment_hash=env)
    replay_request = dict(protocol_version=2, **expected, budget={"max_steps": 64, "wall_clock_ms": 15000})
    receipt = exchange("replay.json", "/formal-replay", replay_request)
    cost = receipt["verification_cost"]
    require(all(receipt[k] == v for k, v in expected.items()) and receipt["status"] == "verified"
            and cost["session"] == "fresh-native-compilation" and cost["sorry_detected"] is False
            and cost["axiom_audit"]["status"] == "passed", "independent source replay failed")
    return dict(passed=True, source=source.decode(), capabilities=caps, environment_manifest=active,
                request=request, admission=admission,
                search=result, manifest=manifest, certificate=certificate, replay=receipt)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, help="create this directory for the raw HTTP exchanges")
    print(json.dumps(qualify(parser.parse_args().evidence_dir), sort_keys=True))
