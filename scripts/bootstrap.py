"""Stable CLI/import facade for the shared offline runtime resolver."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from runtime_manager import (activate_paths, bundle_check, dependencies, entrypoint,
                             main, probe, resolve_runtime, skill_root)
import json
import subprocess
import sys

if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({'ready': False, 'error': str(exc)}, ensure_ascii=True), file=sys.stderr)
        sys.exit(2)
