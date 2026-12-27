import pytest
from pydantic import ValidationError

from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.base import TRACK


def test_context_get_takes_no_parameters():
    params, _ = validate_call("context.get", {})
    assert params == {}
    assert TOOLS["context.get"].read_only
    with pytest.raises(ValidationError):
        validate_call("context.get", {"trackId": TRACK})


def test_project_save_is_a_write_tool_with_optional_collect():
    assert TOOLS["project.save"].read_only is False
    assert validate_call("project.save", {}) == ({}, 30000)
    assert validate_call("project.save", {"collect": {"external": True}}) == ({"collect": {"external": True}}, 30000)
    assert validate_call("project.save", {"collect": {"external": True}, "timeoutMs": 60000}) == (
        {"collect": {"external": True}},
        60000,
    )
    assert validate_call("project.save", {"collect": {"packaged": True, "external": False}})[0] == {
        "collect": {"packaged": True, "external": False}
    }
    bad_calls: list[dict[str, object]] = [
        {"force": True},
        {"collect": {}},
        {"collect": {"external": False}},
        {"collect": {"samples": True}},
    ]
    for bad in bad_calls:
        with pytest.raises(ValidationError):
            validate_call("project.save", bad)


def test_project_save_as_takes_a_final_bwproject_path_and_explicit_flags():

    path = "/home/me/Bitwig Studio/Projects/Song/Song.bwproject"
    assert TOOLS["project.saveAs"].read_only is False
    assert validate_call("project.saveAs", {"path": path}) == ({"path": path}, 30000)
    assert validate_call("project.saveAs", {"path": path, "overwrite": True, "allowAnyPath": False})[0] == {
        "path": path,
        "overwrite": True,
        "allowAnyPath": False,
    }
    assert TOOLS["project.saveAs"].max_timeout_ms == 60000
    for bad in (
        {},
        {"path": "Song/Song.bwproject"},
        {"path": "~/Song/Song.bwproject"},
        {"path": "/p/Song/Song.txt"},
        {"path": "/p/../Song/Song.bwproject"},
        {"path": "/Song.bwproject"},
        {"path": "/p/Song/ Song.bwproject"},
        {"path": "/p/Song/.bwproject"},
        {"path": "/p/t/Template.bwproject"},
        {"path": "/p/auto-backups/S/S.bwproject"},
        {"path": "/p/MySong/Auto-Backups/v2.bwproject"},
        {"path": "/p/MySong/AUTO-BACKUPS/S/S.bwproject"},
        {"path": "C:\\Users\\me\\MySong\\Auto-Backups\\v2.bwproject"},
        {"path": "/"},
        {"path": "C:\\"},
        {"path": path, "overwrite": "yes"},
        {"path": path, "overwrite": None},
        {"path": path, "force": True},
    ):
        with pytest.raises(ValidationError):
            validate_call("project.saveAs", bad)


def test_export_midi_takes_a_new_mid_path_and_never_overwrites():
    path = "/home/me/Music/Song.mid"
    assert TOOLS["export.midi"].read_only is False
    assert validate_call("export.midi", {"path": path}) == ({"path": path}, 5000)
    assert validate_call("export.midi", {"path": "/p/Song.MIDI"})[0] == {"path": "/p/Song.MIDI"}
    for bad in (
        {},
        {"path": "Song.mid"},
        {"path": "~/Song.mid"},
        {"path": "/p/Song.txt"},
        {"path": "/p/Song"},
        {"path": "/p/../Song.mid"},
        {"path": "/"},
        {"path": "C:\\"},
        {"path": path, "overwrite": True},
    ):
        with pytest.raises(ValidationError):
            validate_call("export.midi", bad)


def test_project_open_rejects_root_and_non_bwproject_paths():
    path = "/home/me/Bitwig Studio/Projects/Song/Song.bwproject"
    assert validate_call("project.open", {"path": path}) == ({"path": path}, 30000)
    for bad in ({}, {"path": "/"}, {"path": "C:\\"}, {"path": "/p/.bwproject"}, {"path": "/p/Song.wav"}):
        with pytest.raises(ValidationError):
            validate_call("project.open", bad)


def test_activate_engine_is_a_write_tool_without_arguments():
    assert TOOLS["project.activateEngine"].read_only is False
    assert validate_call("project.activateEngine", {})[0] == {}
    with pytest.raises(ValidationError):
        validate_call("project.activateEngine", {"force": True})


def test_project_key_set_takes_an_option_label_or_value():
    assert TOOLS["project.key.get"].read_only
    assert TOOLS["project.key.set"].inspect == "project.key.get"
    assert validate_call("project.key.get", {})[0] == {}
    assert validate_call("project.key.set", {"root": "D", "scale": 1453})[0] == {"root": "D", "scale": 1453}
    for bad in ({}, {"root": ""}, {"root": 2.0}, {"scale": True}, {"tonic": "D"}):
        with pytest.raises(ValidationError):
            validate_call("project.key.set", bad)
