"""Run with xvfb-run -a python3 smoke_gui.py, or on a desktop."""
import time, tkinter as tk
from thermal_monitor import Monitor
root=tk.Tk(); m=Monitor(root,True)
end=time.monotonic()+2
while time.monotonic()<end: root.update(); time.sleep(.04)
assert len(m.current)==10 and m.cards['CPU'][0].cget('text')!='—'
assert len(m.history.samples)>100 and len(m.canvas.find_all())>20
m.tabs.select(m.detail); root.update(); assert len(m.tree.get_children())==10
m.filter_var.set('CPU');m.update_table();assert len(m.tree.get_children())==3
m.tabs.select(m.settings);root.update();assert m.settings_vars['nvidia'].get() in (True,False)
m.toggle();assert m.paused;m.toggle();assert not m.paused
m.reset();assert not m.history.stats
m.close();print('GUI smoke test passed')
