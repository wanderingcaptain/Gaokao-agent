"""Install dependencies only in the project's virtual environment."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    environment = root / '.venv'
    if Path(sys.prefix).resolve() != environment.resolve() or sys.prefix == sys.base_prefix:
        sys.exit('请使用项目的 .venv 运行环境。')
    requirements = root / 'backend' / 'requirements-app.txt'
    stamp = environment / '.gaokao-requirements'
    digest = sha256(requirements.read_bytes() + sys.version.encode()).hexdigest()
    if stamp.exists() and stamp.read_text(encoding='ascii') == digest:
        return
    print('正在检查项目依赖，首次安装需要联网…', flush=True)
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                    '-r', str(requirements)], check=True)
    stamp.write_text(digest, encoding='ascii')


if __name__ == '__main__':
    main()
