"""Model classes paired by their type number, which Bitwig keeps when it re-obfuscates.

Bitwig's document model gives every type a number. Through 6.1.10 a type has a descriptor class that passes its plain
name and number to its superclass and names the model class. From 6.2 a factory switches over the numbers of one schema
and asks the generated base class for the model class; the plain names are in a table of that schema. Both forms are
recognised by their instructions, not by obfuscated names, and both give (generated base class, model class) per number.

Two schemas can use the same number, so the plain name tells the types of a shared number apart. It decides only there,
because a release can rename a type and keep its number.
"""

import re
from collections import Counter, defaultdict

from .bytecode import tokens
from .classfile import ClassFile, Member, code_body, first_switch

Jar = dict[str, ClassFile]
Pair = tuple[str | None, str | None]
Type = tuple[str | None, Pair]  # plain name, (generated base class, model class)
CLASS_GETTER = "()Ljava/lang/Class;"
CLASS_BY_NUMBER = "(I)Ljava/lang/Class;"
SYNTHETIC = 0x1000
ICONST_0, BIPUSH, SIPUSH = 0x03, "10", "11"
LDC_INT = re.compile(r"1[23] N:([0-9a-f]{8})")  # ldc and ldc_w
NAMED_NUMBER = re.compile(r"b7 R10:\S+\.<init>:\(Ljava/lang/String;I\)V")
ASKS_BASE = re.compile(r"b8 R1[01]:(\S+)\.([^.:]+):\(\)Ljava/lang/Class;")
TABLE_ROW = re.compile(r"^C\t([^\t]+)\t(\d+)\t", re.MULTILINE)  # a type in a schema's table: plain name, number
THROWS = "bb C:java/lang/IllegalStateException"


def body(c: ClassFile, m: Member) -> list[str]:
    def same(name: str) -> str:
        return name

    return tokens(m.code, c.cp, same, same, same) if m.code else []


def number(token: str) -> int | None:
    """The int a push instruction pushes, as `tokens` renders it."""
    if loaded := LDC_INT.fullmatch(token):
        return int.from_bytes(bytes.fromhex(loaded[1]), "big", signed=True)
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


def descriptor_type(c: ClassFile) -> tuple[int, str] | None:
    """Number and name in `super("plain_name", number)`, the whole no-argument constructor of a type descriptor."""
    for m in c.methods:
        if m.name == "<init>" and m.desc == "()V":
            code = body(c, m)
            match code:
                case ["2a", name, pushed, call, "b1"] if name[3:5] == "S:" and NAMED_NUMBER.fullmatch(call):
                    return None if (i := number(pushed)) is None else (i, name[5:])
    return None


def described(jar: Jar) -> list[tuple[int, Type]]:
    """Types with a descriptor class. Their base class returns the descriptor's singleton, or throws when abstract."""
    types = {n: t for n, c in jar.items() if (t := descriptor_type(c))}
    bases: defaultdict[str, set[str]] = defaultdict(set)
    for n, c in jar.items():
        for m in c.methods:
            descriptor = m.desc[3:-1]
            if m.desc.startswith("()L") and descriptor in types and m.code and not m.access & SYNTHETIC:
                code = body(c, m)
                match code:
                    case [first, "b0"] if first.startswith(f"b2 R9:{descriptor}."):
                        bases[descriptor].add(n)
                    case [first, *_] if first == THROWS:
                        bases[descriptor].add(n)
    return [
        (i, (name, (next(iter(bases[n])) if len(bases[n]) == 1 else None, returned_class(jar[n]))))
        for n, (i, name) in types.items()
    ]


def switched(c: ClassFile, m: Member) -> dict[int, str]:
    """The first instruction of every case of the method's first switch, by key."""
    cases, text = first_switch(code_body(m.code or b"")), body(c, m)
    return {key: text[at] for key, at in cases[1].items()} if cases else {}


def table_names(jar: Jar, factories: set[str]) -> dict[str, dict[int, str]]:
    """factory -> number -> plain name, from the only table read by the classes that use this factory and no other.
    A number with two names in that table has none."""
    tables = {n: set(rows) for n, c in jar.items() if (rows := TABLE_ROW.findall("\n".join(c.strings)))}
    found: defaultdict[str, set[str]] = defaultdict(set)
    for n, c in jar.items():
        used = {c.cp[entry[1]][1] for entry in c.cp if entry and entry[0] == "c"} - {n}
        made = used & factories
        if len(made) == 1:
            found[made.pop()] |= used & tables.keys()
    names = {}
    for factory, read in found.items():
        if len(read) == 1:
            types = tables[read.pop()]
            count = Counter(key for _, key in types)
            names[factory] = {int(key): name for name, key in types if count[key] == 1}
    return names


def manufactured(jar: Jar) -> list[tuple[int, Type]]:
    """Types a factory's `Class` by number method knows."""
    out: list[tuple[str, int, Pair]] = []
    for n, c in jar.items():
        for m in c.methods:
            if m.desc == CLASS_BY_NUMBER and m.code:
                for key, first in switched(c, m).items():
                    asked = ASKS_BASE.fullmatch(first)
                    if asked and asked[1] in jar:
                        out.append((n, key, (asked[1], returned_class(jar[asked[1]], asked[2]))))
    names = table_names(jar, {n for n, _, _ in out})
    return [(key, (names.get(n, {}).get(key), pair)) for n, key, pair in out]


def type_numbers(jar: Jar) -> dict[int, set[Type]]:
    """The types of every number."""
    found: defaultdict[int, set[Type]] = defaultdict(set)
    for key, numbered in [*described(jar), *manufactured(jar)]:
        found[key].add(numbered)
    return dict(found)


def claims(numbers: dict[int, set[Type]]) -> Counter[str]:
    """How many types of one jar name each class."""
    return Counter(c for types in numbers.values() for _, pair in types for c in pair if c is not None)


def same_types(before: set[Type], after: set[Type]) -> list[tuple[Pair, Pair]]:
    """The types of one number in both jars: the only one of each, else those whose plain name is unique in each."""
    if len(before) == len(after) == 1:
        return [(pair, other) for (_, pair), (_, other) in zip(before, after, strict=True)]
    old, new = (Counter(name for name, _ in types) for types in (before, after))
    return [
        (pair, other)
        for name, pair in before
        for other_name, other in after
        if name is not None and name == other_name and old[name] == new[name] == 1
    ]


def pairs(old: Jar, new: Jar) -> dict[str, tuple[str, int]]:
    """old class -> (new class, type number) for the types both jars number. A class that two types of its own jar
    name is left out."""
    before, after = type_numbers(old), type_numbers(new)
    old_claims, new_claims = claims(before), claims(after)
    return {
        a: (b, key)
        for key in sorted(before.keys() & after.keys())
        for pair, other in same_types(before[key], after[key])
        for a, b in zip(pair, other, strict=True)
        if a in old and b in new and old_claims[a] == new_claims[b] == 1
    }
