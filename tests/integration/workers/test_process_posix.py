"""POSIX containment includes nested calls through the common CLI engine."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace

from chef.infrastructure import cli_containment, cli_process


CHILD = r'''import os,pathlib,subprocess,sys,time
root=pathlib.Path(sys.argv[1])
grand="import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
options={'stdin':subprocess.DEVNULL,'stdout':subprocess.DEVNULL,'stderr':subprocess.DEVNULL} if sys.argv[2]=='closed' else {}
subprocess.Popen([sys.executable,'-B','-c',grand,str(root/'grand.pid')],**options)
(root/'child.pid').write_text(str(os.getpid()))
time.sleep(30)
'''

PROVIDER = r'''import os,pathlib,sys,threading,time
sys.path.insert(0,sys.argv[1])
from chef.infrastructure import native_inventory
root=pathlib.Path(sys.argv[2])
(root/'provider.pid').write_text(str(os.getpid()))
def work():
    native_inventory.run([sys.executable,'-B','-c',sys.argv[3],str(root),sys.argv[5]],cwd=root,timeout=20)
if sys.argv[4]=='normal':
    threading.Thread(target=work,daemon=True).start()
    deadline=time.monotonic()+5
    while not (root/'grand.pid').exists() and time.monotonic()<deadline: time.sleep(.01)
else: work()
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path('/proc') / str(pid) / 'stat'
    return not stat.exists() or stat.read_text().rpartition(')')[2].split()[0] != 'Z'


@unittest.skipIf(os.name != 'posix', 'POSIX nested process-group containment')
class NestedProcessContainment(unittest.TestCase):
    @unittest.skipUnless(Path('/proc').is_dir(), 'Linux-only observation fixture for the Darwin branch')
    def test_darwin_identity_path_without_product_proc_access_reaps_normal_and_timeout(self):
        def information(pid):
            try:
                fields = (Path('/proc') / str(pid) / 'stat').read_text().rpartition(')')[2].split()
                return {'start': 'darwin:' + fields[19] + ':0', 'group': int(fields[2]),
                        'status': 5 if fields[0] == 'Z' else 2}
            except FileNotFoundError:
                return None

        def product_path(value):
            self.assertNotEqual(value, '/proc')
            return Path(value)

        with tempfile.TemporaryDirectory(prefix='chef-no-proc-') as temporary:
            with mock.patch.object(cli_containment, 'sys', SimpleNamespace(platform='darwin')):
                with mock.patch.object(cli_containment, '_darwin_process_info', side_effect=information):
                    with mock.patch.object(cli_process, 'sys', SimpleNamespace(platform='darwin')):
                        with mock.patch.object(cli_process, 'Path', side_effect=product_path):
                            with mock.patch.object(cli_process.os, 'waitid', create=True,
                                                   side_effect=AssertionError('Darwin does not require waitid')):
                                result = cli_process.run([sys.executable, '-B', '-c', 'print("done")'], '', cwd=temporary,
                                    env={**os.environ, 'TMPDIR': temporary}, timeout=5)
                                self.assertEqual(result.stdout.strip(), 'done')
                                with self.assertRaises(subprocess.TimeoutExpired):
                                    cli_process.run([sys.executable, '-B', '-c', 'import time; time.sleep(30)'], '', cwd=temporary,
                                        env={**os.environ, 'TMPDIR': temporary}, timeout=0.1)

    def test_missing_darwin_identity_fails_before_creating_a_child(self):
        with mock.patch.object(cli_containment, 'sys', SimpleNamespace(platform='darwin')):
            with mock.patch.object(cli_containment, '_darwin_process_info', return_value=None), mock.patch.object(
                    cli_containment, '_darwin_kinfo_for_pid', return_value=None):
                with mock.patch.object(cli_process.subprocess, 'Popen') as spawn:
                    with self.assertRaises(cli_containment.ContainmentError):
                        cli_process.run([sys.executable, '-B', '-c', 'pass'], '', cwd='.', env=dict(os.environ), timeout=1)
                    spawn.assert_not_called()

    def check_nested(self, mode, streams, depth=1):
        with tempfile.TemporaryDirectory(prefix='chef-nested-') as temporary:
            root = Path(temporary)
            for name in ('home', 'tmp', 'workers'):
                (root / name).mkdir()
            env = {**os.environ, 'HOME': str(root/'home'), 'TMPDIR': str(root/'tmp'),
                   'CHEF_WORKERS_HOME': str(root/'workers'), 'PYTHONDONTWRITEBYTECODE': '1'}
            source = str(Path(cli_process.__file__).resolve().parents[2])
            child = CHILD
            if depth == 2:
                child = ("import os,pathlib,sys\nsys.path.insert(0," + repr(source) + ")\n"
                         "from chef.infrastructure import native_inventory\n"
                         "pathlib.Path(sys.argv[1],'middle.pid').write_text(str(os.getpid()))\n"
                         "native_inventory.run([sys.executable,'-B','-c'," + repr(CHILD) +
                         ",sys.argv[1],sys.argv[2]],cwd=sys.argv[1],timeout=20)\n")
            argv = [sys.executable, '-B', '-c', PROVIDER, source, str(root), child, mode, streams]
            try:
                if mode == 'timeout':
                    with self.assertRaises(subprocess.TimeoutExpired):
                        cli_process.run(argv, '', cwd=root, env=env, timeout=10)
                else:
                    self.assertEqual(cli_process.run(argv, '', cwd=root, env=env, timeout=10).returncode, 0)
                pids = {path.stem: int(path.read_text()) for path in root.glob('*.pid')}
                self.assertEqual(set(pids), {'provider', 'child', 'grand'} | ({'middle'} if depth == 2 else set()))
                self.assertEqual({name: pid for name, pid in pids.items() if alive(pid)}, {})
            finally:
                # Only fixtures created by this test are considered for cleanup.
                for marker in root.glob('*.pid'):
                    try:
                        os.killpg(os.getpgid(int(marker.read_text())), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_nested_timeout_and_grandchild_with_inherited_pipes(self):
        self.check_nested('timeout', 'inherited')

    def test_nested_timeout_and_grandchild_with_closed_stdio(self):
        self.check_nested('timeout', 'closed')

    def test_parent_normal_exit_still_reaps_nested_grandchild(self):
        self.check_nested('normal', 'inherited')

    def test_parent_normal_exit_with_closed_nested_stdio(self):
        self.check_nested('normal', 'closed')

    def test_recursive_common_engine_groups_are_all_reaped(self):
        self.check_nested('timeout', 'closed', depth=2)

    def test_inner_return_reaps_its_grandchild_before_outer_finishes(self):
        with tempfile.TemporaryDirectory(prefix='chef-inner-') as temporary:
            root = Path(temporary)
            source = str(Path(cli_process.__file__).resolve().parents[2])
            child = CHILD.replace('time.sleep(30)\n', "deadline=time.monotonic()+3\nwhile not (root/'grand.pid').exists() and time.monotonic()<deadline: time.sleep(.01)\n")
            provider = ("import json,os,pathlib,sys,time\nsys.path.insert(0,sys.argv[1])\n"
                        "from chef.infrastructure import native_inventory\nroot=pathlib.Path(sys.argv[2])\n"
                        "native_inventory.run([sys.executable,'-B','-c',sys.argv[3],str(root),'closed'],cwd=root,timeout=10)\n"
                        "pid=int((root/'grand.pid').read_text())\n"
                        "stat=pathlib.Path('/proc')/str(pid)/'stat'\n"
                        "live=stat.exists() and stat.read_text().rpartition(')')[2].split()[0]!='Z'\n"
                        "(root/'inner.json').write_text(json.dumps({'alive':live}))\n"
                        "print('inner-complete',flush=True)\ntime.sleep(30)\n")
            cli_process.run([sys.executable, '-B', '-c', provider, source, str(root), child], '', cwd=root,
                            env={**os.environ, 'HOME': str(root), 'TMPDIR': str(root), 'PYTHONDONTWRITEBYTECODE': '1'},
                            timeout=15, complete=lambda value: b'inner-complete' in value)
            self.assertEqual(json.loads((root/'inner.json').read_text()), {'alive': False})

    def test_interrupted_spawn_intent_is_uncertain_even_when_parent_exits_normally(self):
        with tempfile.TemporaryDirectory(prefix='chef-pending-') as temporary:
            root = Path(temporary)
            source = str(Path(cli_process.__file__).resolve().parents[2])
            provider = r'''import os,pathlib,sys,threading,time
sys.path.insert(0,sys.argv[1])
from chef.infrastructure import cli_process
root=pathlib.Path(sys.argv[2])
original=cli_process.subprocess.Popen
def pending(*args,**kwargs):
    child=original(*args,**kwargs)
    (root/'spawned.pid').write_text(str(child.pid))
    time.sleep(30)
    return child
cli_process.subprocess.Popen=pending
def work():
    cli_process.run([sys.executable,'-B','-c','import time; time.sleep(30)'],'',cwd=root,env=dict(os.environ),timeout=20)
threading.Thread(target=work,daemon=True).start()
deadline=time.monotonic()+5
while not (root/'spawned.pid').exists() and time.monotonic()<deadline: time.sleep(.01)
'''
            try:
                with self.assertRaises(cli_process.CleanupUncertain) as caught:
                    cli_process.run([sys.executable, '-B', '-c', provider, source, str(root)], '', cwd=root,
                                    env={**os.environ, 'HOME': str(root), 'TMPDIR': str(root),
                                         'PYTHONDONTWRITEBYTECODE': '1'}, timeout=10)
                self.assertTrue((root/'spawned.pid').is_file())
                self.assertFalse(cli_process.cleanup_confirmed(caught.exception.details))
                self.assertIn('container', caught.exception.details)
            finally:
                marker = root/'spawned.pid'
                if marker.exists():
                    try:
                        os.killpg(os.getpgid(int(marker.read_text())), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_closing_subtree_rejects_new_spawn_and_reused_pid_is_never_signalled(self):
        with tempfile.TemporaryDirectory(prefix='chef-closing-') as temporary:
            with cli_containment.spawning({'TMPDIR': temporary}) as (invocation, environment, commit, abort):
                commit(99999999)
            invocation.begin_close()
            try:
                with mock.patch.dict(os.environ, {cli_containment.CONTEXT_ENV: environment[cli_containment.CONTEXT_ENV]}):
                    with self.assertRaises(cli_containment.ContainmentError):
                        with cli_containment.spawning({'TMPDIR': temporary}):
                            self.fail('closed subtree accepted spawn')
                record = {'state': 'running', 'pid': 99999999, 'pgid': 99999999, 'rootStart': 'original'}
                with mock.patch.object(cli_containment, 'process_start', return_value='reused'):
                    with mock.patch.object(cli_containment.os, 'killpg') as kill:
                        with self.assertRaises(cli_containment.ContainmentError):
                            cli_containment.signal_groups([record])
                        kill.assert_not_called()
                        self.assertFalse(cli_containment.confirmed_records([record], lambda details: True))
            finally:
                invocation.discard()


if __name__ == '__main__':
    unittest.main()
