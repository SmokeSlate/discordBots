import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

class UpdateStagingTests(unittest.TestCase):
    def run_failed_download(self,mode):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);bot=root/'bot';bot.mkdir();fake=root/'bin';fake.mkdir()
            originals={name:'# original '+name+'\n' for name in ('main.py','storage.py','auto_update.py','chat_utils.py','support_chat.py')}
            for name,value in originals.items():(bot/name).write_text(value)
            script=(Path(__file__).resolve().parents[1]/'SmokeBot/update_bot.sh').read_text()
            script=re.sub(r'^BOT_DIR=.*$', 'BOT_DIR="'+str(bot)+'"',script,flags=re.M)
            if mode in ('restart', 'restore', 'interrupt', 'stuck'):
                # Model a tracked process without signalling any real PID.
                (bot / 'pid.txt').write_text('43210')
                process = """
running=1
candidate=0
kill() {
  if [[ "$1" == "-0" ]]; then
    [[ "$2" == 43210 && "$running" == 1 || "$2" == "${NEW_PID:-}" && "$candidate" == 1 ]]
  elif [[ "$1" == "${NEW_PID:-}" ]]; then
    echo stopped >> "$BOT_DIR/actions"
    if [[ "$TEST_MODE" != stuck ]]; then candidate=0; fi
  else
    [[ "$1" == 43210 ]] || return 1
    running=0
  fi
}
"""
                script = script.replace('set -Eeuo pipefail', 'set -Eeuo pipefail\n' + process, 1)
            if mode in ('interrupt', 'stuck'):
                clock = """
interrupted=0
sleep() {
  if [[ "$1" == 1 ]]; then
    wait "$NEW_PID" || true
    if [[ "$interrupted" == 0 ]]; then
      interrupted=1
      candidate=1
      return 1
    fi
  fi
}
"""
                script = script.replace('set -Eeuo pipefail', 'set -Eeuo pipefail\nTEST_MODE=' + mode + clock, 1)
            if mode in ('startup', 'restart', 'restore'):
                # Replace the fixture clock, not the updater's liveness/rollback logic.
                # A fixed wall-clock pause can expire before a fake launcher is
                # scheduled under load. Reap that known fake child first instead.
                clock = 'sleep() { if [[ "$1" == 1 ]]; then wait "$NEW_PID" || true; else command sleep "$@"; fi; }'
                script = script.replace('set -Eeuo pipefail', 'set -Eeuo pipefail\n' + clock, 1)
            target=root/'update.sh';target.write_text(script)
            curl=f'''#!{sys.executable}
import pathlib,sys
out=pathlib.Path(sys.argv[sys.argv.index('-o')+1])
if {mode!r}=='download' and out.name=='storage.py':sys.exit(22)
out.write_text('invalid python !!!' if {mode!r}=='syntax' else '# staged synthetic\\n')
'''
            (fake/'curl').write_text(curl)
            for name in ('pkill','nohup'):(fake/name).write_text('#!/bin/sh\necho attempted >> "'+str(root/'process-actions')+'"\nexit 0\n')
            if mode=='replace':
                (fake/'mv').write_text(f"#!{sys.executable}\nimport subprocess,sys\nif '/download/storage.py' in sys.argv[-2]:sys.exit(1)\nsys.exit(subprocess.run(['/bin/mv',*sys.argv[1:]]).returncode)\n")
            if mode == 'restore':
                (fake/'mv').write_text('#!/bin/sh\ncase "$2" in */backup/main.py) exit 1;; esac\nexec /bin/mv "$@"\n')
            for p in fake.iterdir():p.chmod(0o755)
            result=subprocess.run(['bash',str(target)],env={**os.environ,'PATH':str(fake)+os.pathsep+os.environ['PATH']},capture_output=True,text=True,timeout=30)
            self.assertNotEqual(result.returncode,0)
            if mode in ('interrupt', 'stuck'):
                self.assertEqual((bot / 'actions').read_text(), 'stopped\n')
            if mode in ('restore', 'stuck'):
                backups = list(bot.glob('.smokebot-update.*/backup/main.py'))
                self.assertEqual(len(backups), 1, result.stderr)
                self.assertEqual(backups[0].read_text(), originals['main.py'])
                self.assertIn(str(backups[0].parent), result.stderr)
                self.assertEqual((root/'process-actions').read_text().splitlines(), ['attempted'])
                self.assertEqual((bot/'pid.txt').exists(), mode == 'stuck')
                return
            for name,value in originals.items():self.assertEqual((bot/name).read_text(),value,result.stdout+'\n'+result.stderr)
            actions = root / 'process-actions'
            attempts = actions.read_text().splitlines() if actions.exists() else []
            self.assertEqual(len(attempts), {'startup': 1, 'restart': 2, 'interrupt': 2}.get(mode, 0))
            self.assertFalse((bot/'pid.txt').exists())
    def test_download_failure_preserves_files_and_process(self):self.run_failed_download('download')
    def test_syntax_failure_preserves_files_and_process(self):self.run_failed_download('syntax')

    def test_replacement_failure_restores_all_original_files(self):self.run_failed_download('replace')
    def test_startup_failure_restores_all_original_files(self):self.run_failed_download('startup')

    def test_failed_restart_of_old_process_clears_pid(self):
        self.run_failed_download('restart')

    def test_incomplete_restore_retains_backup_and_does_not_restart(self):
        self.run_failed_download('restore')

    def test_interruption_stops_candidate_before_restarting_old_bot(self):
        self.run_failed_download('interrupt')

    def test_stuck_candidate_prevents_rollback_and_second_launch(self):
        self.run_failed_download('stuck')
