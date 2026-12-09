"""Download the current GTFS of every operator and import it into a local database.

Unattended equivalent of the "Obtener datos oficiales" button: it fetches the
allowlisted feeds in ``source_fetch.GTFS_URLS`` and stores each one as a
snapshot dated today, keeping the original ZIP next to the database.

    python scripts/update_current_gtfs.py
    python scripts/update_current_gtfs.py --db data/real/observatorio_real.sqlite3 --report logs/gtfs.json
    python scripts/update_current_gtfs.py --operators irunbus euskotren --backup-dir D:/copias

By default a feed whose bytes match the operator's latest snapshot is skipped,
so a daily schedule does not duplicate every timetable row for each day the
publisher left the feed unchanged. Use --keep-identical to record one snapshot
per run anyway.

A published (immutable) release cannot be updated: point --db at a staging
copy (``release_manager.py stage``) and build a new release afterwards.

Exit status: 0 when every operator was imported or skipped, 1 when any failed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import settings  # noqa: E402
import source_fetch  # noqa: E402


def available_operators() -> list[str]:
    """Operators that have both a download URL and an entry in the catalogue."""
    return [code for code in source_fetch.GTFS_URLS if code in engine.OPERATORS]


def latest_snapshot_hash(conn: sqlite3.Connection, operator: str) -> str | None:
    row = conn.execute(
        'SELECT sha256 FROM feeds WHERE operator=? ORDER BY snapshot_date DESC, id DESC LIMIT 1',
        (operator,),
    ).fetchone()
    return row['sha256'] if row else None


def provider_name(operator: str) -> str:
    return 'Transitland_mirror' if 'transit.land' in source_fetch.GTFS_URLS[operator] else 'Moveuskadi'


def backup_database(db: Path, directory: Path) -> Path:
    """Consistent SQLite copy taken before any write."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'{db.stem}-{datetime.now():%Y%m%d-%H%M%S}.sqlite3'
    source = sqlite3.connect(f'{db.resolve().as_uri()}?mode=ro', uri=True)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()
    return target


def update_operator(conn: sqlite3.Connection, operator: str, snapshot_date: str,
                    keep_identical: bool) -> dict:
    content = source_fetch.fetch_gtfs(operator)
    digest = hashlib.sha256(content).hexdigest()
    if not keep_identical and latest_snapshot_hash(conn, operator) == digest:
        return {'operator': operator, 'state': 'unchanged', 'sha256': digest, 'bytes': len(content)}
    result = engine.ingest(conn, content, operator, snapshot_date,
                           f'{operator}_current_from_{provider_name(operator)}.zip')
    state = 'already_imported' if result['already_imported'] else 'imported'
    return {'operator': operator, 'state': state, 'bytes': len(content), **result}


def run(db: Path, operators: list[str], *, keep_identical: bool = False,
        backup_dir: Path | None = None, today: date | None = None) -> dict:
    snapshot_date = (today or date.today()).isoformat()
    report = {'started_at': datetime.now().isoformat(timespec='seconds'), 'database': str(db),
              'snapshot_date': snapshot_date, 'backup': None, 'operators': []}
    if backup_dir is not None:
        report['backup'] = str(backup_database(db, backup_dir))
    # Opening for writing refuses a published release (release-manifest.json).
    conn = engine.connect(db, readonly=False, initialize=True)
    try:
        for operator in operators:
            try:
                outcome = update_operator(conn, operator, snapshot_date, keep_identical)
            except Exception as exc:  # one failing publisher must not stop the others
                outcome = {'operator': operator, 'state': 'error',
                           'error': f'{type(exc).__name__}: {str(exc)[:300]}'}
            report['operators'].append(outcome)
            print(json.dumps(outcome, ensure_ascii=False), flush=True)
    finally:
        conn.close()
    report['finished_at'] = datetime.now().isoformat(timespec='seconds')
    report['ok'] = all(item['state'] != 'error' for item in report['operators'])
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', type=Path, default=settings.SETTINGS.db,
                        help='Base SQLite a actualizar (por defecto, la que usa la aplicación).')
    parser.add_argument('--operators', nargs='+', choices=available_operators(), default=available_operators(),
                        help='Operadores a descargar (por defecto, todos).')
    parser.add_argument('--keep-identical', action='store_true',
                        help='Importa también un GTFS idéntico a la última instantánea del operador.')
    parser.add_argument('--backup-dir', type=Path,
                        help='Carpeta donde guardar una copia de la base antes de escribir.')
    parser.add_argument('--report', type=Path, help='Guarda el informe JSON de la ejecución en este fichero.')
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.db.is_file():
        print(f'No existe la base de datos: {args.db}', file=sys.stderr)
        return 1
    try:
        report = run(args.db, args.operators, keep_identical=args.keep_identical, backup_dir=args.backup_dir)
    except (ValueError, OSError, sqlite3.Error) as exc:
        # e.g. a published release, a locked database or an unwritable backup folder
        print(f'No se ha actualizado la base: {exc}', file=sys.stderr)
        return 1
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
