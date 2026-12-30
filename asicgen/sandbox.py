"""Runs reference models written by a language model.

Two layers. The parent only passes on source built from an allowlist of syntax, names and
attributes. The child then gives up the right to open any file or socket, and limits
memory (except on macOS) and time, before it executes the source. This file is also the
child's script, so it imports nothing from the package.
"""
import ast
import json
import re
import resource
import signal
import subprocess
import sys

MAX_SOURCE = 12_000
BUILTINS = ("abs all any bin bool dict divmod enumerate filter int isinstance len list map max min pow range "
            "reversed round set sorted str sum tuple zip property staticmethod").split()
METHODS = set("append appendleft pop popleft extend insert remove clear copy index count get items keys values "
              "update setdefault add discard reverse sort rotate bit_length bit_count value name join split zfill "
              "Random randrange randint random choice choices getrandbits shuffle sample uniform seed deque "
              "Enum IntEnum auto".split())
IMPORTS = {"random": {"random", "Random"}, "collections": {"deque"}, "enum": {"Enum", "IntEnum", "auto"},
           "typing": set()}
BANNED = (ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.AsyncFor, ast.AsyncFunctionDef, ast.Await, ast.Yield,
          ast.YieldFrom, ast.Global, ast.Nonlocal, ast.Delete, ast.Match, ast.NamedExpr)
HIDDEN = re.compile(r"__|^(gi|cr|ag|f|tb|co|func)_")


class ModelError(ValueError):
    """A problem in the source, worded for the model that wrote it."""


class _Clean(ast.NodeTransformer):
    """Drops annotations and allowed imports. The child supplies the imported names."""

    def visit_AnnAssign(self, n):
        self.generic_visit(n)
        return ast.copy_location(ast.Assign([n.target], n.value), n) if n.value else None

    def visit_arg(self, n):
        n.annotation = None
        return n

    def visit_FunctionDef(self, n):
        n.returns = None
        self.generic_visit(n)
        n.body = n.body or [ast.Pass()]
        return n

    def visit_ClassDef(self, n):
        self.generic_visit(n)
        n.body = n.body or [ast.Pass()]
        return n

    def visit_Import(self, n):
        if any(a.name not in IMPORTS or a.asname for a in n.names):
            raise ModelError("only random, collections.deque and enum may be imported, without renaming")

    def visit_ImportFrom(self, n):
        ok = IMPORTS.get(n.module or "", None)
        if n.level or ok is None or any(a.asname or n.module != "typing" and a.name not in ok for a in n.names):
            raise ModelError("only random, collections.deque and enum may be imported, without renaming")


