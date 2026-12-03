"""Atajos de teclado configurables. Sin Qt, para poder probarlo sin interfaz.

Se guardan como {orden: "Ctrl+X;F5"}: solo lo que difiere de lo de serie, y "" para una orden a la que se le quitó su atajo.
Una orden que no está en los menús, como las de los botones, también puede tener atajo: entonces es un atajo propio."""
from __future__ import annotations

KEY = "shortcuts"


def split(keys: str) -> list[str]:
    return [key.strip() for key in keys.split(";") if key.strip()]


def join(keys) -> str:
    return ";".join(dict.fromkeys(key for key in keys if key))


def normalize(raw) -> dict[str, str]:
    """Lo guardado, sin lo que no sea una orden con sus teclas."""
    if not isinstance(raw, dict):
        return {}
    return {command.strip(): join(split(keys)) for command, keys in raw.items()
            if isinstance(command, str) and command.strip() and isinstance(keys, str)}


def effective(defaults: dict[str, str], overrides: dict[str, str]) -> dict[str, list[str]]:
    """Las teclas de cada orden: las elegidas o, sin elegir, las de serie. Incluye las órdenes propias."""
    result = {command: split(overrides.get(command, keys)) for command, keys in defaults.items()}
    for command, keys in overrides.items():
        if command not in defaults:
            result[command] = split(keys)
    return result


def overrides_for(defaults: dict[str, str], chosen: dict[str, list[str]]) -> dict[str, str]:
    """Lo que hay que guardar: solo lo que no es como de serie. Una orden propia sin teclas no se guarda."""
    result = {}
    for command, keys in chosen.items():
        text = join(keys)
        if command in defaults:
            if split(text) != split(defaults[command]):
                result[command] = text
        elif text:
            result[command] = text
    return result


def conflicts(mapping: dict[str, list[str]], same=lambda a, b: a.casefold() == b.casefold()) -> dict[str, list[str]]:
    """Cada tecla que tienen varias órdenes, con ellas. `same` compara dos teclas (en la interfaz, como las entiende Qt)."""
    seen: list[tuple[str, list[str]]] = []
    for command, keys in mapping.items():
        for key in keys:
            entry = next((item for item in seen if same(item[0], key)), None)
            if entry is None:
                seen.append((key, [command]))
            elif command not in entry[1]:
                entry[1].append(command)
    return {key: commands for key, commands in seen if len(commands) > 1}
