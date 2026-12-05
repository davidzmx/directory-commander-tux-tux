"""Comprobaciones sobre el propio código."""
import ast
import pathlib

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "directory_commander_tux_tux"


def test_no_class_defines_a_method_twice():
    """Si una clase define dos veces el mismo método, el segundo anula al primero sin avisar. Pasó con el filtro de eventos
    del visor de vídeo: el botón » de la barra dejó de abrir su lista."""
    repeated = []
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef):
                continue
            seen: dict[str, int] = {}
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    accessor = any(getattr(decorator, "attr", "") in ("setter", "deleter") for decorator in item.decorator_list)
                    if item.name in seen and not accessor:
                        repeated.append(f"{path.name}:{item.lineno} {node.name}.{item.name} (ya en la línea {seen[item.name]})")
                    seen[item.name] = item.lineno
    assert not repeated, repeated
