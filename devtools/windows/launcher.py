"""Launch a Windows checkout or the portable bundle with the same project layout."""
import asyncio
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import sys
import tempfile
import webbrowser

ROOT = Path(__file__).resolve().parents[2]


def initialize(folder):
    backend = ROOT / 'backend'
    os.chdir(backend)
    sys.path.insert(0, str(backend))
    folder.mkdir(parents=True, exist_ok=True)
    db = folder / 'gaokao.db'
    if (ROOT / 'runtime/python.exe').exists():
        for name in list(os.environ):
            if name.startswith(('QWEN_', 'DEEPSEEK_', 'LLM_', 'TAVILY_', 'AGENT_', 'LANGSMITH_', 'LANGCHAIN_')):
                del os.environ[name]
        os.environ.update(LLM_PROVIDER='deepseek', PYTHON_DOTENV_DISABLED='1')
    os.environ.update(DATABASE_URL='sqlite:///' + db.as_posix(), PROFILES_DIR=str(folder / 'profiles'),
                      JWT_SECRET_KEY=secrets.token_urlsafe(48), AGENT_EMBEDDED_WORKER='true', PORT='8765')
    print('正在检查本机录取库，首次使用需导入数据…', flush=True)
    from database.import_data import run_import
    run_import(if_needed=True)
    return db


def check():
    with tempfile.TemporaryDirectory() as name:
        path = initialize(Path(name))
        from main import app
        from database.models import engine, SessionLocal
        from database.snapshot import NAME
        from agents.research import query_history
        from services.personal_model import personal_settings, save_personal
        multi = (ROOT / 'backend/database' / NAME).is_file()
        with sqlite3.connect(path) as db:
            assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert db.execute('SELECT count(*) FROM admission_records').fetchone()[0] == (149086 if multi else 77248)
        db.close()
        for province in (('广东', '辽宁', '江苏') if multi else ('广东',)):
            for subject in ('物理类', '历史类'):
                assert query_history(province=province, subject_type=subject, limit=1)['candidates']
        key = secrets.token_hex(20)
        with SessionLocal() as db:
            save_personal(db, 1, 'deepseek-v4-pro', key)
            assert personal_settings(db, 1).api_key == key and not personal_settings(db, 2)
            save_personal(db, 1)
            assert not personal_settings(db, 1)
        engine.dispose()
    print('自检通过。录取库、分科查询和密钥读写均正常。')


async def run():
    import uvicorn
    from main import app
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 8765))
        server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started and not task.done():
            await asyncio.sleep(0.1)
        if server.started:
            url = 'http://127.0.0.1:8765/'
            print('浏览器地址', url, '   保持此窗口开启，按 Ctrl+C 退出。', flush=True)
            if '--no-browser' not in sys.argv:
                webbrowser.open(url)
        await task
        if not server.started:
            raise RuntimeError('服务未能启动，请查看上方信息。')


if __name__ == '__main__':
    if '--check' in sys.argv:
        check()
    else:
        initialize(Path(os.environ['LOCALAPPDATA']) / 'GaokaoAgent' / 'three-provinces-20261217')
        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            pass
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 10048:
                raise
            sys.exit('端口 8765 已占用。如果程序已经启动，请回到原窗口。')
