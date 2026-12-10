"""Run the production release helper against temporary image and service state."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


SHA = "b" * 40
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
TAG = "soundtrack:" + SHA
SCRIPT = Path(__file__).with_name("update.sh")


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "incoming").mkdir()
        self.prod = self.root / "production"
        self.prod.write_text(OLD)
        self.running = self.root / "running"
        self.running.write_text(OLD)
        self.archive = self.root / "incoming" / (SHA + ".tar.gz")
        self.data = self.root / "player.sqlite3"
        self.data.write_bytes(b"existing user data")
        self.upload()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.shim("flock", "#!/bin/sh\nexit 0\n")
        self.shim("sleep", "#!/bin/sh\nexit 0\n")
        self.shim("curl", """#!/bin/sh
if [ -e bad-health ] && [ "$(cat running)" = "$NEW" ]; then echo '{}'; else
  echo '[{"id":"Source","label":"Source","short":"src","default":true}]'
fi
""")
        self.shim("systemctl", """#!/bin/sh
[ "$2" = soundtrack ] || exit 42
case "$1" in
  restart) cp production running ;;
  stop) rm -f running ;;
  *) exit 43 ;;
esac
""")
        self.shim("docker", "#!" + sys.executable + """
import json, os, sys, tarfile
from pathlib import Path
args = sys.argv[1:]
assert args[:2] == ['--host','unix:///var/run/docker.sock']
cmd = args[2:]
prod, running = Path('production'), Path('running')
if cmd[:2] == ['image', 'load']:
    with tarfile.open(cmd[-1]) as t:
        names = t.getnames()
        assert 'index.json' not in names and 'repositories' not in names
        manifest = json.load(t.extractfile('manifest.json'))
        assert len(manifest) == 1 and manifest[0]['RepoTags'] == [os.environ['TAG']]
        assert set(names) == {'manifest.json', manifest[0]['Config'], *manifest[0]['Layers']}
    Path('loaded').touch()
elif cmd[:2] == ['image', 'inspect']:
    assert cmd[-1] == os.environ['TAG']
    print(os.environ['NEW'])
elif cmd[:2] == ['image','ls']:
    pointer = prod if cmd[-1] == 'soundtrack:production' else Path('image.' + cmd[-1].split(':')[1])
    if pointer.exists(): print(pointer.read_text())
elif cmd[:2] == ['image','tag']:
    assert cmd[3] == 'soundtrack:production'
    prod.write_text(cmd[2])
elif cmd[:2] == ['image','rm']:
    if cmd[2:] == ['soundtrack:production']: prod.unlink()
    else:
        assert cmd[2] == '--no-prune' and cmd[3].startswith('soundtrack:')
        Path('image.' + cmd[3].split(':')[1]).unlink()
elif cmd[:2] == ['container','inspect']:
    assert cmd[-1] == 'soundtrack'
    print('true', running.read_text())
else: raise AssertionError(cmd)
""")
        self.script = self.root / "test.sh"
        source = SCRIPT.read_text()
        replacements = {"base=/var/lib/soundtrack-deploy": 'base="' + str(self.root) + '"',
                        "PATH=/usr/sbin:": "PATH=" + str(self.bin) + ":/usr/sbin:",
                        "/usr/bin/docker": str(self.bin / "docker"), "/usr/bin/systemctl": str(self.bin / "systemctl"),
                        "python=/usr/bin/python3": 'python="' + sys.executable + '"',
                        "attempt<20": "attempt<2"}
        for old, new in replacements.items():
            self.assertIn(old, source)
            source = source.replace(old, new)
        self.script.write_text(source)

    def shim(self, name, text):
        p = self.bin / name
        p.write_text(text)
        p.chmod(0o755)

    def upload(self, tags=None):
        config, layer = "blobs/sha256/" + "0"*64, "blobs/sha256/" + "1"*64
        manifest = [{"RepoTags": tags or [TAG], "Config": config, "Layers": [layer]}]
        with tarfile.open(self.archive, "w:gz") as t:
            for name, data in [(config,b"{}"), (layer,b"layer"), ("manifest.json",json.dumps(manifest).encode()),
                               ("repositories",b"{}"), ("index.json",b"{}")]:
                item = tarfile.TarInfo(name)
                item.size = len(data)
                t.addfile(item, io.BytesIO(data))

    def deploy(self, success, digest=None):
        if digest is None:
            digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        result = subprocess.run(["/bin/bash", str(self.script), SHA, digest],
                                env=dict(os.environ, TAG=TAG, NEW=NEW), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stdout.decode())
        self.assertEqual(self.data.read_bytes(), b"existing user data")
        self.assertFalse((self.root / "pending").exists())
        return result.stdout

    def test_release_and_repeat(self):
        self.deploy(True)
        self.assertEqual(self.running.read_text(), NEW)
        self.assertFalse(self.archive.exists())
        self.upload()
        self.assertIn(b"Already serving", self.deploy(True))

    def test_only_two_managed_releases_retained(self):
        prior, older = 'c' * 40, 'd' * 40
        (self.root / 'releases').write_text(prior + ' ' + OLD + '\n' + older + ' ' + OLD + '\n')
        (self.root / ('image.' + prior)).write_text(OLD)
        (self.root / ('image.' + older)).write_text(OLD)
        self.deploy(True)
        self.assertTrue((self.root / ('image.' + prior)).exists())
        self.assertFalse((self.root / ('image.' + older)).exists())
        self.assertEqual((self.root / 'releases').read_text().splitlines(), [SHA + ' ' + NEW, prior + ' ' + OLD])

    def test_hash_mismatch_before_docker(self):
        self.deploy(False, "c"*64)
        self.assertFalse((self.root / "loaded").exists())
        self.assertEqual(self.prod.read_text(), OLD)

    def test_extra_tag_before_docker(self):
        self.upload([TAG, "other:production"])
        self.deploy(False)
        self.assertFalse((self.root / "loaded").exists())

    def test_health_failure_restores_old_container(self):
        (self.root / "bad-health").touch()
        self.deploy(False)
        self.assertEqual(self.prod.read_text(), OLD)
        self.assertEqual(self.running.read_text(), OLD)

    def test_first_release_failure(self):
        self.prod.unlink()
        self.running.unlink()
        (self.root / "bad-health").touch()
        self.deploy(False)
        self.assertFalse(self.prod.exists())
        self.assertFalse(self.running.exists())

    def test_retry_interrupted_switch(self):
        (self.root / "pending").write_text(OLD)
        self.prod.write_text(NEW)
        self.assertIn(b"Previous soundtrack release restored", self.deploy(True))
        self.assertEqual(self.running.read_text(), NEW)


if __name__ == "__main__":
    unittest.main()
