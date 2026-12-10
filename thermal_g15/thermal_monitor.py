#!/usr/bin/env python3
"""Thermal G15 — read-only Linux hardware monitor. Python 3.10+ / Tk 8.6."""
from __future__ import annotations
import argparse, csv, datetime as dt, json, math, os, queue, re, shutil, subprocess, threading, time
from collections import deque
from dataclasses import dataclass, asdict
from pathlib import Path

APP = 'Thermal G15'
CONFIG = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home()/'.config')))/'thermal-g15'/'settings.json'
DEFAULTS = dict(interval=3, nvidia=False, notifications=True, history=15, thresholds={'CPU':[85,95], 'GPU':[80,90], 'Storage':[65,75], 'Battery':[40,50], 'Memory':[70,85], 'System':[75,90]})
GROUPS = ('CPU','GPU','Storage','Memory','Battery','System','Fans')
COLORS = {'CPU':'#66a8ff','GPU':'#ad94ff','Storage':'#4bd7bc','Memory':'#f0ab68','Battery':'#e7ca68','System':'#8ea4ba','Fans':'#64c6e8'}

def read(p):
    try: return p.read_text().strip()
    except (OSError, UnicodeError): return ''

def number(s):
    try:
        n=float(s); return n if math.isfinite(n) else None
    except (ValueError, TypeError): return None

def scaled(p, div=1, low=-20, high=150):
    v=number(read(p)); return v/div if v is not None and low <= v/div <= high else None

def classify(chip,label):
    c=chip.lower(); l=label.lower()
    if c in ('coretemp','k10temp','zenpower','peci_cputemp','cpu_thermal','x86_pkg_temp') or 'cpu' in c or 'cpu' in l or 'processor' in l: return 'CPU'
    if c in ('amdgpu','nouveau','nvidia','i915','xe','gpu_thermal') or 'gpu' in c or 'gpu' in l: return 'GPU'
    if 'nvme' in c or c in ('drivetemp','sata') or 'ssd' in l: return 'Storage'
    if c.startswith(('spd','jc42','ee1004','tsod')) or any(x in l for x in ('dimm','memory','ram')): return 'Memory'
    if 'battery' in c or 'battery' in l or c.startswith('bat'): return 'Battery'
    return 'System'

@dataclass(frozen=True)
class Sensor:
    key:str; group:str; label:str; source:str; value:float; unit:str='°C'; maximum:float|None=None; critical:float|None=None

def parse_nvidia(output):
    result=[]
    for row in csv.reader(output.splitlines(),skipinitialspace=True):
        if len(row)!=6: continue
        uuid,name,*values=row
        if not uuid or not name: continue
        for label,raw,unit,high in zip(('GPU core','GPU utilization','GPU power','VRAM used'),values,('°C','%','W','MiB'),(150,100,2000,1000000)):
            v=number(raw)
            if v is not None and 0<=v<=high:
                result.append(Sensor(f'nvidia:{uuid}:{label}','GPU',f'{name} · {label}','nvidia-smi',v,unit))
    return result

