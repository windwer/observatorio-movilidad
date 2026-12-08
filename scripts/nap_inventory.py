"""Inventory official Gipuzkoa GTFS publications; credential stays in the environment."""
import httpx,os,json,argparse,time
from pathlib import Path
from datetime import date

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    api_key=os.environ.get('NAP_API_KEY')
    if not api_key:raise SystemExit('Configura NAP_API_KEY en el entorno local')
    args.output.mkdir(parents=True,exist_ok=True);rows=[]
    with httpx.Client(base_url='https://nap.transportes.gob.es',headers={'ApiKey':api_key},timeout=60) as client:
        response=client.get('/api/Fichero/GetListByRegion/20');response.raise_for_status();payload=response.json()
        datasets=payload['conjuntosDatoDto'] if isinstance(payload,dict) else payload
        for item in datasets:
            ident=item['conjuntoDatoId']
            detail=client.get(f'/api/Fichero/{ident}');detail.raise_for_status();item=detail.json()
            if not any('gtfs' in str(f.get('tipoFicheroNombre','')).lower() for f in item.get('ficherosDto',[])):continue
            response=client.get(f'/api/Fichero/historico/{ident}');response.raise_for_status();history=response.json()
            versions=[v for v in history if 'gtfs' in str(v.get('format','')).lower() and '2023-01-01'<=str(v.get('fecha',''))[:10]<=date.today().isoformat()]
            org=item.get('organizacion') or {}
            row={'dataset_id':ident,'name':item['nombre'],'organization':org.get('nombre'),'obsolete':item.get('isObsolete'),
                 'versions':versions,'current_files':item.get('ficherosDto',[]),'count':len(versions),
                 'by_year':{str(y):sum(str(v.get('fecha','')).startswith(str(y)) for v in versions) for y in range(2023,2027)}}
            rows.append(row)
            (args.output/'inventory.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({k:v for k,v in row.items() if k not in ('versions','current_files')},ensure_ascii=False),flush=True)
            time.sleep(.2)
    print('TOTAL',sum(x['count'] for x in rows),'DATASETS',len(rows),flush=True)

if __name__=='__main__':main()

