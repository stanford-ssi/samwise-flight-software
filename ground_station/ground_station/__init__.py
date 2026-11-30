"""Public ground-station API."""

import sys

_EXPORT_MODULES = {
    "LoraRadio": ".radio_commands",
    "get_radio": ".radio_commands",
    "initialize": ".radio_initialization",
    "debug_listen_mode": ".ui",
    "interactive_command_loop": ".ui",
}
__all__ = list(_EXPORT_MODULES)

if sys.implementation.name == "circuitpython":
    from .radio_commands import LoraRadio, get_radio
    from .radio_initialization import initialize
    from .ui import debug_listen_mode, interactive_command_loop
else:
    from importlib import import_module

    def __getattr__(name):
        """Load radio dependencies when callers access the hardware API."""
        module_name = _EXPORT_MODULES.get(name)
        if module_name is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        value = getattr(import_module(module_name, __name__), name)
        globals()[name] = value
        return value
