"""Supertypes of the numbered types, paired by which numbered types are below them.

A shared superclass or interface has no type number of its own. The set of numbered types below it identifies it as long
as the hierarchy stays, whatever happened to its members. Superclasses with the same set form a chain and pair by their
position in it, and so do interfaces.
"""

from collections import defaultdict

from .classfile import ACC_INTERFACE, ClassFile

Jar = dict[str, ClassFile]
Above = dict[str, frozenset[str]]
Alike = tuple[list[str], list[str]]  # superclasses, interfaces


def supertypes(jar: Jar) -> Above:
    """Every class with all its superclasses and interfaces in the jar."""
    above: Above = {}

    def climb(name: str) -> frozenset[str]:
        if name not in above:
            above[name] = frozenset()  # ends a cycle in a malformed jar
            direct = {n for n in (jar[name].super, *jar[name].interfaces) if n in jar}
            above[name] = frozenset(direct).union(*map(climb, direct))
        return above[name]

    for name in jar:
        climb(name)
    return above


def alike(jar: Jar, above: Above, numbered: list[str]) -> dict[frozenset[int], Alike]:
    """Positions in `numbered` -> the supertypes of exactly these types."""
    below: defaultdict[str, set[int]] = defaultdict(set)
    for i, name in enumerate(numbered):
        for supertype in above[name]:
            below[supertype].add(i)
    found: defaultdict[frozenset[int], Alike] = defaultdict(lambda: ([], []))
    for name, types in below.items():
        found[frozenset(types)][bool(jar[name].access & ACC_INTERFACE)].append(name)
    return dict(found)


def chain(names: list[str], above: Above) -> list[str]:
    """The names from the top down, or none when they are not one line of inheritance."""
    height = {n: len(above[n].intersection(names)) for n in names}
    return sorted(names, key=height.__getitem__) if sorted(height.values()) == list(range(len(names))) else []


def pairs(old: Jar, new: Jar, numbered: dict[str, str], known: dict[str, str]) -> dict[str, tuple[str, int]]:
    """old class -> (new class, how many numbered classes are below it).

    A set of types counts only when both jars have equally many superclasses and equally many interfaces for it, and a
    chain only when it agrees with the `known` pairs."""
    above_old, above_new = supertypes(old), supertypes(new)
    after = alike(new, above_new, list(numbered.values()))
    known_new = {b: a for a, b in known.items()}
    found = {}
    for types, before in alike(old, above_old, list(numbered)).items():
        same = after.get(types, ([], []))
        if [*map(len, before)] != [*map(len, same)]:
            continue
        for olds, news in zip(before, same, strict=True):
            line = list(zip(chain(olds, above_old), chain(news, above_new), strict=False))
            if all(known.get(a, b) == b and known_new.get(b, a) == a for a, b in line):
                found.update({a: (b, len(types)) for a, b in line if a not in known})
    return found
