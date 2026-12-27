"""Protocol path validation for audio.excerpt and audio.ab outPath."""

import pytest
from pydantic import ValidationError

from bitwig_agent.protocol import validate_call

BAD_PATHS = (
    "../escape.wav",
    "relative/out.wav",
    "/tmp/../escape.wav",
    "//server/share/out.wav",
    "/tmp//out.wav",
    "/tmp/bad\x00.wav",
)


@pytest.mark.parametrize("out_path", BAD_PATHS)
def test_audio_excerpt_rejects_unvalidated_out_paths(out_path):
    with pytest.raises(ValidationError, match="absolute normalized path"):
        validate_call(
            "audio.excerpt",
            {"path": "/tmp/a.wav", "startSeconds": 0, "endSeconds": 1, "outPath": out_path},
        )


@pytest.mark.parametrize("out_path", BAD_PATHS)
def test_audio_ab_rejects_unvalidated_out_paths(out_path):
    with pytest.raises(ValidationError, match="absolute normalized path"):
        validate_call(
            "audio.ab",
            {
                "a": "/tmp/a.wav",
                "b": "/tmp/b.wav",
                "startSeconds": 0,
                "endSeconds": 8,
                "segmentSeconds": 4,
                "outPath": out_path,
            },
        )


@pytest.mark.parametrize("out_path", ["/tmp/out.wav", "/tmp/listen"])
def test_audio_listen_accepts_absolute_normalized_out_paths(out_path):
    excerpt, _ = validate_call(
        "audio.excerpt",
        {"path": "/tmp/a.wav", "startSeconds": 0, "endSeconds": 1, "outPath": out_path},
    )
    assert excerpt["outPath"] == out_path
    ab, _ = validate_call(
        "audio.ab",
        {
            "a": "/tmp/a.wav",
            "b": "/tmp/b.wav",
            "startSeconds": 0,
            "endSeconds": 8,
            "segmentSeconds": 4,
            "outPath": out_path,
        },
    )
    assert ab["outPath"] == out_path
