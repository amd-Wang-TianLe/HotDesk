"""Temporary files of the unit tests: all of them in one directory, which goes when the test ends. Import it before anything that makes some."""
import atexit
import shutil
import tempfile

tempfile.tempdir = tempfile.mkdtemp(prefix="hotdesk-ut-")
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)
