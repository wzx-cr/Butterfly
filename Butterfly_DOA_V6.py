"""Butterfly DOA prototype for Butterfly W/L/R/Z and dataset W/X/Y/Z layouts.
Uncalibrated directions only. No external web service. Ctrl+C stops capture.
"""
import argparse, base64, csv, io, json, math, secrets, sys, time, wave, webbrowser
from collections import deque
from pathlib import Path
import numpy as np
RATE=48000
HOP=480
N=1920
VERTICAL_GAIN=1.45
VERTICAL_BIAS_DEG=-3.5
# Physical mounting polarity. Set to -1 only when the installed Z dipole is
# wired with its positive lobe opposite to the documented array direction.
VERTICAL_POLARITY=1.0
INPUT_LAYOUT="raw"
import struct, re, urllib.request, zipfile, threading

def info(path):
    """Return RIFF audio layout, including WAVE_FORMAT_EXTENSIBLE files."""
    with open(path,'rb') as f:
        hdr=f.read(12)
        if hdr[:4]!=b'RIFF' or hdr[8:]!=b'WAVE':
            raise ValueError('expected RIFF WAV')
        fmt=payload=None
        while True:
            h=f.read(8)
            if len(h)<8: break
            kind,n=struct.unpack('<4sI',h)
            start=f.tell()
            if kind==b'fmt ' and n>=16:
                fmt=struct.unpack('<HHIIHH',f.read(16))
            if kind==b'data':
                payload=start,n
                break
            f.seek(start+n+(n&1))
        if not fmt or fmt[0] not in (1,3,65534) or fmt[1]!=4 or fmt[5] not in (16,32) or not payload:
            raise ValueError('WAV must be four-channel PCM/Float32')
        start,n=payload
        block=fmt[1]*fmt[5]//8
        if n%block or n==0 or f.seek(0,2)<start+n:
            raise ValueError('WAV data is empty or truncated')
        return fmt[0],start,n//block,fmt[1],fmt[2],fmt[5]

def samples(path):
    tag,offset,frames,channels,rate,bits=info(path)
    block=channels*bits//8
    with open(path,'rb') as f:
        f.seek(offset)
        while frames:
            n=min(65536,frames)
            data=f.read(n*block)
            if len(data)!=n*block: raise IOError('truncated WAV data')
            if bits==16:
                arr=np.frombuffer(data,'<i2').reshape(n,channels).astype(np.float64)/(2.0**15)
            elif tag==3:
                arr=np.frombuffer(data,'<f4').reshape(n,channels).astype(np.float64)
            else:
                arr=np.frombuffer(data,'<i4').reshape(n,channels).astype(np.float64)/(2.0**31)
            if not np.isfinite(arr).all(): raise ValueError('WAV contains non-finite samples')
            yield arr
            frames-=n

def read(path):
    rate=info(path)[4]
    x=np.concatenate(list(samples(path)),axis=0).astype(np.float64,copy=False)
    if rate != RATE:
        old=np.arange(len(x),dtype=np.float64)
        new=np.arange(0,len(x),rate/RATE,dtype=np.float64)
        x=np.column_stack([np.interp(new,old,x[:,j]) for j in range(x.shape[1])])
    return x

class FloatWriter:
    """Match the observed Butterfly RIFF layout: fmt, fact, PEAK, data."""
    def __init__(self,path,stamp=None):
        self.frames=0
        self.stamp=int(time.time()) if stamp is None else stamp
        self.peaks=np.zeros(4)
        self.pos=[0]*4
        self.file=open(path,'xb')
        try:self.checkpoint()
        except BaseException:
            self.file.close()
            raise
    def checkpoint(self):
        n=self.frames*16
        h=struct.pack('<4sI4s4sIHHIIHH',b'RIFF',96+n,b'WAVE',b'fmt ',16,3,4,RATE,RATE*16,16,32)
        h+=struct.pack('<4sII4sIII',b'fact',4,self.frames,b'PEAK',40,1,self.stamp)
        h+=b''.join(struct.pack('<fI',v,i) for v,i in zip(self.peaks,self.pos))
        h+=struct.pack('<4sI',b'data',n)
        self.file.seek(0)
        self.file.write(h)
        self.file.seek(104+n)
        self.file.flush()
    def write(self,x):
        if not len(x):return
        if self.frames+len(x)>(0xffffffff-96)//16:raise ValueError('超出 WAV 容量')
        if x.dtype.kind=='i':
            x=x.astype(np.float64)*(2.0**-31)
        a=np.asarray(x,dtype='<f4',order='C')
        y=np.abs(a)
        indices=y.argmax(axis=0)
        for j,k in enumerate(indices):
            if y[k,j]>self.peaks[j]:
                self.peaks[j]=y[k,j]
                self.pos[j]=self.frames+int(k)
        self.file.write(a.tobytes())
        old=self.frames
        self.frames+=len(a)
        if old//RATE!=self.frames//RATE:self.checkpoint()
    def close(self):
        try:self.checkpoint()
        finally:self.file.close()

def new_file(folder,ts):
    stem=ts.strftime('Butterfly_%Y-%m-%d_%H%M%S')
    for i in range(10000):
        file=folder/(stem+('' if not i else f'_{i:02d}')+'.wav')
        try:return file,FloatWriter(file)
        except FileExistsError:continue
    raise FileExistsError(stem)

def convert(path):
    path=Path(path).resolve()
    info(path)
    ts=datetime.fromtimestamp(path.stat().st_mtime)
    match=re.match(r'Butterfly_(\d{4})-?(\d\d)-?(\d\d)_(\d{6})',path.stem)
    if match:
        try:ts=datetime.strptime(''.join(match.groups()),'%Y%m%d%H%M%S')
        except ValueError:pass
    folder=path.parent/'Butterfly_Float32'
    folder.mkdir(exist_ok=True)
    out,w=new_file(folder,ts)
    try:
        try:
            for buf in samples(path):w.write(buf)
        finally:w.close()
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    print('转换完成',out)
    return out

def pick_files():
    import tkinter as tk
    from tkinter import filedialog,messagebox
    root=tk.Tk()
    root.withdraw()
    paths=filedialog.askopenfilenames(title='选择旧版四通道 WAV（可多选）',initialdir=str(OUT if OUT.is_dir() else OUT.parent),filetypes=[('WAV','*.wav')])
    saved=[]
    failed=[]
    for p in paths:
        try:saved.append(convert(p))
        except Exception as exc:failed.append(f'{Path(p).name}  {exc}')
    if paths:
        text=f'已生成 {len(saved)} 个 4 通道 Float32 副本。原文件保留。'
        if saved:text+='\n'+str(saved[0].parent)
        if failed:text+='\n'+'\n'.join(failed)
        messagebox.showinfo('转换结果',text)
        if saved and sys.platform=='win32':os.startfile(str(saved[0].parent))
    root.destroy()

