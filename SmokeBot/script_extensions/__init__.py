"""Operator-installed script helpers and event hooks, loaded once at startup."""
from importlib import import_module


def _bind(helper, message):
    async def invoke(*args, **kwargs):
        return await helper(message, *args, **kwargs)
    return invoke


class ScriptExtensions:
    def __init__(self, names):
        self.helpers = {}
        self.routes = []
        self.filters = []
        self.snippet_hooks = []
        for name in dict.fromkeys(item.strip() for item in names.split(",")):
            if not name:
                continue
            if not name.isidentifier() or name.startswith("_"):
                raise ValueError(f"Invalid script extension name: {name!r}")
            module = import_module(f".{name}", __package__)
            for key, fn in getattr(module, "message_helpers", {}).items():
                if not key.isidentifier() or key.startswith("_") or key in self.helpers or not callable(fn):
                    raise ValueError(f"Invalid or duplicate script helper: {key!r}")
                self.helpers[key] = fn
            if hasattr(module, "register_routes"):
                self.routes.append(module.register_routes)
            if hasattr(module, "skip_message"):
                self.filters.append(module.skip_message)
            if hasattr(module, "before_snippets"):
                self.snippet_hooks.append(module.before_snippets)

    def bind_helpers(self, namespace, message):
        for key, fn in self.helpers.items():
            if key in namespace or key in namespace["__builtins__"]:
                raise ValueError(f"Reserved script helper: {key!r}")
            namespace[key] = _bind(fn, message)

    def register_routes(self, app, bot):
        for register in self.routes:
            register(app, bot)

    def skip_message(self, message):
        return any(check(message) for check in self.filters)

    async def before_snippets(self, message, snippets):
        for hook in self.snippet_hooks:
            if await hook(message, snippets):
                return True
        return False
