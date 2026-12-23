"""Model classes paired by their type number, which Bitwig keeps when it re-obfuscates.

Bitwig's document model gives every type a number. Through 6.1.10 a type has a descriptor class that passes its plain
name and number to its superclass and names the model class. From 6.2 a factory switches over the numbers and asks the
generated base class for the model class. Both forms are recognised by their instructions, not by obfuscated names, and
both give (generated base class, model class) per number.
"""

import re
import struct
from collections import defaultdict

from .bytecode import tokens
from .classfile import LOOKUPSWITCH, TABLESWITCH, ClassFile, Member, code_body, instructions

Jar = dict[str, ClassFile]
Pair = tuple[str | None, str | None]
CLASS_GETTER = "()Ljava/lang/Class;"
CLASS_BY_NUMBER = "(I)Ljava/lang/Class;"
SYNTHETIC = 0x1000
ICONST_0, BIPUSH, SIPUSH, LDC_INT = 0x03, "10", "11", "12 N:"
NAMED_NUMBER = re.compile(r"b7 R10:\S+\.<init>:\(Ljava/lang/String;I\)V")
ASKS_BASE = re.compile(r"b8 R1[01]:(\S+)\.([^.:]+):\(\)Ljava/lang/Class;")
THROWS = "bb C:java/lang/IllegalStateException"


def body(c: ClassFile, m: Member) -> list[str]:
    def same(name: str) -> str:
        return name

    return tokens(m.code, c.cp, same, same, same) if m.code else []


def number(token: str) -> int | None:
    """The int a push instruction pushes, as `tokens` renders it."""
    if token.startswith(LDC_INT):
        return int.from_bytes(bytes.fromhex(token[len(LDC_INT) :]), "big", signed=True)
    if token[:2] in (BIPUSH, SIPUSH):
        return int.from_bytes(bytes.fromhex(token[2:]), "big", signed=True)
    return int(token, 16) - ICONST_0 if re.fullmatch("0[3-8]", token) else None


def returned_class(c: ClassFile, name: str | None = None) -> str | None:
    """The class a `Class` getter of `c` returns as a constant: the one named, else the only one."""
    found = set()
    for m in c.methods:
        if m.desc == CLASS_GETTER and name in (None, m.name):
            match body(c, m):
                case [constant, "b0"] if constant[2:5] == " C:":
                    found.add(constant[5:])
    return found.pop() if len(found) == 1 else None


def descriptor_number(c: ClassFile) -> int | None:
    """The number in `super("plain_name", number)`, the whole no-argument constructor of a type descriptor."""
    for m in c.methods:
        if m.name == "<init>" and m.desc == "()V":
            code = body(c, m)
            match code:
                case ["2a", name, pushed, call, "b1"] if name[3:5] == "S:" and NAMED_NUMBER.fullmatch(call):
                    return number(pushed)
    return None


def described(jar: Jar) -> list[tuple[int, Pair]]:
    """Types with a descriptor class. Their base class returns the descriptor's singleton, or throws when abstract."""
    numbers = {n: i for n, c in jar.items() if (i := descriptor_number(c)) is not None}
    bases: defaultdict[str, set[str]] = defaultdict(set)
    for n, c in jar.items():
        for m in c.methods:
            descriptor = m.desc[3:-1]
            if m.desc.startswith("()L") and descriptor in numbers and m.code and not m.access & SYNTHETIC:
                code = body(c, m)
                match code:
                    case [first, "b0"] if first.startswith(f"b2 R9:{descriptor}."):
                        bases[descriptor].add(n)
                    case [first, *_] if first == THROWS:
                        bases[descriptor].add(n)
    return [
        (i, (next(iter(bases[n])) if len(bases[n]) == 1 else None, returned_class(jar[n]))) for n, i in numbers.items()
    ]


def switched(c: ClassFile, m: Member) -> dict[int, str]:
    """The first instruction of every case of the method's first switch, by key."""
    code = code_body(m.code or b"")
    rows = list(instructions(code))
    text, index = body(c, m), {row[0]: k for k, row in enumerate(rows)}
    start, op = next(((row[0], row[2]) for row in rows if row[2] in (TABLESWITCH, LOOKUPSWITCH)), (0, None))
    if op is None:
        return {}
    at = (start + 4) & ~3
    if op == LOOKUPSWITCH:
        (count,) = struct.unpack_from(">i", code, at + 4)
        targets = dict(struct.unpack_from(">ii", code, at + 8 + 8 * k) for k in range(count))
    else:
        low, high = struct.unpack_from(">ii", code, at + 4)
        targets = {low + k: struct.unpack_from(">i", code, at + 12 + 4 * k)[0] for k in range(high - low + 1)}
    return {key: text[index[start + offset]] for key, offset in targets.items()}


def manufactured(jar: Jar) -> list[tuple[int, Pair]]:
    """Types a factory's `Class` by number method knows."""
    out: list[tuple[int, Pair]] = []
    for c in jar.values():
        for m in c.methods:
            if m.desc == CLASS_BY_NUMBER and m.code:
                for key, first in switched(c, m).items():
                    asked = ASKS_BASE.fullmatch(first)
                    if asked and asked[1] in jar:
                        out.append((key, (asked[1], returned_class(jar[asked[1]], asked[2]))))
    return out


def type_numbers(jar: Jar) -> dict[int, Pair]:
    """(generated base class, model class) of every number that one type has; numbers used twice are left out."""
    found: defaultdict[int, set[Pair]] = defaultdict(set)
    for key, pair in [*described(jar), *manufactured(jar)]:
        found[key].add(pair)
    return {key: next(iter(pairs)) for key, pairs in found.items() if len(pairs) == 1}


def pairs(old: Jar, new: Jar) -> dict[str, tuple[str, int]]:
    """old class -> (new class, type number) for the types both jars number. A class two numbers disagree on, or whose
    new class another one claims, is left out."""
    before, after = type_numbers(old), type_numbers(new)
    forward: defaultdict[str, dict[str, int]] = defaultdict(dict)
    backward: defaultdict[str, set[str]] = defaultdict(set)
    for key in sorted(before.keys() & after.keys()):
        for a, b in zip(before[key], after[key], strict=True):
            if a in old and b in new:
                forward[a].setdefault(b, key)
                backward[b].add(a)
    return {
        a: next(iter(targets.items()))
        for a, targets in forward.items()
        if len(targets) == 1 and len(backward[next(iter(targets))]) == 1
    }