# 40 ms trailing Hann STFT. One new hop of 480 samples every 10 ms.
# Empirical transfer curves for this Butterfly: microphone sensitivity relative
# to W, and phase in degrees. These are not a factory calibration. L/R use a
# shared gain prior (same model) to avoid treating a quiet sector as low gain.
FREQ=np.array([175,300,450,700,980,1325,1800,2400])
PHASE=np.array([[6,7,13],[10,12,19],[15,18,25],[23,28,36],
                [20,37,37],[20,40,45],[10,31,44],[10,27,32]])
AXIS_GAIN=np.array([[.57,.57,2.1],[.58,.58,2.3],[.61,.61,2.6],[.78,.78,3.8],
                    [.82,.82,4.3],[1.09,1.09,5.2],[1.45,1.45,7.8],[1.7,1.7,12.]])
def curve(a):
    return np.stack([np.interp(FBIN,FREQ,x) for x in a.T],axis=1)
FBIN=np.fft.rfftfreq(N,1/RATE)[:100]
EQ=np.exp(-1j*np.radians(curve(PHASE)))/curve(AXIS_GAIN)
EDGES=[7,14,23,33,45,62,82,92]
PRIOR=np.array([.65,1.,1.,.85,.70,.46,.25,.12])
WIN=np.hanning(N)[:,None]
NORM=2/(N*float(np.sum(WIN**2)))
def pool(a):
    return np.add.reduceat(a,EDGES,axis=0)
def unit(a):
    return a/(np.linalg.norm(a,axis=-1,keepdims=True)+1e-15)
def slerp(a,b,f):
    if a is None:return b
    c=float(a@b)
    if c>.9995:return unit(a+(b-a)*f)
    if c<-.9995:return b
    angle=math.acos(c)
    return (math.sin((1-f)*angle)*a+math.sin(f*angle)*b)/math.sin(angle)
class Tracker:
    """Two causal estimates. No future samples, external labels or networking."""
    def __init__(self):
        self.buf=np.empty((0,4))
        self.x=np.zeros((N,4))
        self.n=0
        self.ps=self.cs=self.fast=self.mid=self.slow=None
        self.floor=-81.
        self.votes=deque(maxlen=6)
        self.hold=self.miss=self.count=0
    def reset_stream(self,skip=0):
        n=self.n+len(self.buf)+skip
        self.__init__()
        self.n=n
    def push(self,x):
        if len(self.buf): x=np.concatenate((self.buf,x))
        stop=len(x)-len(x)%HOP
        for j in range(0,stop,HOP):
            self.x[:-HOP]=self.x[HOP:]
            self.x[-HOP:]=x[j:j+HOP]
            self.n+=HOP
            yield self.process()
        self.buf=x[stop:].copy()
    def process(self):
        f=np.fft.rfft(self.x*WIN,axis=0)
        wp=np.abs(f[:161,0])**2
        level=10*math.log10(float(wp[7:100].sum())*NORM+1e-15)
        # Pitch-range periodicity after removing DC, rumble and upper frequencies.
        power=wp[5:]
        acf=np.fft.irfft(np.pad(power,(5,0)),n=N)
        pitch=float(np.max(acf[120:685])/(acf[0]+1e-12))
        flat=float(np.exp(np.log(power+1e-15).mean())/(power.mean()+1e-15))
        floor=self.floor
        self.floor=max(-94.,min(-52.,floor+(.07 if level<floor else .001)*(level-floor)))
        if INPUT_LAYOUT=='xyz':
            voiced=level>max(-85.,floor+3)
        else:
            voiced=level>max(-85.,floor+6) and pitch>.53 and flat<.16
        self.votes.append(int(voiced))
        if sum(self.votes)>=4:self.hold=14
        elif self.hold:self.hold-=1
        vad=int(self.hold>0)
        # Equalise in the complex domain before combining nearby bins.
        y=f[:100].copy()
        if INPUT_LAYOUT!='xyz':
            y[:,1:]*=EQ
        ps=pool(abs(y)**2)
        cs=pool(y[:,1:]*y[:,:1].conj())
        if self.ps is None:self.ps,self.cs=ps,cs
        else:
            self.ps += .32*(ps-self.ps)
            self.cs += .32*(cs-self.cs)
        p,c=self.ps,self.cs
        d=c.real/(p[:,:1]+1e-16)
        mag=np.linalg.norm(d,axis=1)
        coh=np.minimum(1.,abs(c)/np.sqrt(p[:,:1]*p[:,1:]+1e-24))
        reliability=(coh*coh).mean(1)**.5
        weights=(p[:,0]**.48)*PRIOR*reliability*np.minimum(1,mag/.32)*np.minimum(1,1.9/(mag+1e-15))
        dirs=unit(d)
        centre=unit(weights@dirs)
        weights*=.18+.82*np.maximum(0,dirs@centre)
        weights/=weights.sum()+1e-15
        g=weights@dirs
        q=float(min(1,np.linalg.norm(g)*(weights@reliability)))
        if INPUT_LAYOUT=='xyz':
            # Dataset layout is W, X, Y, Z. Its documented axes are
            # x=right, y=up, z=front, while V6 stores front/right/up.
            v=unit(np.array([g[2],g[0],g[1]]))
        else:
            v=unit(np.array([(g[0]+g[1])*.70710678,(g[1]-g[0])*.70710678,
                             VERTICAL_POLARITY*g[2]]))
        # V6 keeps the V4 horizontal solution and applies a configurable
        # elevation calibration after spatial fusion. This leaves azimuth
        # unchanged while correcting the vertical transfer mismatch.
        horizontal=np.hypot(v[0],v[1])
        elevation=np.arctan2(v[2],max(horizontal,1e-12))
        if INPUT_LAYOUT!='xyz':
            elevation=np.clip(elevation*VERTICAL_GAIN+np.radians(VERTICAL_BIAS_DEG),
                              -np.pi/2+1e-6,np.pi/2-1e-6)
        v=unit(np.array([np.cos(elevation)*np.cos(np.arctan2(v[1],v[0])),
                         np.cos(elevation)*np.sin(np.arctan2(v[1],v[0])),
                         np.sin(elevation)]))
        self.count+=1
        reliable=q>=.36 and level>=-85 and self.count>=4 and v@v>.9
        if reliable and level>=max(-85.,min(-70.,floor+4)):
            if self.miss>=15:self.fast=self.mid=self.slow=None
            self.miss=0
            self.fast=slerp(self.fast,v,.16+.17*q)
            self.mid=slerp(self.mid,v,.06)
            self.slow=slerp(self.slow,self.mid,.06)
        else:self.miss+=1
        vec=np.r_[self.slow,self.fast] if reliable and self.miss==0 else np.zeros(6)
        # Time is local to this stream, at the END of the current hop.
        return [round(self.n/RATE,6),round(level,2),round(q,4),*np.round(vec,7).tolist(),vad,round(pitch,3)]

