import subprocess
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent.parent
NOTES_PATH = Path(__file__).parent.parent / "notes.txt"

_BLOCKED_NAMES = {".env", ".env.local", ".env.production", "credentials.json", "wifi_networks.json", "chat_history.json", "secrets.h"}
_BLOCKED_SUFFIXES = {".key", ".pem", ".secret", ".p12"}


def _safe_path(path: str) -> Path:
    resolved = (REPO_ROOT / path).resolve()
    if not resolved.is_relative_to(REPO_ROOT.resolve()):
        raise ValueError(f"Path outside repo: {path}")
    return resolved


def _is_blocked(p: Path) -> bool:
    return p.name in _BLOCKED_NAMES or p.suffix in _BLOCKED_SUFFIXES


def read_file(path: str, max_lines: int = 100) -> str:
    p = _safe_path(path)
    if not p.exists():
        return f"File not found: {path}"
    if _is_blocked(p):
        return f"Blocked: cannot read sensitive file '{p.name}'"
    if not p.is_file():
        return f"Not a file: {path}"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    truncated = lines[:max_lines]
    text = "\n".join(f"{i+1}: {line}" for i, line in enumerate(truncated))
    if total > max_lines:
        text += f"\n... ({total - max_lines} more lines)"
    return text


def list_directory(path: str = ".") -> str:
    p = _safe_path(path)
    if not p.exists():
        return f"Directory not found: {path}"
    if not p.is_dir():
        return f"Not a directory: {path}"
    entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name))
    lines = []
    for e in entries[:50]:
        prefix = "📁 " if e.is_dir() else "   "
        rel = e.relative_to(REPO_ROOT)
        lines.append(f"{prefix}{rel}")
    if len(entries) > 50:
        lines.append(f"... ({len(entries) - 50} more)")
    return "\n".join(lines) if lines else "(empty directory)"


def search_files(query: str, file_pattern: str = "*") -> str:
    try:
        result = subprocess.run(
            ["grep", "-rn", "--include", file_pattern, "-l", query, str(REPO_ROOT)],
            capture_output=True, text=True, timeout=5,
        )
    except subprocess.TimeoutExpired:
        return "Search timed out"
    files = result.stdout.strip().splitlines()[:20]
    if not files:
        return f"No files match '{query}'"
    lines = []
    for f in files:
        rel = Path(f).relative_to(REPO_ROOT)
        lines.append(str(rel))
    return "\n".join(lines)


def save_note(text: str) -> str:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = f"[{timestamp}] {text}\n"
    with open(NOTES_PATH, "a", encoding="utf-8") as f:
        f.write(entry)
    return f"Nota guardada: {text[:50]}"


def get_repo_overview() -> str:
    lines = []
    for p in sorted(REPO_ROOT.rglob("*")):
        if any(part.startswith(".") for part in p.parts):
            continue
        if p.name in ("node_modules", "__pycache__", ".pio", "build"):
            continue
        rel = p.relative_to(REPO_ROOT)
        depth = len(rel.parts) - 1
        if depth > 3:
            continue
        indent = "  " * depth
        name = p.name + ("/" if p.is_dir() else "")
        lines.append(f"{indent}{name}")
    return "\n".join(lines[:100]) if lines else "(empty repo)"


TOOL_FUNCTIONS = {
    "read_file": read_file,
    "list_directory": list_directory,
    "search_files": search_files,
    "save_note": save_note,
    "get_repo_overview": get_repo_overview,
}

TOOLS_CLAUDE = [
    {
        "name": "read_file",
        "description": "Lee un archivo del repositorio del proyecto. Devuelve contenido con numeros de linea.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Ruta relativa al repo (ej: 'src/main.cpp')"},
                "max_lines": {"type": "integer", "description": "Maximo de lineas a leer", "default": 100},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_directory",
        "description": "Lista archivos y carpetas de un directorio del proyecto.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Ruta relativa al repo (ej: 'openwear-server/plugins')", "default": "."},
            },
        },
    },
    {
        "name": "search_files",
        "description": "Busca texto en archivos del proyecto. Devuelve lista de archivos que contienen el texto.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Texto a buscar"},
                "file_pattern": {"type": "string", "description": "Patron de archivo (ej: '*.py', '*.cpp')", "default": "*"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "save_note",
        "description": "Guarda una nota en notes.txt con timestamp. Para recordatorios, ideas, bugs, etc.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Texto de la nota"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "get_repo_overview",
        "description": "Muestra la estructura general del repositorio del proyecto.",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
]

TOOLS_OPENAI = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Lee un archivo del repositorio del proyecto. Devuelve contenido con numeros de linea.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa al repo (ej: 'src/main.cpp')"},
                    "max_lines": {"type": "integer", "description": "Maximo de lineas a leer", "default": 100},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "Lista archivos y carpetas de un directorio del proyecto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Ruta relativa al repo", "default": "."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Busca texto en archivos del proyecto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Texto a buscar"},
                    "file_pattern": {"type": "string", "description": "Patron de archivo", "default": "*"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_note",
            "description": "Guarda una nota en notes.txt con timestamp.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Texto de la nota"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_repo_overview",
            "description": "Muestra la estructura general del repositorio.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def execute_tool(name: str, args: dict) -> str:
    fn = TOOL_FUNCTIONS.get(name)
    if not fn:
        return f"Unknown tool: {name}"
    try:
        return fn(**args)
    except Exception as e:
        return f"Error: {e}"
