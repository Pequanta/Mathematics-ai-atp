"""The frozen source probe keeps each wire exchange even when qualification fails."""
import io
import json
from pathlib import Path
import runpy
import urllib.error
import urllib.request

import pytest

PROBE = Path(__file__).resolve().parents[3] / "docker/frozen-gnn/qualify.py"


@pytest.mark.parametrize("failure", ["rejected", "http-error", "malformed", "no-response", None])
def test_raw_evidence_survives_replay_failure(tmp_path, monkeypatch, failure):
    probe = runpy.run_path(str(PROBE))
    evidence = tmp_path / "provider-control"
    wire = {}
    model = json.loads(PROBE.with_name("deployments.json").read_bytes())["deployments"][probe["DEPLOYMENT"]]["model"]
    active = {"library": {"import_closure_sha256": {"Init": "a", "Mathlib": "b"}}}
    env = probe["digest"](json.dumps({"environment_id": "local", "manifest": active},
                                    sort_keys=True, separators=(",", ":")).encode())
    cap = dict(available=True, inputs=["source"], model=model, environment_id="local", environment_hash=env,
               profile_config_hashes={probe["PROFILE"]: "profile-hash"})
    resolved = dict(deployment_id=probe["DEPLOYMENT"], profile=probe["PROFILE"], model=model,
                    environment_hash=env, profile_config_hash="profile-hash")
    artifacts = {}

    def artifact(value):
        raw = json.dumps(value).encode()
        key = probe["digest"](raw)
        artifacts[key] = raw
        return key

    def response(name, body):
        wire[name] = json.dumps(body, indent=2).encode() + b"\n"
        return io.BytesIO(wire[name])

    def urlopen(request, timeout):
        path = request.selector
        if path == "/formal-capabilities":
            return io.BytesIO(json.dumps({"deployments": {probe["DEPLOYMENT"]: cap}}).encode())
        if path == "/ready?include_environment=1":
            return io.BytesIO(json.dumps({"backends": {"accepted-gnn": {"formal_environment": active}}}).encode())
        if path == "/formal-artifacts":
            return io.BytesIO(json.dumps({"artifact_hash": probe["digest"](request.data)}).encode())
        if path.startswith("/formal-artifacts/"):
            assert (evidence / "search.json").read_bytes() == wire["search"]
            return io.BytesIO(artifacts[path.split("/")[-1]])
        if path == "/formal-search/start":
            assert (evidence / "admission-request.json").read_bytes() == request.data
            return response("admission", {"status": "admitting"})
        if path.startswith("/formal-search/"):
            assert (evidence / "admission.json").read_bytes() == wire["admission"]
            original = json.loads((evidence / "admission-request.json").read_bytes())["input"]
            target = {"declaration": original["declaration"]}
            cert = artifact({"native_target": target})
            source = original["artifact_hash"]
            manifest = artifact(dict(input=original, native_target=target, source_artifact_hash=source, environment_hash=env))
            return response("search", dict(status="finished", disposition="proved-pending-replay", resolved=resolved,
                result={"certificate": {"artifact_hash": cert}}, source_artifact_hash=source, input_artifact_hash=manifest))
        assert path == "/formal-replay"
        assert (evidence / "replay-request.json").read_bytes() == request.data
        assert (evidence / "search.json").read_bytes() == wire["search"]
        if failure == "no-response":
            raise TimeoutError("connection lost")
        if failure == "http-error":
            wire["replay"] = b'{"detail":"worker unavailable"}\n'
            raise urllib.error.HTTPError(request.full_url, 503, "unavailable", {}, io.BytesIO(wire["replay"]))
        if failure == "malformed":
            wire["replay"] = b"truncated response"
            return io.BytesIO(wire["replay"])
        return response("replay", dict(json.loads(request.data), status=failure or "verified",
            verification_cost={"session": "fresh-native-compilation", "sorry_detected": False, "axiom_audit": {"status": "passed"}}))

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    if failure is None:
        result = probe["qualify"](evidence)
        assert result["passed"]
        for stage in ("admission", "search", "replay"):
            assert result[stage] == json.loads(wire[stage])
    else:
        error = {"http-error": urllib.error.HTTPError, "no-response": TimeoutError,
                 "malformed": json.JSONDecodeError, "rejected": ValueError}[failure]
        with pytest.raises(error):
            probe["qualify"](evidence)
    for stage, raw in wire.items():
        assert (evidence / (stage + ".json")).read_bytes() == raw
    assert (evidence / "replay.json").exists() == (failure != "no-response")