class RobotImu:
    """Background reader for Microduck Studio diagnostics.

    The diagnostic gravity vector supplies roll and pitch.  It cannot observe
    rotation around gravity, so yaw compensation requires a separate heading
    sensor and is deliberately left unchanged.
    """
    def __init__(self, url='http://192.168.2.110:8000', period=0.5):
        self.url=url.rstrip('/') + '/api/diag'
        self.period=max(.1,float(period)); self.gravity=None; self.age=time.monotonic()
        self.error=''; self.stop=threading.Event()
        self.thread=threading.Thread(target=self._run,daemon=True,name='Butterfly-robot-imu')
        self.thread.start()
    def _run(self):
        while not self.stop.wait(self.period):
            try:
                req=urllib.request.Request(self.url,headers={'Cache-Control':'no-cache'})
                with urllib.request.urlopen(req,timeout=2.5) as r: data=r.read()
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    state=json.loads(z.read('state.json').decode('utf-8'))
                g=np.asarray(state.get('gravity'),dtype=float)
                if g.shape==(3,) and np.isfinite(g).all() and np.linalg.norm(g)>.5:
                    self.gravity=unit(g); self.age=time.monotonic(); self.error=''
            except Exception as exc:
                self.error=str(exc)
    def close(self): self.stop.set()
    def rotate(self, v):
        g=self.gravity
        if g is None or time.monotonic()-self.age>2.0:return np.asarray(v),False
        # Shortest rotation mapping measured down direction onto world down.
        target=np.array([0.,0.,-1.]); axis=np.cross(g,target); s=np.linalg.norm(axis)
        c=float(np.clip(g@target,-1.,1.))
        if s<1e-8:return np.asarray(v),True
        axis/=s; angle=math.atan2(s,c); vv=np.asarray(v,dtype=float)
        out=vv*math.cos(angle)+np.cross(axis,vv)*math.sin(angle)+axis*(axis@vv)*(1-math.cos(angle))
        return unit(out),True

def compensate_row(row, imu):
    if imu is None:return row
    a=np.asarray(row,dtype=float).copy()
    for start in (3,6):
        v,ok=imu.rotate(a[start:start+3])
        if ok:a[start:start+3]=v
    return a.tolist()

def replay(path):
    x=read(path)
    rows=list(Tracker().push(x))
    if not rows: raise ValueError('录音短于 40 ms')
    # W only, 16 kHz mono for the self-contained offline player.
    k=np.arange(-48,49)
    lp=np.sinc(.30*k)*np.hanning(len(k))
    a=np.convolve(x[:,0],lp/lp.sum(),'same')[::3]
    a=a*min(150.,.80/(1e-9+abs(a).max()))
    b=io.BytesIO()
    with wave.open(b,'wb') as f:
        f.setparams((1,2,16000,0,'NONE','')); f.writeframes((a*32767).astype('<i2').tobytes())
    return rows,base64.b64encode(b.getvalue()).decode('ascii')

def device(sd):
    apis = sd.query_hostapis()
    found = []
    for i, d in enumerate(sd.query_devices()):
        name = d["name"].casefold()
        api = apis[d["hostapi"]]["name"].casefold()
        if ("wdm-ks" in api and "soundskrit" in name and "raw" in name
                and "loopback" not in name and "环回" not in name
                and d["max_input_channels"] >= 12):
            found.append(i)
    if len(found) != 1:
        raise RuntimeError(f"找到 {len(found)} 个合适的 WDM-KS 端点。请只连接一台 Butterfly，切换到 Raw，退出官方软件后重启本程序。")
    return found[0]



import os, queue, threading
from datetime import datetime

OUT = Path(__file__).resolve().parent / 'Recordings'

# The file timeline is derived from each recorded segment itself, so it starts
# with empty state and is exactly reproducible by replaying just that WAV.
FIELDS=['time_s','w_dbfs','consistency','detected','az_right_deg','el_up_deg',
        'fast_az_right_deg','fast_el_up_deg','vad','periodicity','start_sample',
        'end_sample_exclusive','front','right','up','fast_front','fast_right','fast_up',
        'stream_warnings']
def angles(v):
    f,r,u=v
    el=math.degrees(math.atan2(u,math.hypot(f,r)))
    az=math.degrees(math.atan2(r,f))
    return [round(az,4) if abs(el)<82 else '',round(el,4)]
def valid(row):
    return bool(row[9] and row[1]>=-70 and row[2]>=.45 and sum(z*z for z in row[3:6])>.5)
def entry(row,warnings=0):
    ok=valid(row)
    end=int(round(row[0]*RATE))
    dirs=angles(row[3:6])+angles(row[6:9]) if ok else ['']*4
    return [*row[:3],int(ok),*dirs,*row[9:11],end-HOP,end,*row[3:9],warnings]

def unused(base):
    if not base.exists():return base
    return base.with_name(base.stem+'_'+secrets.token_hex(4)+base.suffix)
class Sidecar:
    def __init__(self,wavpath):
        self.path=unused(wavpath.with_name(wavpath.stem+'_V6.csv'))
        self.track=Tracker()
        self.handle=self.path.open('x',encoding='utf-8-sig',newline='')
        self.csv=csv.writer(self.handle)
        self.csv.writerow(FIELDS)
    def append(self,four,warnings):
        a=(four.astype(np.float64)*(2.**-31)).astype('<f4').astype(np.float64)
        for row in self.track.push(a):
            self.csv.writerow(entry(row,warnings))
            if self.track.n%RATE==0:self.handle.flush()
    def close(self):self.handle.close()

def get_reference(txt,duration):
    text=txt.read_text(encoding='utf-8-sig')
    lines=[l for l in text.splitlines() if l.strip() and not l.strip().startswith('#')]
    d=np.genfromtxt(io.StringIO('\n'.join(lines)),names=True)
    z=np.column_stack([d[k] for k in ['time_s','energy','azimuth_deg','elevation_deg']])
    if len(z)<2 or (np.diff(z[:,0])<=0).any() or not np.isfinite(z).all():
        raise ValueError('参考 TXT 应包含一条时间递增的官方方向轨迹。')
    if abs(z[-1,0]-duration)>.06:raise ValueError('参考 TXT 与 WAV 时长不同，请核对来源。')
    return z

