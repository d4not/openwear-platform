import importlib
import pkgutil
from pathlib import Path

from plugins.base import Plugin


def load_plugins() -> dict[str, Plugin]:
    plugins = {}
    plugins_dir = Path(__file__).parent.parent / "plugins"

    for _, name, _ in pkgutil.iter_modules([str(plugins_dir)]):
        if name == "base":
            continue
        module = importlib.import_module(f"plugins.{name}")
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if isinstance(attr, type) and issubclass(attr, Plugin) and attr is not Plugin:
                instance = attr()
                plugins[instance.name] = instance

    return plugins
