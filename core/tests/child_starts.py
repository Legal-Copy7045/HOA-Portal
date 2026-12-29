"""Finds the places in the code that start a program with an environment that
could leave out what this Python needs to start (used by ``test_child_env.py``).

Read from the source, nothing is run. An environment passes when it begins
with the whole of this process's (``{**os.environ, ...}``, ``os.environ.copy()``)
or comes from ``child_env``, ``loader_env`` or the tests' ``script_env``, also
through a variable, ``a or b``, ``a if x else b`` or a function of the same
file. Everything else is named, also what can't be followed: options handed
over as ``**options``, an environment given by place, a name set in a loop or
a pair. Not seen: a variable taken out of an environment after it was made.
"""

from __future__ import annotations

import ast
from pathlib import Path

STARTS = {"run", "Popen", "call", "check_call", "check_output"}
ASYNC_STARTS = {"create_subprocess_exec", "create_subprocess_shell", "subprocess_exec"}
ENV_PLACE = 10  # ``subprocess.run(args, bufsize, ..., cwd, env)``
# These take the environment by place, not by name: none is used, none is followed.
BY_PLACE = {"execve", "execvpe", "execle", "execlpe", "posix_spawn", "posix_spawnp"} | {
    f"spawn{kind}" for kind in ("ve", "vpe", "le", "lpe")
}
HELPERS = {"child_env", "loader_env", "script_env"}
Scope = ast.Module | ast.FunctionDef | ast.AsyncFunctionDef


def _name(node: ast.AST) -> str:
    """The last word of ``a.b.c`` or ``c``."""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_environ(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute | ast.Name) and _name(node) == "environ"


class _File:
    def __init__(self, tree: ast.Module):
        self.tree = tree
        self.scopes: dict[ast.AST, list[Scope]] = {}
        self.modules, self.names = {"subprocess"}, set()
        self._walk(tree, [tree])

    def _walk(self, node: ast.AST, scopes: list[Scope]) -> None:
        for child in ast.iter_child_nodes(node):
            self.scopes[child] = scopes
            if isinstance(child, ast.Import):
                self.modules |= {a.asname or a.name for a in child.names if a.name == "subprocess"}
            elif isinstance(child, ast.ImportFrom) and child.module == "subprocess":
                self.names |= {a.asname or a.name for a in child.names if a.name in STARTS}
            inside = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
            self._walk(child, [child, *scopes] if inside else scopes)

    def _own(self, scope: Scope) -> list[ast.AST]:
        return [n for n, scopes in self.scopes.items() if scopes[0] is scope]

    def starts(self, call: ast.Call) -> bool:
        func = call.func
        if isinstance(func, ast.Name):
            return func.id in self.names | ASYNC_STARTS | BY_PLACE
        if not isinstance(func, ast.Attribute):
            return False
        if func.attr in ASYNC_STARTS or func.attr in BY_PLACE:
            return True
        return func.attr in STARTS and _name(func.value) in self.modules

    def _values(self, name: str, scopes: list[Scope]) -> tuple[list[ast.expr], list[Scope]]:
        """What ``name`` is set to where it is known, nearest function first."""
        for i, scope in enumerate(scopes):
            if not isinstance(scope, ast.Module):
                args = scope.args
                taken = (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
                if name in {a.arg for a in taken if a}:  # the caller's, also when set again
                    return [], scopes
            found, named = [], 0
            for node in self._own(scope):
                if isinstance(node, ast.Name) and node.id == name:
                    named += isinstance(node.ctx, ast.Store)
                targets = node.targets if isinstance(node, ast.Assign) else []
                if isinstance(node, ast.AnnAssign | ast.NamedExpr):
                    targets = [node.target]
                if any(isinstance(t, ast.Name) and t.id == name for t in targets) and node.value:
                    found.append(node.value)
            if named:  # set somewhere else too (a loop, a pair, ``with``): not followed
                return found if len(found) == named else [], scopes[i:]
        return [], scopes

    def starts_python(
        self, env: ast.expr, scopes: list[Scope], seen: frozenset = frozenset()
    ) -> bool:
        """Whether this environment surely holds the loader's variables."""
        if _is_environ(env):
            return True
        if isinstance(env, ast.Constant) and env.value is None:
            return True  # this process's own
        if isinstance(env, ast.Name):
            values, where = self._values(env.id, scopes)
            mark = (env.id, where[0])
            return (
                mark not in seen
                and bool(values)
                and all(self.starts_python(v, where, seen | {mark}) for v in values)
            )
        if isinstance(env, ast.Dict):
            return any(
                key is None and self.starts_python(value, scopes, seen)
                for key, value in zip(env.keys, env.values, strict=True)
            )
        if isinstance(env, ast.IfExp):
            return all(self.starts_python(v, scopes, seen) for v in (env.body, env.orelse))
        if isinstance(env, ast.BoolOp):
            return all(self.starts_python(v, scopes, seen) for v in env.values)
        if isinstance(env, ast.BinOp) and isinstance(env.op, ast.BitOr):
            return any(self.starts_python(v, scopes, seen) for v in (env.left, env.right))
        if isinstance(env, ast.Call):
            return self._call(env, scopes, seen)
        return False

    def _call(self, env: ast.Call, scopes: list[Scope], seen: frozenset) -> bool:
        name = _name(env.func)
        if name in HELPERS:
            return True
        if name == "copy" and isinstance(env.func, ast.Attribute):
            return self.starts_python(env.func.value, scopes, seen)
        if name == "dict" and env.args:
            return self.starts_python(env.args[0], scopes, seen)
        if not isinstance(env.func, ast.Name) or f"{name}()" in seen:
            return False
        for node in ast.walk(self.tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                back = [n for n in self._own(node) if isinstance(n, ast.Return) and n.value]
                return bool(back) and all(
                    self.starts_python(r.value, self.scopes[r], seen | {f"{name}()"}) for r in back
                )
        return False

    def hidden_env(self, call: ast.Call, scopes: list[Scope]) -> bool:
        """Whether an environment may be given where it can't be read."""
        if len(call.args) > ENV_PLACE or _name(call.func) in BY_PLACE:
            return True
        for options in (k.value for k in call.keywords if k.arg is None):
            values = [options]
            if isinstance(options, ast.Name):
                values = self._values(options.id, scopes)[0]
            if not values or not all(
                isinstance(v, ast.Dict)
                and all(isinstance(k, ast.Constant) and k.value != "env" for k in v.keys)
                for v in values
            ):
                return True
        return False


def unsafe_starts(source: str) -> list[int]:
    """The lines that start a program without making sure Python could start."""
    file = _File(ast.parse(source))
    lines = []
    for node, scopes in file.scopes.items():
        if not isinstance(node, ast.Call) or not file.starts(node):
            continue
        env = [k.value for k in node.keywords if k.arg == "env"]
        if file.hidden_env(node, scopes) or any(not file.starts_python(e, scopes) for e in env):
            lines.append(node.lineno)
    return sorted(lines)


def unsafe_in(root: Path, names: list[str]) -> list[str]:
    found = []
    for name in names:
        text = (root / name).read_text(encoding="utf-8")
        if "subprocess" in text or any(start in text for start in BY_PLACE):
            found += [f"{name}:{line}" for line in unsafe_starts(text)]
    return found