def compare_csv(path,rows,ref):
    # Same time, same sign convention. No shift, axis fitting or rescaling.
    out=unused(path.with_name(path.stem+'_V6.csv'))
    diffs=[]; vertical_diffs=[]; azimuth_diffs=[]
    with out.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        extra=['official_t','energy','official_az','official_el','angle3d_deg'] if ref is not None else []
        w.writerow(FIELDS+extra)
        for row in rows:
            other=[]
            if ref is not None:
                i=int(np.searchsorted(ref[:,0],row[0]))
                j=min([max(0,i-1),min(i,len(ref)-1)],key=lambda k:abs(ref[k,0]-row[0]))
                t,conf,az,el=ref[j]
                other=['']*5
                if abs(t-row[0])<=.00501:
                    other=[t,conf,az,el,'']
                    if valid(row) and conf>=.5:
                        a,e=math.radians(az),math.radians(el)
                        v=[math.cos(a)*math.cos(e),math.sin(a)*math.cos(e),math.sin(e)]
                        diff=math.degrees(math.acos(np.clip(unit(np.asarray(row[3:6]))@v,-1,1)))
                        diffs.append(diff)
                        official_az,official_el=float(az),float(el)
                        pred_az,pred_el=angles(row[3:6])
                        vertical_diffs.append(abs(pred_el-official_el))
                        if pred_az!='':
                            azimuth_diffs.append(abs((pred_az-official_az+180)%360-180))
                        other[-1]=round(diff,3)
            w.writerow(entry(row)+other)
    print('已保存轨迹',out)
    if diffs:
        print(f'同一时刻，共同有效 {len(diffs)} 帧，平均三维夹角 {np.mean(diffs):.2f}°，中位数 {np.median(diffs):.2f}°。')
        print(f'垂直角 MAE {np.mean(vertical_diffs):.2f}°，方位角 MAE {np.mean(azimuth_diffs):.2f}°。官方轨迹仅为参照。')
    elif ref is not None:print('没有可比较的共同有效帧。')

class Recorder:
    """Commands and PCM blocks share one FIFO. Only the worker touches the WAV."""
    def __init__(self, folder=OUT, segment=3600*RATE):
        self.folder, self.segment = folder, segment
        self.jobs = queue.SimpleQueue()
        self.active = False
        self.overflow = False
        self.snapshot = dict(active=False, frames=0, name='', parts=0, alerts=0, error='', version=0)
        self.worker = threading.Thread(target=self._run, daemon=True, name='WAV writer')
        self.worker.start()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.jobs.put(('quit', None))
        self.worker.join()

    def feed(self, raw, warn):
        if self.active:
            if self.jobs.qsize() >= 512:
                self.overflow = True
            else:
                self.jobs.put((raw, warn))

    def command(self, action):
        ack = threading.Event()
        self.jobs.put((action, ack))
        if not ack.wait(8):
            raise TimeoutError('写入响应超时，请检查磁盘和录音状态。')
        return self.snapshot

    def _run(self):
        wav = side = None
        name, error = '', ''
        total = parts = alerts = version = 0
        def publish():
            nonlocal version
            version += 1
            self.snapshot = dict(active=self.active, frames=total, name=name,
                parts=parts, alerts=alerts, error=error, version=version)
        def close_part():
            nonlocal wav,side
            try:
                if wav is not None:
                    w, wav = wav, None
                    w.close()
            finally:
                if side is not None:
                    c,side=side,None
                    c.close()
        def open_part():
            nonlocal name, wav, parts, side, error
            parts += 1
            path, wav = new_file(self.folder,datetime.now())
            name = path.name
            try: side=Sidecar(path)
            except Exception as exc:
                side=None
                error='WAV 正常，CSV 创建失败。'+str(exc)
            print('录制中',self.folder/name,flush=True)
        while True:
            item, arg = self.jobs.get()
            cmd = isinstance(item,str)
            try:
                if self.overflow:
                    self.overflow = False
                    raise OSError('磁盘写入过慢，已停止录音，文件可能不完整。')
                if cmd:
                    if item == 'start' and not self.active:
                        total = parts = alerts = 0
                        name = error = ''
                        self.folder.mkdir(parents=True,exist_ok=True)
                        open_part()
                        self.active = True
                    elif item in ('finish','quit') and self.active:
                        self.active = False
                        close_part()
                        print(f'录制结束  {total/RATE:.2f} 秒  {parts} 个文件',flush=True)
                elif self.active:
                    alerts += int(arg)
                    four = np.frombuffer(item,'<i4').reshape(-1,12)[:,:4]
                    while len(four):
                        if wav.frames >= self.segment:
                            close_part()
                            open_part()
                        count = min(len(four),self.segment-wav.frames)
                        wav.write(four[:count])
                        if side is not None:
                            try:side.append(four[:count],alerts)
                            except Exception as exc:
                                error='WAV 继续写入，CSV 已中断。'+str(exc)
                                try:side.close()
                                except Exception:pass
                                side=None
                        total += count
                        four = four[count:]
            except Exception as exc:
                self.active = False
                error = '录音出错，请检查文件和磁盘空间。'+str(exc)
                try: close_part()
                except Exception: pass
                print(error,flush=True)
            finally:
                publish()
                if cmd and arg is not None: arg.set()
            if item == 'quit':break

