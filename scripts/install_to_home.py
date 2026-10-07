"""One-time installer with fixed destinations; refuses to overwrite a project."""
from pathlib import Path
import shutil
import subprocess

source = Path(__file__).resolve().parents[1]
target = Path('/path/to/litterature_assistant')
vault = Path('/path/to/your/vault/Scholar inbox')
if target.exists():
    raise SystemExit('Destination already exists; refusing to overwrite it.')
if not vault.is_dir():
    raise SystemExit('Expected Scholar inbox vault folder is missing.')
shutil.copytree(source, target, ignore=shutil.ignore_patterns(
    '.venv', '__pycache__', '.pytest_cache', '.secrets', 'data', 'logs', '.git'))
(target / 'config.toml').chmod(0o600)
(target / 'run.sh').chmod(0o755)
uv = '/path/to/uv'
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
