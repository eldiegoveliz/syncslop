"""Desktop package boundaries and repeatable archives, using public fixture bytes."""
import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('desktop_builder', SOURCE / 'tools/build_desktop_release.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class DesktopPackageTests(unittest.TestCase):
    def test_allowlist_and_byte_reproducibility_with_unrelated_personal_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / 'source'
            source.mkdir()
            names = list(builder.PUBLIC_FILES) + ['desktop/syncslop.svg', 'docs/desktop.md',
                                                  'desktop/install-linux.sh', 'desktop/open-linux.sh']
            for name in names:
                target = source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SOURCE / name, target)
            first = builder.build(source, base / 'one', '0.4.6.1', platform='arch-linux')
            sentinel = b'PERSONAL_SECRET_MUST_NOT_SHIP_7fd2be'
            for name in ('peer_release_key.json', 'credentials.json', 'private.pem',
                         'personal.py', 'android/assets/config.json', 'state/config.json'):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(sentinel)
            second = builder.build(source, base / 'two', '0.4.6.1', platform='arch-linux')
            self.assertEqual(first, second)
            import io, tarfile
            with tarfile.open(fileobj=io.BytesIO((base / 'two' / second[0]['filename']).read_bytes())) as package:
                for item in package:
                    self.assertNotIn(sentinel, package.extractfile(item).read())

    def test_public_input_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            (source / 'LICENSE').symlink_to(SOURCE / 'LICENSE')
            with self.assertRaisesRegex(ValueError, 'symlink'):
                builder.base_entries(source)

    def test_artifact_label_cannot_escape_output_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, 'label'):
                builder.build(SOURCE, temporary, '../personal', platform='arch-linux')


if __name__ == '__main__':
    unittest.main()
