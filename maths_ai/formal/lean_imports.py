"""Content identity of the compiled imports resolved by a pinned Lean process."""
import hashlib
import json
import subprocess
from functools import lru_cache
from pathlib import Path


_IMPORTS = """
import Lean
open Lean
#eval show IO Unit from do
  initSearchPath (← getBuildDir)
  let some raw ← IO.getEnv "ATP_CLOSURE_IMPORTS" | throw <| IO.userError "missing imports"
  let names ← IO.ofExcept <| (Json.parse raw).bind (fromJson? (α := Array String))
  let roots ← names.mapM fun root => do
    let (_, closure) ← (importModulesCore #[{module := root.toName}]).run
    let entries ← closure.moduleNames.mapM fun n => do
      return (toString n, (← findOLean n).toString)
    return (root, entries)
  IO.println (toJson roots).compress
"""


@lru_cache(maxsize=16384)
def _file_digest(path, identity):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def import_closure_digests(lean, imports, *, env, cwd, timeout):
    """Compare module names and bytes across installations with different paths."""
    result = subprocess.run([lean, '--stdin'], input=_IMPORTS, text=True, cwd=cwd,
        env={**env, 'ATP_CLOSURE_IMPORTS': json.dumps(imports)}, capture_output=True, timeout=timeout)
    if result.returncode:
        raise ValueError('Lean could not resolve its compiled import closure: ' + (result.stderr or result.stdout)[-512:])
    roots = {}
    for root, entries in json.loads(result.stdout):
        modules = {}
        for name, filename in entries:
            path = Path(filename)
            if not path.is_absolute():
                path = Path(cwd or Path.cwd(), path)
            stat = path.stat()
            # Re-stat even on cache hits, including timestamp-preserving writes.
            identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            modules[name] = _file_digest(path, identity)
        if root not in modules:
            raise ValueError('Lean returned an incomplete compiled import closure')
        raw = json.dumps(modules, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
        roots[root] = hashlib.sha256(raw).hexdigest()
    if set(roots) != set(imports):
        raise ValueError('Lean returned a different set of imports')
    return roots
