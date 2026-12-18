"""Portable history data. Keep the export allowlist independent of the live ORM schema."""
import argparse
import gzip
from itertools import batched, islice
import json
from pathlib import Path
import sqlite3

NAME = 'admissions.jsonl.gz'
FIELDS = {
    'universities': ('university_id', 'name', 'province', 'city', 'university_type',
                     'is_sino_foreign', 'official_website', 'logo_url'),
    'admission_records': ('university_id', 'university_name', 'major_name', 'major_category',
                          'enrollment_type', 'province', 'subject_type', 'year', 'min_score',
                          'min_rank', 'max_score', 'avg_score', 'enrollment_count', 'score_diff'),
}


def export_history(db, destination):
    # Stable order, zero timestamp and no absolute paths in the gzip header.
    with destination.open('xb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as out:
        def emit(value):
            out.write((json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8'))

        for table, columns in FIELDS.items():
            order = 'university_id' if table == 'universities' else 'id'
            count = db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            emit({'table': table, 'columns': columns, 'count': count})
            for row in db.execute(f"SELECT {','.join(columns)} FROM {table} ORDER BY {order}"):
                emit(row)


def load_history(connection, path):
    """Stream the two tables in a caller-owned transaction. Existing IDs stay local."""
    inserted = []
    with gzip.open(path, 'rt', encoding='utf-8') as data:
        for table, columns in FIELDS.items():
            header = json.loads(data.readline())
            if header['table'] != table or tuple(header['columns']) != columns:
                raise ValueError('历史录取快照字段不匹配')
            sql = (f"INSERT INTO {table} ({','.join(columns)}) "
                   f"VALUES ({','.join('?' for _ in columns)}) ON CONFLICT DO NOTHING")
            total = 0
            seen = 0
            for rows in batched(islice(data, header['count']), 1000):
                values = [tuple(json.loads(row)) for row in rows]
                total += connection.exec_driver_sql(sql, values).rowcount
                seen += len(rows)
            if seen != header['count']:
                raise ValueError('历史录取快照不完整')
            inserted.append(total)
        if data.readline():
            raise ValueError('历史录取快照包含额外数据')
    return inserted


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='仅导出院校和专业历年录取数据，输出文件须为新文件')
    parser.add_argument('database', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    with sqlite3.connect(args.database.resolve().as_uri() + '?mode=ro', uri=True) as source:
        source.execute('BEGIN')
        export_history(source, args.destination)
