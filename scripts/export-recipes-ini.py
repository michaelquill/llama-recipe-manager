#!/usr/bin/env python3
"""Export recipes from Llama Recipe Manager SQLite database to llama-server presets INI format."""

import os
import shlex
import sqlite3
import sys
from pathlib import Path

APP_ID = "com.ashar.llama-recipe-manager"


def default_db_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_ID / "recipes.db"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_ID / "recipes.db"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / APP_ID / "recipes.db"


DEFAULT_DB_PATH = default_db_path()


def is_value_token(token: str) -> bool:
    if not token.startswith("-"):
        return True
    after_minus = token[1:]
    return bool(after_minus and after_minus[0].isdigit())


def flatten_newlines(val: str) -> str:
    return val.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")


def expand_tilde(val: str) -> str:
    if val.startswith("~/"):
        return os.path.expanduser(val)
    return val


def reject_comment_delimiters(recipe_name: str, key: str, val: str) -> None:
    for ch in (";", "#"):
        if ch in val:
            raise ValueError(
                f"Cannot export recipe '{recipe_name}' to INI: value for '{key}' contains '{ch}', "
                "which llama-server treats as a comment delimiter"
            )


def validate_ini_key(recipe_name: str, key: str) -> None:
    if key.startswith("-") or any(c.isspace() or c in "=;#[]" for c in key):
        raise ValueError(f"Cannot export recipe '{recipe_name}' to INI: invalid option name '{key}'")


def validate_ini_path(recipe_name: str, field: str, raw_path: str) -> str:
    if "\r" in raw_path or "\n" in raw_path:
        raise ValueError(f"Cannot export recipe '{recipe_name}' to INI: {field} path contains a newline")
    expanded = expand_tilde(raw_path)
    reject_comment_delimiters(recipe_name, field, expanded)
    return expanded


def format_ini_value(recipe_name: str, key: str, raw_val: str) -> str:
    expanded = expand_tilde(raw_val)
    flattened = flatten_newlines(expanded)
    reject_comment_delimiters(recipe_name, key, flattened)
    return flattened


def sanitize_section_name(raw: str, recipe_name: str) -> str:
    flattened = flatten_newlines(raw)
    stripped = "".join(c for c in flattened if c not in "[]").strip()
    if not stripped or stripped == "*":
        raise ValueError(
            f"Cannot export recipe '{recipe_name}' to INI: section name is empty or reserved"
        )
    return stripped


def format_recipe(recipe: dict) -> str:
    recipe_name = recipe["name"]
    model_path = validate_ini_path(recipe_name, "model", recipe.get("model_path", ""))
    if not model_path:
        raise ValueError(f"Cannot export recipe '{recipe_name}' to INI: model path is empty")

    raw_mmproj = recipe.get("mmproj_path") or ""
    mmproj_path = validate_ini_path(recipe_name, "mmproj", raw_mmproj) if raw_mmproj else None

    cmd = recipe.get("command", "").strip()
    try:
        tokens = shlex.split(cmd)
    except ValueError as exc:
        raise ValueError(f"Failed to parse command for recipe '{recipe_name}': {exc}") from exc

    if tokens and (tokens[0] == "llama-server" or tokens[0].endswith("/llama-server")):
        tokens = tokens[1:]

    entries: list[tuple[str, str]] = []
    explicit_alias: str | None = None
    i = 0
    while i < len(tokens):
        arg = tokens[i]
        if is_value_token(arg):
            i += 1
            continue

        if arg.startswith("--") or arg.startswith("-"):
            rest = arg[2:] if arg.startswith("--") else arg[1:]
            if not rest:
                i += 1
                continue

            if "=" in rest:
                k, raw_v = rest.split("=", 1)
                if not k:
                    i += 1
                    continue
                validate_ini_key(recipe_name, k)
                if k not in ("m", "model", "mmproj"):
                    v = format_ini_value(recipe_name, k, raw_v)
                    if k in ("a", "alias"):
                        explicit_alias = v
                        entries.append(("alias", v))
                    else:
                        entries.append((k, v))
                i += 1
            else:
                k = rest
                validate_ini_key(recipe_name, k)
                if k in ("m", "model", "mmproj"):
                    if i + 1 < len(tokens) and is_value_token(tokens[i + 1]):
                        i += 2
                    else:
                        i += 1
                elif i + 1 < len(tokens) and is_value_token(tokens[i + 1]):
                    v = format_ini_value(recipe_name, k, tokens[i + 1])
                    if k in ("a", "alias"):
                        explicit_alias = v
                        entries.append(("alias", v))
                    else:
                        entries.append((k, v))
                    i += 2
                else:
                    entries.append((k, "true"))
                    i += 1
        else:
            i += 1

    section_source = explicit_alias if explicit_alias is not None else recipe_name
    section_name = sanitize_section_name(section_source, recipe_name)

    lines = [f"[{section_name}]", f"model = {model_path}"]
    if mmproj_path:
        lines.append(f"mmproj = {mmproj_path}")
    if recipe.get("description"):
        lines.append(f"; description: {flatten_newlines(recipe['description'])}")
    if recipe.get("tags"):
        lines.append(f"; tags: {flatten_newlines(recipe['tags'])}")
    if recipe.get("gpu_info"):
        lines.append(f"; gpu: {flatten_newlines(recipe['gpu_info'])}")

    for k, v in entries:
        lines.append(f"{k} = {v}")

    if explicit_alias is None and ";" not in section_name and "#" not in section_name:
        lines.append(f"alias = {section_name}")

    return "\n".join(lines)


def export_all(db_path: Path, out_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM recipes ORDER BY updated_at DESC").fetchall()
    conn.close()

    header = [
        "; Auto-generated llama.cpp models configuration file",
        "; Exported from Llama Recipe Manager",
        "; For usage with: llama-server --models-preset <file.ini>\n",
    ]

    sections = [format_recipe(dict(r)) for r in rows]
    content = "\n".join(header) + "\n\n".join(sections) + "\n"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    print(f"Exported {len(rows)} recipes to {out_path}")


if __name__ == "__main__":
    db = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DB_PATH
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("sample_exports/llama_models.ini")
    export_all(db, out)