PAGE=r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Butterfly · 声源方位</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0a121d;color:#edf6ff;font-family:system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1060px;width:94%;margin:28px auto}header,.bar,.actions,.transport{display:flex;gap:14px;align-items:center;flex-wrap:wrap}header,.bar{justify-content:space-between}header{margin-bottom:18px}h1{font-size:24px;margin:4px 0}small,.note{color:#9dafc3;line-height:1.75;font-size:13px}b{color:#52e1cc;letter-spacing:.13em;font-size:12px}
.panel{background:#101e2e;border:1px solid #223447;border-radius:18px;padding:20px}.grid{display:grid;grid-template-columns:1.3fr 1fr;gap:14px}.pill{background:#172c3e;border-radius:22px;padding:7px 15px;font-size:13px;color:#9ac8ed}
canvas{display:block;width:100%}#radar{height:clamp(315px,46vh,460px)}#elev{height:116px}
.numbers{display:flex;gap:12px;margin:12px 0 0}.numbers div{flex:1}.big{display:block;font-weight:550;letter-spacing:-1px;font-size:clamp(30px,4vw,49px);color:#61e6d4}.big.orange{color:#ffbe75}
button{font:inherit;font-size:14px;color:#ecf7ff;background:#20364c;border-radius:9px;padding:9px 14px;border:1px solid transparent;cursor:pointer}
button:hover{border-color:#65decd}button:disabled{opacity:.48;cursor:default}button.on,.primary{background:#55dfca;color:#082122;font-weight:600}.actions{gap:7px;margin-top:13px}
input{accent-color:#55dfca;min-width:0;cursor:pointer}#gate{width:100%;margin:10px 0}
hr{border:none;border-top:1px solid #29394c;margin:13px 0}
#timeline{height:85px;cursor:pointer}#time{font-family:monospace;font-size:16px}
#msg{color:#ffcb81;font-size:13px;margin-top:9px}.foot{margin-top:14px}.transport{margin-bottom:10px}#seek{flex:1}.muted{font-size:13px;color:#9dafc3}
@media(max-width:700px){.grid{grid-template-columns:1fr}main{margin:14px auto}.panel{padding:14px}#radar{height:300px}.transport{gap:6px}button{font-size:13px;padding:9px}.big{font-size:38px}}
#recBar{margin-bottom:14px;padding:14px 20px}#recBar .transport{margin:0 0 7px}#rec{color:#ffb1af;background:#432531;border-color:#85404a;min-width:128px}
#rec.recording{background:#ff8686;color:#361018}#recTime{font:18px monospace}#recNote{overflow-wrap:anywhere}#recErr{color:#ffc388}#folder{margin-left:auto}
</style>
<main><header><div><b>BUTTERFLY　/　DOA 06</b><h1>主声源方向跟踪 · V6</h1><small id="source"></small></div><div id="badge" class="pill"></div></header>
<section id="recBar" class="panel" hidden><div class="transport">
<button id="rec" disabled>●  开始录制</button><span id="recTime">00:00:00.0</span><small>四通道 Float32 WAV　+　同步 CSV</small><button id="folder">打开录音目录</button></div>
<div class="note" id="recNote">正在连接设备…</div><div id="recErr" role="alert"></div></section>
<div class="grid"><section class="panel"><div class="bar"><strong>水平方向</strong><small>俯视图 · 近 3 秒</small></div><canvas id="radar"></canvas><div id="refnote" style="color:#f5b267;font-size:13px" hidden></div>
<div class="bar"><small>圆周表示方向，不显示距离</small><small id="basis">阵列参考系</small></div></section>
<section class="panel"><div class="bar"><strong>相对角度</strong><small id="state"></small></div>
<div class="actions"><button id="stable" class="on">稳定</button><button id="fast">快速</button><button id="voice" class="on">仅语音</button></div>
<div class="numbers"><div><small>方位角　右为正</small><span class="big" id="az">—</span></div><div><small>俯仰角　上为正</small><span class="big orange" id="el">—</span></div></div>
<canvas id="elev"></canvas>
<div class="bar"><small id="level"></small><small id="quality"></small></div>
<hr><div class="bar"><small>检测门限</small><small id="gv"></small></div><input id="gate" type="range" min="-85" max="-35" value="-70" step="1">
<div class="actions"><button id="zero" class="primary">设为正前</button><button id="mirror">左右翻转</button><button id="flip">上下翻转</button><button id="reset">重置</button></div>
<div id="msg" role="status"></div></section></div>
<section class="panel foot"><div class="transport"><button class="primary" id="play">播放录音</button><span id="time">00:00</span><input type="range" id="seek" min="0" max="100" value="0" step="0.01"><small id="duration"></small><button id="csv">导出当前视图 CSV</button></div>
<div class="bar"><strong id="history">跟踪时间轴</strong><small>青色为有效估计，灰色为跳过的帧</small></div><canvas id="timeline"></canvas>
<div class="note" id="hint"></div></section>
<p class="note">未做已知方位校准。零点、左右和上下可能与实物不同。朝正前方持续发声时可设置水平零点，俯仰角仅供观察趋势。稳定模式的平滑更强，快速模式响应更快。语音筛选基于周期性，可能漏掉清辅音或误检音乐。强反射、多个同时声源或环境噪声均会影响读数。</p>
<audio id="sound" preload="auto"></audio></main>
<script>
const data=__DATA__,live=data.live,$=id=>document.getElementById(id), pi=Math.PI,deg=180/pi;
let rows=data.rows,now=0,bias=0,hor=1,vert=1,end=false,last=0,limit=720*100,gate=-70,fast=false,speech=true;
const dur=data.duration,audio=$('sound'),teal='#5de2d1',orange='#ffbc73',sub='#94afc7';
const fmt=t=>String(Math.floor(t/60)).padStart(2,'0')+':'+(t%60).toFixed(1).padStart(4,'0');
const valid=r=>!!r&&r[1]>=gate&&r[2]>=.45&&(!speech||r[9])&&Math.hypot(r[3],r[4],r[5])>.5;
const fid=()=>fast?6:3;
const bearing=r=>Math.atan2(r[fid()+1],r[fid()]), azimuth=r=>Math.atan2(Math.sin((bearing(r)-bias)*hor),Math.cos((bearing(r)-bias)*hor)), elevation=r=>Math.atan2(r[fid()+2]*vert,Math.hypot(r[fid()],r[fid()+1]));
const azOK=r=>valid(r)&&Math.abs(elevation(r)*deg)<82;
function index(){return live?rows.length-1:Math.min(rows.length-1,Math.floor((now-.01+1e-6)/.01))}
function cv(id){let c=$(id),s=window.devicePixelRatio||1,w=c.clientWidth,h=c.clientHeight;if(c.width!==Math.round(w*s)||c.height!==Math.round(h*s)){c.width=Math.round(w*s);c.height=Math.round(h*s)}
let a=c.getContext('2d');a.setTransform(s,0,0,s,0,0);a.clearRect(0,0,w,h);return [a,w,h]}
function ln(c,x,y,u,v,col,w=1){c.beginPath();c.moveTo(x,y);c.lineTo(u,v);c.strokeStyle=col;c.lineWidth=w;c.stroke()}
function dot(c,x,y,r,col,fill=true){c.beginPath();c.arc(x,y,r,0,2*pi);if(fill){c.fillStyle=col;c.fill()}else{c.strokeStyle=col;c.lineWidth=1;c.stroke()}}
function label(c,x,y,s,col=sub){c.textAlign='center';c.textBaseline='middle';c.font='13px system-ui';c.fillStyle=col;c.fillText(s,x,y)}
function draw(){
 const i=index(),r=rows[i],ok=valid(r)&&!end,az=ok&&azOK(r);
 $('state').textContent=end?'已停止':ok?'跟踪中':r&&r[1]>=gate?(speech&&!r[9]?'等待语音':'方向不稳定'):'等待声音';
 $('state').style.color=ok?teal:sub;$('zero').disabled=!az;$('csv').disabled=!rows.length;
 $('level').textContent='W  '+(r?r[1].toFixed(1):'—')+' dBFS';$('gv').textContent=gate+' dBFS';
 $('quality').textContent='频带一致性  '+(r?r[2].toFixed(2):'—');
 $('time').textContent=fmt(now);$('seek').value=now;
 $('az').textContent=az?Math.round(azimuth(r)*deg)+'°':'—';$('el').textContent=ok?Math.round(elevation(r)*deg)+'°':'—';
 $('basis').textContent=bias?'已设水平零点':'阵列参考系';
 let [c,w,h]=cv('radar'),x=w/2,y=h/2,R=Math.min(x,y)-38;
 for(let m=1;m<=4;m++)dot(c,x,y,R*m/4,'#284055',false);
 for(let m=0;m<72;m++){let u=m*pi/36,s=Math.sin(u),b=-Math.cos(u);ln(c,x+s*(m%9?R-5:0),y+b*(m%9?R-5:0),x+s*R,y+b*R,'#2e485e');if(m%9===0)label(c,x+s*(R+21),y+b*(R+21),['前','45°','右','135°','后','−135°','左','−45°'][m/9])}
 for(let n=Math.max(0,i-300);n<=i;n++){let k=rows[n];if(!azOK(k)||now-k[0]>3)continue;let a=azimuth(k);c.globalAlpha=Math.max(.04,.75-(now-k[0])/4);dot(c,x+R*Math.sin(a),y-R*Math.cos(a),3,teal)}c.globalAlpha=1;
 if(az){let a=azimuth(r),u=x+R*Math.sin(a),v=y-R*Math.cos(a);
 c.beginPath();c.moveTo(x,y);c.arc(x,y,R,a-pi/2-.14,a-pi/2+.14);c.closePath();c.fillStyle='#4be2ca20';c.fill();
 ln(c,x,y,u,v,teal,2);dot(c,u,v,12,'#5de2d136');dot(c,u,v,6,teal)}
 else label(c,x,y+28,ok?'接近垂直':end?'已停止':'暂无稳定方向');
 dot(c,x,y,6,'#d8f6ff');
 let ref=null;
 if(data.ref){
    let low=0,high=data.ref.length-1;
    while(low<high){let mid=(low+high+1)>>1;if(data.ref[mid][0]<=now)low=mid;else high=mid-1}
    let val=data.ref[low];$('refnote').hidden=false;
    if(val[1]>=.50&&Math.abs(val[0]-now)<.025){
        ref=val;let angle=val[2]/deg;
        let xx=x+Math.sin(angle)*R,yy=y-Math.cos(angle)*R;
        c.setLineDash([4,5]);ln(c,x,y,xx,yy,orange,2);c.setLineDash([]);dot(c,xx,yy,5,orange,false)
        $('refnote').textContent='虚线 · 官方原始坐标　'+val[2].toFixed(1)+'° / '+val[3].toFixed(1)+'°';
    }else $('refnote').textContent='官方参考值低于门限或不可用';
 }
 let [e,ew,eh]=cv('elev'),ex=ew*.42,ey=eh/2,er=eh*.39;
 ln(e,ex-er,ey,ex+er+48,ey,'#415b70');ln(e,ex,ey-er,ex,ey+er,'#415b70');
 e.beginPath();e.arc(ex,ey,er,-pi/2,pi/2);e.strokeStyle='#47637b';e.stroke();
 label(e,ex-19,ey-er,'上');label(e,ex-19,ey+er,'下');label(e,ex+er+64,ey,'0°');
 if(ok){let b=elevation(r),u=ex+er*Math.cos(b),v=ey-er*Math.sin(b);ln(e,ex,ey,u,v,orange,2);dot(e,u,v,5,orange)}dot(e,ex,ey,4,'white');
 if(ref){let b=ref[3]/deg;e.setLineDash([3,5]);ln(e,ex,ey,ex+er*Math.cos(b),ey-er*Math.sin(b),'#ffffff',2);e.setLineDash([])}
 let [t,tw,th]=cv('timeline'),span=live?20:dur,from=live?Math.max(0,now-span):0;
 for(let n=live?Math.max(0,rows.length-2005):0;n<rows.length;n++){
 let k=rows[n],px=(k[0]-from)*tw/span,z=Math.max(2,Math.min(th-14,(k[1]+90)*1.22));t.fillStyle=valid(k)?'#45b9b0':'#38536b';t.fillRect(px,th-z-4,Math.max(1,.01*tw/span*.84),z)}
 let mark=(now-from)*tw/span;ln(t,mark,5,mark,th,'#ffcd8e',2)
}
function switches(){
 $('stable').classList.toggle('on',!fast);$('fast').classList.toggle('on',fast);
 $('voice').classList.toggle('on',speech);$('voice').textContent=speech?'仅语音':'所有声音';draw()
}
$('stable').onclick=()=>{fast=false;switches()};$('fast').onclick=()=>{fast=true;switches()};
$('voice').onclick=()=>{speech=!speech;switches()};
$('gate').oninput=()=>{gate=+$('gate').value;draw()};
$('zero').onclick=()=>{let r=rows[index()];if(azOK(r))bias=bearing(r);draw()};
$('mirror').onclick=()=>{hor*=-1;$('mirror').classList.toggle('on',hor<0);draw()};
$('flip').onclick=()=>{vert*=-1;$('flip').classList.toggle('on',vert<0);draw()};
$('reset').onclick=()=>{hor=vert=1;bias=0;fast=false;speech=true;gate=-70;switches();$('gate').value=gate;for(let s of ['mirror','flip'])$(s).classList.remove('on');draw()};
$('csv').onclick=()=>{
 let text=['time_s,w_dbfs,consistency,detected,az_right_deg,el_up_deg,vad,mode'];
 for(let r of rows)text.push([r[0],r[1],r[2],+valid(r),azOK(r)?(deg*azimuth(r)).toFixed(2):'',valid(r)?(deg*elevation(r)).toFixed(2):'',r[9],fast?'fast':'stable'].join(','));
 let u=URL.createObjectURL(new Blob([text.join('\r\n')],{type:'text/csv'})),a=document.createElement('a');a.href=u;a.download='Butterfly_V6_view.csv';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000)};
window.onresize=draw;
if(!live){
 $('source').textContent='四通道方向估计   /   48 kHz   ·   40 ms 分析窗   ·   100 次/秒';
 $('badge').textContent='录音回放   ·   离线';$('duration').textContent=fmt(dur);
 $('hint').textContent='点击时间轴跳转。播放的是 W 通道的单声道试听音频，方向由原始四路计算。暂停时可设置参考方向。';
 audio.src='data:audio/wav;base64,'+data.audio;$('seek').max=dur;
 function jump(s){now=Math.max(0,Math.min(s,dur));audio.currentTime=now;draw()}
 $('timeline').onclick=e=>jump(e.offsetX/$('timeline').clientWidth*dur);
 $('seek').oninput=e=>jump(+e.target.value);
 $('play').onclick=()=>{if(audio.paused){if(now>=dur-.01)jump(0);audio.play().catch(()=>{$('msg').textContent='请下载并用 Edge 或 Chrome 打开。'})}else audio.pause()};
 audio.onpause=()=>{$('play').textContent='播放录音'};audio.onplay=()=>{$('play').textContent='暂停'};
 audio.onended=()=>{now=dur;draw()};setInterval(()=>{if(!audio.paused){now=audio.currentTime;draw()}},40);
 draw()
}else{
 $('badge').textContent='实时   ·   本机';$('source').textContent='Soundskrit Raw   /   WDM-KS   ·   48 kHz   ·   12 路输入，取前四路   ·   100 Hz';
 $('play').textContent='停止采集';$('seek').hidden=true;$('history').textContent='最近 20 秒';
 $('hint').textContent='录音目录中的 CSV 从每段 WAV 的首样本独立计算，使用原始坐标和默认门限。页面导出仅包含最近 12 分钟，应用当前模式、零点及翻转。';
 const rec=$('rec'),clock=$('recTime'),note=$('recNote');
 let recording=false,busy=false,version=-1,closing=false;
 $('recBar').hidden=false;
 function updateRec(s){
   if(!s||s.version<version)return;
   version=s.version; recording=s.active;
   rec.classList.toggle('recording',recording);
   rec.textContent=recording?'■  停止录制':'●  开始录制';
   rec.disabled=end||busy||closing;
   $('play').disabled=end||busy||closing;
   let sec=Math.floor(s.frames/4800);
   clock.textContent=[Math.floor(sec/36000),Math.floor(sec/600)%60,Math.floor(sec/10)%60].map(n=>String(n).padStart(2,'0')).join(':')+'.'+sec%10;
   clock.style.color=recording?'#ff9595':sub;
   note.style.color=s.error||s.alerts?'#ffbf82':sub;
   note.textContent=s.error||(s.name?((recording?'录制中  ':'已保存  ')+s.name+(s.parts>1?'  ·  共 '+s.parts+' 段':'')+(s.alerts?'  ·  音频流告警 '+s.alerts+' 次，可能丢帧':'')):'仅定位，尚未录制。点击开始后保存至脚本旁的 Recordings 文件夹。');
 }
 async function post(cmd){
    const resp=await fetch(cmd,{method:'POST',cache:'no-store'});
    if(!resp.ok)throw Error('本机服务未响应');
    const d=await resp.json();
    if(d.problem)throw Error(d.problem);
    return d.rec;
 }
 rec.onclick=async()=>{
   if(busy||end)return;
   busy=true;rec.disabled=true;$('play').disabled=true;
   try{updateRec(await post(recording?'finish':'start'))}
   catch(e){$('recErr').textContent='请确认录音状态。'+e.message}
   finally{busy=false;rec.disabled=end;$('play').disabled=end}
 };
 $('folder').onclick=async()=>{try{await post('folder');$('recErr').textContent=''}catch(e){$('recErr').textContent=e.message}};
 $('play').onclick=async()=>{
   if(closing||busy||end)return;
   closing=true;rec.disabled=true;$('play').disabled=true;
   try{updateRec(await post('stop'));end=true;$('folder').disabled=true;draw()}
   catch(e){closing=false;$('recErr').textContent='停止失败，请在终端按 Ctrl+C。';$('play').disabled=false}
 };
 window.addEventListener('pagehide',()=>{if(!end&&(recording||busy))navigator.sendBeacon('finish','')});
 let received=performance.now();
 async function poll(){
 try{let d=await (await fetch('frames?after='+last,{cache:'no-store'})).json();
 updateRec(d.rec);
 if(d.rows.length){rows=rows.concat(d.rows).slice(-limit);last=now=rows[rows.length-1][0];received=performance.now()}
 $('msg').textContent=d.error||(performance.now()-received>2000?'未收到数据，请确认设备连接。':d.err?'音频流告警或队列丢块累计 '+d.err+' 次':'');
 if(d.error)end=true;
 }catch{
 if(closing)return;
 if(performance.now()-received<5000){setTimeout(poll,350);return}
 end=true;rec.disabled=true;$('folder').disabled=true;
 $('msg').textContent='已与本机采集断开。请查看终端和 Recordings 目录。';
 if(recording)note.textContent='录音状态未知，请在终端按 Ctrl+C 确认退出。';
 }
 if(end)$('play').disabled=true;draw();if(!end)setTimeout(poll,30)}
 draw();poll()
}
</script></html>
"""
def render(payload):
    return PAGE.replace('__DATA__',json.dumps(payload,separators=(',',':'))).encode('utf-8')

def serve(url_open=True,sd=None,robot_imu_url=None):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlsplit,parse_qs
    if sd is None:
        import sounddevice as sd
    idx=device(sd)
    q=deque(maxlen=256)
    robot_imu=RobotImu(robot_imu_url) if robot_imu_url else None
    track=Tracker()
    history=deque(maxlen=2000)
    seq=expected=errors=sample_index=next_sample=0
    def callback(indata,frames,timing,status):
        nonlocal seq,sample_index
        raw=bytes(indata)
        q.append((seq,raw,bool(status),sample_index))
        sample_index+=frames
        recorder.feed(raw,bool(status))
        seq+=1
    page=render({'live':True,'rows':[]})
    key='/'+secrets.token_hex(16)+'/'
    done=False
    seen=False
    last_ping=time.monotonic()
    class Local(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def answer(self,raw,kind):
            self.send_response(200)
            self.send_header('Content-Type',kind)
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Length',str(len(raw)))
            self.end_headers()
            try:self.wfile.write(raw)
            except OSError:pass
        def do_GET(self):
            nonlocal last_ping,seen
            s=urlsplit(self.path)
            if self.headers.get('Host')!=host: return self.send_error(403)
            if s.path==key: return self.answer(page,'text/html; charset=utf-8')
            if s.path!=key+'frames':return self.send_error(404)
            try:after=float(parse_qs(s.query).get('after',['0'])[0])
            except ValueError:return self.send_error(400)
            last_ping=time.monotonic()
            seen=True
            self.answer(json.dumps(dict(rows=[r for r in history.copy() if r[0]>after],err=errors,error='',rec=recorder.snapshot)).encode(),'application/json')
        def do_POST(self):
            nonlocal done
            if self.headers.get('Host')!=host or not self.path.startswith(key):return self.send_error(403)
            action=self.path[len(key):]
            if action not in ('start','finish','folder','stop'):return self.send_error(404)
            problem=''
            with controls:
                try:
                    if done: raise RuntimeError('采集已结束。')
                    if action=='folder':
                        OUT.mkdir(parents=True,exist_ok=True)
                        os.startfile(str(OUT))
                    elif action=='stop':
                        recorder.command('finish')
                        done=True
                    else:
                        recorder.command(action)
                except Exception as exc:
                    problem=str(exc)
                self.answer(json.dumps(dict(rec=recorder.snapshot,problem=problem)).encode(),'application/json')
    controls=threading.Lock()
    # Threaded to avoid browser speculative idle connections blocking capture.
    from http.server import ThreadingHTTPServer
    with ThreadingHTTPServer(('127.0.0.1',0),Local) as server:
        server.daemon_threads=True
        host='127.0.0.1:'+str(server.server_port)
        url='http://'+host+key
        with Recorder() as recorder, sd.RawInputStream(device=idx,channels=12,samplerate=RATE,dtype='int32',blocksize=0,dither_off=True,callback=callback) as stream:
            from threading import Thread
            http_errors=[]
            def serve_http():
                try:
                    server.serve_forever(poll_interval=.02)
                except BaseException as exc:
                    http_errors.append(exc)
            http_thread=Thread(target=serve_http,daemon=True,name='Butterfly-V6-HTTP')
            http_thread.start()
            try:
                print(f'WDM-KS [{idx}]   12 ch / 48 kHz   V6 纯 DSP，100 Hz。点击开始录制后保存 WAV 和同时间轴 CSV。')
                print('请保留此窗口。按 Ctrl+C 停止。浏览器没有自动打开时请复制下面整行地址。')
                print(url,flush=True)
                if url_open:
                    try:webbrowser.open(url)
                    except Exception:pass
                last_ping=received=time.monotonic()
                while not done:
                    for _ in range(len(q)):
                        number,raw,warn,first=q.popleft()
                        if number!=expected or warn:
                            errors+=max(0,number-expected)+int(warn)
                            track.reset_stream(max(0,first-next_sample))
                        expected=number+1
                        x=np.frombuffer(raw,'<i4').reshape(-1,12)[:,:4]/2147483648.
                        next_sample=first+len(x)
                        for row in track.push(x):
                            history.append(compensate_row(row,robot_imu))
                        received=time.monotonic()
                    if not stream.active or time.monotonic()-received>6:
                        raise RuntimeError('音频中断，请检查 USB 和设备占用并重新启动。')
                    if time.monotonic()-last_ping>(15 if seen else 100):
                        print('网页已关闭或未连接，自动停止采集。')
                        break
                    time.sleep(.001)
            finally:
                done=True
                if robot_imu is not None: robot_imu.close()
                server.shutdown()
                http_thread.join(timeout=2)
                if http_errors:
                    raise http_errors[0]
    print('已结束。')

def main():
    global VERTICAL_GAIN,VERTICAL_BIAS_DEG,VERTICAL_POLARITY,INPUT_LAYOUT
    p=argparse.ArgumentParser(description='Butterfly V6 单文件声源定位，默认实时模式，重点优化垂直方向误差。')
    p.add_argument('wav',nargs='?',type=Path)
    p.add_argument('--live',action='store_true',help='连接 WDM-KS 设备并启动实时页面')
    p.add_argument('--no-browser',action='store_true')
    p.add_argument('--convert',action='store_true',help='将旧版 WAV 转换为四通道 Float32，不连接硬件。省略文件名可弹窗多选。')
    p.add_argument('--reference',type=Path,help='同一 WAV 的官方 _doa.txt，可在回放中叠加')
    p.add_argument('--vertical-gain',type=float,default=VERTICAL_GAIN,
                   help='垂直角增益，默认 1.45，可用 1.0 关闭增益校正')
    p.add_argument('--vertical-bias',type=float,default=VERTICAL_BIAS_DEG,
                   help='垂直角偏置，单位度，默认 -3.5')
    p.add_argument('--vertical-polarity',type=float,choices=[-1.0,1.0],default=VERTICAL_POLARITY,
                   help='Z 轴物理极性，默认 1，安装反向时使用 -1')
    p.add_argument('--layout',choices=['raw','xyz'],default=INPUT_LAYOUT,
                   help='???????raw=W/L/R/Z?xyz=??? W/X/Y/Z')
    p.add_argument('--robot-imu-url',default='http://192.168.2.110:8000',
                   help='Microduck Studio 地址，实时模式用重力向量补偿俯仰和横滚')
    p.add_argument('--no-robot-imu',action='store_true',
                   help='关闭机器人 IMU 姿态补偿')
    args=p.parse_args()
    VERTICAL_GAIN=float(args.vertical_gain)
    VERTICAL_BIAS_DEG=float(args.vertical_bias)
    VERTICAL_POLARITY=float(args.vertical_polarity)
    INPUT_LAYOUT=args.layout
    if args.reference and (args.wav is None or args.live):p.error('--reference 需要同时指定 WAV，不能和 --live 一起使用。')
    if args.convert:
        return convert(args.wav) if args.wav else pick_files()
    if args.live or args.wav is None:
        serve(not args.no_browser,robot_imu_url=None if args.no_robot_imu else args.robot_imu_url)
    else:
        rows,audio=replay(args.wav)
        audio_data=read(args.wav)
        duration=len(audio_data)/RATE
        txt=args.reference
        ref=get_reference(txt,duration) if txt else None
        compare_csv(args.wav,rows,ref)
        out=args.wav.with_suffix('.V6.html')
        if out.exists():out=out.with_name(out.stem+'_'+secrets.token_hex(3)+'.html')
        out.write_bytes(render(dict(live=False,rows=rows,audio=audio,duration=duration,ref=ref.tolist() if ref is not None else None)))
        print('已生成本机回放页面（内含 W 通道试听声音）',out)
        if not args.no_browser:webbrowser.open(out.resolve().as_uri())
if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:print('已停止。')
    except Exception as exc:
        print('启动或处理失败：',exc)
        if len(sys.argv)==1:print('请确认 PARDI 为 Raw，关闭监视器、官方软件及其他占用设备的程序。')
        sys.exit(1)
