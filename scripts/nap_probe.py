"""Explicit official NAP access/download probe; never imports or stores credentials."""
import os,json,hashlib,zipfile,io,argparse
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime,timezone
import httpx


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    key=os.environ.get('NAP_API_KEY')
    if not key:raise SystemExit('Configura NAP_API_KEY en el entorno local')
    with httpx.Client(base_url='https://nap.transportes.gob.es',headers={'ApiKey':key},timeout=45,follow_redirects=False) as api:
        region=api.get('/api/Region/GetByName/Guip%C3%BAzcoa');region.raise_for_status()
        data=api.get('/api/Fichero/998');data.raise_for_status()
        feed=next(f for f in data.json()['ficherosDto'] if f['tipoFicheroNombre']=='GTFS-ZIP')
        ident=feed['ficheroId']
        response=api.get(f'/api/Fichero/downloadLink/{ident}');response.raise_for_status()
        try:link=response.json()
        except ValueError:link=response.text.strip()
        if not isinstance(link,str) or urlsplit(link).scheme!='https' or urlsplit(link).username:raise SystemExit('Formato de enlace no admitido')
        history=api.get('/api/Fichero/historico/998');history.raise_for_status();hist=history.json()
    # This separate client never carries ApiKey to the download destination.
    with httpx.Client(timeout=60,follow_redirects=False) as download:
        with download.stream('GET',link) as response:
            response.raise_for_status();content=bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content)>90_000_000:raise SystemExit('GTFS supera el límite')
    raw=bytes(content)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sum(i.file_size for i in archive.infolist())>1_000_000_000:raise SystemExit('ZIP expandido supera el límite')
        if archive.testzip():raise SystemExit('CRC incorrecto')
        names=archive.namelist()
        if not {'routes.txt','trips.txt','stops.txt','stop_times.txt'}.issubset(names):raise SystemExit('Faltan tablas GTFS')
    args.output.mkdir(parents=True,exist_ok=True);sha=hashlib.sha256(raw).hexdigest()
    path=args.output/f'irunbus_{ident}_{sha[:12]}.zip';path.write_bytes(raw)
    report={'downloaded':True,'dataset_id':998,'file_id':ident,'bytes':len(raw),'sha256':sha,'zip_crc_ok':True,
            'tables':names,'historical_entries':len(hist) if isinstance(hist,list) else None,
            'publication_date':feed.get('fechaActualizacion'),'service_from':feed.get('fechaDesde'),'service_until':feed.get('fechaHasta'),
            'downloaded_at':datetime.now(timezone.utc).isoformat(),'imported_into_viewer':False}
    (args.output/'download-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2));print('FILE',path.resolve())


if __name__=='__main__':main()

