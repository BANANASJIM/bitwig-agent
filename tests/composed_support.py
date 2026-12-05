import asyncio
import copy
from typing import Any

from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import BridgeError, bridge_error, unknown_result
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.devices import DEVICE_REF, TRACK_REF
from bitwig_agent.protocol.launcher import ARRANGER_CLIP_REF, CLIP_REF, SLOT_REF
from bitwig_agent.protocol.modulators import DEVICE_REF as GRID_DEVICE

FILTER = {"kind": "file", "path": "/devices/Synthetic.bwdevice"}
NEW_DEVICE = {**DEVICE_REF, "index": 1, "name": "Filter+"}
LFO = {"kind": "modulator", "device": GRID_DEVICE, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}


def parameter(owner, pid, name):
    return {"ref": {"kind": "parameter", "owner": owner, "id": pid, "name": name}, "name": name, "value": {"value": 0}}


DEVICE_ROWS = [
    parameter(NEW_DEVICE, "CUTOFF", "Cutoff"),
    parameter(NEW_DEVICE, "RESONANCE", "Resonance"),
    parameter(NEW_DEVICE, "MIX_A", "Mix"),
    parameter(NEW_DEVICE, "MIX_B", "Mix"),
]
LFO_ROW: dict[str, Any] = {
    "ref": LFO,
    "name": "LFO",
    "parameters": [parameter(LFO, "RATE", "Rate"), {"name": "Unnamed", "value": {"value": 0}}],
    "outputs": [{"outputId": "out", "mappings": []}],
}
APPLIED_NATIVE = {"outcome": "applied", "verification": "native_readback"}


class ConfiguredHost:
    def __init__(self, **overrides):
        self.calls = []
        self.answers = {
            "devices.insert": {**APPLIED_NATIVE, "ref": NEW_DEVICE, "inserted": {"index": 1}},
            "status": {"grid": {"hostVersion": "6.1.10"}},
            "parameters.list": {"parameters": DEVICE_ROWS},
            "parameters.set": APPLIED_NATIVE,
            "modulators.insert": {**APPLIED_NATIVE, "ref": LFO, "modulator": LFO_ROW},
            "modulators.map": APPLIED_NATIVE,
            **overrides,
        }

    async def call(self, method, params, timeout_ms=5000):
        validate_call(method, {**params, "timeoutMs": timeout_ms}, host=True)
        self.calls.append((method, copy.deepcopy(params)))
        answer = self.answers[method]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return {**answer, "ref": params["target"]} if method == "parameters.set" else answer


def call_composed(host, method, args):
    envelope = asyncio.run(invoke(method, args, host))
    assert not isinstance(envelope, Error), envelope
    return envelope.result


DRUMS = {**DEVICE_REF, "name": "Drum Machine"}
PAD_CHAIN = {"kind": "chain", "device": DRUMS, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Snare"}
SAMPLER = {"kind": "device", "chain": PAD_CHAIN, "index": 0, "name": "Sampler"}
SNARE = {"kind": "file", "path": "/samples/Snare.wav"}


def chain_host(created, filled=None):
    return ConfiguredHost(
        **{
            "chains.insert": {**APPLIED_NATIVE, "ref": PAD_CHAIN, "pad": 38} if created is None else created,
            "devices.insert": filled or {**APPLIED_NATIVE, "ref": SAMPLER},
        }
    )


API = {"outcome": "applied", "verification": "api_readback"}
NATIVE = {"outcome": "applied", "verification": "native_readback"}
SLOT: dict[str, Any] = SLOT_REF
EMPTY = {**SLOT, "scene": {**SLOT["scene"], "index": 1}}
TEMPORARY = {**CLIP_REF, "slot": {"scene": EMPTY["scene"]}, "name": "beat"}
ARRANGER = {**ARRANGER_CLIP_REF, "start": 8, "name": "beat"}
TO = {"track": TRACK_REF, "start": 8}


def slots(*content, complete=True, offset=0):
    rows = [
        {"ref": {**SLOT, "scene": {**SLOT["scene"], "index": offset + i}}, "hasContent": full}
        for i, full in enumerate(content)
    ]
    listed = {"ref": TRACK_REF, "slots": rows, "complete": complete}
    return listed if complete else {**listed, "next": {"sceneOffset": offset + len(content)}}


def import_host(**overrides):
    defaults = {
        "arranger.list": {
            "clips": [{"start": 0, "length": 8, "name": "intro"}, {"start": 12, "length": 4, "name": "x"}]
        },
        "launcher.list": slots(True, False),
        "clips.import": {**API, "ref": TEMPORARY, "requestedFileVerified": False},
        "clips.copy": {**NATIVE, "ref": ARRANGER, "clip": {"start": 8, "length": 4, "name": "beat"}},
        "clips.delete": API,
    }
    return ConfiguredHost(**{**defaults, **overrides})


NATIVE = {"outcome": "applied", "verification": "native_readback"}
NEW_CLIP = {**CLIP_REF, "name": "Lead"}
UNKNOWN = unknown_result("not_observed", "No callback.", next="Inspect launcher.list, then ack.")


def note(start, end, pitch, velocity=100, channel=0):
    return [(start, "note_on", channel, pitch, velocity), (end, "note_off", channel, pitch, 0)]


LEAD = {"name": "Lead", "events": note(0, 240, 72) + note(480, 960, 74, 90)}
BASS = {"name": "Bass", "events": note(0, 1920, 36)}


def midi_host(**overrides):
    return ConfiguredHost(
        **{"clips.insert": {**NATIVE, "ref": NEW_CLIP}, "notes.set": NATIVE, "transport.set": NATIVE, **overrides}
    )


ANSWERS: dict[str, Any] = {
    "native": {"outcome": "applied", "verification": "native_readback"},
    "api": {"outcome": "applied", "verification": "api_readback"},
    "matched": {"outcome": "already_matched"},
    "sent": {"outcome": "sent"},
    "not_applied": {"outcome": "not_applied", "reason": "limit_reached"},
    "unknown": {"outcome": "unknown", "reason": "not_observed", "next": "Inspect with transport.get."},
    "error": BridgeError(bridge_error("unsafe_state", "Stop the transport first.").error),
}


class BatchHost:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def call(self, method, params, timeout_ms=5000):
        validate_call(method, {**params, "timeoutMs": timeout_ms}, host=True)
        turn = len(self.calls)
        self.calls.append(method)
        answer = ANSWERS[self.script[turn]]
        if isinstance(answer, Exception):
            raise answer
        return {**answer, "turn": turn}


WRITE = {"method": "transport.set", "params": {"playing": False}}