def scan(root=Path('/sys'), nvidia=False, runner=subprocess.run):
    root=Path(root); sensors=[]; notes=[]; seen=set(); chips=set()
    for hw in sorted((root/'class/hwmon').glob('hwmon*')):
        chip=read(hw/'name') or hw.name; chips.add(chip)
        # Physical device path is more stable than the dynamically allocated hwmon number.
        device=hw/'device'
        identity=str(device.resolve() if device.exists() else hw.resolve())
        for p in sorted(hw.glob('*_input')):
            m=re.fullmatch(r'(temp|fan|power)(\d+)_input',p.name)
            if not m: continue
            kind,index=m.groups(); prefix=f'{kind}{index}'; key=f'{identity}:{chip}:{prefix}'
            if key in seen: continue
            seen.add(key)
            if read(hw/f'{prefix}_fault')=='1': continue
            label=read(hw/f'{prefix}_label') or f'{chip} · {prefix}'
            group=classify(chip,label)
            if kind=='temp':
                if read(hw/f'{prefix}_type')=='0': continue
                v=scaled(p,1000); maximum=scaled(hw/f'{prefix}_max',1000,1,150); critical=scaled(hw/f'{prefix}_crit',1000,1,150)
                if v is not None: sensors.append(Sensor(key,group,label,chip,v,'°C',maximum,critical))
            elif kind=='fan':
                v=scaled(p,1,0,100000)
                if v is not None: sensors.append(Sensor(key,'Fans',label,chip,v,'RPM'))
            elif kind=='power':
                v=scaled(p,1000000,0,2000)
                if v is not None: sensors.append(Sensor(key,group,label,chip,v,'W'))
    # Thermal zones supplement hwmon. Skip common CPU/GPU aliases when a direct driver exists.
    for z in sorted((root/'class/thermal').glob('thermal_zone*')):
        typ=read(z/'type') or z.name; group=classify(typ,typ)
        if typ in chips or (typ in ('x86_pkg_temp','cpu_thermal','gpu_thermal') and any(s.group==group and s.unit=='°C' for s in sensors)): continue
        v=scaled(z/'temp',1000)
        if v is not None:
            crits=[scaled(t.with_name(t.name.replace('_type','_temp')),1000,1,150) for t in z.glob('trip_point_*_type') if read(t)=='critical']
            crits=[x for x in crits if x is not None]
            sensors.append(Sensor(f'thermal:{z.resolve()}','System' if group=='System' else group,typ,'thermal zone',v,'°C',None,min(crits) if crits else None))
    for b in sorted((root/'class/power_supply').glob('*')):
        if read(b/'type')!='Battery': continue
        v=scaled(b/'temp',10)
        if v is not None: sensors.append(Sensor(f'battery:{b.name}','Battery',b.name,'power_supply',v))
    if nvidia:
        try:
            cmd=['nvidia-smi','--query-gpu=uuid,name,temperature.gpu,utilization.gpu,power.draw,memory.used','--format=csv,noheader,nounits']
            p=runner(cmd,capture_output=True,text=True,timeout=5,check=True)
            extra=parse_nvidia(p.stdout); sensors.extend(extra)
            if not any(s.unit=='°C' for s in extra): notes.append('NVIDIA did not expose a temperature.')
        except (OSError,subprocess.SubprocessError): notes.append('NVIDIA query unavailable; check nvidia-smi / driver.')
    else: notes.append('NVIDIA polling off (enable in Settings; may wake discrete GPU).')
    if not any(s.group=='Fans' for s in sensors): notes.append('Fan RPM not exposed by firmware/driver.')
    if not any(s.unit=='°C' for s in sensors): notes.append('No readable temperature sensors found.')
    sensors.sort(key=lambda s:(GROUPS.index(s.group),s.unit!='°C',s.label,s.key))
    return sensors,notes

def severity(s,thresholds):
    if s.unit!='°C': return '—'
    warn,crit=thresholds[s.group]
    if s.critical is not None: crit=min(crit,s.critical)
    if s.maximum is not None: warn=min(warn,s.maximum)
    warn=min(warn,crit-1)
    return 'Critical' if s.value>=crit else 'Warm' if s.value>=warn else 'Normal'

def load_config(path=CONFIG):
    cfg=json.loads(json.dumps(DEFAULTS))
    try: data=json.loads(path.read_text())
    except (OSError,ValueError): return cfg
    if not isinstance(data,dict): return cfg
    for k,choices in [('interval',(1,2,3,5,10)),('history',(5,15,30,60))]:
        if type(data.get(k)) is int and data[k] in choices: cfg[k]=data[k]
    for k in ('nvidia','notifications'):
        if isinstance(data.get(k),bool): cfg[k]=data[k]
    if isinstance(data.get('thresholds'),dict):
        for g,vals in data['thresholds'].items():
            if g in cfg['thresholds'] and isinstance(vals,list) and len(vals)==2 and all(type(x) in (int,float) and math.isfinite(x) for x in vals) and 0<=vals[0]<vals[1]<=150: cfg['thresholds'][g]=vals
    return cfg

