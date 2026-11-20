"""Revision publication must preserve originals and existing deliverables."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from workspace import prepare, publish, cleanup, digest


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

    def test_publish_trims_only_zero_alpha_without_changing_reviewed_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'sample.png'
            Image.new('RGB', (14, 12), 'black').save(source)
            run = Path(prepare(source)['run'])
            candidate = run / 'candidate.png'
            image = Image.new('RGBA', (14, 12), (250, 90, 40, 0))
            image.paste((20, 40, 60, 255), (4, 4, 9, 8))
            image.putpixel((2, 3), (123, 45, 67, 1))
            image.putpixel((10, 9), (76, 54, 32, 1))
            image.save(candidate)
            before = digest(candidate)
            result = publish(source, run, candidate, True)
            self.assertEqual(result['crop_box'], [2, 3, 11, 10])
            self.assertEqual(result['size'], [9, 7])
            self.assertTrue(result['trimmed'])
            self.assertEqual(digest(candidate), before)
            with Image.open(result['output']) as saved:
                difference = ImageChops.difference(saved, image.crop((2, 3, 11, 10)))
                self.assertTrue(all(v == (0, 0) for v in difference.getextrema()))
                self.assertEqual(saved.getpixel((0, 0))[3], 1)
            cleanup(source, run)
            self.assertFalse((source.parent / '.tmp').exists())

    def test_trim_can_produce_an_opaque_rectangle_and_empty_alpha_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'sample.png'
            Image.new('RGB', (10, 8), 'black').save(source)
            run = Path(prepare(source)['run'])
            candidate = run / 'candidate.png'
            Image.new('RGBA', (10, 8), (200, 100, 50, 0)).save(candidate)
            with self.assertRaisesRegex(ValueError, 'fully transparent'):
                publish(source, run, candidate, True)
            image = Image.new('RGBA', (10, 8))
            image.paste((20, 40, 60, 255), (2, 1, 8, 7))
            image.save(candidate)
            result = publish(source, run, candidate, True)
            self.assertEqual(result['size'], [6, 6])
            with Image.open(result['output']) as saved:
                self.assertEqual(saved.mode, 'RGBA')
                self.assertEqual(saved.getchannel('A').getextrema(), (255, 255))
            cleanup(source, run)

    def test_last_run_removes_tmp_but_peers_and_unknown_files_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'sample.png'
            Image.new('RGB', (10, 8), 'black').save(source)
            first = Path(prepare(source)['run'])
            second = Path(prepare(source)['run'])
            unknown = source.parent / '.tmp' / 'existing-user-file.txt'
            unknown.write_text('keep', encoding='utf-8')
            result = cleanup(source, first)
            self.assertFalse(result['tmp_removed'])
            self.assertTrue(second.is_dir())
            result = cleanup(source, second)
            self.assertEqual(result['remaining_unowned_or_active_entries'], [unknown.name])
            self.assertEqual(unknown.read_text(encoding='utf-8'), 'keep')
            # Remove only this test's fixture, then test the last-run case.
            unknown.unlink()
            third = Path(prepare(source)['run'])
            result = cleanup(source, third)
            self.assertTrue(result['tmp_empty'])
            self.assertTrue(result['tmp_removed'])
            self.assertFalse((source.parent / '.tmp').exists())

    def test_file_created_at_final_empty_check_is_not_deleted(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'sample.png'
            Image.new('RGB', (10, 8), 'black').save(source)
            run = Path(prepare(source)['run'])
            temp = run.parent
            original_rmdir = Path.rmdir
            def racing_rmdir(path):
                if path == temp:
                    (temp / 'new-active-work.txt').write_text('keep', encoding='utf-8')
                return original_rmdir(path)
            with patch.object(Path, 'rmdir', racing_rmdir):
                result = cleanup(source, run)
            self.assertFalse(result['tmp_removed'])
            self.assertEqual(result['remaining_unowned_or_active_entries'], ['new-active-work.txt'])


if __name__ == '__main__':
    unittest.main()
