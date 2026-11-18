"""Revision publication must preserve originals and existing deliverables."""
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from workspace import prepare, publish, cleanup


class RevisionPublicationTest(unittest.TestCase):
    def test_alternate_revision_is_exclusive_and_beside_source(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'sample.png'
            Image.new('RGB', (12, 12), 'red').save(source)
            old = source.with_name('sampletransparent.png')
            old.write_bytes(b'previous deliverable, do not overwrite')
            with self.assertRaises(FileExistsError):
                prepare(source)
            info = prepare(source, candidate_only=True)
            run = Path(info['run'])
            self.assertTrue((run / 'scripts/fur_matte.py').is_file())
            candidate = run / 'candidate.png'
            Image.new('RGBA', (12, 12), (20, 40, 60, 100)).save(candidate)
            for name in ('../other.png', 'sample.png', 'bad.jpg'):
                with self.assertRaises((ValueError, FileExistsError)):
                    publish(source, run, candidate, True, name)
            with self.assertRaises(FileExistsError):
                publish(source, run, candidate, True)
            report = publish(source, run, candidate, True, 'sample_furtransparent.png')
            self.assertEqual(Path(report['output']).parent.resolve(), source.parent.resolve())
            self.assertEqual(old.read_bytes(), b'previous deliverable, do not overwrite')
            with self.assertRaises(FileExistsError):
                publish(source, run, candidate, True, 'sample_furtransparent.png')
            cleanup(source, run)


if __name__ == '__main__':
    unittest.main()
