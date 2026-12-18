"""Engines: the one place the app learns how a kind of agent program works (Claude Code today; Codex and
Gemini adapters plug in here next). The rest of the app reaches engine-specific behaviour only through
the functions below, so adding an engine means adding one module and one register() line.

The contract every engine module meets is written out in README.md beside this file.
"""

REQUIRED = ("sessions", "start_command", "transcript_path", "read", "history", "rules_option")
# What an engine may leave out, and what the app then assumes.
DEFAULTS = {
    "LABEL": None,                                   # shown in the page; the engine's NAME if missing
    "FEATURES": frozenset(),                         # see README.md: questions, aside, slash, remote, cost, manager
    "env": lambda account: {},                       # environment that runs the engine's program under an account
    "worktree_option": lambda slug: "",              # no isolated copies of a repo: two agents may share a folder
    "helpers": lambda path: {"running": [], "recent": [], "total": 0, "done": 0},
    "signed_in": lambda account: None,               # can't tell whether an account is signed in
    "prompt_box": lambda lines: None,
    "model_label": None,                             # how a model id reads in the page (set below: Claude's naming)
    "COPY": (),                                      # files "Same settings as …" copies into a new account's folder
    "DEFAULT_HOME": "",                              # the program's own settings folder when nothing is set                # no input box it can recognise on screen: the app trusts a paste
    "FIRST_AT_DEFAULT": False,                       # True: the first account added on it uses DEFAULT_HOME itself
}

_engines = {}
_host = None


def register(module):
    """Add an engine module (it names itself with NAME). Raises if it lacks a required function."""
    missing = [f for f in REQUIRED if not callable(getattr(module, f, None))]
    if missing or not getattr(module, "NAME", ""):
        raise ValueError(f"engine {getattr(module, 'NAME', module.__name__)!r} is missing: {', '.join(missing) or 'NAME'}")
    for k, v in DEFAULTS.items():
        if not hasattr(module, k):
            setattr(module, k, v if k != "LABEL" else module.NAME.capitalize())
    module.FEATURES = frozenset(module.FEATURES)
    module.host = _host
    _engines[module.NAME] = module
    return module


def unregister(name):
    _engines.pop(name, None)


def bind(host):
    """Give every engine the launcher module (tmux, ps and Ghostty helpers: see README.md)."""
    global _host
    _host = host
    for m in _engines.values():
        m.host = host


def get(name):
    """The engine module called name, or None when it isn't installed."""
    return _engines.get(name or "claude")


def names():
    return list(_engines)


from .common import model_name  # noqa: E402
DEFAULTS["model_label"] = model_name
from . import claude      # noqa: E402  (the built-in engine)
register(claude)
from . import codex       # noqa: E402
register(codex)
from . import gemini      # noqa: E402
register(gemini)