def screen(source):
    """Return cleaned source, or raise ModelError."""
    if len(source) > MAX_SOURCE:
        raise ModelError("source too long")
    try:
        tree = _Clean().visit(ast.parse(source))
    except (SyntaxError, ValueError, RecursionError) as e:
        raise e if isinstance(e, ModelError) else ModelError(f"syntax error: {e}") from None
    nodes = list(ast.walk(tree))
    stored = {n.attr for n in nodes if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
    stored |= {n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    stored |= {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    for n in nodes:
        if isinstance(n, BANNED):
            raise ModelError(f"{type(n).__name__} is not allowed")
        if isinstance(n, ast.Attribute) and (HIDDEN.search(n.attr) or n.attr not in METHODS | stored):
            raise ModelError(f"attribute .{n.attr} is not allowed")
        if isinstance(n, ast.Name) and HIDDEN.search(n.id):
            raise ModelError(f"name {n.id} is not allowed")
        if isinstance(n, ast.FunctionDef) and n.name != "__init__" and HIDDEN.search(n.name):
            raise ModelError(f"method {n.name} is not allowed")
        if isinstance(n, ast.ClassDef) and n.keywords:
            raise ModelError("class keywords are not allowed")
    if not any(isinstance(n, ast.ClassDef) and n.name == "Model" for n in tree.body):
        raise ModelError("there is no class Model at the top level")
    return ast.unparse(ast.fix_missing_locations(tree))


def run(sources, contract, scenarios=None, plan=False, seconds=4.0):
    """Execute screened sources and return one dict per source.

    With plan, the dict has the source's own scenarios and stable inputs. Otherwise it maps
    each given scenario to a string: outputs before and after every edge, '-' for unspecified.
    """
    job = dict(sources=sources, scenarios=scenarios or {}, plan=plan, seconds=seconds,
               inputs=[(p.name, p.width) for p in contract.inputs],
               outputs=[(p.name, p.width) for p in contract.outputs])
    out, k = [], 0
    while k < len(sources):  # a source that kills the child only costs itself
        job["sources"] = sources[k:]
        try:
            r = subprocess.run([sys.executable, "-I", "-S", __file__], input=json.dumps(job), text=True, env={},
                               capture_output=True, timeout=seconds * len(sources[k:]) + 10).stdout
        except subprocess.TimeoutExpired as e:
            r = (e.stdout or b"").decode()
        lines = r.split("\n")[:-1]  # the last piece is empty or cut off
        out += [json.loads(x) for x in lines]
        k = len(out)
        if k < len(sources):
            out.append({"error": "the model used too much time or memory"})
            k += 1
    return out


# ---- child process

def _namespace():
    import builtins
    import random
    from collections import deque
    from enum import Enum, IntEnum, auto
    from types import SimpleNamespace as NS
    safe = {n: getattr(builtins, n) for n in BUILTINS}
    safe["__build_class__"] = builtins.__build_class__
    rng = random.Random(0)
    names = "randrange randint random choice choices getrandbits shuffle sample uniform seed".split()
    return {"__builtins__": safe, "__name__": "model", "Random": random.Random, "deque": deque, "Enum": Enum,
            "IntEnum": IntEnum, "auto": auto, "collections": NS(deque=deque),
            "random": NS(Random=random.Random, **{n: getattr(rng, n) for n in names}),
            "enum": NS(Enum=Enum, IntEnum=IntEnum, auto=auto)}


def _outputs(model, v, outputs):
    d = model.outputs(dict(v))
    if not v["rst_n"]:  # reset may be synchronous or not, so nothing is compared during it
        return "-" * sum(w for _, w in outputs)
    if not isinstance(d, dict) or set(d) != {n for n, _ in outputs}:
        raise ValueError("outputs() must return a dict with exactly these keys: " + ", ".join(n for n, _ in outputs))
    row = ""
    for n, w in outputs:
        x = d[n]
        if x is None:
            row += "-" * w
        elif isinstance(x, int) and 0 <= x < 1 << w:
            row += format(int(x), f"0{w}b")
        else:
            raise ValueError(f"output {n} is {str(x)[:40]}, which is not a {w}-bit value or None")
    return row


def _play(ns, scenarios, outputs):
    out = {}
    for name, vectors in scenarios.items():
        m, rows = ns["Model"](), []
        for c, v in enumerate(vectors):
            try:
                rows.append(_outputs(m, v, outputs))
                m.step(dict(v))
                rows.append(_outputs(m, v, outputs))
            except TimeoutError:
                raise
            except Exception as e:
                raise ValueError(f"scenario {name}, cycle {c}: {type(e).__name__}: {str(e)[:200]}") from None
        out[name] = "".join(rows)
    return out


def _plan(ns, inputs):
    """Scenarios of the source, with omitted inputs filled in. Malformed ones are left out."""
    raw, out, bad = ns["scenarios"]() if "scenarios" in ns else {}, {}, []
    if not isinstance(raw, dict):
        raise ValueError("scenarios() must return a dict of name to list of input dicts")
    width = dict(inputs)
    for name, vs in list(raw.items())[:16]:
        ok = isinstance(vs, list) and 0 < len(vs) <= 2500 and all(
            isinstance(v, dict) and set(v) <= set(width) and
            all(isinstance(x, int) and 0 <= x < 1 << width[n] for n, x in v.items()) for v in vs)
        if ok:
            out[str(name)[:40]] = [{n: int(v.get(n, n == "rst_n")) for n in width} for v in vs]
        else:
            bad.append(str(name)[:40])
    stable = ns.get("STABLE", [])
    stable = [str(n) for n in stable if n in width and n != "rst_n"] if isinstance(stable, (list, tuple, set)) else []
    return dict(scenarios=out, malformed=bad, stable=stable)


def _child():
    job, base = json.load(sys.stdin), _namespace()

    def stop(*_):
        raise TimeoutError("the model is too slow or does not finish")
    signal.signal(signal.SIGALRM, stop)
    if sys.platform != "darwin":        # macOS refuses this limit
        resource.setrlimit(resource.RLIMIT_AS, (1 << 29, 1 << 29))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (0, 0))  # no new files, sockets or programs from here on
    for src in job["sources"]:
        ns = {**base, "__builtins__": dict(base["__builtins__"])}
        signal.setitimer(signal.ITIMER_REAL, job["seconds"])
        try:
            exec(compile(src, "model", "exec"), ns)
            r = _plan(ns, job["inputs"]) if job["plan"] else _play(ns, job["scenarios"], job["outputs"])
        except (Exception, MemoryError) as e:
            r = {"error": str(e)[:400] if type(e) in (ValueError, TimeoutError) else f"{type(e).__name__}: {str(e)[:300]}"}
        signal.setitimer(signal.ITIMER_REAL, 0)
        sys.stdout.write(json.dumps(r) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    _child()
