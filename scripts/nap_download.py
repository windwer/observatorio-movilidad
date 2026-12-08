"""Resumable original NAP downloads. No import, scheduling or credential storage."""
import argparse,concurrent.futures,hashlib,json,os,re,shutil,sqlite3,threading,time,zipfile
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime,timezone
import httpx

LOCK=threading.Lock()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--inventory',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--workers',type=int,default=3,choices=range(1,5));args=parser.parse_args()
    key=os.environ.get('NAP_API_KEY')
    if not key:raise SystemExit('Falta NAP_API_KEY')
    rows=json.loads(args.inventory.read_text(encoding='utf-8'))
    selected=[r for r in rows if r['name'].lower().startswith('lurraldebus') or r['name'].lower().startswith('urbano') or r['dataset_id'] in (929,995,1062,998)]
    args.output.mkdir(parents=True,exist_ok=True);state=args.output/'downloads.sqlite3'
    conn=sqlite3.connect(state);conn.execute('PRAGMA journal_mode=WAL');conn.execute('CREATE TABLE IF NOT EXISTS downloads(dataset_id INTEGER,file_id INTEGER,publication TEXT,name TEXT,path TEXT,sha256 TEXT,bytes INTEGER,status TEXT,error TEXT,checked_at TEXT,PRIMARY KEY(dataset_id,file_id))');conn.commit();conn.close()
    (args.output/'selection.json').write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf-8')
    jobs={(r['dataset_id'],v['id']):(r,v) for r in selected for v in r['versions']}
    def save(r,v,path,sha,size,status,error=''):
        with LOCK:
            con=sqlite3.connect(state);con.execute('INSERT OR REPLACE INTO downloads VALUES (?,?,?,?,?,?,?,?,?,?)',(r['dataset_id'],v['id'],v['fecha'],r['name'],str(path),sha,size,status,error,datetime.now(timezone.utc).isoformat()));con.commit();con.close()
    def download(job):
        r,v=job;dataset=r['dataset_id'];ident=v['id']
        folder=args.output/str(dataset);folder.mkdir(exist_ok=True)
        name=re.sub(r'[^\w.-]','_',v.get('archivename') or str(ident)).removesuffix('.zip')
        target=folder/f'{ident}_{name}.zip';pending=target.with_suffix('.part')
        with LOCK:
            con=sqlite3.connect(state);previous=con.execute('SELECT sha256,bytes,status FROM downloads WHERE dataset_id=? AND file_id=?',(dataset,ident)).fetchone();con.close()
        if previous and previous[2]=='complete' and target.is_file() and target.stat().st_size==previous[1]:
            sha=hashlib.sha256(target.read_bytes()).hexdigest()
            if sha==previous[0]:return 'reused'
        error=''
        for attempt in range(4):
            try:
                if shutil.disk_usage(args.output).free<10_000_000_000:raise OSError('Reserva mínima de disco alcanzada')
                with httpx.Client(headers={'ApiKey':key},timeout=60,follow_redirects=False) as api:
                    response=api.get(f'https://nap.transportes.gob.es/api/Fichero/historico/downloadLink/{ident}');response.raise_for_status()
                    try:link=response.json()
                    except ValueError:link=response.text.strip()
                    if isinstance(link,dict):link=link.get('enlaceDescarga')
                if not isinstance(link,str):raise ValueError('Formato de enlace desconocido')
                # Never forward ApiKey to the signed download destination.
                with httpx.Client(timeout=120,follow_redirects=False) as client:
                    for hop in range(6):
                        parsed=urlsplit(link)
                        if parsed.scheme!='https' or parsed.username or not parsed.hostname or parsed.hostname.lower() in ('localhost','127.0.0.1','::1'):raise ValueError('Destino de descarga no permitido')
                        with client.stream('GET',link) as response:
                            if response.is_redirect:
                                from urllib.parse import urljoin
                                link=urljoin(link,response.headers['location']);continue
                            response.raise_for_status();sha=hashlib.sha256();size=0
                            with pending.open('wb') as output:
                                for block in response.iter_bytes(1024*1024):
                                    size+=len(block)
                                    if size>90_000_000:raise ValueError('ZIP supera 90 MB')
                                    sha.update(block);output.write(block)
                            break
                    else:raise ValueError('Demasiadas redirecciones')
                with zipfile.ZipFile(pending) as archive:
                    if sum(f.file_size for f in archive.infolist())>1_000_000_000:raise ValueError('ZIP expandido supera 1 GB')
                    if not {'routes.txt','trips.txt','stops.txt','stop_times.txt'}.issubset({Path(n).name for n in archive.namelist()}):raise ValueError('Faltan tablas GTFS básicas')
                    if archive.testzip():raise ValueError('CRC incorrecto')
                pending.replace(target);save(r,v,target,sha.hexdigest(),size,'complete');return 'complete'
            except Exception as exc:
                status=exc.response.status_code if isinstance(exc,httpx.HTTPStatusError) else None
                error=f'{type(exc).__name__}'+(f' HTTP {status}' if status else '')
                pending.unlink(missing_ok=True)
                if status in (401,403,404) or isinstance(exc,(ValueError,zipfile.BadZipFile,OSError)) and not isinstance(exc,httpx.TransportError):break
                time.sleep(min(30,2**attempt))
        save(r,v,target,'',0,'failed',error);return 'failed'
    counts={'complete':0,'reused':0,'failed':0};started=time.monotonic()
    print(json.dumps({'datasets':len(selected),'publications':len(jobs),'output':str(args.output.resolve())}),flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        for number,result in enumerate(pool.map(download,jobs.values()),1):
            counts[result]+=1
            if number%25==0 or number==len(jobs):
                report={'processed':number,'total':len(jobs),**counts,'seconds':round(time.monotonic()-started,1)}
                (args.output/'progress.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps(report),flush=True)
    con=sqlite3.connect(state);con.row_factory=sqlite3.Row
    manifest=[dict(row) for row in con.execute('SELECT * FROM downloads ORDER BY dataset_id,publication,file_id')];con.close()
    (args.output/'download-manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    if counts['failed']:raise SystemExit(2)

if __name__=='__main__':main()

