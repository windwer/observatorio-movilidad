"""GTFS snapshot ingestion and reproducible calendar analysis.

Historical cut-off is frozen at 2026-10-18.  All results are scheduled
service, not proof that trips actually ran.
"""
from __future__ import annotations
import calendar as cal
import csv
import hashlib
import io
import json
import sqlite3
import statistics
import zipfile
from contextlib import nullcontext
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
import settings

CUTOFF = settings.SETTINGS.cutoff
# The original bus pair remains the default combined scope used by the
# historical comparison and the "both" map toggle.  New networks can still
# be selected independently without changing the meaning of that existing
# comparison.
OPERATORS = {key: value["label"] for key, value in settings.OPERATOR_CATALOG.items()}
CORE_OPERATORS = settings.CORE_OPERATORS
SUMMARY_SCHEMA='''
CREATE TABLE IF NOT EXISTS trip_summaries(
 feed_id INTEGER NOT NULL,trip_id TEXT NOT NULL,first_dep REAL,last_arr REAL,origin_id TEXT,
 PRIMARY KEY(feed_id,trip_id),FOREIGN KEY(feed_id,trip_id) REFERENCES trips(feed_id,trip_id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS trip_summary_feeds(
 feed_id INTEGER PRIMARY KEY,sha256 TEXT NOT NULL,trip_count INTEGER NOT NULL,
 FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE);
'''


def has_trip_summary(conn,feed_id):
    try:
        return conn.execute('''SELECT 1 FROM trip_summary_feeds s JOIN feeds f ON f.id=s.feed_id
            WHERE s.feed_id=? AND s.sha256=f.sha256''',(feed_id,)).fetchone() is not None
    except sqlite3.OperationalError:return False


def prepare_trip_summaries(conn,feed_id=None):
    """Materialize endpoint times once at import/release preparation, never on GET.

    Keeping each trip (including direction and service through the trips join)
    preserves arbitrary date exceptions, overnight times and hourly filters.
    """
    for statement in SUMMARY_SCHEMA.split(';'):
        if statement.strip():conn.execute(statement)
    feeds=conn.execute('SELECT id,sha256 FROM feeds'+(' WHERE id=?' if feed_id is not None else ''),
                       (feed_id,) if feed_id is not None else ()).fetchall()
    prepared=0
    for feed in feeds:
        fid=feed['id']
        if has_trip_summary(conn,fid):continue
        with (conn if feed_id is None else nullcontext()):
            conn.execute('DELETE FROM trip_summaries WHERE feed_id=?',(fid,))
            conn.execute('''INSERT INTO trip_summaries
                SELECT t.feed_id,t.trip_id,
                  (SELECT s.dep_min FROM stop_times s WHERE s.feed_id=t.feed_id AND s.trip_id=t.trip_id ORDER BY s.seq LIMIT 1),
                  (SELECT COALESCE(s.arr_min,s.dep_min) FROM stop_times s WHERE s.feed_id=t.feed_id AND s.trip_id=t.trip_id ORDER BY s.seq DESC LIMIT 1),
                  (SELECT s.stop_id FROM stop_times s WHERE s.feed_id=t.feed_id AND s.trip_id=t.trip_id ORDER BY s.seq LIMIT 1)
                FROM trips t WHERE t.feed_id=?''',(fid,))
            count=conn.execute('SELECT COUNT(*) FROM trip_summaries WHERE feed_id=?',(fid,)).fetchone()[0]
            conn.execute('INSERT OR REPLACE INTO trip_summary_feeds VALUES (?,?,?)',(fid,feed['sha256'],count))
        prepared+=1
    if feed_id is None:
        conn.execute('ANALYZE trip_summaries');conn.commit()
    return {'prepared_feeds':prepared,'summary_trips':conn.execute('SELECT COUNT(*) FROM trip_summaries').fetchone()[0]}

