"""Exercise the portable data import without touching the user's database."""
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import import_data
from database.models import Base
from database.snapshot import NAME, export_history


class HistorySnapshotTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.enterContext(patch.object(import_data, 'SessionLocal', sessionmaker(self.engine)))
        self.enterContext(patch.object(import_data, 'init_db'))

    def test_checkout_has_three_provinces_and_no_accounts(self):
        self.assertEqual(import_data.run_import(if_needed=True), [2970, 149086])
        with self.engine.connect() as db:
            rows = db.exec_driver_sql('SELECT province, min(year), max(year), count(*), '
                                      'count(distinct subject_type) FROM admission_records GROUP BY province')
            self.assertEqual([tuple(row) for row in rows], [
                ('广东', 2021, 2025, 77248, 2), ('江苏', 2021, 2025, 29294, 2), ('辽宁', 2023, 2025, 42544, 2)])
            for table in ('users', 'multi_agent_sessions', 'personal_models'):
                self.assertEqual(db.exec_driver_sql(f'SELECT count(*) FROM {table}').scalar(), 0)
        with patch.object(import_data, 'load_history', side_effect=AssertionError('duplicate import')):
            self.assertEqual(import_data.run_import(if_needed=True), [0, 0])

    def test_export_allowlist_merge_and_rollback(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / NAME
        with self.engine.begin() as db:
            db.exec_driver_sql("INSERT INTO users VALUES (1,'private-user','private-hash','x','x')")
            db.exec_driver_sql("INSERT INTO universities VALUES ('a','示例大学','江苏','南京','普通',0,NULL,NULL)")
            db.exec_driver_sql("INSERT INTO admission_records (id,university_id,university_name,major_name,"
                               "enrollment_type,province,subject_type,year,min_score) "
                               "VALUES (1,'a','示例大学','法学','普通类','辽宁','历史类',2025,600)")
            export_history(db.connection.driver_connection, path)
            db.exec_driver_sql("UPDATE admission_records SET min_score=601")
            db.exec_driver_sql('DELETE FROM universities')
        whole = path.read_bytes()
        self.assertNotIn(b'private-', gzip.decompress(whole))
        path.write_bytes(whole[:-5])
        with self.assertRaises(EOFError):
            import_data.run_import(folder)
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql('SELECT count(*) FROM universities').scalar(), 0)
        path.write_bytes(whole)
        self.assertEqual(import_data.run_import(folder), [1, 0])
        self.assertEqual(import_data.run_import(folder), [0, 0])
        with self.engine.connect() as db:
            self.assertEqual(db.exec_driver_sql('SELECT min_score FROM admission_records').scalar(), 601)
            self.assertEqual(db.exec_driver_sql('SELECT username FROM users').scalar(), 'private-user')