def save_config(cfg,path=CONFIG):
    path.parent.mkdir(parents=True,exist_ok=True); tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(cfg,indent=2)); tmp.replace(path)

class History:
    def __init__(self): self.samples=deque(maxlen=4000); self.stats={}
    def add(self,stamp,sensors):
        self.samples.append((stamp,tuple(sensors)))
        while self.samples and self.samples[0][0]<stamp-3600: self.samples.popleft()
        for s in sensors:
            if s.unit!='°C': continue
            lo,hi,total,n=self.stats.get(s.key,(s.value,s.value,0,0)); self.stats[s.key]=(min(lo,s.value),max(hi,s.value),total+s.value,n+1)
    def series(self,group,minutes,now):
        result=[]
        for t,ss in self.samples:
            if t<now-minutes*60: continue
            vals=[s.value for s in ss if s.group==group and s.unit=='°C']; result.append((t,max(vals) if vals else None))
        return result
    def export(self,path):
        with open(path,'w',newline='',encoding='utf-8') as f:
            w=csv.writer(f); w.writerow(['timestamp','sensor_id','component','sensor','source','value','unit','hardware_max_c','hardware_critical_c'])
            for t,ss in self.samples:
                for s in ss: w.writerow([dt.datetime.fromtimestamp(t).astimezone().isoformat(),s.key,s.group,s.label,s.source,s.value,s.unit,s.maximum,s.critical])

def alert_transition(previous,current):
    return current in ('Warm','Critical') and previous!=current and (previous!='Critical' or current!='Warm')

def demo_scan(offset=0):
    t=(time.monotonic()+offset)/9
    specs=[('CPU','CPU package',56,13,'coretemp'),('CPU','Core 0',49,9,'coretemp'),('CPU','Core 1',51,9,'coretemp'),('GPU','GeForce RTX · GPU core',48,10,'demo'),('Storage','NVMe composite',39,4,'nvme'),('Memory','DIMM 0',42,3,'demo'),('Battery','Battery pack',32,2,'demo'),('System','Motherboard',44,4,'demo')]
    ss=[Sensor('demo:'+label,g,label,src,round(base+amp*math.sin(t+i),1)) for i,(g,label,base,amp,src) in enumerate(specs)]
    ss.extend([Sensor('demo:fan1','Fans','CPU fan','demo',1800+round(400*math.sin(t)),'RPM'),Sensor('demo:fan2','Fans','GPU fan','demo',1600,'RPM')]); return ss,['DEMO — simulated readings and preloaded sample history; not actual hardware.']