# The official Euskotren feed contains rail, tram and funicular services for
# the whole Basque Country.  This observatory is scoped to the
# Oarsoaldea–Bidasoaldea corridor, so only the corridor rail lines are loaded
# under the Euskotren operator.  Keeping the filter at ingestion time avoids
# silently presenting trams/funiculars as train routes in the selector,
# coverage calculations or population estimates.
OPERATOR_ROUTE_FILTERS = {code:set(entry['route_names']) for code,entry in settings.OPERATOR_CATALOG.items() if entry.get('route_names')}
SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS schema_migrations (
 version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feeds (
 id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, operator TEXT NOT NULL,
 snapshot_date TEXT NOT NULL, original_name TEXT NOT NULL,
 imported_at TEXT NOT NULL, min_date TEXT, max_date TEXT,
 route_count INT DEFAULT 0, stop_count INT DEFAULT 0, warning TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS agencies (
 feed_id INT NOT NULL, agency_id TEXT NOT NULL, name TEXT, url TEXT, timezone TEXT,
 PRIMARY KEY(feed_id,agency_id), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS routes (
 feed_id INT NOT NULL, route_id TEXT NOT NULL, short_name TEXT, long_name TEXT,
 agency_id TEXT DEFAULT '', route_type INT,
 PRIMARY KEY(feed_id,route_id), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS stops (
 feed_id INT NOT NULL, stop_id TEXT NOT NULL, name TEXT,
 lat REAL, lon REAL, location_type INT DEFAULT 0, parent_station TEXT DEFAULT '',
 wheelchair_boarding INT DEFAULT 0,
 PRIMARY KEY(feed_id,stop_id), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS services (
 feed_id INT NOT NULL, service_id TEXT NOT NULL,
 start_date TEXT NOT NULL, end_date TEXT NOT NULL,
 mon INT,tue INT,wed INT,thu INT,fri INT,sat INT,sun INT,
 PRIMARY KEY(feed_id,service_id), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS exceptions (
 feed_id INT NOT NULL, service_id TEXT NOT NULL,
 service_date TEXT NOT NULL, exception_type INT NOT NULL,
 PRIMARY KEY(feed_id,service_id,service_date), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS trips (
 feed_id INT NOT NULL, trip_id TEXT NOT NULL,route_id TEXT NOT NULL,
 service_id TEXT NOT NULL, direction_id TEXT, headsign TEXT, shape_id TEXT,
 wheelchair_accessible INT DEFAULT 0,
 PRIMARY KEY(feed_id,trip_id), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE,
 FOREIGN KEY(feed_id,route_id) REFERENCES routes(feed_id,route_id)
);
CREATE TABLE IF NOT EXISTS stop_times (
 feed_id INT NOT NULL, trip_id TEXT NOT NULL, stop_id TEXT NOT NULL,
 seq INT NOT NULL, dep_min REAL, arr_min REAL, pickup_type INT DEFAULT 0, drop_off_type INT DEFAULT 0,
 PRIMARY KEY(feed_id,trip_id,seq), FOREIGN KEY(feed_id,trip_id) REFERENCES trips(feed_id,trip_id),
 FOREIGN KEY(feed_id,stop_id) REFERENCES stops(feed_id,stop_id)
);
CREATE TABLE IF NOT EXISTS shapes (
 feed_id INT NOT NULL,shape_id TEXT NOT NULL,seq INT NOT NULL,lat REAL,lon REAL,
 PRIMARY KEY(feed_id,shape_id,seq), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS service_reviews (
 id INTEGER PRIMARY KEY,
 operator TEXT NOT NULL,
 service_date TEXT NOT NULL,
 feed_id INT NOT NULL,
 sha256 TEXT NOT NULL,
 review_state TEXT NOT NULL CHECK(review_state IN ('verified','rejected')),
 reviewer TEXT NOT NULL,
 evidence TEXT NOT NULL,
 reviewed_at TEXT NOT NULL,
 UNIQUE(operator,service_date),
 FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS line_identities (
 operator TEXT NOT NULL, public_line_id TEXT NOT NULL, display_name TEXT NOT NULL,
 source TEXT NOT NULL DEFAULT 'gtfs_short_name', reviewed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(operator,public_line_id)
);
CREATE TABLE IF NOT EXISTS route_equivalences (
 feed_id INT NOT NULL, route_id TEXT NOT NULL, public_line_id TEXT NOT NULL,
 source TEXT NOT NULL DEFAULT 'gtfs_short_name', reviewed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(feed_id,route_id),
 FOREIGN KEY(feed_id,route_id) REFERENCES routes(feed_id,route_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_feeds_lookup ON feeds(operator,min_date,max_date,snapshot_date);
CREATE INDEX IF NOT EXISTS ix_feeds_hash ON feeds(sha256,operator,snapshot_date);
CREATE INDEX IF NOT EXISTS ix_services_dates ON services(feed_id,start_date,end_date);
CREATE INDEX IF NOT EXISTS ix_exceptions ON exceptions(feed_id,service_date);
CREATE INDEX IF NOT EXISTS ix_trips_service ON trips(feed_id,service_id);
CREATE INDEX IF NOT EXISTS ix_trips_route_service ON trips(feed_id,route_id,service_id);
CREATE INDEX IF NOT EXISTS ix_stoptimes_trip ON stop_times(feed_id,trip_id);
CREATE INDEX IF NOT EXISTS ix_stoptimes_stop ON stop_times(feed_id,stop_id);
CREATE INDEX IF NOT EXISTS ix_shapes ON shapes(feed_id,shape_id,seq);
CREATE INDEX IF NOT EXISTS ix_service_reviews_date ON service_reviews(operator,service_date);
CREATE INDEX IF NOT EXISTS ix_route_equivalences_public ON route_equivalences(feed_id,public_line_id);
"""

def connect(path, *, readonly=False, initialize=True, timeout=30):
    """Open a database, explicitly separating request reads from setup/writes."""
    target=Path(path)
    if not readonly and (target.resolve().parent/'release-manifest.json').is_file():
        raise ValueError('La release publicada es inmutable; crea una copia de staging antes de importar')
    if readonly:
        if not target.is_file():
            raise FileNotFoundError(f'No existe la base de datos: {target}')
        immutable='&immutable=1' if (target.resolve().parent/'release-manifest.json').is_file() else ''
        conn=sqlite3.connect(f'{target.resolve().as_uri()}?mode=ro{immutable}',uri=True,timeout=timeout)
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        conn.execute('PRAGMA foreign_keys=ON')
        return conn
    target.parent.mkdir(parents=True, exist_ok=True)
    conn=sqlite3.connect(target,timeout=timeout)
    conn.row_factory=sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=30000')
    if initialize:
        conn.executescript(SCHEMA)
        migrate_schema(conn)
    return conn


def _columns(conn, table):
    return {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}


def migrate_schema(conn):
    """Run small, idempotent migrations before the service starts, never per read."""
    migrate_feed_hash_constraint(conn)
    additions={
        'routes': [('agency_id', "TEXT DEFAULT ''"), ('route_type', 'INTEGER')],
        'stops': [('location_type', 'INTEGER DEFAULT 0'), ('parent_station', "TEXT DEFAULT ''"),
                  ('wheelchair_boarding', 'INTEGER DEFAULT 0')],
        'trips': [('wheelchair_accessible', 'INTEGER DEFAULT 0')],
        'stop_times': [('pickup_type', 'INTEGER DEFAULT 0'), ('drop_off_type', 'INTEGER DEFAULT 0')],
    }
    with conn:
        for table, fields in additions.items():
            existing=_columns(conn,table)
            for name,definition in fields:
                if name not in existing:
                    conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
        conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS ux_feeds_capture ON feeds(operator,snapshot_date,sha256)')
        conn.execute('CREATE INDEX IF NOT EXISTS ix_trips_route_service ON trips(feed_id,route_id,service_id)')
        conn.executescript('''CREATE TABLE IF NOT EXISTS service_reviews (
 id INTEGER PRIMARY KEY, operator TEXT NOT NULL, service_date TEXT NOT NULL,
 feed_id INT NOT NULL, sha256 TEXT NOT NULL,
 review_state TEXT NOT NULL CHECK(review_state IN ('verified','rejected')),
 reviewer TEXT NOT NULL, evidence TEXT NOT NULL, reviewed_at TEXT NOT NULL,
 UNIQUE(operator,service_date), FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE);
 CREATE INDEX IF NOT EXISTS ix_service_reviews_date ON service_reviews(operator,service_date);''')
        conn.executescript('''CREATE TABLE IF NOT EXISTS line_identities (
 operator TEXT NOT NULL, public_line_id TEXT NOT NULL, display_name TEXT NOT NULL,
 source TEXT NOT NULL DEFAULT 'gtfs_short_name', reviewed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(operator,public_line_id));
 CREATE TABLE IF NOT EXISTS route_equivalences (
 feed_id INT NOT NULL, route_id TEXT NOT NULL, public_line_id TEXT NOT NULL,
 source TEXT NOT NULL DEFAULT 'gtfs_short_name', reviewed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(feed_id,route_id),
 FOREIGN KEY(feed_id,route_id) REFERENCES routes(feed_id,route_id) ON DELETE CASCADE);
 CREATE INDEX IF NOT EXISTS ix_route_equivalences_public ON route_equivalences(feed_id,public_line_id);
 INSERT OR IGNORE INTO line_identities(operator,public_line_id,display_name)
 SELECT f.operator,COALESCE(NULLIF(TRIM(r.short_name),''),r.route_id),
        COALESCE(NULLIF(TRIM(r.short_name),''),r.route_id)
 FROM routes r JOIN feeds f ON f.id=r.feed_id;
 INSERT OR IGNORE INTO route_equivalences(feed_id,route_id,public_line_id)
 SELECT r.feed_id,r.route_id,COALESCE(NULLIF(TRIM(r.short_name),''),r.route_id) FROM routes r;''')
        conn.execute('INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES (?,?)',
                     (4,datetime.now().isoformat(timespec='seconds')))

def migrate_feed_hash_constraint(conn):
    """Allow identical GTFS bytes to be kept for different capture dates.

    Older databases declared ``feeds.sha256`` UNIQUE, which erased a valid
    historical snapshot when two dated downloads had identical bytes. The
    migration preserves every feed id and child row while replacing that
    global uniqueness with a non-unique lookup index.
    """
    indexes=conn.execute('PRAGMA index_list(feeds)').fetchall()
    if not any(int(row['unique']) and str(row['name']).startswith('sqlite_autoindex') for row in indexes):
        return
    with conn:
        conn.execute('DROP INDEX IF EXISTS ix_feeds_lookup')
        conn.execute('ALTER TABLE feeds RENAME TO feeds_legacy_hash_unique')
        conn.execute('''CREATE TABLE feeds (
 id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, operator TEXT NOT NULL,
 snapshot_date TEXT NOT NULL, original_name TEXT NOT NULL,
 imported_at TEXT NOT NULL, min_date TEXT, max_date TEXT,
 route_count INT DEFAULT 0, stop_count INT DEFAULT 0, warning TEXT DEFAULT ''
)''')
        conn.execute('''INSERT INTO feeds
 (id,sha256,operator,snapshot_date,original_name,imported_at,min_date,max_date,route_count,stop_count,warning)
 SELECT id,sha256,operator,snapshot_date,original_name,imported_at,min_date,max_date,route_count,stop_count,warning
 FROM feeds_legacy_hash_unique''')
        conn.execute('DROP TABLE feeds_legacy_hash_unique')
        conn.execute('CREATE INDEX IF NOT EXISTS ix_feeds_lookup ON feeds(operator,min_date,max_date,snapshot_date)')
        conn.execute('CREATE INDEX IF NOT EXISTS ix_feeds_hash ON feeds(sha256,operator,snapshot_date)')

def clean_date(s):
    s=(s or '').strip()
    if len(s)==8 and s.isdigit(): s=f'{s[:4]}-{s[4:6]}-{s[6:]}'
    return date.fromisoformat(s).isoformat()

def minutes(s):
    if not s: return None
    parts=s.split(':')
    try:
        if len(parts)!=3: return None
        h,m,sec=map(int,parts)
        if h<0 or h>48 or m<0 or m>59 or sec<0 or sec>59 or (h==48 and (m!=0 or sec!=0)): return None
        return h*60+m+sec/60
    except (ValueError, IndexError, TypeError): return None

def fmt_minutes(n):
    if n is None: return None
    total_secs=round(float(n)*60)
    hh,remaining=divmod(total_secs,3600)
    mm,ss=divmod(remaining,60)
    return f'{hh:02d}:{mm:02d}:{ss:02d}' if ss else f'{hh:02d}:{mm:02d}'

def safe_float(s):
    try: return float(s)
    except (ValueError,TypeError): return None

def read_gtfs(z,file):
    try: raw=z.read(file)
    except KeyError: return []
    txt=raw.decode('utf-8-sig',errors='replace')
    return list(csv.DictReader(io.StringIO(txt)))

def expand_exact_frequencies(data,frequencies):
    """Expand GTFS exact_times=1 only; fail closed for statistical headways.

    The application stores whole-minute precision. Reject any sub-minute pattern
    rather than silently rounding arrivals/departures.
    """
    by_trip=defaultdict(list)
    for i,row in enumerate(frequencies):
        if str(row.get('exact_times','0'))!='1':
            raise ValueError('frequencies.txt define frecuencias sin horas exactas (exact_times=0); no se puede reconstruir una tabla de salidas al minuto')
        try:headway=int(row.get('headway_secs','0'))
        except ValueError:raise ValueError('Frecuencia GTFS con headway_secs inválido')
        if not 60<=headway<=86400 or headway%60:
            raise ValueError('Frecuencia GTFS con intervalo no representable al minuto')
        def exact_minute(t):
            parts=str(t or '').split(':')
            if len(parts)!=3 or not parts[2].isdigit() or int(parts[2])!=0:
                raise ValueError('Frecuencia con segundos de salida no representables al minuto')
            value=minutes(t)
            if value is None:raise ValueError('frequencies.txt contiene hora inválida')
            return int(value)
        start=exact_minute(row.get('start_time'));end=exact_minute(row.get('end_time'))
        if end<=start:raise ValueError('frequencies.txt tiene una ventana vacía')
        by_trip[row['trip_id']].append((i,start,end,headway//60))
    trip_map={r['trip_id']:r for r in data['trips']}
    stops_by_trip=defaultdict(list)
    for row in data['stop_times']:stops_by_trip[row['trip_id']].append(row)
    new_trips=[];new_times=[]
    for trip in data['trips']:
        key=trip['trip_id'];patterns=by_trip.get(key)
        if not patterns:
            new_trips.append(trip);new_times.extend(stops_by_trip[key]);continue
        rows=sorted(stops_by_trip[key],key=lambda r:int(r['stop_sequence']))
        if not rows:raise ValueError('Plantilla GTFS de frecuencias sin paradas')
        base=minutes(rows[0].get('departure_time'))
        if base is None:raise ValueError('Plantilla GTFS de frecuencias sin salida de cabecera')
        for r in rows:
            for typ in ('arrival_time','departure_time'):
                t=r.get(typ)
                if t and (len(t.split(':'))!=3 or int(t.split(':')[-1])!=0):
                    raise ValueError('Plantilla GTFS de frecuencias con precisión de segundos no admitida')
        for i,start,end,step in patterns:
            for n,value in enumerate(range(start,end,step)):
                tid=f'{key}__exact_frequency_{i}_{n}'
                new_trips.append({**trip,'trip_id':tid})
                delta=value-base
                for row in rows:
                    shifted=dict(row);shifted['trip_id']=tid
                    for typ in ('arrival_time','departure_time'):
                        val=minutes(row.get(typ))
                        shifted[typ]=fmt_minutes(val+delta)+':00' if val is not None else ''
                    new_times.append(shifted)
                if len(new_trips)>750000 or len(new_times)>5000000:
                    raise ValueError('Expansión de frecuencias supera el límite de seguridad')
    unknown=set(by_trip)-set(trip_map)
    if unknown:raise ValueError('Plantillas en frequencies.txt sin trip_id existente')
    return {**data,'trips':new_trips,'stop_times':new_times}


def filter_operator_feed(data, operator):
    """Apply a documented operator/territory filter before persistence.

    ``routes.txt`` in the Euskotren publication is a multi-mode, Euskadi-wide
    feed.  The observatory deliberately stores the two rail corridor lines
    (E1/E2) only.  All dependent GTFS tables are reduced together so every
    persisted reference remains valid and the original ZIP is still preserved
    by :func:`ingest` for auditability.
    """
    allowed_names = OPERATOR_ROUTE_FILTERS.get(operator)
    if not allowed_names:
        return data, ''
    selected_routes = {
        str(row.get('route_id') or '').strip()
        for row in data['routes']
        if str(row.get('route_short_name') or '').strip() in allowed_names
    }
    if not selected_routes:
        raise ValueError('El GTFS de Euskotren no contiene las líneas ferroviarias E1/E2 esperadas')
    selected_trips = [row for row in data['trips'] if row.get('route_id') in selected_routes]
    selected_trip_ids = {row.get('trip_id') for row in selected_trips}
    selected_stop_times = [row for row in data['stop_times'] if row.get('trip_id') in selected_trip_ids]
    selected_stop_ids = {row.get('stop_id') for row in selected_stop_times}
    parent_ids = {row.get('parent_station') for row in data['stops']
                  if row.get('stop_id') in selected_stop_ids and row.get('parent_station')}
    selected_stop_ids.update(parent_ids)
    selected_shape_ids = {row.get('shape_id') for row in selected_trips if row.get('shape_id')}
    selected_service_ids = {row.get('service_id') for row in selected_trips}
    selected_agency_ids = {row.get('agency_id') for row in data['routes']
                           if row.get('route_id') in selected_routes and row.get('agency_id')}
    filtered = {
        **data,
        'routes': [row for row in data['routes'] if row.get('route_id') in selected_routes],
        'agency': [row for row in data.get('agency',[]) if not selected_agency_ids or row.get('agency_id') in selected_agency_ids],
        'trips': selected_trips,
        'stop_times': selected_stop_times,
        'stops': [row for row in data['stops'] if row.get('stop_id') in selected_stop_ids],
        'shapes': [row for row in data['shapes'] if row.get('shape_id') in selected_shape_ids],
        'calendar': [row for row in data['calendar'] if row.get('service_id') in selected_service_ids],
        'calendar_dates': [row for row in data['calendar_dates'] if row.get('service_id') in selected_service_ids],
    }
    return filtered, 'Filtro de ámbito Euskotren aplicado: líneas ferroviarias E1/E2 del corredor'

def ingest(conn, content:bytes, operator:str, snapshot_date:str, filename:str):
    if operator not in OPERATORS: raise ValueError('Operador no permitido')
    snap=clean_date(snapshot_date)
    if date.fromisoformat(snap)>date.today():
        raise ValueError('La fecha de captura no puede ser futura')
    if len(content)>90_000_000: raise ValueError('GTFS supera el límite de 90 MB')
    digest=hashlib.sha256(content).hexdigest()
    # A captured GTFS with the same bytes on a different date is still a
    # distinct historical snapshot. Only the same operator/date/content is a
    # duplicate; otherwise the snapshot date would disappear from the index.
    existing=conn.execute('SELECT * FROM feeds WHERE sha256=? AND operator=? AND snapshot_date=?',(digest,operator,snap)).fetchone()
    if existing:
        return {"already_imported":True,"feed_id":existing['id'],"sha256":digest}
    foreign=conn.execute('SELECT * FROM feeds WHERE sha256=? AND operator<>? LIMIT 1',(digest,operator)).fetchone()
    if foreign: raise ValueError('Ese GTFS ya está asignado a otro operador')
    try: z=zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as e: raise ValueError('No es un fichero ZIP válido') from e
    with z:
        if len(z.infolist())>60: raise ValueError('El ZIP GTFS contiene demasiados ficheros internos')
        names=set(z.namelist())
        required={'routes.txt','stops.txt','trips.txt','stop_times.txt'}
        if not required.issubset(names): raise ValueError('Faltan archivos GTFS: '+', '.join(sorted(required-names)))
        if any(i.file_size>100_000_000 for i in z.infolist()): raise ValueError('Archivo interno demasiado grande')
        if sum(i.file_size for i in z.infolist()) > 300_000_000: raise ValueError('GTFS descomprimido demasiado grande')
        data={s:read_gtfs(z,s+'.txt') for s in ['agency','routes','stops','trips','stop_times','calendar','calendar_dates','shapes','feed_info']}
        # Preservar segundos GTFS sin truncarlos durante la conversión a minutos fraccionarios.
        for entry in data['stop_times']:
            for field in ('arrival_time','departure_time'):
                raw=entry.get(field,'')
                if raw and minutes(raw) is None:
                    raise ValueError(f'GTFS contiene {field} inválido: {raw!r}')
        # Exact-times frequency patterns can be enumerated as deterministic trips.
        # Non-exact patterns do not define departures and cannot become timetables.
        frequencies=read_gtfs(z,'frequencies.txt') if 'frequencies.txt' in names else []
        if frequencies:
            data=expand_exact_frequencies(data,frequencies)
    data, feed_filter_warning = filter_operator_feed(data, operator)
    # Este MVP requiere GTFS con identificadores únicos por archivo.
    for table,key in (('routes','route_id'),('stops','stop_id'),('trips','trip_id'),('calendar','service_id')):
        ids=[r.get(key) for r in data[table]]
        if any(not x for x in ids) or len(ids)!=len(set(ids)):
            raise ValueError(f'{table}.txt contiene identificadores vacíos o duplicados')
    cal_dates=[]
    cal_dates += [clean_date(x['start_date']) for x in data['calendar'] if x.get('start_date')]
    cal_dates += [clean_date(x['end_date']) for x in data['calendar'] if x.get('end_date')]
    cal_dates += [clean_date(x['date']) for x in data['calendar_dates'] if x.get('date')]
    if cal_dates:
        low,high=min(cal_dates),max(cal_dates)
        warn = 'Sin calendar.txt; únicamente servicios de excepción' if not data['calendar'] else ''
    else:
        # Some historical planning snapshots are valid empty feeds: they carry
        # no routes or services but do publish their validity window in
        # feed_info.txt. Preserve that dated evidence instead of discarding it.
        info=data.get('feed_info') or []
        first_info=info[0] if info else {}
        try:
            low=clean_date(first_info.get('feed_start_date'))
            high=clean_date(first_info.get('feed_end_date'))
        except (TypeError,ValueError):
            raise ValueError('El feed no tiene calendario ni rango feed_info válido')
        warn = 'Feed GTFS vacío; rango tomado de feed_info.txt'
    if feed_filter_warning:
        warn = f'{feed_filter_warning}. {warn}' if warn else feed_filter_warning
    db_path=conn.execute('PRAGMA database_list').fetchone()['file']
    staged_zip=None;original_zip=None
    if db_path:
        original_dir=Path(db_path).parent/'originals'
        original_dir.mkdir(exist_ok=True)
        original_zip=original_dir/(digest+'.zip')
        if not original_zip.exists():
            staged_zip=original_dir/(digest+'.zip.pending')
            staged_zip.write_bytes(content)
    try:
      with conn:
        cur=conn.execute('INSERT INTO feeds(sha256,operator,snapshot_date,original_name,imported_at,min_date,max_date,route_count,stop_count,warning) VALUES (?,?,?,?,?,?,?,?,?,?)',
            (digest,operator,snap,filename,datetime.now().isoformat(timespec='seconds'),low,high,len(data['routes']),len(data['stops']),warn))
        fid=cur.lastrowid
        conn.executemany('INSERT INTO agencies(feed_id,agency_id,name,url,timezone) VALUES (?,?,?,?,?)',
          ((fid,a.get('agency_id') or 'default',a.get('agency_name',''),a.get('agency_url',''),a.get('agency_timezone','')) for a in data.get('agency',[])))
        conn.executemany('INSERT INTO routes(feed_id,route_id,short_name,long_name,agency_id,route_type) VALUES (?,?,?,?,?,?)',
          ((fid,r['route_id'],r.get('route_short_name',''),r.get('route_long_name',''),r.get('agency_id',''),
            int(r['route_type']) if str(r.get('route_type','')).isdigit() else None) for r in data['routes']))
        identities=[(operator,(r.get('route_short_name') or r['route_id']).strip(),
                     (r.get('route_short_name') or r['route_id']).strip()) for r in data['routes']]
        conn.executemany('INSERT OR IGNORE INTO line_identities(operator,public_line_id,display_name) VALUES (?,?,?)',identities)
        conn.executemany('INSERT INTO route_equivalences(feed_id,route_id,public_line_id) VALUES (?,?,?)',
          ((fid,r['route_id'],(r.get('route_short_name') or r['route_id']).strip()) for r in data['routes']))
        conn.executemany('INSERT INTO stops(feed_id,stop_id,name,lat,lon,location_type,parent_station,wheelchair_boarding) VALUES (?,?,?,?,?,?,?,?)',
          ((fid,s['stop_id'],s.get('stop_name',''),safe_float(s.get('stop_lat')),safe_float(s.get('stop_lon')),
            int(s.get('location_type') or 0),s.get('parent_station',''),int(s.get('wheelchair_boarding') or 0)) for s in data['stops']))
        conn.executemany('INSERT INTO services VALUES (?,?,?,?,?,?,?,?,?,?,?)',(
          (fid,r['service_id'],clean_date(r['start_date']),clean_date(r['end_date']),*(int(r.get(k,0)) for k in ['monday','tuesday','wednesday','thursday','friday','saturday','sunday'])) for r in data['calendar']))
        conn.executemany('INSERT OR REPLACE INTO exceptions VALUES (?,?,?,?)',((fid,r['service_id'],clean_date(r['date']),int(r['exception_type'])) for r in data['calendar_dates']))
        conn.executemany('INSERT INTO trips(feed_id,trip_id,route_id,service_id,direction_id,headsign,shape_id,wheelchair_accessible) VALUES (?,?,?,?,?,?,?,?)',
          ((fid,t['trip_id'],t['route_id'],t['service_id'],t.get('direction_id',''),t.get('trip_headsign',''),t.get('shape_id',''),
            int(t.get('wheelchair_accessible') or 0)) for t in data['trips']))
        conn.executemany('INSERT INTO stop_times(feed_id,trip_id,stop_id,seq,dep_min,arr_min,pickup_type,drop_off_type) VALUES (?,?,?,?,?,?,?,?)',
          ((fid,s['trip_id'],s['stop_id'],int(s['stop_sequence']),minutes(s.get('departure_time')),minutes(s.get('arrival_time')),
            int(s.get('pickup_type') or 0),int(s.get('drop_off_type') or 0)) for s in data['stop_times']))
        conn.executemany('INSERT OR REPLACE INTO shapes(feed_id,shape_id,seq,lat,lon) VALUES (?,?,?,?,?)',
          ((fid,s['shape_id'],int(s['shape_pt_sequence']),safe_float(s.get('shape_pt_lat')),safe_float(s.get('shape_pt_lon'))) for s in data['shapes']))
        prepare_trip_summaries(conn,fid)
        if staged_zip is not None:
            staged_zip.replace(original_zip)
    except Exception:
        if staged_zip is not None and staged_zip.exists():
            staged_zip.unlink()
        raise
    return {"feed_id":fid,"sha256":digest,"operator":operator,"min_date":low,"max_date":high,"routes":len(data['routes']),"stops":len(data['stops']),"trips":len(data['trips']),"already_imported":False}

def versions(conn):
    return [dict(x) for x in conn.execute('SELECT * FROM feeds ORDER BY snapshot_date DESC, id DESC')]

def pick_version(conn, operator, day):
    """For historical days, never use a source captured after frozen cutoff.

    Future planning may use a later feed, but is never labelled historical.
    Snapshot-on-date is provenance, not certification of performed service.
    """
    ceiling=CUTOFF.isoformat() if date.fromisoformat(day)<=CUTOFF else date.today().isoformat()
    candidates=conn.execute('SELECT * FROM feeds WHERE operator=? AND min_date<=? AND max_date>=? AND snapshot_date<=? ORDER BY snapshot_date DESC,id DESC',(operator,day,day,ceiling)).fetchall()
    if not candidates: return None, 'missing'
    prior=[r for r in candidates if r['snapshot_date']<=day]
    if prior: return prior[0], 'snapshot_on_or_before_date'
    return sorted(candidates,key=lambda r:r['snapshot_date'])[0], 'retrospective_snapshot'

def route_known(conn, operators, route_id):
    """True when ``route_id`` appears in any loaded feed of ``operators``."""
    operators=tuple(operators)
    if not operators or not route_id:return False
    marks=','.join('?' for _ in operators)
    return conn.execute(f'''SELECT 1 FROM routes r JOIN feeds f ON f.id=r.feed_id
        WHERE f.operator IN ({marks}) AND r.route_id=? LIMIT 1''',(*operators,route_id)).fetchone() is not None

def active_services(conn,fid,day):
    wd=date.fromisoformat(day).weekday()
    field=['mon','tue','wed','thu','fri','sat','sun'][wd]
    out={r['service_id'] for r in conn.execute(f'SELECT service_id FROM services WHERE feed_id=? AND start_date<=? AND end_date>=? AND {field}=1',(fid,day,day))}
    for r in conn.execute('SELECT service_id,exception_type FROM exceptions WHERE feed_id=? AND service_date=?',(fid,day)):
        if r['exception_type']==1: out.add(r['service_id'])
        elif r['exception_type']==2: out.discard(r['service_id'])
    return out

def day_category(d):
    wd=d.weekday()
    return 'LJ' if wd<4 else 'V' if wd==4 else 'S' if wd==5 else 'D'

def all_days(year,month,day_type):
    return [date(year,month,d) for d in range(1,cal.monthrange(year,month)[1]+1) if day_category(date(year,month,d))==day_type]

def date_trip_rows(conn,feed_id,services,hour_start=0,hour_end=2880):
    if not services: return []
    markers=','.join('?' for _ in services)
    if has_trip_summary(conn,feed_id):
        return [dict(row) for row in conn.execute(f'''SELECT t.trip_id,t.route_id,t.direction_id,t.headsign,
            r.short_name,r.long_name,s.first_dep,s.origin_id
            FROM trips t JOIN routes r ON r.feed_id=t.feed_id AND r.route_id=t.route_id
            JOIN trip_summaries s ON s.feed_id=t.feed_id AND s.trip_id=t.trip_id
            WHERE t.feed_id=? AND t.service_id IN ({markers}) AND s.first_dep>=? AND s.first_dep<?''',
            (feed_id,*services,hour_start,hour_end))]
    sql=f'''SELECT t.trip_id,t.route_id,t.direction_id,t.headsign,r.short_name,r.long_name,
      (SELECT s.dep_min FROM stop_times s WHERE s.feed_id=t.feed_id AND s.trip_id=t.trip_id ORDER BY s.seq LIMIT 1) AS first_dep,
      (SELECT s.stop_id FROM stop_times s WHERE s.feed_id=t.feed_id AND s.trip_id=t.trip_id ORDER BY s.seq LIMIT 1) AS origin_id
      FROM trips t JOIN routes r ON r.feed_id=t.feed_id AND r.route_id=t.route_id
      WHERE t.feed_id=? AND t.service_id IN ({markers})'''
    out=[]
    for row in conn.execute(sql,(feed_id,*services)):
        if row['first_dep'] is not None and hour_start<=row['first_dep']<hour_end:
            out.append(dict(row))
    return out

def month_analysis(conn, operator,year,month,day_type,hour_start=0,hour_end=2880,route_filter='',calendar_filter='all'):
    if operator not in OPERATORS or day_type not in ('LJ','V','S','D') or calendar_filter not in ('all','ordinary','exception') or not settings.SETTINGS.min_year<=year<=settings.SETTINGS.max_year or not 1<=month<=12:
        raise ValueError('Filtros no válidos')
    result={"operator":operator,"year":year,"month":month,"day_type":day_type,"hour_start":hour_start,"hour_end":hour_end,"cutoff":CUTOFF.isoformat(),"calendar_filter":calendar_filter,"segments":[]}
    grouped={"historical":[],"planning":[]}
    departures_cache={}
    for d in all_days(year,month,day_type):
        segment='historical' if d<=CUTOFF else 'planning'
        version,confidence=pick_version(conn,operator,d.isoformat())
        if version is None:
            grouped[segment].append({"date":d.isoformat(),"source":"missing","trips":[],"snapshot_quality":"missing"})
            continue
        explicit_exceptions=conn.execute('SELECT COUNT(*) AS n FROM exceptions WHERE feed_id=? AND service_date=?',(version['id'],d.isoformat())).fetchone()['n']
        if calendar_filter=='ordinary' and explicit_exceptions or calendar_filter=='exception' and not explicit_exceptions:
            continue
        sid=active_services(conn,version['id'],d.isoformat())
        key=(version['id'],tuple(sorted(sid)))
        if key not in departures_cache:departures_cache[key]=date_trip_rows(conn,version['id'],sid,hour_start,hour_end)
        trips=departures_cache[key]
        if route_filter: trips=[r for r in trips if r['route_id']==route_filter]
        grouped[segment].append({"date":d.isoformat(),"source":version['id'],"sha256":version['sha256'],"snapshot_quality":confidence,"explicit_exception":bool(explicit_exceptions),"trips":trips})
    for segment,items in grouped.items():
        if not items: continue
        good=[d for d in items if d['source']!='missing']
        total_count=sum(len(d['trips']) for d in good)
        by_line=defaultdict(lambda:{'counts':0,'departures':defaultdict(list),'directions':set(), 'short_name':'','long_name':''})
        for day in good:
            for t in day['trips']:
                b=by_line[t['route_id']]
                b['counts']+=1
                b['short_name']=t['short_name'];b['long_name']=t['long_name']
                b['directions'].add(str(t['direction_id'] or '0'))
                b['departures'][(day['date'],str(t['direction_id'] or '0'),t['headsign'] or '')].append(t['first_dep'])
        lines=[]
        for route_id,detail in by_line.items():
            intervals=[]
            for departures in detail['departures'].values():
                ordered=sorted(departures)
                intervals += [b-a for a,b in zip(ordered,ordered[1:]) if b>=a]
            lines.append({"route_id":route_id,"name":detail['short_name'] or route_id,"long_name":detail['long_name'],
             "trips_per_day":round(detail['counts']/len(good),2) if good else None,
             "median_interval":round(statistics.median(intervals),1) if intervals else None,
             "direction_count":len(detail['directions'])})
        lines.sort(key=lambda x:x['name'])
        result['segments'].append({"state":segment,"from":items[0]['date'],"to":items[-1]['date'],
         "days_total":len(items),"days_available":len(good),"days_missing":len(items)-len(good),
         "days_retrospective":sum(d['snapshot_quality']=='retrospective_snapshot' for d in good),
         "average_trips_per_day":round(total_count/len(good),2) if good else None,
         "total_trips":total_count if good else None, "lines":lines,
         "complete_source_coverage":len(good)==len(items),"certified":False,
         "days_explicit_exception":sum(bool(d.get('explicit_exception')) for d in good),
         "daily": [{"date":d['date'],"trips":len(d['trips']) if d['source']!='missing' else None,"status":d['snapshot_quality'],"exception":bool(d.get('explicit_exception')),"feed_id":d['source']} for d in items]})
    return result

def route_catalog(conn, operator, year=2026, month=10):
    """List line identifiers available in the selected period.

    This catalogue is deliberately independent from ``month_analysis``. The
    latter is filtered by weekday, hour and selected route, so rebuilding the
    UI select from its response can make every other line disappear. A route
    remains selectable even when it has no service on the current day type;
    the UI marks that state instead of dropping the option.
    """
    if operator not in OPERATORS or not settings.SETTINGS.min_year <= int(year) <= settings.SETTINGS.max_year or not 1 <= int(month) <= 12:
        raise ValueError('Filtros no válidos')
    first=f'{int(year):04d}-{int(month):02d}-01'
    last=f'{int(year):04d}-{int(month):02d}-{cal.monthrange(int(year),int(month))[1]:02d}'
    rows=conn.execute('''SELECT r.route_id,r.short_name,r.long_name,f.snapshot_date,f.id
        FROM routes r JOIN feeds f ON f.id=r.feed_id
        WHERE f.operator=? AND f.max_date>=? AND f.min_date<=?
        ORDER BY f.snapshot_date DESC,f.id DESC,r.short_name,r.route_id''',(operator,first,last)).fetchall()
    # Empty planning feeds may not have routes. If no period-overlapping feed
    # has rows, expose the historical catalogue rather than a blank selector.
    if not rows:
        rows=conn.execute('''SELECT r.route_id,r.short_name,r.long_name,f.snapshot_date,f.id
            FROM routes r JOIN feeds f ON f.id=r.feed_id WHERE f.operator=?
            ORDER BY f.snapshot_date DESC,f.id DESC,r.short_name,r.route_id''',(operator,)).fetchall()
    seen=set();routes=[]
    for row in rows:
        route_id=str(row['route_id'] or '').strip()
        if not route_id or route_id in seen:continue
        seen.add(route_id)
        routes.append({'route_id':route_id,'name':row['short_name'] or route_id,
                       'long_name':row['long_name'] or '',
                       'snapshot_date':row['snapshot_date']})
    routes.sort(key=lambda x:(str(x['name']).casefold(),x['route_id']))
    return {'operator':operator,'year':int(year),'month':int(month),'routes':routes,
            'source':'historical_catalog','complete':bool(routes)}

def map_data(conn, operator,day,route_filter=''):
    if operator not in OPERATORS: raise ValueError('Operador no válido')
    day=clean_date(day)
    v,quality=pick_version(conn,operator,day)
    if not v: return {"stops":[],"routes":[],"quality":"missing","day":day}
    fid=v['id']; services=active_services(conn,fid,day)
    if not services: return {"stops":[],"routes":[],"quality":quality,"day":day,'feed_id':fid}
    marks=','.join('?' for _ in services)
    active_routes={r['route_id'] for r in conn.execute(f'SELECT DISTINCT route_id FROM trips WHERE feed_id=? AND service_id IN ({marks})',(fid,*services))}
    if route_filter: active_routes.intersection_update([route_filter])
    lines=[];stop_ids=set();truncated_patterns=[]
    for route_id in sorted(active_routes):
        r=conn.execute('SELECT * FROM routes WHERE feed_id=? AND route_id=?',(fid,route_id)).fetchone()
        patterns=conn.execute(f'''SELECT DISTINCT shape_id,direction_id FROM trips
            WHERE feed_id=? AND route_id=? AND service_id IN ({marks}) ORDER BY direction_id,shape_id''',
            (fid,route_id,*services)).fetchall()
        if len(patterns)>60:
            truncated_patterns.append({'route_id':route_id,'available':len(patterns),'rendered':60})
            patterns=patterns[:60]
        # Include all served stops across every active trip/variant, not a single pattern.
        all_stop_rows=conn.execute(f'''SELECT DISTINCT st.stop_id FROM stop_times st
          JOIN trips t ON t.feed_id=st.feed_id AND t.trip_id=st.trip_id
          WHERE st.feed_id=? AND t.route_id=? AND t.service_id IN ({marks})
            AND COALESCE(st.pickup_type,0)<>1''',(fid,route_id,*services))
        stop_ids.update(s['stop_id'] for s in all_stop_rows)
        for pattern in patterns:
            shape_id=pattern['shape_id']
            points=conn.execute('SELECT lat,lon FROM shapes WHERE feed_id=? AND shape_id=? ORDER BY seq',(fid,shape_id)).fetchall()
            coords=[[s['lon'],s['lat']] for s in points if s['lon'] is not None and s['lat'] is not None]
            if not coords:
                t=conn.execute(f'''SELECT trip_id FROM trips WHERE feed_id=? AND route_id=? AND service_id IN ({marks})
                     AND COALESCE(shape_id,'')=COALESCE(?,'') AND COALESCE(direction_id,'')=COALESCE(?,'') LIMIT 1''',(fid,route_id,*services,shape_id,pattern['direction_id'])).fetchone()
                if t:
                    rows=conn.execute('SELECT s.lon,s.lat FROM stop_times st JOIN stops s ON s.feed_id=st.feed_id AND s.stop_id=st.stop_id WHERE st.feed_id=? AND st.trip_id=? ORDER BY st.seq',(fid,t['trip_id'])).fetchall()
                    coords=[[p['lon'],p['lat']] for p in rows if p['lon'] is not None and p['lat'] is not None]
            if coords:
                lines.append({'id':route_id,'name':r['short_name'] or route_id,'long_name':r['long_name'],
                    'direction':pattern['direction_id'],'shape_id':shape_id,
                    'coordinates':coords})
    stops=[]
    if stop_ids:
        marks=','.join('?' for _ in stop_ids)
        stops=[{'id':s['stop_id'],'name':s['name'],'lat':s['lat'],'lon':s['lon']} for s in conn.execute(f'SELECT * FROM stops WHERE feed_id=? AND stop_id IN ({marks})',(fid,*stop_ids)) if s['lon'] is not None and s['lat'] is not None]
    return {'feed_id':fid,'quality':quality,'day':day,
            'state':'historical' if date.fromisoformat(day)<=CUTOFF else 'planning',
            'routes':lines,'stops':stops,'snapshot_date':v['snapshot_date'],
            'patterns_truncated':truncated_patterns,'complete_patterns':not truncated_patterns}

def stop_departures(conn,operator,day,stop_id):
    day=clean_date(day);v,quality=pick_version(conn,operator,day)
    if not v: return {"departures":[],"status":"missing"}
    sid=active_services(conn,v['id'],day)
    if not sid:return {"departures":[],"status":quality}
    marks=','.join('?' for _ in sid)
    sql=f'''SELECT st.dep_min,r.short_name,t.headsign,t.direction_id FROM stop_times st
       JOIN trips t ON t.feed_id=st.feed_id AND t.trip_id=st.trip_id
       JOIN routes r ON r.feed_id=t.feed_id AND r.route_id=t.route_id
       WHERE st.feed_id=? AND st.stop_id=? AND t.service_id IN ({marks}) ORDER BY st.dep_min'''
    return {"status":quality,"state":"historical" if date.fromisoformat(day)<=CUTOFF else "planning","departures":[{'time':fmt_minutes(x['dep_min']),'line':x['short_name'],'destination':x['headsign'],'direction':x['direction_id']} for x in conn.execute(sql,(v['id'],stop_id,*sid))]}


def historical_comparison(conn,operator,month,day_type,hour_start=0,hour_end=2880,old_year=2025,new_year=2026):
    """Compare the same calendar window and weekday category, only historical days.

    Comparison is exploratory, never labelled as certified or actually operated.
    It refuses to calculate a delta if either source has any missing date.
    """
    if month<1 or month>12 or operator not in OPERATORS or day_type not in ('LJ','V','S','D'):
        raise ValueError('Filtros inválidos')
    if not max(2000,settings.SETTINGS.min_year-1)<=old_year<new_year<=settings.SETTINGS.max_year:raise ValueError('Años inválidos')
    days2026=[d for d in all_days(new_year,month,day_type) if d<=CUTOFF]
    if not days2026:
        return {'operator':operator,'month':month,'day_type':day_type,'comparable':False,
                'reason':f'No hay histórico de {new_year} para este periodo; solo planificación',
                'cutoff':CUTOFF.isoformat(),'old_year':old_year,'new_year':new_year,str(old_year):None,str(new_year):None,'delta_pct':None}
    last_day=max(d.day for d in days2026)
    # Restrict both years to same day-of-month range; weekday distributions
    # differ so daily mean (not total monthly service) is the comparison unit.
    out={}
    for year in (old_year,new_year):
        days=[d for d in all_days(year,month,day_type) if d.day<=last_day]
        values=[];retrospective=0;missing=[];sources=set()
        for d in days:
            v,quality=pick_version(conn,operator,d.isoformat())
            if not v:
                missing.append(d.isoformat());continue
            services=active_services(conn,v['id'],d.isoformat())
            rows=date_trip_rows(conn,v['id'],services,hour_start,hour_end)
            values.append(len(rows));sources.add(v['sha256'])
            if quality=='retrospective_snapshot':retrospective+=1
        out[str(year)]={'days_expected':len(days),'days_available':len(values),
         'days_missing':missing,'retrospective_days':retrospective,
         'average_trips_per_day':round(sum(values)/len(values),2) if values else None,
         'source_hashes':sorted(sources)}
    valid=bool(out[str(old_year)]['days_expected'] and out[str(new_year)]['days_expected']
          and not out[str(old_year)]['days_missing'] and not out[str(new_year)]['days_missing'])
    a=out[str(old_year)]['average_trips_per_day'];b=out[str(new_year)]['average_trips_per_day']
    delta=round((b-a)/a*100,2) if valid and a is not None and a>0 and b is not None else None
    return {'operator':operator,'month':month,'day_type':day_type,'cutoff':CUTOFF.isoformat(),
            'period_window':f'1-{last_day} de cada mes','comparable':valid,'certified':False,
            'reason':'Cálculo exploratorio; falta certificación de versiones históricas' if valid else 'Faltan fechas con fuente validable en uno o ambos periodos',
            'old_year':old_year,'new_year':new_year,**out,'delta_pct':delta}
