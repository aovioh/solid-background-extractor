"""Run observable skill checks through the shared, offline runtime."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from bootstrap import entrypoint
entrypoint('layered')

if __name__ == '__main__':
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent))
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
