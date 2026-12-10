import csv, json, subprocess, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from thermal_monitor import Sensor, History, scan, severity, DEFAULTS, load_config, save_config, alert_transition, parse_nvidia

class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.root=Path(self.temp.name)
    def tearDown(self): self.temp.cleanup()
    def put(self,p,v):
        p=self.root/p; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(str(v)); return p
    def hw(self,i,chip,**attrs):
        self.put(f'class/hwmon/hwmon{i}/name',chip)
        for k,v in attrs.items(): self.put(f'class/hwmon/hwmon{i}/{k}',v)
    def test_cpu_and_hardware_limits(self):
        self.hw(0,'coretemp',temp1_input=61000,temp1_label='Package id 0',temp1_crit=100000,temp1_max=85000,temp2_input=42000,temp2_label='Core 0')
        ss,_=scan(self.root); self.assertEqual(len(ss),2); package=next(s for s in ss if s.value==61); self.assertEqual((package.group,package.critical,package.maximum),('CPU',100,85))
    def test_all_groups_and_units(self):
        self.hw(0,'nvme',temp1_input=39000);self.hw(1,'amdgpu',temp1_input=50000,power1_input=18000000);self.hw(2,'dell_smm',fan1_input=0,fan2_input=3200,temp1_input=44000,temp1_label='Motherboard');self.hw(3,'spd5118',temp1_input=41000);self.put('class/power_supply/BAT0/type','Battery');self.put('class/power_supply/BAT0/temp',320)
        ss,_=scan(self.root); self.assertEqual({s.group for s in ss},{'Storage','GPU','Fans','System','Memory','Battery'}); self.assertIn((18,'W'),[(s.value,s.unit) for s in ss]); self.assertIn((0,'RPM'),[(s.value,s.unit) for s in ss]); self.assertIn((32,'°C'),[(s.value,s.unit) for s in ss])
    def test_bad_values_and_fault(self):
        self.hw(0,'coretemp',temp1_input='oops',temp2_input=999000,temp3_input='nan',temp4_input=50000,temp4_fault=1,temp5_input=39000)
        ss,_=scan(self.root); self.assertEqual([s.value for s in ss],[39])
    def test_thermal_zone_fallback(self):
        self.put('class/thermal/thermal_zone0/type','x86_pkg_temp');self.put('class/thermal/thermal_zone0/temp',58000);self.put('class/thermal/thermal_zone0/trip_point_0_type','critical');self.put('class/thermal/thermal_zone0/trip_point_0_temp',99000)
        ss,_=scan(self.root); self.assertEqual((ss[0].group,ss[0].critical),('CPU',99));self.hw(0,'coretemp',temp1_input=55000);ss,_=scan(self.root);self.assertEqual(len(ss),1)
    def test_nvidia(self):
        calls=[]
        def run(cmd,**kwargs):calls.append(cmd);return SimpleNamespace(stdout='GPU-abc, NVIDIA GeForce RTX 3050, 55, 42, 18.5, 1024\nGPU-def, Other, N/A, 0, [N/A], 10')
        ss,_=scan(self.root,nvidia=True,runner=run);self.assertEqual(len(ss),6);self.assertEqual(len(calls),1);self.assertEqual(len({s.key for s in ss}),6)
        self.assertEqual(parse_nvidia('broken,row'),[])
    def test_nvidia_failure_and_opt_out(self):
        def fail(*a,**kw):raise subprocess.TimeoutExpired('nvidia-smi',5)
        self.hw(0,'coretemp',temp1_input=50000);ss,notes=scan(self.root,True,fail);self.assertEqual(len(ss),1);self.assertTrue(any('unavailable' in n for n in notes))
        ss,notes=scan(self.root,False,lambda *a,**k:self.fail('GPU must not be polled'));self.assertEqual(len(ss),1)
    def test_missing_sensors(self):
        ss,notes=scan(self.root);self.assertEqual(ss,[]);self.assertTrue(any('No readable' in n for n in notes))
    def test_thresholds(self):
        for val,expected in [(79,'Normal'),(80,'Warm'),(90,'Critical')]: self.assertEqual(severity(Sensor('x','GPU','gpu','x',val),DEFAULTS['thresholds']),expected)
        self.assertEqual(severity(Sensor('x','CPU','cpu','x',76,maximum=70,critical=75),DEFAULTS['thresholds']),'Critical');self.assertTrue(alert_transition('Warm','Critical'));self.assertFalse(alert_transition('Critical','Warm'));self.assertFalse(alert_transition('Warm','Warm'))
    def test_history_and_csv(self):
        h=History();s=lambda v:Sensor('x','CPU','package','coretemp',v);h.add(100,[s(40)]);h.add(110,[s(60)]);h.add(120,[]);self.assertEqual(h.stats['x'],(40,60,100,2));self.assertEqual(h.series('CPU',5,120),[(100,40),(110,60),(120,None)]);p=self.root/'export.csv';h.export(p)
        with p.open() as f: rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),2);self.assertEqual(rows[1]['value'],'60');h.add(4000,[s(50)]);self.assertEqual(len(h.samples),1)
    def test_config(self):
        p=self.root/'settings.json';self.assertEqual(load_config(p),DEFAULTS);cfg=load_config(p);cfg['nvidia']=True;save_config(cfg,p);self.assertTrue(load_config(p)['nvidia']);p.write_text(json.dumps({'interval':0,'thresholds':{'CPU':[100,10]},'notifications':'yes'}));self.assertEqual(load_config(p),DEFAULTS);p.write_text('bad');self.assertEqual(load_config(p),DEFAULTS)

if __name__=='__main__': unittest.main(verbosity=2)
