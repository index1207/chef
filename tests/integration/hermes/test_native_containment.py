"""Real POSIX native shell cleanup includes registered nested CLI groups."""

import json
import os
from pathlib import Path
import shlex
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from chef.guards import mission
from chef.runtimes.hermes import native


CHILD = r'''import os,pathlib,subprocess,sys,time
root=pathlib.Path(sys.argv[1])
grand="import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
subprocess.Popen([sys.executable,'-B','-c',grand,str(root/'grand.pid')])
(root/'child.pid').write_text(str(os.getpid()))
time.sleep(30)
'''

LAUNCHER = r'''import os,pathlib,sys
sys.path.insert(0,sys.argv[1])
from chef.infrastructure import cli_process
cli_process.run([sys.executable,'-B','-c',sys.argv[3],sys.argv[2]],'',cwd=sys.argv[2],env=dict(os.environ),timeout=20)
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path('/proc') / str(pid) / 'stat'
    return not status.exists() or status.read_text().rpartition(')')[2].split()[0] != 'Z'


def nested_native_probe(*, cancel=False):
    """Return survivor counts, always cleaning only fixture-created groups."""
    with tempfile.TemporaryDirectory(prefix='chef-native-nested-') as temporary:
        root = Path(temporary)
        state = root/'state'
        (state/'sample').mkdir(parents=True)
        (state/'ACTIVE').write_text(json.dumps({'id': 'sample', 'session': 'example-owner', 'runtime': 'hermes'}))
        (state/'sample/mission.md').write_text('# Example task\n')
        job = native.NativeJob(str(root), str(state), mission.read_active(str(state)), None, None, 'dev-small', settings={})
        source = str(Path(native.__file__).resolve().parents[3])
        command = shlex.join([sys.executable, '-B', '-c', LAUNCHER, source, str(root), CHILD])
        environment = {**os.environ, 'HOME': str(root), 'TMPDIR': str(root), 'PYTHONDONTWRITEBYTECODE': '1'}
        pids = []
        try:
            with mock.patch.object(job, 'guard'):
                with mock.patch.object(native, 'child_env', return_value=environment):
                    errors = []

                    def work():
                        try:
                            job.shell({'command': command, 'timeout': 10 if cancel else 2}, 'example-task')
                        except ValueError as error:
                            errors.append(error)

                    if cancel:
                        thread = threading.Thread(target=work)
                        thread.start()
                        deadline = time.monotonic() + 5
                        while not (root/'grand.pid').is_file() and time.monotonic() < deadline:
                            time.sleep(.01)
                        job.revoke()
                        thread.join(timeout=10)
                        if thread.is_alive():
                            raise AssertionError('native shell did not drain after cancellation')
                    else:
                        work()
                    if not errors or not any(word in str(errors[0]) for word in ('timed out', 'no longer active')):
                        raise AssertionError('the fixture did not observe timeout or cancellation: ' + repr(errors))
            pids = [int((root/name).read_text()) for name in ('child.pid', 'grand.pid')]
            deadline = time.monotonic() + 2
            while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
                time.sleep(.01)
            return {'observed': len(pids), 'aliveAfterStop': sum(alive(pid) for pid in pids)}
        finally:
            for name in ('child.pid', 'grand.pid'):
                marker = root/name
                if marker.is_file():
                    pid = int(marker.read_text())
                    try:
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass


@unittest.skipIf(os.name != 'posix', 'native shell requires POSIX filesystem/process capabilities')
class NativeNestedContainment(unittest.TestCase):
    def test_native_shell_stops_nested_common_cli_and_ordinary_grandchild(self):
        self.assertEqual(nested_native_probe(), {'observed': 2, 'aliveAfterStop': 0})

    def test_native_cancellation_serializes_cleanup_with_the_shell_finally(self):
        self.assertEqual(nested_native_probe(cancel=True), {'observed': 2, 'aliveAfterStop': 0})


if __name__ == '__main__':
    unittest.main()
