"""Update the installed app's code, preserving credentials, config, notes and PDFs."""
from datetime import datetime
from pathlib import Path
import shutil
import sys
import tempfile
import os

source = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(source / 'src'))
from litterature_assistant.core import load_config, run_lock

target = Path(os.environ.get('SCHOLAR_PROJECT_DIR', str(Path.home() / 'litterature_assistant'))).expanduser()
if source == target.resolve():
    print('Already running from the canonical repository; no copy is needed.')
    raise SystemExit(0)
if not (target / 'config.toml').exists():
    raise SystemExit('Installed project is missing. Use install_to_home.py for a first installation.')
cfg = load_config(target / 'config.toml')
paths = [p.relative_to(source) for p in (source / 'src').rglob('*')
         if p.is_file() and '__pycache__' not in p.parts
         and (p.suffix == '.py' or p.is_relative_to(source / 'src/litterature_assistant/static'))]
paths += [Path(p) for p in ('README.md', 'pyproject.toml', 'requirements.lock', 'config.example.toml',
                             'Reading Room.command', 'scripts/update_home.py')]
paths += [p.relative_to(source) for p in (source / 'tests').glob('test_*.py')]
with run_lock(cfg['data_dir']):
    backup = cfg['data_dir'] / 'code-backups' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    for relative in paths:
        destination = target / relative
        if destination.exists():
            old = backup / relative
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, old)
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.code-update-', dir=destination.parent)
        os.close(fd)
        try:
            shutil.copy2(source / relative, name)
            os.replace(name, destination)
        finally:
            Path(name).unlink(missing_ok=True)
print('Updated installed application:', target)
print('Previous code backed up:', backup)
print('Config, credentials, reading state, notes and PDFs were not modified by the update.')
