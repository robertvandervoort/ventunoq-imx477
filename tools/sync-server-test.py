#!/usr/bin/env python3
"""Test hardware sync through the frame server (../docs/SYNC.md): the first sink picture, the sink alone
keeping the source up, recovery when the source's capture program is killed, and idle stop.

usage: sync-server-test.py http://HOST:PORT SERVER-LOG-FILE

The log file is the server's output (it is read for the source capture program's process
id). Run the server by hand on a spare port, with VQ_CAM_SYNC=0:1, VQ_CAM_IDLE_STOP_S=10
and its output in a file. Needs python3-pil. Kills the source's capture program once.
"""
import urllib.request, time, json, io, subprocess, re, sys
from PIL import Image
U=sys.argv[1]; LOG=sys.argv[2]
def get(cam):
    r=urllib.request.urlopen(f'{U}/frame.jpg?camera=ventunoq:{cam}',timeout=30); d=r.read()
    g=Image.open(io.BytesIO(d)).convert('L').resize((64,48)); px=list(g.getdata())
    return int(r.headers['X-Frame-Monotonic-Us']), round(sum(px)/len(px))
def status():
    return {c['id'].split(':')[1]:c for c in json.load(urllib.request.urlopen(U+'/status'))['cameras']}
st=status(); print('0. before: streaming', st['camera0-imx477']['streaming'], st['camera1-imx477']['streaming'])
print('1. first sink picture after a start: brightness', get('camera1-imx477')[1])
for i in range(3): time.sleep(0.3); print('   next', get('camera1-imx477')[1])
st=status(); print('   source streaming:', st['camera0-imx477']['streaming'], '(nobody asked for it)')
print('2. ask the sink only for 25 s (idle stop is 10 s)')
t=time.time(); n=0
while time.time()-t<25: get('camera1-imx477'); n+=1; time.sleep(0.5)
st=status(); s0=st['camera0-imx477']; s1=st['camera1-imx477']
print('   sink pictures fetched',n,'; source streaming',s0['streaming'],'; errors',repr(s0['error']),repr(s1['error']))
starts=(s0['starts_total'],s1['starts_total'])
print('3. kill the source capture program while the sink runs')
pid=re.findall(r'camera0-imx477: stream started \(pid (\d+)\)', open(LOG).read())[-1]
subprocess.run(['sudo','kill','-KILL',pid]); print('   killed pid',pid)
ok=fail=0; t=time.time(); last=''
while time.time()-t<20:
    try: get('camera1-imx477'); ok+=1
    except Exception as e: fail+=1; last=str(e)
    time.sleep(0.5)
st=status(); s0=st['camera0-imx477']; s1=st['camera1-imx477']
print('   in the 20 s after: sink requests ok',ok,'failed',fail,last,'; new starts: source',s0['starts_total']-starts[0],'sink',s1['starts_total']-starts[1],'; streaming',s0['streaming'],s1['streaming'],'; sink error',repr(s1['error']))
rs=[]
for i in range(10):
    a=get('camera0-imx477')[0]; b=get('camera1-imx477')[0]; d=b-a; rs.append(d-round(d/33329.0)*33329.0)
print('   after recovery, 10 pairs: remainder after whole frames %.0f to %.0f us'%(min(rs),max(rs)))
print('4. stop asking; after 14 s both should be idle')
time.sleep(14); st=status(); print('   streaming', st['camera0-imx477']['streaming'], st['camera1-imx477']['streaming'])
