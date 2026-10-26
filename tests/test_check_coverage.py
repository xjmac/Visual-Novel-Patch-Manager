import json

from scripts.check_coverage import FLOOR, REQUIRED, main


def _report(percents):
    files = {}
    for name, percent in percents.items():
        files[name] = {"summary": {"percent_covered": percent}}
    return {"files": files}


def test_coverage_gate_passes_at_ninety(tmp_path, capsys):
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(_report({name: FLOOR for name in REQUIRED})), encoding="utf-8")
    assert main(["check_coverage.py", str(path)]) == 0
    output = capsys.readouterr().out
    for name in REQUIRED:
        assert name in output


def test_coverage_gate_fails_under_ninety(tmp_path, capsys):
    percents = {name: FLOOR for name in REQUIRED}
    percents["vnpatchmanager/patch_execution.py"] = 89.9
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(_report(percents)), encoding="utf-8")
    assert main(["check_coverage.py", str(path)]) == 1
    assert "89.9%" in capsys.readouterr().out


def test_coverage_gate_fails_when_a_file_is_missing(tmp_path, capsys):
    percents = {name: FLOOR for name in REQUIRED}
    del percents["vnpatchmanager/ipc_service.py"]
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(_report(percents)), encoding="utf-8")
    assert main(["check_coverage.py", str(path)]) == 1
    assert "missing from coverage report" in capsys.readouterr().out
