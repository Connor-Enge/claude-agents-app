# Run a working copy of the Agents server on a test port, beside the live one:
#   python3 ~/.claude/vibe/serve-dev.py <folder holding dashboard.py and ui/> [port, default 4778]
import importlib.machinery, importlib.util, os, sys
folder = os.path.abspath(sys.argv[1])
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("vibe", os.path.expanduser("~/.local/bin/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
sys.modules["vibe"] = vibe
loader.exec_module(vibe)
vibe.CACHE.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, folder)
import dashboard
dashboard.serve(vibe, int(sys.argv[2]) if len(sys.argv) > 2 else 4778)
