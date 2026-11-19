# Proof that the package has no import cycle: each module's top-level imports are read
# from its source, and the graph of the package's parts must have no cycle.
import ast
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "src"
PACKAGE = SOURCE / "medstruct"


def module_name(path: Path) -> str:
    return ".".join(path.relative_to(SOURCE).with_suffix("").parts).removesuffix(".__init__")


def part_of(module: str) -> str:
    """The part of the package a module belongs to: medstruct.kinds.base is in medstruct.kinds."""
    return ".".join(module.split(".")[:2])


def _type_checking_only(node: ast.stmt) -> bool:
    return isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test)


def top_level_imports(path: Path) -> set[str]:
    """The medstruct modules a module imports when it loads: not inside a function, and not
    under `if TYPE_CHECKING:`."""
    found: set[str] = set()
    statements = list(ast.parse(path.read_text(encoding="utf-8")).body)
    while statements:
        node = statements.pop()
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            # `from medstruct import reasons` loads the module medstruct.reasons.
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
        elif isinstance(node, (ast.If, ast.Try)) and not _type_checking_only(node):
            for block in ("body", "orelse", "finalbody", "handlers"):
                for child in getattr(node, block, []):
                    statements += child.body if isinstance(child, ast.ExceptHandler) else [child]
    modules = {module_name(path) for path in PACKAGE.rglob("*.py")}
    return {name for name in found if name in modules}


def import_graph() -> dict[str, set[str]]:
    """Each part of the package and the other parts its modules import when they load."""
    graph: dict[str, set[str]] = {}
    for path in PACKAGE.rglob("*.py"):
        if path.name == "__main__.py":
            continue
        source = part_of(module_name(path))
        graph.setdefault(source, set())
        graph[source] |= {part_of(name) for name in top_level_imports(path)} - {source}
    return graph


def a_cycle(graph: dict[str, set[str]]) -> list[str]:
    """One cycle in the graph, as the parts along it, or an empty list when there is none."""
    done: set[str] = set()

    def visit(node: str, path: list[str]) -> list[str]:
        if node in path:
            return [*path[path.index(node) :], node]
        if node in done:
            return []
        for target in sorted(graph.get(node, ())):
            if cycle := visit(target, [*path, node]):
                return cycle
        done.add(node)
        return []

    for node in sorted(graph):
        if cycle := visit(node, []):
            return cycle
    return []


def test_the_parts_of_the_package_import_one_another_without_a_cycle():
    # The package root imports its parts to export them, so it is left out: a part that
    # imported the root would be a cycle, and the next test refuses that.
    graph = {part: targets - {"medstruct"} for part, targets in import_graph().items()}
    assert a_cycle(graph) == []


def test_no_module_inside_the_package_imports_the_package_root():
    rooted = [
        module_name(path)
        for path in PACKAGE.rglob("*.py")
        if path.parent != PACKAGE or path.name != "__init__.py"
        if "medstruct" in top_level_imports(path)
    ]
    assert rooted == []


def test_a_cycle_is_found_when_there_is_one():
    graph = {"medstruct.kinds": {"medstruct.checks"}, "medstruct.checks": {"medstruct.kinds"}}
    assert a_cycle(graph) == ["medstruct.checks", "medstruct.kinds", "medstruct.checks"]
