"""memgate's commit cap is keyed on what CMD runs, not on --name (brain_board fold19, 2026-11-29:
the relaunched off arms got 24.0 / 19.1 GB, the fresh on arms the 12 GB floor and HIT it --
place_cells' R70_270 died of MemoryError on one side of the A/B only).  python3.12 test_memgate_cap.py"""
import json
import os
import sys
import tempfile

os.environ["MEMGATE_STATE"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memgate as m  # noqa: E402

CMD = ["bash", "routePS3.sh", "fold19_on_s1", "intent_p27b.json", "1"]
recs = [{"name": "fold19_off_s1", "stage": "routePS3.sh", "rc": 124, "cap_hit": True, "peak_ram_gb": 6.0,
         "peak_commit_gb": 12.01, "cmd": "bash routePS3.sh fold19_off_s1 intent_p27b.json 1"},
        {"name": "fold19_off_s1", "stage": "routePS3.sh", "rc": 0, "cap_hit": False, "peak_ram_gb": 8.7,
         "peak_commit_gb": 17.68, "cmd": "bash routePS3.sh fold19_off_s1 intent_p27b.json 1"},
        {"name": "fold17_s1", "rc": 0, "cap_hit": False, "peak_ram_gb": 3.0,       # old: no 'stage'
         "peak_commit_gb": 3.53, "cmd": "bash routePS2.sh fold17_s1 intent_p25d.json 1"},
        {"name": "build", "stage": "agent_sync.py", "rc": 0, "cap_hit": False, "peak_ram_gb": 5.3,
         "peak_commit_gb": 30.0, "cmd": "agent_sync.py build"}]
json.dump(recs, open(os.path.join(os.environ["MEMGATE_STATE"], "peaks.json"), "w"))
bad = []
st = m.stage_of(CMD)
off = m.cap_for("fold19_off_s1", st)
on = m.cap_for("fold19_on_s1", st)          # a fresh name: no history of its own
if not off == on == 35.4:
    bad.append("A/B arms on one stage want one cap (2 x 17.68 = 35.4): off %s, on %s" % (off, on))
if m.cap_for("fold20_a_s1", "routePS2.sh") != 12.0:
    bad.append("a stage whose only peak is 3.53 wants the 12 GB floor: %s" % m.cap_for("fold20_a_s1", "routePS2.sh"))
if m.cap_for("build", "newscript.sh") != 60.0:
    bad.append("an unseen stage falls back to its name's history (build 2 x 30): %s"
               % m.cap_for("build", "newscript.sh"))
if m.cap_for("nosuch", "newscript.sh") != m.MIN_CAP_GB:
    bad.append("no history at all wants MIN_CAP_GB")
print("\n".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
