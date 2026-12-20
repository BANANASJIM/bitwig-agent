import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def report(tmp_path):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    (tmp_path / "scripts").mkdir()
    for name in ("coverage-gate.py", "tooling.py"):
        shutil.copy(scripts / name, tmp_path / "scripts" / name)

    def run(*args):
        return subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, check=True)

    def commit():
        run(
            "git",
            "-c",
            "user.name=Example",
            "-c",
            "user.email=tests@example.org",
            "commit",
            "-qm",
            "test",
            "--allow-empty",
        )

    run("git", "init", "-q")
    commit()
    for source in ("src/bitwig_agent/sample.py", "extension/src/main/java/dev/Sample.java"):
        path = tmp_path / source
        path.parent.mkdir(parents=True)
        path.write_text("measured\n" * 5, encoding="utf-8")
    run("git", "add", "src", "extension")
    commit()
    output = tmp_path / "build/coverage"
    output.mkdir(parents=True)

    def check():
        return run(sys.executable, "scripts/coverage-gate.py", "--stage", "report", "--compare-branch", "HEAD^")

    return output, check


@pytest.mark.parametrize(("python", "java", "passes"), [(5, 4, True), (4, 5, True), (5, 3, False), (3, 5, False)])
def test_reports_cover_changed_python_and_java_lines_together(report, python, java, passes):
    output, check = report
    lines = "".join(f'<line number="{i}" hits="{int(i <= python)}"/>' for i in range(1, 6))
    (output / "python.xml").write_text(
        "<coverage><sources><source>src/bitwig_agent</source></sources>"
        f'<class filename="sample.py"><lines>{lines}</lines></class></coverage>',
        encoding="utf-8",
    )
    lines = "".join(f'<line nr="{i}" ci="{int(i <= java)}" mi="{int(i > java)}"/>' for i in range(1, 6))
    (output / "java.xml").write_text(
        f'<report name="test"><package name="dev"><sourcefile name="Sample.java">{lines}</sourcefile></package></report>',
        encoding="utf-8",
    )
    if passes:
        assert "90%" in check().stdout
    else:
        with pytest.raises(subprocess.CalledProcessError) as failed:
            check()
        assert "80%" in failed.value.stdout


@pytest.mark.parametrize("name", ["python.xml", "java.xml"])
@pytest.mark.parametrize("empty", [False, True])
def test_missing_and_empty_reports_fail_closed(report, name, empty):
    output, check = report
    other = "java.xml" if name == "python.xml" else "python.xml"
    (output / other).write_text("<coverage/>", encoding="utf-8")
    if empty:
        (output / name).touch()
    with pytest.raises(subprocess.CalledProcessError) as failed:
        check()
    assert "Missing or empty coverage report" in failed.value.stderr
    assert name in failed.value.stderr
