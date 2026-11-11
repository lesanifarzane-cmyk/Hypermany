import requests,pathlib,concurrent.futures,hashlib,json,datetime,zipfile,io
root=pathlib.Path('/home/user/work/viva-audit/deep_audit_01/binance_public');root.mkdir(exist_ok=True)
tasks=[]
for sym,tf,months in [('BTCUSDT','4h',[(2026,m) for m in (8,9,10)]),('ETHUSDT','1d',[(2026,m) for m in (5,6,7,8,9,10)]),('PEPEUSDT','1w',[(y,m) for y in range(2023,2027) for m in range(1,13) if (y,m)>=(2023,5) and (y,m)<=(2026,10)])]:
 for y,m in months:tasks.append((sym,tf,y,m))
def fetch(t):
 sym,tf,y,m=t;name=f'{sym}-{tf}-{y}-{m:02d}.zip';url=f'https://data.binance.vision/data/spot/monthly/klines/{sym}/{tf}/{name}';item={'symbol':sym,'tf':tf,'month':f'{y}-{m:02d}','url':url,'fetched_utc':datetime.datetime.now(datetime.UTC).isoformat()}
 try:
  r=requests.get(url,timeout=15);item['status']=r.status_code
  if r.status_code==200:
   zipfile.ZipFile(io.BytesIO(r.content)).testzip();p=root/name;p.write_bytes(r.content);item.update(file=str(p),bytes=len(r.content),sha256=hashlib.sha256(r.content).hexdigest())
 except Exception as e:item['error']=type(e).__name__+': '+str(e)
 return item
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex: out=list(ex.map(fetch,tasks))
(root/'manifest.json').write_text(json.dumps(out,indent=2));print('requested',len(out),'200',sum(x.get('status')==200 for x in out),'other',[(x['month'],x.get('status'),x.get('error')) for x in out if x.get('status')!=200])
