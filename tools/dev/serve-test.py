# Run a working copy of the Agents server AND launcher on a test port, with every file it writes kept in this folder:
#   ZZ="zz w0" python3 serve-test.py <folder with server files + vibe.py> [port]
import importlib.machinery, importlib.util, os, sys
from pathlib import Path
folder = os.path.abspath(sys.argv[1])
HERE = Path(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("vibe", folder + "/vibe.py")
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
sys.modules["vibe"] = vibe
loader.exec_module(vibe)
vibe.CACHE.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, folder)
import dashboard
ZZ = os.environ.get("ZZ") or "zz"
# Everything the server writes goes to a test file of the same name here. The record it only reads (playbook, decisions, project cards) stays the real one.
for name in ("QUEUE QLOG THREAD SAID REPLIES SHOTS DAILY READS OUTCOMES CARDS ORDERS WINDOWS KEY IDEAS POLICY WATCH WATCHLOG ASIDES QMODES ATTACH "
             "ACCOUNTS SLACKIN DRAFTS NAMES FRESH HANDOFFS STARTS").split():
    if hasattr(dashboard, name):
        setattr(dashboard, name, HERE / ("test-" + Path(str(getattr(dashboard, name))).name.lstrip(".")))
dashboard.CTL = Path(folder) / "agentctl"
dashboard.MANAGE_ONLY = ZZ
dashboard.PHONE_TITLE = ZZ + " phone manager"
dashboard.PHONE_NAME = "Agents manager (test)"
dashboard.PHONE_WAIT = 5
dashboard.BRAIN_REFRESH = False
dashboard.FORK_ALWAYS = True
dashboard.SPEND_PHONE = False
dashboard.SLACK_LOOP = os.environ.get("SLACK_LOOP") == "1"
dashboard.NEW_EXTRA = "--model haiku"
dashboard.NEW_FOLDER = os.path.expanduser("~/agents-scratch")
dashboard.NEW_PREFIX = ZZ + " "
dashboard.MODELS.update(read="haiku", reply="haiku", phone="haiku")
dashboard.Hub.read_run.__defaults__ = ("haiku",) + dashboard.Hub.read_run.__defaults__[1:]
dashboard.serve(vibe, int(sys.argv[2]) if len(sys.argv) > 2 else 4778)
