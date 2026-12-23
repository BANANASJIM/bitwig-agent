"""Members by the number of the property or operation they serve, which Bitwig keeps when it re-obfuscates.

Generated dispatchers switch over the numbers of one type and pass every other number on to their superclass. Through
6.1.10 the type's descriptor class dispatches on an object it is given; from 6.2 the generated base class dispatches on
itself. A case calls one accessor or writes one field in both forms, so both number the same members.
"""

import re
from collections import defaultdict
from collections.abc import Iterator

from .bytecode import member_ref
from .classfile import (
    BRANCHES,
    ENDS,
    INVOKESPECIAL,
    INVOKEVIRTUAL,
    LOOKUPSWITCH,
    PUTFIELD,
    TABLESWITCH,
    ClassFile,
    Member,
    code_body,
    first_switch,
    instructions,
)
from .hierarchy import Hierarchy

Key = tuple[str, str, str]  # ('f' | 'm', name, descriptor)
Reference = tuple[str, str, str, str]  # ('f' | 'm', owner, name, descriptor)
CONSTRUCTOR = "<init>"
Numbers = dict[str, dict[Key, set[int]]]
TAKES_INT = re.compile(r"\((?:\[*L[^;]+;|\[+[ZBCSIJFD]|[ZBCSJFD])*I")


def case_references(c: ClassFile, rows: list[tuple[int, int, int, int | None]], at: int) -> list[tuple[int, Reference]]:
    """(opcode, reference) of every member the case starting at instruction `at` uses, up to where it jumps out or
    returns; none when it branches, since the instructions that follow are then only one of its paths."""
    out = []
    for _, _, op, index in rows[at:]:
        if index is not None and (ref := member_ref(c.cp, index)):
            out.append((op, ref))
        if op in ENDS:
            return out
        if op in (*BRANCHES, TABLESWITCH, LOOKUPSWITCH):
            break
    return []


def dispatched(c: ClassFile, m: Member) -> Iterator[tuple[int, list[tuple[int, Reference]]]]:
    """(number, member references) of every case, when the method is a dispatcher."""
    if m.code is None or (cases := first_switch(code := code_body(m.code))) is None:
        return
    default, targets = cases
    rows = list(instructions(code))
    match case_references(c, rows, default):
        case [(op, (_, owner, name, desc))] if op == INVOKESPECIAL and owner == c.super and name != CONSTRUCTOR:
            if TAKES_INT.match(desc):
                for number, at in targets.items():
                    if at != default:
                        yield number, case_references(c, rows, at)


def declarations(hierarchy: Hierarchy, ref: Reference) -> list[str]:
    """The classes whose declaration a reference reaches: a field's own, a method's and those that one overrides."""
    kind, owner, name, desc = ref
    if kind == "m":
        return hierarchy.overridden(owner, name, desc)
    declaring = hierarchy.declaring(owner, name, desc, field=True)
    return [declaring] if declaring else []


def numbers(hierarchy: Hierarchy) -> Numbers:
    """class -> member it declares -> the numbers that member serves."""
    out: defaultdict[str, defaultdict[Key, set[int]]] = defaultdict(lambda: defaultdict(set))
    for c in hierarchy.jar.values():
        for m in c.methods:
            for number, references in dispatched(c, m):
                used = [
                    (op, ref)
                    for op, ref in references
                    if op in (INVOKEVIRTUAL, INVOKESPECIAL, PUTFIELD) and ref[1] in hierarchy.jar
                ]
                match used:
                    case [(op, (kind, _, name, desc) as ref)] if op != INVOKESPECIAL:
                        for n in declarations(hierarchy, ref):
                            out[n][kind, name, desc].add(number)
    return {n: dict(found) for n, found in out.items()}
