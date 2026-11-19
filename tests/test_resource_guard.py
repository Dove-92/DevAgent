"""Own-process termination and evidence/credential safeguards; no models or services."""
import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest
import psutil

from scripts import resource_guard


def test_low_start_memory_is_observed_without_blocking_process(tmp_path, monkeypatch):
    monkeypatch.setattr(resource_guard.psutil, "virtual_memory", lambda: SimpleNamespace(available=2**30))
    output = tmp_path / "guard.json"
    result=resource_guard.run_guarded([sys.executable,'-B','-s','-c',"print('started normally')"],output)
    assert result['status']=='passed' and result['returncode']==0
    assert result['available_before_mib']==1024 and 'minimum_start_mib' not in result
    assert 'started normally' in output.with_suffix('.log').read_text()


def test_low_runtime_ram_is_recorded_without_killing_the_child(tmp_path, monkeypatch):
    readings = iter([4 * 2**30, 512 * 2**20])
    monkeypatch.setattr(resource_guard.psutil, "virtual_memory", lambda: SimpleNamespace(available=next(readings, 512 * 2**20)))
    output=tmp_path/'guard.json'
    result = resource_guard.run_guarded([sys.executable, "-B", "-s", "-c", "import time; time.sleep(.2); print('completed normally')"], output)
    assert result["status"] == "passed" and result["returncode"] == 0
    assert result['minimum_available_mib']==512 and result['peak_child_rss_mib']>0
    assert result['runtime_ram_policy']=='observe_only' and 'reserve_mib' not in result
    assert json.loads(output.read_text())==result
    assert 'completed normally' in output.with_suffix('.log').read_text()
    assert not psutil.pid_exists(result['child_pid'])


@pytest.mark.parametrize('program,message,exit_code', [
    ("raise MemoryError('controlled OOM evidence')",'MemoryError',1),
    ("import sys; print('explicit exit'); sys.exit(23)",'explicit exit',23)])
def test_real_failure_exit_and_oom_log_are_preserved(tmp_path,monkeypatch,program,message,exit_code):
    # MemoryError is deliberately raised; never allocate enough memory to cause a real OOM.
    monkeypatch.setattr(resource_guard.psutil,'virtual_memory',lambda:SimpleNamespace(available=4*2**30))
    output=tmp_path/'guard.json'
    result=resource_guard.run_guarded([sys.executable,'-B','-s','-c',program],output)
    assert result['status']=='failed' and result['returncode']==exit_code
    assert message in output.with_suffix('.log').read_text()
    assert not psutil.pid_exists(result['child_pid'])


def test_timeout_still_kills_and_reaps_only_the_owned_child(tmp_path,monkeypatch):
    monkeypatch.setattr(resource_guard.psutil,'virtual_memory',lambda:SimpleNamespace(available=4*2**30))
    result=resource_guard.run_guarded([sys.executable,'-B','-s','-c','import time;time.sleep(5)'],
        tmp_path/'guard.json',timeout=.2)
    assert result['status']=='stopped_timeout' and result['returncode']!=0
    assert not psutil.pid_exists(result['child_pid'])


def test_cancellation_still_stops_only_the_owned_child(tmp_path,monkeypatch):
    monkeypatch.setattr(resource_guard.psutil,'virtual_memory',lambda:SimpleNamespace(available=4*2**30))
    cancel=threading.Event();timer=threading.Timer(.3,cancel.set);timer.start()
    try:
        result=resource_guard.run_guarded([sys.executable,'-B','-s','-c','import time;time.sleep(5)'],
            tmp_path/'guard.json',cancel=cancel)
    finally:timer.cancel()
    assert result['status']=='cancelled' and result['returncode']!=0
    assert not psutil.pid_exists(result['child_pid'])


def test_existing_evidence_is_not_overwritten(tmp_path):
    output = tmp_path / "guard.json"
    output.write_text("keep")
    with pytest.raises(ValueError, match="Evidence exists"):
        resource_guard.run_guarded([], output)
    assert output.read_text() == "keep"


def test_spawn_failure_is_recorded_and_original_exception_propagates(tmp_path):
    output=tmp_path/'guard.json'
    with pytest.raises(FileNotFoundError):
        resource_guard.run_guarded([str(tmp_path/'missing-executable')],output)
    record=json.loads(output.read_text())
    assert record['status']=='failed' and record['error_type']=='FileNotFoundError'


def test_acceptance_command_clears_owner_secret_and_stops_after_first_failure(tmp_path, monkeypatch, capsys):
    from scripts import validate_bug_locator as cli
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["validate_bug_locator", "--prefix", "offline_test"])
    monkeypatch.delenv("DEVAGENT_TEST_OWNER_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "getpass", lambda prompt: "not-real-owner-password")
    calls = []
    def failed(*a, **kw):
        assert os.environ["DEVAGENT_TEST_OWNER_PASSWORD"] == "not-real-owner-password"
        calls.append(1)
        return {"status": "failed"}
    monkeypatch.setattr(cli, "run_guarded", failed)
    assert cli.main() == 1 and calls == [1]
    assert "DEVAGENT_TEST_OWNER_PASSWORD" not in os.environ
    assert "not-real-owner-password" not in capsys.readouterr().out