class Monitor:
    def __init__(self,root,demo=False):
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
        self.tk,self.ttk,self.dialog,self.messagebox=tk,ttk,filedialog,messagebox
        self.root=root; self.demo=demo; self.cfg=load_config(); self.history=History(); self.current=[]; self.notes=[]; self.last_states={}; self.last_notify={}; self.q=queue.Queue(); self.busy=False; self.paused=False; self.closed=False; self.next_poll=0; self.last_sample=None; self.last_duration=0; self.cards={}; self.settings_vars={}
        self.bg='#101722'; self.panel='#192433'; self.ink='#e9f0fa'; self.muted='#99aabd'; self.line='#2a3b50'; self.accent='#71adff'
        root.title(APP); root.geometry('1120x820'); root.minsize(820,720); root.configure(bg=self.bg)
        style=ttk.Style(root); style.theme_use('clam'); style.configure('.',font=('Sans',10),background=self.bg,foreground=self.ink,fieldbackground=self.panel,bordercolor=self.line); style.configure('TButton',padding=(13,8),background=self.panel,foreground=self.ink); style.map('TButton',background=[('active','#30445d')]); style.configure('TNotebook',borderwidth=0); style.configure('TNotebook.Tab',padding=(18,10),background=self.panel); style.map('TNotebook.Tab',background=[('selected','#314968')],foreground=[('selected','#ffffff')]); style.configure('Treeview',background=self.panel,fieldbackground=self.panel,foreground=self.ink,rowheight=30,borderwidth=0); style.configure('Treeview.Heading',background='#26384d',foreground=self.ink,padding=7); style.map('Treeview',background=[('selected','#375578')]); style.configure('TCombobox',padding=5); style.map('TCombobox',fieldbackground=[('readonly',self.panel)],foreground=[('readonly',self.ink)]); style.configure('TCheckbutton',background=self.bg,foreground=self.ink)
        root.option_add('*TCombobox*Listbox.background',self.panel); root.option_add('*TCombobox*Listbox.foreground',self.ink)
        header=tk.Frame(root,bg=self.bg); header.pack(fill='x',padx=24,pady=(19,14)); left=tk.Frame(header,bg=self.bg); left.pack(side='left'); self.label(left,'THERMAL / G15',size=12,color=self.accent,bold=True).pack(anchor='w'); self.label(left,'Hardware monitor',size=26,bold=True).pack(anchor='w'); model=read(Path('/sys/class/dmi/id/product_name')) or 'Linux system'; self.label(left,('SIMULATED DATA  ·  ' if demo else '')+model+'  /  Linux',size=10,color=self.muted).pack(anchor='w',pady=(4,0))
        controls=tk.Frame(header,bg=self.bg); controls.pack(side='right',anchor='n',pady=8); self.pause_btn=ttk.Button(controls,text='Pause',command=self.toggle); self.pause_btn.pack(side='left',padx=4); ttk.Button(controls,text='Refresh',command=self.refresh).pack(side='left',padx=4); ttk.Button(controls,text='Export CSV',command=self.export).pack(side='left',padx=4)
        self.status=self.label(root,'Connecting to hardware…',color=self.muted,size=10); self.status.pack(fill='x',padx=24,pady=(0,8),anchor='w')
        self.tabs=ttk.Notebook(root); self.tabs.pack(fill='both',expand=True,padx=24,pady=(0,5)); self.overview=tk.Frame(self.tabs,bg=self.bg); self.detail=tk.Frame(self.tabs,bg=self.bg); self.settings=tk.Frame(self.tabs,bg=self.bg); self.tabs.add(self.overview,text='Overview'); self.tabs.add(self.detail,text='All sensors'); self.tabs.add(self.settings,text='Settings')
        self.make_overview(); self.make_detail(); self.make_settings();
        if demo:
            now=time.time()
            for offset in range(-900,0,6): self.history.add(now+offset,demo_scan(offset)[0])
        self.footer=self.label(root,'Read-only  •  No root access  •  Values depend on driver support',color=self.muted,size=9); self.footer.pack(fill='x',padx=24,pady=(0,12),anchor='w')
        root.protocol('WM_DELETE_WINDOW',self.close); root.after(50,self.tick)
    def label(self,parent,text='',size=11,color=None,bold=False,bg=None):
        return self.tk.Label(parent,text=text,font=('Sans',size,'bold' if bold else 'normal'),fg=color or self.ink,bg=bg or self.bg,anchor='w',justify='left')
    def make_overview(self):
        tk=self.tk; ttk=self.ttk; cards=tk.Frame(self.overview,bg=self.bg); cards.pack(fill='x',pady=(12,6))
        names=['CPU','GPU','Storage','Memory','Battery','System','Fans']
        for i,g in enumerate(names):
            c=tk.Frame(cards,bg=self.panel,highlightbackground=self.line,highlightthickness=1,padx=13,pady=7); c.grid(row=i//4,column=i%4,sticky='nsew',padx=4,pady=4); cards.columnconfigure(i%4,weight=1,uniform='card')
            self.label(c,g.upper(),size=10,color=COLORS[g],bold=True,bg=self.panel).pack(anchor='w'); value=self.label(c,'—',size=23,bold=True,bg=self.panel); value.pack(anchor='w'); sub=self.label(c,'Waiting for data',size=9,color=self.muted,bg=self.panel); sub.pack(anchor='w'); self.cards[g]=(value,sub)
        summary=tk.Frame(cards,bg=self.panel,highlightbackground=self.line,highlightthickness=1,padx=13,pady=7); summary.grid(row=1,column=3,sticky='nsew',padx=4,pady=4); self.label(summary,'THERMAL STATUS',size=10,color=self.accent,bold=True,bg=self.panel).pack(anchor='w'); self.health=self.label(summary,'—',size=19,bold=True,bg=self.panel); self.health.pack(anchor='w'); self.count=self.label(summary,'0 sensors',size=9,color=self.muted,bg=self.panel); self.count.pack(anchor='w')
        graph=tk.Frame(self.overview,bg=self.panel,highlightbackground=self.line,highlightthickness=1); graph.pack(fill='both',expand=True,padx=4,pady=(5,5)); head=tk.Frame(graph,bg=self.panel); head.pack(fill='x',padx=14,pady=(10,3)); self.label(head,'Temperature history',size=15,bold=True,bg=self.panel).pack(side='left'); self.chart_group=tk.StringVar(value='All'); cb=ttk.Combobox(head,textvariable=self.chart_group,values=('All',)+GROUPS[:-1],state='readonly',width=11); cb.pack(side='right'); cb.bind('<<ComboboxSelected>>',lambda e:self.draw()); self.range_var=tk.StringVar(value=str(self.cfg['history'])); cb2=ttk.Combobox(head,textvariable=self.range_var,values=('5','15','30','60'),state='readonly',width=4); cb2.pack(side='right',padx=(0,10)); cb2.bind('<<ComboboxSelected>>',lambda e:self.draw()); self.label(head,'Minutes',size=9,color=self.muted,bg=self.panel).pack(side='right',padx=5)
        self.canvas=tk.Canvas(graph,bg=self.panel,highlightthickness=0,height=170); self.canvas.pack(fill='both',expand=True,padx=10,pady=(0,6)); self.canvas.bind('<Configure>',lambda e:self.draw()); self.graph_caption=self.label(graph,'Hottest sensor per component · °C · gaps indicate unavailable readings',size=9,color=self.muted,bg=self.panel); self.graph_caption.pack(anchor='w',padx=14,pady=(0,8)); self.notice=self.label(self.overview,'',size=9,color=self.muted); self.notice.configure(wraplength=780); self.notice.pack(fill='x',padx=6,pady=3)
    def make_detail(self):
        tk=self.tk; ttk=self.ttk; bar=tk.Frame(self.detail,bg=self.bg); bar.pack(fill='x',pady=12); self.label(bar,'Sensor readings & session statistics',size=16,bold=True).pack(side='left'); self.filter_var=tk.StringVar(value='All'); cb=ttk.Combobox(bar,textvariable=self.filter_var,values=('All',)+GROUPS,state='readonly',width=13); cb.pack(side='right'); cb.bind('<<ComboboxSelected>>',lambda e:self.update_table()); ttk.Button(bar,text='Reset statistics',command=self.reset).pack(side='right',padx=8)
        columns=('component','sensor','source','now','min','max','avg','status'); self.tree=ttk.Treeview(self.detail,columns=columns,show='headings'); widths=(90,210,120,90,75,75,75,95)
        for key,title,w in zip(columns,('Component','Sensor','Driver / source','Current','Min','Max','Avg','Status'),widths): self.tree.heading(key,text=title); self.tree.column(key,width=w,minwidth=55,stretch=key in ('sensor','source'),anchor='w' if key in columns[:3] else 'center')
        y=ttk.Scrollbar(self.detail,orient='vertical',command=self.tree.yview); x=ttk.Scrollbar(self.detail,orient='horizontal',command=self.tree.xview); self.tree.configure(yscrollcommand=y.set,xscrollcommand=x.set); x.pack(side='bottom',fill='x'); y.pack(side='right',fill='y'); self.tree.pack(fill='both',expand=True); self.tree.tag_configure('Warm',foreground='#f4c46c'); self.tree.tag_configure('Critical',foreground='#ff8990'); self.tree.tag_configure('missing',foreground=self.muted)
    def make_settings(self):
        tk=self.tk; ttk=self.ttk; frame=tk.Frame(self.settings,bg=self.bg); frame.pack(fill='both',expand=True,padx=16,pady=12); self.label(frame,'Monitoring preferences',size=18,bold=True).grid(row=0,column=0,columnspan=3,sticky='w',pady=(0,12)); self.settings_vars['interval']=tk.StringVar(value=str(self.cfg['interval'])); self.settings_vars['history']=tk.StringVar(value=str(self.cfg['history']));
        for i,(k,title,choices) in enumerate([('interval','Refresh interval (seconds)',('1','2','3','5','10')),('history','Default history (minutes)',('5','15','30','60'))],1): self.label(frame,title).grid(row=i,column=0,sticky='w',pady=4); ttk.Combobox(frame,textvariable=self.settings_vars[k],values=choices,state='readonly',width=9).grid(row=i,column=1,sticky='w',padx=8)
        for i,(k,title) in enumerate([('nvidia','Poll NVIDIA GPU (may wake the GPU and increase battery drain)'),('notifications','Desktop temperature notifications')],3): self.settings_vars[k]=tk.BooleanVar(value=self.cfg[k]); ttk.Checkbutton(frame,text=title,variable=self.settings_vars[k]).grid(row=i,column=0,columnspan=3,sticky='w',pady=4)
        self.label(frame,'Temperature alert thresholds (°C)',size=14,bold=True).grid(row=5,column=0,columnspan=3,sticky='w',pady=(12,4)); self.label(frame,'Warning',color=self.muted).grid(row=6,column=1,sticky='w',padx=8); self.label(frame,'Critical',color=self.muted).grid(row=6,column=2,sticky='w',padx=8)
        for i,g in enumerate(GROUPS[:-1],7):
            self.label(frame,g).grid(row=i,column=0,sticky='w',pady=3)
            for j,v in enumerate(self.cfg['thresholds'][g],1): var=tk.StringVar(value=str(v)); self.settings_vars[g,j]=var; ttk.Entry(frame,textvariable=var,width=11).grid(row=i,column=j,sticky='w',padx=8,pady=2)
        self.label(frame,'These are configurable alert limits, not manufacturer operating guarantees.\nLower reported hardware limits take precedence. No automatic shutdown or fan control.',size=9,color=self.muted).grid(row=13,column=0,columnspan=3,sticky='w',pady=(8,5)); ttk.Button(frame,text='Save settings',command=self.apply_settings).grid(row=14,column=0,sticky='w',pady=4)
    def apply_settings(self):
        try:
            cfg={k:(int(self.settings_vars[k].get()) if k in ('interval','history') else self.settings_vars[k].get()) for k in ('interval','history','nvidia','notifications')}; cfg['thresholds']={}
            for g in GROUPS[:-1]:
                w,c=(float(self.settings_vars[g,j].get()) for j in (1,2))
                if not 0<=w<c<=150: raise ValueError(f'{g}: require 0 ≤ warning < critical ≤ 150.')
                cfg['thresholds'][g]=[w,c]
            if not self.demo: save_config(cfg)
            self.cfg=cfg; self.range_var.set(str(cfg['history'])); self.next_poll=0; self.last_states.clear(); self.render(); self.messagebox.showinfo(APP,'Settings saved.' if not self.demo else 'Demo settings applied (not saved).')
        except (ValueError,OSError) as e: self.messagebox.showerror(APP,str(e))
    def refresh(self):
        if not self.busy: self.start_poll()
    def toggle(self):
        self.paused=not self.paused; self.pause_btn.configure(text='Resume' if self.paused else 'Pause'); self.next_poll=0; self.render()
    def reset(self):
        self.history.stats.clear(); self.update_table()
    def close(self):
        self.closed=True; self.root.destroy()
    def start_poll(self):
        self.busy=True; enabled=self.cfg['nvidia']; started=time.monotonic()
        def worker():
            try: ss,notes=demo_scan() if self.demo else scan(nvidia=enabled)
            except Exception as e: ss,notes=[],[f'Scan failed: {e}']
            self.q.put((time.time(),ss,notes,time.monotonic()-started))
        threading.Thread(target=worker,daemon=True).start()
    def tick(self):
        if self.closed:return
        try:
            stamp,ss,notes,duration=self.q.get_nowait(); self.busy=False; self.last_sample=stamp; self.last_duration=duration; self.current=ss; self.notes=notes; self.history.add(stamp,ss); self.notify(ss); self.render(); self.next_poll=time.monotonic()+self.cfg['interval']
        except queue.Empty: pass
        if not self.paused and not self.busy and time.monotonic()>=self.next_poll: self.start_poll()
        self.root.after(150,self.tick)
    def notify(self,ss):
        active={}
        for s in ss:
            if s.unit!='°C': continue
            state=severity(s,self.cfg['thresholds']); active[s.key]=state; prev=self.last_states.get(s.key,'Normal'); last=self.last_notify.get(s.key,(-math.inf,'')); now=time.monotonic()
            if alert_transition(prev,state) and (now-last[0]>=60 or state=='Critical' and last[1]!='Critical') and self.cfg['notifications'] and not self.demo and shutil.which('notify-send'):
                try:
                    subprocess.Popen(['notify-send','-a',APP,'-u','critical' if state=='Critical' else 'normal',f'{s.group}: {state}',f'{s.label}: {s.value:.1f} °C'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); self.last_notify[s.key]=(now,state)
                except OSError: pass
        self.last_states=active
    def render(self):
        ss=self.current; states=[severity(s,self.cfg['thresholds']) for s in ss if s.unit=='°C']; critical=states.count('Critical'); warm=states.count('Warm'); color={'Normal':'#64d6aa','Warm':'#f4c46c','Critical':'#ff8990','No data':self.muted}
        for g,(value,sub) in self.cards.items():
            items=[s for s in ss if s.group==g and s.unit==('RPM' if g=='Fans' else '°C')]
            if not items: value.configure(text='—',fg=self.muted); sub.configure(text='Not exposed / unavailable'); continue
            top=max(items,key=lambda s:s.value); state='Critical' if any(severity(s,self.cfg['thresholds'])=='Critical' for s in items) else 'Warm' if any(severity(s,self.cfg['thresholds'])=='Warm' for s in items) else 'Normal'
            value.configure(text=f'{top.value:,.0f} RPM' if g=='Fans' else f'{top.value:.0f} °C',fg=self.ink if g=='Fans' else color[state]); sub.configure(text=f'{len(items)} sensor(s) · max speed' if g=='Fans' else f'{len(items)} sensor(s) · {state}')
        state='Critical' if critical else 'Warm' if warm else 'Normal' if states else 'No data'; self.health.configure(text=state,fg=color[state]); self.count.configure(text=f'{len(states)} temp · {critical+warm} elevated'); self.status.configure(text=('PAUSED  ·  ' if self.paused else 'LIVE  ·  ')+ (f'Last sample {dt.datetime.fromtimestamp(self.last_sample):%H:%M:%S}  ·  Scan {self.last_duration:.2f}s  ·  {len(ss)} readings' if self.last_sample else 'Waiting for first sample')); self.notice.configure(text='  |  '.join(self.notes)); self.update_table(); self.draw()
    def update_table(self):
        selected=self.tree.selection(); current_ids=set(self.tree.get_children()); wanted=set(); group=self.filter_var.get()
        for s in self.current:
            if group!='All' and s.group!=group: continue
            wanted.add(s.key); stat=self.history.stats.get(s.key); fmt=lambda v:f'{v:.1f}°' if v is not None else '—'; state=severity(s,self.cfg['thresholds']); values=(s.group,s.label,s.source,f'{s.value:.1f} {s.unit}',fmt(stat[0]) if stat else '—',fmt(stat[1]) if stat else '—',fmt(stat[2]/stat[3]) if stat else '—',state)
            if s.key in current_ids:self.tree.item(s.key,values=values,tags=(state,))
            else:self.tree.insert('','end',iid=s.key,values=values,tags=(state,))
        for key in current_ids-wanted:self.tree.delete(key)
        if selected and selected[0] in wanted:self.tree.selection_set(selected[0])
    def draw(self):
        c=self.canvas; c.delete('all'); w,h=c.winfo_width(),c.winfo_height()
        if w<120 or h<100:return
        left,right,top,bottom=46,w-18,12,h-45; now=self.last_sample or time.time(); minutes=int(self.range_var.get()); start=now-minutes*60; groups=GROUPS[:-1] if self.chart_group.get()=='All' else (self.chart_group.get(),); data={g:self.history.series(g,minutes,now) for g in groups}; vals=[v for series in data.values() for _,v in series if v is not None]; lo=min(20,math.floor(min(vals,default=20)/10)*10); hi=max(100,math.ceil(max(vals,default=100)/10)*10); xp=lambda t:left+(t-start)/(minutes*60)*(right-left); yp=lambda v:bottom-(v-lo)/(hi-lo)*(bottom-top)
        for i in range(5):
            v=lo+(hi-lo)*i/4; y=yp(v); c.create_line(left,y,right,y,fill=self.line); c.create_text(left-7,y,text=f'{v:.0f}°',fill=self.muted,anchor='e',font=('Sans',9))
        for i in range(5):
            x=left+(right-left)*i/4; c.create_line(x,top,x,bottom,fill=self.line); c.create_text(x,bottom+11,text='now' if i==4 else f'−{minutes*(4-i)/4:g}m',fill=self.muted,font=('Sans',9))
        if not vals:c.create_text((left+right)/2,(top+bottom)/2,text='Waiting for temperature samples',fill=self.muted,font=('Sans',12))
        for idx,(g,series) in enumerate(data.items()):
            segment=[]; prev=None
            def flush():
                if len(segment)>=4:c.create_line(*segment,fill=COLORS[g],width=2)
                elif len(segment)==2:
                    x,y=segment;c.create_oval(x-2,y-2,x+2,y+2,fill=COLORS[g],outline='')
            for t,v in series:
                if v is None or prev is not None and t-prev>max(12,self.cfg['interval']*3):flush();segment=[]
                if v is not None:segment.extend((xp(t),yp(v)))
                prev=t
            flush(); x=left+idx*(right-left)/len(data); c.create_line(x,h-12,x+13,h-12,fill=COLORS[g],width=3); c.create_text(x+18,h-12,text=g,anchor='w',fill=self.muted,font=('Sans',9))
    def export(self):
        if not self.history.samples: self.messagebox.showinfo(APP,'No samples to export.'); return
        path=self.dialog.asksaveasfilename(defaultextension='.csv',initialfile=('demo-' if self.demo else '')+'thermal-g15-'+dt.date.today().isoformat()+'.csv',filetypes=[('CSV files','*.csv')]);
        if path:
            try:self.history.export(path);self.messagebox.showinfo(APP,'CSV saved (up to the last 60 minutes).')
            except OSError as e:self.messagebox.showerror(APP,str(e))

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--demo',action='store_true',help='Use simulated sensors');p.add_argument('--check',action='store_true',help='Print sensor discovery JSON and exit');p.add_argument('--nvidia',action='store_true',help='Include NVIDIA in --check');args=p.parse_args()
    if args.check:
        ss,notes=demo_scan() if args.demo else scan(nvidia=args.nvidia); print(json.dumps({'demo':args.demo,'sensors':[asdict(s) for s in ss],'notes':notes},indent=2)); return 0 if any(s.unit=='°C' for s in ss) else 2
    try:
        import tkinter as tk
        root=tk.Tk()
    except (ImportError,RuntimeError) as e: p.exit(1,f'Install Fedora python3-tkinter: {e}\n')
    except Exception as e:p.exit(1,f'Cannot open desktop window: {e}\n')
    Monitor(root,args.demo); root.mainloop(); return 0

if __name__=='__main__':raise SystemExit(main())
