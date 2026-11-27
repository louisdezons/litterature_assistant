"""One-time installer; configure destinations with SCHOLAR_PROJECT_DIR and SCHOLAR_VAULT_DIR."""
from pathlib import Path
import shutil
import os
import subprocess

source = Path(__file__).resolve().parents[1]
target = Path(os.environ.get('SCHOLAR_PROJECT_DIR', str(Path.home() / 'litterature_assistant'))).expanduser()
if not os.environ.get('SCHOLAR_VAULT_DIR'):
    raise SystemExit('Set SCHOLAR_VAULT_DIR to your existing notes folder before installing.')
vault = Path(os.environ['SCHOLAR_VAULT_DIR']).expanduser()
if target.exists():
    raise SystemExit('Destination already exists; refusing to overwrite it.')
if not vault.is_dir():
    raise SystemExit('Expected Scholar inbox vault folder is missing.')
shutil.copytree(source, target, ignore=shutil.ignore_patterns(
    '.venv', '__pycache__', '.pytest_cache', '.secrets', 'data', 'logs', '.git'))
(target / 'config.toml').chmod(0o600)
(target / 'run.sh').chmod(0o755)
uv = shutil.which('uv')
if not uv:
    raise SystemExit('Install uv and make it available on PATH.')
subprocess.run([uv, '--cache-dir', '/private/tmp/litterature-uv-cache', 'venv',
                '--python', '/opt/homebrew/bin/python3', str(target / '.venv')], check=True)
subprocess.run([uv, '--cache-dir', '/private/tmp/litterature-uv-cache', 'pip', 'install',
                '--offline', '--python', str(target / '.venv/bin/python'),
                '-r', str(target / 'requirements.lock')], check=True)
subprocess.run(['git', 'init', '-b', 'main', str(target)], check=True, capture_output=True)
setup = vault / 'Assistant setup.md'
if not setup.exists():
    shutil.copyfile(target / 'VAULT_SETUP.md', setup)
print('Installed project:', target)
print('Created Markdown setup note:', setup)
print('Account username configured; password/session still needs your input.')
