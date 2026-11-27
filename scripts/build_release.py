"""Build local artifacts reproducibly and record exact inputs; never publish/commit."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
EPOCH = '1735689600'


def main():
    env = dict(os.environ, SOURCE_DATE_EPOCH=EPOCH)
    subprocess.run(['uv', 'build', '--wheel', '--sdist'], cwd=ROOT, env=env, check=True)
    inputs = {}
    for path in sorted(ROOT.rglob('*')):
        if (not path.is_file() or any(part in {'dist', 'build', '.git', '.venv', '__pycache__'} or part.endswith('.egg-info')
                                     for part in path.relative_to(ROOT).parts)):
            continue
        inputs[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {'version': '0.1.0', 'source_date_epoch': EPOCH, 'sources': inputs,
                'artifacts': {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                              for path in sorted((ROOT / 'dist').iterdir()) if path.suffix in {'.whl', '.gz'}}}
    output = ROOT / 'dist/source-manifest.json'
    output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    print(json.dumps({'manifest': str(output), 'artifacts': manifest['artifacts']}, sort_keys=True))


if __name__ == '__main__':
    main()
