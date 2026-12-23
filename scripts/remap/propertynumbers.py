"""Members by the number of the property or operation they serve, which Bitwig keeps when it re-obfuscates.

Generated dispatchers switch over the numbers of one type and pass every other number on to their superclass. Through
6.1.10 the type's descriptor class dispatches on an object it is given; from 6.2 the generated base class dispatches on
itself. A case calls one accessor or writes one field in both forms, so both number the same members.
"""

from collections import defaultdict
from collections.abc import Iterator

from .bytecode import member_ref
from .classfile import (
    ACC_PRIVATE,
    ACC_STATIC,
    ENDS,
    INVOKESPECIAL,
    INVOKEVIRTUAL,
    PUTFIELD,
    ClassFile,
    Member,
    code_body,
    first_switch,
    instructions,
)
from .hierarchy import Hierarchy

Key = tuple[str, str, str]  # ('f' | 'm', name, descriptor)
Reference = tuple[str, str, str, str]  # ('f' | 'm', owner, name, descriptor)
Numbers = dict[str, dict[Key, set[int]]]


def case_references(c: ClassFile, rows: list[tuple[int, int, int, int | None]], at: int) -> list[tuple[int, Reference]]:
    """(opcode, reference) of every member the case starting at instruction `at` uses, up to its first jump or return."""
    out = []
    for _, _, op, index in rows[at:]:
        if index is not None and (ref := member_ref(c.cp, index)):
            out.append((op, ref))
        if op in ENDS:
            break
    return out


def dispatched(c: ClassFile, m: Member) -> Iterator[tuple[int, list[tuple[int, Reference]]]]:
    """(number, member references) of every case, when the method is a dispatcher."""
    if m.code is None or (cases := first_switch(code := code_body(m.code))) is None:
        return
    default, targets = cases
    rows = list(instructions(code))
    match case_references(c, rows, default):
        case [(op, (_, owner, name, _))] if op == INVOKESPECIAL and owner == c.super and name != "<init>":
            for number, at in targets.items():
                if at != default:
                    yield number, case_references(c, rows, at)


def declarations(hierarchy: Hierarchy, ref: Reference) -> list[str]:
    """The classes whose declaration a reference reaches: a field's own class, a method's class and those it overrides."""
    kind, owner, name, desc = ref
    if kind == "f":
        declaring = hierarchy.declaring(owner, name, desc, field=True)
        return [declaring] if declaring else []
    return [
        n
        for n in hierarchy.chain(owner)
        if any(
            m.name == name and m.desc == desc and not m.access & (ACC_PRIVATE | ACC_STATIC)
            for m in hierarchy.jar[n].methods
        )
    ]


def numbers(hierarchy: Hierarchy) -> Numbers:
    """class -> member it declares -> the numbers that member serves."""
    out: defaultdict[str, defaultdict[Key, set[int]]] = defaultdict(lambda: defaultdict(set))
    for c in hierarchy.jar.values():
        for m in c.methods:
            for number, references in dispatched(c, m):
                used = [
                    ref
                    for op, ref in references
                    if op in (INVOKEVIRTUAL, INVOKESPECIAL, PUTFIELD) and ref[1] in hierarchy.jar
                ]
                if len(used) == 1:
                    kind, _, name, desc = used[0]
                    for n in declarations(hierarchy, used[0]):
                        out[n][kind, name, desc].add(number)
    return {n: dict(found) for n, found in out.items()}
