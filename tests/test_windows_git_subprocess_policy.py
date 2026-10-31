from __future__ import annotations

import ast
import re
from pathlib import Path, PureWindowsPath

REPOSITORY = Path(__file__).resolve().parents[1]
PYTHON_AREAS = (REPOSITORY / "src", REPOSITORY / "tests", REPOSITORY / "tools")
SUBPROCESS_METHODS = {"run", "Popen", "call", "check_call", "check_output"}
SCOPE_NODES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _git_executable(value: str) -> bool:
    return PureWindowsPath(value.strip()).name.lower() in {"git", "git.exe"}


def _git_command_string(value: str) -> bool:
    command = value.strip()
    if not command:
        return False
    quoted = re.match(r"^(['\"])(.*?)\1", command)
    executable = quoted.group(2) if quoted else command.split()[0]
    return _git_executable(executable)


def _literal_git_command(expression: ast.expr) -> bool:
    if isinstance(expression, (ast.List, ast.Tuple)):
        return bool(expression.elts) and isinstance(expression.elts[0], ast.Constant) and (
            isinstance(expression.elts[0].value, str)
            and _git_executable(expression.elts[0].value)
        )
    return isinstance(expression, ast.Constant) and isinstance(expression.value, str) and (
        _git_command_string(expression.value)
    )


def _scope_assignments(scope: ast.AST) -> dict[str, list[tuple[int, ast.expr]]]:
    assignments: dict[str, list[tuple[int, ast.expr]]] = {}
    body = getattr(scope, "body", ())
    pending = list(body) if isinstance(body, list) else []
    while pending:
        node = pending.pop()
        if isinstance(node, SCOPE_NODES):
            continue
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            targets, value = [], None
        if value is not None:
            for target in targets:
                if isinstance(target, ast.Name):
                    assignments.setdefault(target.id, []).append((node.lineno, value))
        pending.extend(ast.iter_child_nodes(node))
    for values in assignments.values():
        values.sort(key=lambda item: item[0])
    return assignments


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    result: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            result[child] = parent
    return result


def _scope_chain(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> list[ast.AST]:
    scopes: list[ast.AST] = []
    current = parents.get(node)
    while current is not None:
        if isinstance(current, SCOPE_NODES):
            scopes.append(current)
        current = parents.get(current)
    return scopes


def _is_git_command(
    expression: ast.expr,
    line: int,
    scopes: list[ast.AST],
    assignments: dict[int, dict[str, list[tuple[int, ast.expr]]]],
    seen: set[tuple[str, int]],
) -> bool:
    if _literal_git_command(expression):
        return True
    if not isinstance(expression, ast.Name):
        return False
    marker = (expression.id, line)
    if marker in seen:
        return False
    seen.add(marker)
    for scope in scopes:
        candidates = [
            (assigned_line, value)
            for assigned_line, value in assignments[id(scope)].get(expression.id, [])
            if assigned_line < line
        ]
        if candidates:
            assigned_line, value = candidates[-1]
            return _is_git_command(
                value,
                assigned_line + 1,
                [scope, *[parent for parent in scopes if parent is not scope]],
                assignments,
                seen,
            )
    return False


def _subprocess_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    modules = {"subprocess"}
    methods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "subprocess":
                    modules.add(alias.asname or "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            for alias in node.names:
                if alias.name in SUBPROCESS_METHODS:
                    methods.add(alias.asname or alias.name)
    return modules, methods


def _is_subprocess_call(node: ast.Call, modules: set[str], methods: set[str]) -> bool:
    if isinstance(node.func, ast.Name):
        return node.func.id in methods
    return (
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in modules
        and node.func.attr in SUBPROCESS_METHODS
    )


def _command_expression(node: ast.Call) -> ast.expr | None:
    if node.args:
        return node.args[0]
    return next((keyword.value for keyword in node.keywords if keyword.arg == "args"), None)


def _uses_create_no_window(node: ast.Call, modules: set[str]) -> bool:
    flags = next(
        (keyword.value for keyword in node.keywords if keyword.arg == "creationflags"), None
    )
    if (
        not isinstance(flags, ast.Call)
        or not isinstance(flags.func, ast.Name)
        or flags.func.id != "getattr"
    ):
        return False
    return (
        len(flags.args) == 3
        and isinstance(flags.args[0], ast.Name)
        and flags.args[0].id in modules
        and isinstance(flags.args[1], ast.Constant)
        and flags.args[1].value == "CREATE_NO_WINDOW"
        and isinstance(flags.args[2], ast.Constant)
        and type(flags.args[2].value) is int
        and flags.args[2].value == 0
    )


def _git_subprocess_violations(source: str, filename: str = "<source>") -> list[int]:
    tree = ast.parse(source, filename=filename)
    modules, methods = _subprocess_aliases(tree)
    parents = _parents(tree)
    scope_assignments = {
        id(node): _scope_assignments(node)
        for node in ast.walk(tree)
        if isinstance(node, SCOPE_NODES)
    }
    violations: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_subprocess_call(node, modules, methods):
            continue
        command = _command_expression(node)
        if command is None:
            continue
        scopes = _scope_chain(node, parents)
        if not _is_git_command(command, node.lineno, scopes, scope_assignments, set()):
            continue
        if not _uses_create_no_window(node, modules):
            violations.append(node.lineno)
    return violations


def test_direct_git_subprocesses_disable_console_windows() -> None:
    violations: list[str] = []
    for area in PYTHON_AREAS:
        for path in area.rglob("*.py"):
            for line in _git_subprocess_violations(
                path.read_text(encoding="utf-8"), filename=str(path)
            ):
                violations.append(f"{path.relative_to(REPOSITORY)}:{line}")

    assert not violations, "Git subprocesses must use CREATE_NO_WINDOW: " + ", ".join(violations)


def test_guard_detects_keyword_variable_alias_shell_and_invalid_fallback() -> None:
    source = '''
import subprocess as sp
from subprocess import run as launch
git_command = [r"C:\\Program Files\\Git\\cmd\\git.exe", "status"]
sp.run(args=git_command)
launch("git status", shell=True)
launch(["git.exe", "status"], creationflags=getattr(sp, "CREATE_NO_WINDOW", 1))
'''

    assert _git_subprocess_violations(source) == [5, 6, 7]
