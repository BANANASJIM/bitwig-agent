"""The host-symbol remapper on tiny synthetic jars written here; no Bitwig bytes, no JVM."""

import json
import re
import struct
import sys
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from remap import bytecode, classfile, classmap, inventory, propertynumbers, subtypes, table, typenumbers
from remap.__main__ import main, run, run_table
from remap.bytecode import tokens
from remap.hierarchy import Hierarchy
from remap.members import Members
from remap.symbols import Mapper
from tooling import sha256_of

OBJECT = "java/lang/Object"
RETURN, ALOAD_0, ILOAD_1, IRETURN, ICONST_1, ICONST_2, IADD = 0xB1, 0x2A, 0x1B, 0xAC, 0x04, 0x05, 0x60
OPCODES = {"getstatic": 0xB2, "getfield": 0xB4, "invokevirtual": 0xB6, "invokespecial": 0xB7, "invokestatic": 0xB8}
# tableswitch 0..1, lookupswitch {7}, wide iinc, wide iload, ifeq, goto_w: switches start at offset 0, so 3 pad bytes
SWITCHES = (
    bytes([0xAA, 0, 0, 0])
    + struct.pack(">iii", 24, 0, 1)
    + struct.pack(">ii", 24, 24)
    + bytes([0xAB, 0, 0, 0])
    + struct.pack(">iiii", 20, 1, 7, 20)
    + bytes([0xC4, 0x84, 0, 1, 0, 1, 0xC4, 0x15, 0, 1, 0x99, 0, 3, 0xC8, 0, 0, 0, 5])
)


class Pool:
    """Constant-pool writer; entries are interned so equal constants share one index."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.index: dict[tuple, int] = {}
        self.next = 1

    def add(self, key: tuple, payload: bytes, slots: int = 1) -> int:
        if key not in self.index:
            self.index[key], self.next = self.next, self.next + slots
            self.data += payload
        return self.index[key]

    def utf8(self, text: str) -> int:
        raw = text.encode()
        return self.add(("u", text), bytes([1]) + struct.pack(">H", len(raw)) + raw)

    def cls(self, name: str) -> int:
        return self.add(("c", name), bytes([7]) + struct.pack(">H", self.utf8(name)))

    def string(self, text: str) -> int:
        return self.add(("s", text), bytes([8]) + struct.pack(">H", self.utf8(text)))

    def ref(self, tag: int, owner: str, name: str, desc: str) -> int:
        nat = self.add(("nt", name, desc), bytes([12]) + struct.pack(">HH", self.utf8(name), self.utf8(desc)))
        return self.add(("r", tag, owner, name, desc), bytes([tag]) + struct.pack(">HH", self.cls(owner), nat))


@dataclass
class Spec:
    name: str
    methods: list[tuple] = field(default_factory=list)  # (access, name, desc, instructions or None)
    fields: list[tuple] = field(default_factory=list)  # (access, name, desc)
    interfaces: list[str] = field(default_factory=list)
    access: int = 0x21
    super: str = OBJECT


def assemble(code: list, pool: Pool, cls, member) -> bytes:
    out = bytearray()
    for ins in code:
        if isinstance(ins, int):
            out.append(ins)
        elif isinstance(ins, bytes):
            out += ins
        elif ins[0] == "ldc":
            out += bytes([0x12, pool.string(ins[1])])
        elif ins[0] == "ldc_class":
            target = rename_desc(ins[1], cls) if ins[1].startswith("[") else cls(ins[1])
            out += bytes([0x12, pool.cls(target)])
        elif ins[0] == "ldc2":
            out += bytes([0x14]) + struct.pack(">H", pool.add(("J", ins[1]), bytes([5]) + struct.pack(">q", ins[1]), 2))
        elif ins[0] == "invokeinterface":
            _, owner, name, desc = ins
            out += bytes([0xB9]) + struct.pack(">H", pool.ref(11, cls(owner), member(owner, name), desc)) + b"\x01\x00"
        else:
            op, owner, name, desc = ins
            tag = 9 if op in ("getfield", "getstatic") else 10
            target = rename_desc(owner, cls) if owner.startswith("[") else cls(owner)
            desc = desc if owner == OBJECT else rename_desc(desc, cls)
            out += bytes([OPCODES[op]]) + struct.pack(">H", pool.ref(tag, target, member(owner, name), desc))
    return bytes(out)


def rename_desc(desc: str, cls) -> str:
    return re.sub(r"L([^;]+);", lambda m: "L" + cls(m.group(1)) + ";", desc)


def class_bytes(spec: Spec, cls, member, extra_constants: bool = False) -> bytes:
    pool = Pool()
    this = pool.cls(cls(spec.name))
    sup = pool.cls(OBJECT if spec.super == OBJECT else cls(spec.super))
    interfaces = [pool.cls(cls(i)) for i in spec.interfaces]
    if extra_constants:  # tags the parser must step over
        pool.add(("f",), bytes([4]) + struct.pack(">f", 1.5))
        pool.add(("mt",), bytes([16]) + struct.pack(">H", pool.utf8("()V")))
        pool.add(("mh",), bytes([15, 6]) + struct.pack(">H", pool.ref(10, OBJECT, "hashCode", "()I")))
        pool.add(("dyn",), bytes([18]) + struct.pack(">HH", 0, pool.index[("nt", "hashCode", "()I")]))
        pool.add(("mod",), bytes([19]) + struct.pack(">H", pool.utf8("mod")))
    members = bytearray()
    for access, name, desc in spec.fields:
        members += struct.pack(
            ">HHHH", access, pool.utf8(member(spec.name, name)), pool.utf8(rename_desc(desc, cls)), 0
        )
    methods = bytearray()
    for access, name, desc, code in spec.methods:
        head = struct.pack(">HHH", access, pool.utf8(member(spec.name, name)), pool.utf8(rename_desc(desc, cls)))
        if code is None:
            methods += head + struct.pack(">H", 0)
            continue
        body = assemble(code, pool, cls, member)
        attribute = struct.pack(">HHI", 4, 4, len(body)) + body + struct.pack(">HH", 0, 0)
        methods += head + struct.pack(">HHI", 1, pool.utf8("Code"), len(attribute)) + attribute
    head = b"\xca\xfe\xba\xbe" + struct.pack(">HHH", 0, 55, pool.next) + pool.data
    head += struct.pack(">HHHH", spec.access, this, sup, len(interfaces)) + b"".join(
        struct.pack(">H", i) for i in interfaces
    )
    return bytes(head + struct.pack(">H", len(spec.fields)) + members + struct.pack(">H", len(spec.methods)) + methods)


def write_jar(path: Path, specs: list[Spec], cls=lambda n: n, member=lambda o, n: n) -> Path:
    with zipfile.ZipFile(path, "w") as jar:
        jar.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
        for spec in specs:
            jar.writestr(cls(spec.name) + ".class", class_bytes(spec, cls, member, spec.name == "com/acme/Host"))
    return path


HOST = "com/acme/Host"
CLASSES = {"b": "q", "c": "r", "d": "s", "f": "t", "g": "v", "h": "w", "i": "x"}
MEMBERS = {
    (HOST, "aB"): "xQ",
    (HOST, "eF"): "wR",
    (HOST, "hh"): "kk",
    (HOST, "ii"): "jj",
    ("b", "cD"): "zz",
    ("b", "gH"): "yy",
    ("c", "iJ"): "vv",
    ("d", "iJ"): "vv",
    ("d", "kL"): "uu",
    ("f", "xA"): "pp",
    ("f", "yB"): "oo",
    ("f", "zC"): "nn",
    **{("g", n): n[::-1] for n in ("aa", "ab", "ac", "ad", "ae", "ah", "ai")},
}


def specs(new: bool) -> list[Spec]:
    out = [
        Spec(
            HOST,
            fields=[(0x2, "eF", "Lb;"), (0x2, "hh", "Lh;")],
            methods=[
                (
                    0x1,
                    "aB",
                    "()V",
                    [ALOAD_0, ("getfield", HOST, "eF", "Lb;"), ("invokevirtual", "b", "cD", "()V"), RETURN],
                ),
                (0x1, "run", "()V", [("ldc", "host"), ("ldc2", 7), ("invokeinterface", "c", "iJ", "(I)I"), RETURN]),
                (0x1, "ii", "(Li;)V", [RETURN]),
                (0x9, "jump", "(I)V", [SWITCHES, RETURN]),
            ],
        ),
        Spec(
            "b",
            methods=[
                (0x1, "<init>", "()V", [ALOAD_0, ("invokespecial", OBJECT, "<init>", "()V"), RETURN]),
                (0x1, "cD", "()V", [("ldc", "hello"), RETURN]),
                (0x1, "gH", "()V", [("ldc", "world"), RETURN]),
            ],
        ),
        Spec("c", access=0x601, methods=[(0x401, "iJ", "(I)I", None)]),
        Spec(
            "d",
            interfaces=["c"],
            methods=[
                (0x1, "iJ", "(I)I", [ILOAD_1, IRETURN]),
                (0x1, "kL", "(I)I", [ILOAD_1, ICONST_2 if new else ICONST_1, IADD, IRETURN]),
                *((0x1, n, d, [RETURN]) for n, d in (("p1", "(J)V"), ("p2", "(F)V"), ("p3", "(D)V"))),
            ],
        ),
        Spec(
            "f",
            methods=[(0x1, "xA", "()V", [RETURN]), (0x1, "yB", "()V", [RETURN]), (0x1, "zC", "(I)V", [("ldc", "f")])],
        ),
        Spec(
            "g",
            methods=[
                (0x1, n, d, [("ldc", "g")] if n == "aa" else [RETURN])
                for n, d in (
                    ("aa", "(I)V"),
                    ("ad", "()V"),
                    ("ae", "()V"),
                    ("ab", "(J)V"),
                    ("ah", "(Z)V"),
                    ("ac", "(F)V"),
                    ("ai", "(Z)V"),
                )
            ],
        ),
        Spec("h"),
        Spec("i"),
    ]
    return [*out, Spec("u", methods=[(0x1, "zz", "()V", [("ldc", "new only")])])] if new else [*out, Spec("e")]


HARNESS = """LOG\tTYPE\tcom.acme.Host
LOG\tMETHOD\tcom.acme.Host\taB\tvoid\tfalse\t
LOG\tDECL\tcom.acme.Host\taB\tcom.acme.Host
LOG\tMETHOD\tb\tcD\tvoid\tfalse\t
LOG\tMETHOD\td\tiJ\tint\tfalse\tint
LOG\tMETHOD\td\tkL\tint\tfalse\tint
LOG\tDECL\td\tkL\tc
LOG\tCTOR\tb\t
LOG\tCONST\tcom.acme.Host\teF\tb
LOG\tMETHOD\tf\txA\tvoid\tfalse\t
LOG\tMETHOD\tgone\tzZ\tvoid\tfalse\t
LOG\tMETHOD\tb\tnope\tvoid\tfalse\t
LOG\tMETHOD\tcom.acme.Host\tii\tvoid\tfalse\ti
GATE\topen
"""
EXTRA = """# kind\towner\tname\treturn\tstatic\tparams\twhy
TYPE\te\t\t\t\t\tdeleted in the new jar
GETMETHODS\tc\t\t\t\t\tinterface scan
OVERRIDE\tc\tiJ\tint\tfalse\tint\tcompile-time override

DECLARED\tb\tgH\tvoid\tfalse\t\tgetDeclaredMethod
""" + "\n".join(
    f"METHOD\tg\t{n}\tvoid\tfalse\t{p}\torder"
    for n, p in (("ad", ""), ("ae", ""), ("ah", "boolean"), ("ai", "boolean"))
)


@pytest.fixture
def jars(tmp_path):
    write_jar(tmp_path / "old.jar", specs(False))
    write_jar(
        tmp_path / "new.jar",
        specs(True),
        lambda n: CLASSES.get(n, n),
        lambda owner, name: MEMBERS.get((owner, name), name),
    )
    (tmp_path / "run.txt").write_text(HARNESS, encoding="utf-8")
    (tmp_path / "extra.tsv").write_text(EXTRA, encoding="utf-8")
    return tmp_path


def test_maps_each_member_in_its_own_class(jars):
    result = run(jars / "old.jar", jars / "new.jar", jars / "run.txt", jars / "extra.tsv")
    s = result["symbols"]
    assert {k: (v["new"], v["status"]) for k, v in s.items() if v["kind"] == "class"} == {
        "com.acme.Host": ("com.acme.Host", "exact"),
        "b": ("q", "exact"),
        "c": ("r", "exact"),
        "d": ("s", "exact"),
        "f": ("t", "exact"),
        "i": ("x", "confident"),
        "g": ("v", "exact"),
        "e": (None, "unmapped"),
    }
    assert (s["com.acme.Host.aB()V"]["new"], s["com.acme.Host.aB()V"]["status"]) == ("com.acme.Host.xQ()V", "exact")
    assert s["com.acme.Host.aB()V"]["body"] == "renamed-only"
    assert s["b.cD()V"]["new"] == "q.zz()V"
    assert s["b.cD()V"]["evidence"].startswith("bytecode-ref votes=1")
    assert s["b.gH()V"]["new"] == "q.yy()V"
    assert s["b.<init>()V"]["body"] == "identical"
    assert s["com.acme.Host.eF:Lb;"]["new"] == "com.acme.Host.wR:Lq;"
    assert (s["d.iJ(I)I"]["new"], s["d.kL(I)I"]["body"]) == ("s.vv(I)I", "changed")
    assert (s["c.iJ(I)I"]["new"], s["c.iJ(I)I"]["kind"], s["c.iJ(I)I"]["body"]) == ("r.vv(I)I", "override", "no-body")
    assert s["g.ad()V"]["new"] == "v.da()V"
    assert s["g.ae()V"]["evidence"].startswith("declaration-order gap")
    assert s["g.ah(Z)V"]["new"] == "v.ha(Z)V"
    assert s["g.ai(Z)V"]["new"] == "v.ia(Z)V"
    assert s["f.xA()V"]["status"] == "uncertain"
    assert sorted(s["f.xA()V"]["candidates"]) == ["oo()V", "pp()V"]
    assert s["gone.zZ()V"]["evidence"] == "owner not in old jar"
    assert s["b.nope()V"]["evidence"] == "member not found in old jar"
    assert "DECL MISMATCH" in s["d.kL(I)I"]["evidence"]
    assert any(check.startswith("getMethods(c)") for check in result["checks"])


def test_without_order_anchoring_order_only_members_stay_uncertain(jars):
    s = run(jars / "old.jar", jars / "new.jar", jars / "run.txt", jars / "extra.tsv", use_order=False)["symbols"]
    assert s["g.ad()V"]["status"] == "uncertain"
    assert s["g.ah(Z)V"]["status"] == "uncertain"
    assert s["com.acme.Host.aB()V"]["status"] == "exact"


def test_cli_writes_map_report_and_class_map(jars, capsys):
    notes = jars / "notes.md"
    notes.write_text("Reviewed by hand.\n", encoding="utf-8")
    args = [str(jars / n) for n in ("old.jar", "new.jar")]
    args += ["--harness", str(jars / "run.txt"), "--extra", str(jars / "extra.tsv"), "--notes", str(notes)]
    args += ["--map", str(jars / "map.json"), "--report", str(jars / "map.md"), "--classes", str(jars / "cls.json")]
    assert main(args) == 0
    symbols = json.loads((jars / "map.json").read_text(encoding="utf-8"))["symbols"]
    report = (jars / "map.md").read_text(encoding="utf-8")
    assert symbols["b.cD()V"]["new"] == "q.zz()V"
    assert json.loads((jars / "cls.json").read_text(encoding="utf-8"))["map"]["h"] == "w"
    assert "Reviewed by hand." in report
    assert "**uncertain** `f.xA()V`" in report
    assert "`d.kL(I)I` -> `s.uu(I)I` [changed]" in report
    assert str(jars) not in report
    assert "symbols:" in capsys.readouterr().err


def test_parser_reads_bytes_only_and_rejects_malformed_input(jars):
    with zipfile.ZipFile(jars / "old.jar") as jar:
        data = jar.read("com/acme/Host.class")
    host = classfile.parse(data)
    assert (host.name, host.super, host.strings) == (HOST, OBJECT, ["host"])
    jump = next(m for m in host.methods if m.name == "jump")
    assert jump.code is not None
    assert tokens(jump.code, host.cp, str, str, str)[:4] == [
        "tableswitch 0 1",
        "lookupswitch [7]",
        "c48400010001",
        "c4150001",
    ]
    with pytest.raises(ValueError, match="truncated"):
        classfile.parse(data[:-5])
    with pytest.raises(ValueError, match="tag 99"):
        classfile.parse(data[:10] + bytes([99]) + data[11:])


def test_inventory_descriptors():
    assert (
        inventory.method_desc("[Ljava.lang.String;", "int,java.lang.Object")
        == "(ILjava/lang/Object;)[Ljava/lang/String;"
    )
    assert inventory.field_desc("") == ""


NAMES: table.Table = {
    "classes": {"host": "com.acme.Host", "b": "b", "c": "c", "d": "d"},
    "members": {
        "host.run": {"owner": "host", "name": "aB", "desc": "()V"},
        "host.field": {"owner": "host", "name": "eF", "desc": "Lb;"},
        "b.world": {"owner": "b", "name": "gH", "desc": "()V"},
        "d.inherited": {"owner": "d", "name": "iJ", "desc": "(I)I"},
        "c.decided": None,
    },
}


def test_a_name_table_maps_to_the_next_jar_by_owner_name_and_descriptor(jars):
    names = jars / "names_old.json"
    names.write_text(table.render(NAMES), encoding="utf-8")
    args = [str(jars / "old.jar"), str(jars / "new.jar"), "--from-table", str(names), "--out", str(jars / "new.json")]
    assert main([*args, "--report", str(jars / "names.md")]) == 0
    assert b"\r\n" not in (jars / "new.json").read_bytes()
    assert b"\r\n" not in (jars / "names.md").read_bytes()
    assert json.loads((jars / "new.json").read_text(encoding="utf-8")) == {
        "classes": {"b": "q", "c": "r", "d": "s", "host": "com.acme.Host"},
        "members": {
            "b.world": {"owner": "b", "name": "yy", "desc": "()V"},
            "c.decided": None,
            "d.inherited": {"owner": "d", "name": "vv", "desc": "(I)I"},
            "host.field": {"owner": "host", "name": "wR", "desc": "Lq;"},
            "host.run": {"owner": "host", "name": "xQ", "desc": "()V"},
        },
    }
    assert "## Totals by status" in (jars / "names.md").read_text(encoding="utf-8")
    back = jars / "back.json"
    assert (
        main([str(jars / "new.jar"), str(jars / "old.jar"), "--from-table", str(jars / "new.json"), "--out", str(back)])
        == 0
    )
    assert json.loads(back.read_text(encoding="utf-8")) == json.loads(names.read_text(encoding="utf-8")), (
        "mapping back restores the source table"
    )


def test_a_key_not_mapped_exact_or_confident_fails_the_table(jars, capsys):
    names = jars / "names_old.json"
    uncertain: table.Table = {"classes": {"f": "f"}, "members": {"f.x": {"owner": "f", "name": "xA", "desc": "()V"}}}
    names.write_text(table.render(uncertain), encoding="utf-8")
    out = jars / "new.json"
    assert main([str(jars / "old.jar"), str(jars / "new.jar"), "--from-table", str(names), "--out", str(out)]) == 1
    assert "member f.x: uncertain" in capsys.readouterr().err
    assert not out.exists()
    for incomplete, message in (("--from-table", "--from-table requires --out"), ("--harness", "--harness requires")):
        with pytest.raises(SystemExit):
            main([str(jars / "old.jar"), str(jars / "new.jar"), incomplete, str(names)])
        assert message in capsys.readouterr().err


def test_verify_resolves_every_member_and_records_the_hashes(jars, capsys):
    names, record = jars / "names_old.json", jars / "verified.json"
    names.write_text(table.render(NAMES), encoding="utf-8")
    assert table.main(["verify", str(names), str(jars / "old.jar"), "--record", str(record)]) == 0
    assert b"\r\n" not in record.read_bytes()
    assert json.loads(record.read_text(encoding="utf-8"))["names_old"] == {
        "jarSha256": sha256_of(jars / "old.jar"),
        "tableSha256": sha256_of(names),
    }
    wrong = json.loads(names.read_text(encoding="utf-8"))
    wrong["members"]["host.run"]["desc"] = "(I)V"
    wrong["classes"]["gone"] = "e.Gone"
    names.write_text(table.render(wrong), encoding="utf-8")
    assert table.main(["verify", str(names), str(jars / "old.jar")]) == 1
    err = capsys.readouterr().err
    assert "member host.run: aB(I)V does not resolve on its owner" in err
    assert "class gone: e.Gone is not in the jar" in err
    with pytest.raises(SystemExit, match=r"host\.run does not resolve"):
        table.symbols(wrong, classfile.read_jar(jars / "old.jar"))


def test_table_shape_and_lookup_kinds(tmp_path):
    bad: table.Table = {
        "classes": {"k": "k"},
        "members": {
            "k.fields": {"owner": "k", "name": "x"},
            "k.owner": {"owner": "nope", "name": "x", "desc": "()V"},
            "k.desc": {"owner": "k", "name": "x", "desc": "(Lk)V"},
            "k.fine": {"owner": "k", "name": "x", "desc": "([[Ljava/lang/String;J)[I"},
        },
    }
    assert table.shape_errors(bad) == [
        "member k.fields: fields ['name', 'owner'], expected owner, name, desc",
        "member k.owner: unknown owner 'nope' or empty name",
        "member k.desc: malformed descriptor '(Lk)V'",
    ]
    jar = classfile.read_jar(write_jar(tmp_path / "k.jar", [Spec("k", methods=[(0x2, "hid", "()V", [RETURN])])]))
    names: table.Table = {
        "classes": {"k": "k", "gone": "gone"},
        "members": {
            "k.hid": {"owner": "k", "name": "hid", "desc": "()V"},
            "gone.x": {"owner": "gone", "name": "x", "desc": "()V"},
        },
    }
    hierarchy = table.Hierarchy(jar)
    hidden = table.symbol(names, "k.hid", hierarchy)
    assert hidden is not None
    assert hidden.kind == "DECLARED"
    assert table.symbol(names, "gone.x", hierarchy) is None


def test_inherited_member_applies_shape_gate_to_propagated_declaring_superclass(tmp_path, capsys):
    old_specs = [
        Spec(
            "p",
            methods=[
                (0x1, "kA", "()V", [RETURN]),
                (0x1, "m1", "(I)V", [RETURN]),
                (0x1, "m2", "(J)V", [RETURN]),
                (0x1, "m3", "(D)V", [RETURN]),
            ],
        ),
        Spec("r", methods=[(0x1, "oK", "()V", [RETURN])]),
        Spec("t", methods=[(0x1, "oK", "()V", [RETURN])]),
        Spec("u", methods=[(0x1, "eX", "()V", [("ldc", "exact-super"), RETURN])]),
        Spec("com/acme/BadSub", super="p"),
        Spec("com/acme/GoodSub", super="r"),
        Spec("com/acme/ExactSub", super="u"),
    ]
    new_specs = [
        Spec("q", methods=[(0x1, "zZ", "()V", [RETURN])]),
        Spec("s", methods=[(0x1, "yY", "()V", [RETURN])]),
        Spec("w", methods=[(0x1, "yY", "()V", [RETURN])]),
        Spec("v", methods=[(0x1, "xE", "()V", [("ldc", "exact-super"), RETURN])]),
        Spec("com/acme/BadSub", super="q"),
        Spec("com/acme/GoodSub", super="s"),
        Spec("com/acme/ExactSub", super="v"),
    ]
    old_jar = write_jar(tmp_path / "old.jar", old_specs)
    new_jar = write_jar(tmp_path / "new.jar", new_specs)

    bad_table: table.Table = {
        "classes": {
            "bad": "com.acme.BadSub",
            "good": "com.acme.GoodSub",
            "exact": "com.acme.ExactSub",
        },
        "members": {
            "bad.keep": {"owner": "bad", "name": "kA", "desc": "()V"},
            "good.ok": {"owner": "good", "name": "oK", "desc": "()V"},
            "exact.ex": {"owner": "exact", "name": "eX", "desc": "()V"},
        },
    }
    res = run_table(old_jar, new_jar, bad_table)
    cm = res["classes"]
    assert cm.evidence["p"].startswith("propagation")
    assert cm.status("p") == "confident"
    assert cm.evidence["r"].startswith("propagation")
    assert cm.status("r") == "confident"
    assert cm.status("u") == "exact"
    assert res["symbols"]["com.acme.BadSub.kA()V"]["status"] == "uncertain"
    assert res["symbols"]["com.acme.GoodSub.oK()V"]["status"] == "confident"
    assert res["symbols"]["com.acme.ExactSub.eX()V"]["status"] == "exact"
    assert len(res["errors"]) == 1
    assert res["errors"][0].startswith("member bad.keep: uncertain")

    bad_path = tmp_path / "bad.json"
    bad_out = tmp_path / "bad_out.json"
    bad_path.write_text(table.render(bad_table), encoding="utf-8")
    assert main([str(old_jar), str(new_jar), "--from-table", str(bad_path), "--out", str(bad_out)]) == 1
    err = capsys.readouterr().err
    assert "member bad.keep: uncertain" in err
    assert "declaring class uncertain" in err
    assert "<50% align or shape<0.9" in err
    assert "good.ok" not in err
    assert "exact.ex" not in err
    assert not bad_out.exists()

    good_table: table.Table = {
        "classes": {"good": "com.acme.GoodSub", "exact": "com.acme.ExactSub"},
        "members": {
            "good.ok": {"owner": "good", "name": "oK", "desc": "()V"},
            "exact.ex": {"owner": "exact", "name": "eX", "desc": "()V"},
        },
    }
    good_path = tmp_path / "good.json"
    good_out = tmp_path / "good_out.json"
    good_report = tmp_path / "good_report.md"
    good_path.write_text(table.render(good_table), encoding="utf-8")
    assert (
        main(
            [
                str(old_jar),
                str(new_jar),
                "--from-table",
                str(good_path),
                "--out",
                str(good_out),
                "--report",
                str(good_report),
            ]
        )
        == 0
    )
    assert json.loads(good_out.read_text(encoding="utf-8")) == {
        "classes": {"exact": "com.acme.ExactSub", "good": "com.acme.GoodSub"},
        "members": {
            "exact.ex": {"owner": "exact", "name": "xE", "desc": "()V"},
            "good.ok": {"owner": "good", "name": "yY", "desc": "()V"},
        },
    }
    report_text = good_report.read_text(encoding="utf-8")
    assert "**confident** `com.acme.GoodSub.oK()V` -> `com.acme.GoodSub.yY()V`" in report_text
    assert "`com.acme.ExactSub.eX()V`" not in report_text


def test_is_obfuscated_class_checks_inner_segments():
    assert classmap.is_obfuscated_class("com/acme/Plain$1")
    assert classmap.is_obfuscated_class("com/acme/Plain$30")
    assert classmap.is_obfuscated_class("com/acme/Plain$1000")
    assert classmap.is_obfuscated_class("com/acme/Plain$1Local")
    assert classmap.is_obfuscated_class("com/acme/Plain$aB")
    assert classmap.is_obfuscated_class("com/acme/Plain$auxx")
    assert classmap.is_obfuscated_class("com/acme/Plain$Helper$1")
    assert classmap.is_obfuscated_class("com/acme/Plain$")
    assert classmap.is_obfuscated_class("com/acme/aB$Helper")
    assert not classmap.is_obfuscated_class("com/acme/Plain")
    assert not classmap.is_obfuscated_class("com/acme/Plain$Helper")
    assert not classmap.is_obfuscated_class("com/acme/Plain$Helper$Listener")


def test_inner_classes_do_not_pin_anonymous_or_obfuscated_names(tmp_path):
    old_specs = [
        Spec("com/acme/Plain"),
        Spec("com/acme/Plain$1", methods=[(0x1, "run", "()V", [("ldc", "anon-first"), RETURN])]),
        Spec("com/acme/Plain$2", methods=[(0x1, "run", "()V", [("ldc", "anon-second"), RETURN])]),
        Spec("com/acme/Plain$1Local", methods=[(0x1, "run", "()V", [("ldc", "local-first"), RETURN])]),
        Spec("com/acme/Plain$2Local", methods=[(0x1, "run", "()V", [("ldc", "local-second"), RETURN])]),
        Spec("com/acme/Plain$aB", methods=[(0x1, "run", "()V", [("ldc", "obf-first"), RETURN])]),
        Spec("com/acme/Plain$cD", methods=[(0x1, "run", "()V", [("ldc", "obf-second"), RETURN])]),
        Spec("com/acme/Plain$Helper", methods=[(0x1, "run", "()V", [("ldc", "helper-v1"), RETURN])]),
    ]
    new_specs = [
        Spec("com/acme/Plain"),
        Spec("com/acme/Plain$1", methods=[(0x1, "run", "()V", [("ldc", "anon-second"), RETURN])]),
        Spec("com/acme/Plain$2", methods=[(0x1, "run", "()V", [("ldc", "anon-first"), RETURN])]),
        Spec("com/acme/Plain$1Local", methods=[(0x1, "run", "()V", [("ldc", "local-second"), RETURN])]),
        Spec("com/acme/Plain$2Local", methods=[(0x1, "run", "()V", [("ldc", "local-first"), RETURN])]),
        Spec("com/acme/Plain$aB", methods=[(0x1, "run", "()V", [("ldc", "obf-second"), RETURN])]),
        Spec("com/acme/Plain$cD", methods=[(0x1, "run", "()V", [("ldc", "obf-first"), RETURN])]),
        Spec("com/acme/Plain$Helper", methods=[(0x1, "run", "()V", [("ldc", "helper-v2"), RETURN])]),
    ]
    old_jar = classfile.read_jar(write_jar(tmp_path / "old.jar", old_specs))
    new_jar = classfile.read_jar(write_jar(tmp_path / "new.jar", new_specs))
    cm = classmap.build(old_jar, new_jar)

    assert cm.forward["com/acme/Plain$1"] == "com/acme/Plain$2"
    assert cm.forward["com/acme/Plain$2"] == "com/acme/Plain$1"
    assert cm.evidence["com/acme/Plain$1"].startswith("fingerprint-")
    assert cm.evidence["com/acme/Plain$2"].startswith("fingerprint-")

    assert cm.forward["com/acme/Plain$1Local"] == "com/acme/Plain$2Local"
    assert cm.forward["com/acme/Plain$2Local"] == "com/acme/Plain$1Local"
    assert cm.evidence["com/acme/Plain$1Local"].startswith("fingerprint-")
    assert cm.evidence["com/acme/Plain$2Local"].startswith("fingerprint-")

    assert cm.forward["com/acme/Plain$aB"] == "com/acme/Plain$cD"
    assert cm.forward["com/acme/Plain$cD"] == "com/acme/Plain$aB"
    assert cm.evidence["com/acme/Plain$aB"].startswith("fingerprint-")
    assert cm.evidence["com/acme/Plain$cD"].startswith("fingerprint-")

    assert cm.forward["com/acme/Plain$Helper"] == "com/acme/Plain$Helper"
    assert cm.evidence["com/acme/Plain$Helper"] == "stable-name"


ARETURN = 0xB0
NAMED = "(Ljava/lang/String;I)V"


def sipush(value: int) -> bytes:
    return bytes([0x11]) + struct.pack(">h", value)


def described_type(descriptor: str, base: str, model: str, plain: str, number: int) -> list[Spec]:
    """A type as 6.1.10 numbers it: the descriptor names itself and its model class, the base returns the descriptor."""
    return [
        Spec(
            descriptor,
            super="type",
            methods=[
                (
                    0x1,
                    "<init>",
                    "()V",
                    [ALOAD_0, ("ldc", plain), sipush(number), ("invokespecial", "type", "<init>", NAMED), RETURN],
                ),
                (0x1, "cl", "()Ljava/lang/Class;", [("ldc_class", model), ARETURN]),
            ],
            fields=[(0x19, "it", f"L{descriptor};")],
        ),
        Spec(
            base,
            methods=[(0x1, "de", f"()L{descriptor};", [("getstatic", descriptor, "it", f"L{descriptor};"), ARETURN])],
        ),
        Spec(model, super=base),
    ]


def factory(types: dict[int, tuple[str, str]], name: str = "fa") -> list[Spec]:
    """The same types as 6.2 numbers them: a factory switches over the numbers and asks the base for the model class."""
    pairs = sorted(types.items())
    size = 11 + 8 * len(pairs)  # opcode, two pad bytes, default, count and pairs, after iload_1
    table = [struct.pack(">ii", number, size + 4 * k) for k, (number, _) in enumerate(pairs)]
    code: list = [ILOAD_1, bytes([0xAB, 0, 0]) + struct.pack(">ii", size, len(pairs)) + b"".join(table)]
    for _, (base, _) in pairs:
        code += [("invokestatic", base, "cl", "()Ljava/lang/Class;"), ARETURN]
    specs = [Spec(name, methods=[(0x1, "by", "(I)Ljava/lang/Class;", code)])]
    for base, model in dict.fromkeys(types.values()):
        specs.append(Spec(base, methods=[(0x9, "cl", "()Ljava/lang/Class;", [("ldc_class", model), ARETURN])]))
        specs.append(Spec(model, super=base))
    return specs


def schema(name: str, factory: str, table: str, plain: dict[int, str]) -> list[Spec]:
    """The class that uses a factory and the table with the plain names of its types."""
    rows = [("ldc", f"C\t{text}\t{number}\t-\t\t0\nM\tbool\tvalue\t9\t264\t-\n") for number, text in plain.items()]
    return [
        Spec(name, methods=[(0x8, "<clinit>", "()V", [("ldc_class", factory), ("ldc_class", table), RETURN])]),
        Spec(table, methods=[(0x8, "<clinit>", "()V", [*rows, RETURN])]),
    ]


def type_jars(tmp_path, new_types: dict[int, tuple[str, str]]) -> tuple[classmap.Jar, classmap.Jar]:
    old = [
        Spec("type", methods=[(0x1, "<init>", NAMED, [RETURN])]),
        *described_type("d1", "b1", "m1", "send_module", 636),
        *described_type("d2", "b2", "m2", "note_clip_lane", 3832),
    ]
    jars = write_jar(tmp_path / "old.jar", old), write_jar(tmp_path / "new.jar", factory(new_types))
    return classfile.read_jar(jars[0]), classfile.read_jar(jars[1])


def test_type_numbers_pair_the_base_and_model_classes_of_both_forms(tmp_path):
    old, new = type_jars(tmp_path, {636: ("x2", "y2"), 3832: ("x1", "y1"), 7: ("x3", "y3")})
    assert typenumbers.type_numbers(old) == {
        636: {("send_module", ("b1", "m1"))},
        3832: {("note_clip_lane", ("b2", "m2"))},
    }
    assert typenumbers.pairs(old, new) == {
        "b1": ("x2", 636),
        "m1": ("y2", 636),
        "b2": ("x1", 3832),
        "m2": ("y1", 3832),
    }
    cm = classmap.build(old, new)
    assert (cm.forward["m1"], cm.evidence["m1"], cm.status("m1")) == ("y2", "type-number(636)", "exact")


def test_a_number_or_class_that_is_not_unique_pairs_nothing(tmp_path):
    old, new = type_jars(tmp_path, {636: ("x1", "y1"), 3832: ("x1", "y1")})
    assert typenumbers.pairs(old, new) == {}
    old, new = type_jars(tmp_path, {636: ("x1", "y1"), 7: ("x1", "y1"), 3832: ("x2", "y2")})
    assert set(typenumbers.pairs(old, new)) == {"b2", "m2"}, "a number only the new jar has claims its class too"


SHARED_OLD = [
    Spec("type", methods=[(0x1, "<init>", NAMED, [RETURN])]),
    *described_type("d1", "b1", "m1", "note_event", 102),
    *described_type("d2", "b2", "m2", "client_request", 102),
]
SHARED_NEW = [*factory({102: ("x2", "y2")}, "fa"), *factory({102: ("x1", "y1")}, "fb")]
NOTE, REQUEST = schema("sb", "fb", "tb", {102: "note_event"}), schema("sa", "fa", "ta", {102: "client_request"})


def shared_pairs(tmp_path, *new: Spec, old: list[Spec] = SHARED_OLD) -> dict[str, str]:
    jars = write_jar(tmp_path / "old.jar", old), write_jar(tmp_path / "new.jar", list(new))
    found = typenumbers.pairs(*(classfile.read_jar(jar) for jar in jars))
    assert {number for _, number in found.values()} <= {102}
    return {a: b for a, (b, _) in found.items()}


def test_the_plain_name_tells_types_of_two_schemas_with_one_number_apart(tmp_path):
    both = {"b1": "x1", "m1": "y1", "b2": "x2", "m2": "y2"}
    assert shared_pairs(tmp_path, *SHARED_NEW, *NOTE, *REQUEST) == both
    renamed = schema("sa", "fa", "ta", {102: "server_request"})
    assert shared_pairs(tmp_path, *SHARED_NEW, *NOTE, *renamed) == {"b1": "x1", "m1": "y1"}


def test_a_type_without_a_plain_name_does_not_pair_by_a_shared_number(tmp_path):
    new = [*SHARED_NEW, *NOTE]
    assert shared_pairs(tmp_path, *new, old=new) == {"x1": "x1", "y1": "y1"}


def test_the_plain_name_does_not_matter_for_a_number_one_type_has(tmp_path):
    new = [*factory({102: ("x1", "y1")}), *schema("sa", "fa", "ta", {102: "renamed_event"})]
    assert shared_pairs(tmp_path, *new, old=SHARED_OLD[:4]) == {"b1": "x1", "m1": "y1"}


@pytest.mark.parametrize(
    "schemas",
    [
        [],
        [*schema("sb", "fb", "tb", {102: "note_event"}), *schema("sa", "fa", "ta", {102: "note_event"})],
        [*NOTE[:1], *schema("sa", "fb", "ta", {102: "client_request"}), *NOTE[1:]],
        [Spec("s", methods=[*NOTE[0].methods, (0x8, "use", "()V", [("ldc_class", "fa"), RETURN])]), NOTE[1]],
    ],
    ids=["no table", "one name twice", "two tables for a factory", "two factories in a class"],
)
def test_a_shared_number_without_distinct_names_pairs_nothing(tmp_path, schemas):
    assert shared_pairs(tmp_path, *SHARED_NEW, *schemas) == {}


def test_a_factory_with_a_second_table_in_any_class_has_no_names(tmp_path):
    other = schema("sc", "fa", "tc", {102: "server_request"})
    reads_both = Spec("sc", methods=[*other[0].methods, (0x8, "use", "()V", [("ldc_class", "ta"), RETURN])])
    assert shared_pairs(tmp_path, *SHARED_NEW, *NOTE, *REQUEST, reads_both, other[1]) == {"b1": "x1", "m1": "y1"}


@pytest.mark.parametrize(
    ("again", "name"),
    [("client_request", "client_request"), ("server_request", None)],
    ids=["the same name", "another name"],
)
def test_a_number_with_two_names_in_its_table_has_none(tmp_path, again, name):
    user, names = REQUEST
    row = (0x8, "more", "()V", [("ldc", f"C\t{again}\t102\tmore\n"), RETURN])
    twice = Spec("ta", methods=[*names.methods, row])
    jar = write_jar(tmp_path / "new.jar", [*factory({102: ("x2", "y2")}), user, twice])
    assert typenumbers.type_numbers(classfile.read_jar(jar)) == {102: {(name, ("x2", "y2"))}}


def hierarchy(path: Path, supers: dict[str, str], interfaces: dict[str, list[str]]) -> classmap.Jar:
    """A jar of empty classes: `supers` are the superclasses, a key of `interfaces` with a capital is an interface."""
    names = dict.fromkeys([*supers, *supers.values(), *interfaces, *(i for all_ in interfaces.values() for i in all_)])
    specs = [
        Spec(n, super=supers.get(n, "java/lang/Object"), interfaces=interfaces.get(n, []))
        if n[0].islower()
        else Spec(n, access=0x601, interfaces=interfaces.get(n, []))
        for n in names
    ]
    return classfile.read_jar(write_jar(path, specs))


NUMBERED = {"a": "x", "b": "y"}


def subtype_pairs(tmp_path, old: tuple, new: tuple, known: dict[str, str] | None = None) -> dict[str, tuple[str, int]]:
    jars = hierarchy(tmp_path / "old.jar", *old), hierarchy(tmp_path / "new.jar", *new)
    return subtypes.pairs(*jars, NUMBERED, NUMBERED | (known or {}))


def test_superclasses_and_interfaces_pair_by_the_numbered_types_below_them(tmp_path):
    old = {"a": "p", "b": "p", "p": "q", "q": "r"}, {"a": ["I"], "r": ["J"], "J": ["K"]}
    new = {"x": "v", "y": "v", "v": "u", "u": "w"}, {"x": ["L"], "w": ["N"], "N": ["M"]}
    interfaces = {"I": ("L", 1), "J": ("N", 2), "K": ("M", 2)}
    assert subtype_pairs(tmp_path, old, new) == interfaces | {"p": ("v", 2), "q": ("u", 2), "r": ("w", 2)}
    assert subtype_pairs(tmp_path, old, new, {"q": "u"}) == interfaces | {"p": ("v", 2), "r": ("w", 2)}
    for elsewhere in ({"q": "other"}, {"other": "u"}):
        assert subtype_pairs(tmp_path, old, new, elsewhere) == interfaces, "a known pair contradicts the chain"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (({"a": "p", "b": "p"}, {}), ({"x": "u", "y": "y2"}, {})),
        (({"a": "p", "b": "p"}, {}), ({"x": "u", "y": "u", "u": "v"}, {})),
        (({"a": "p", "b": "p"}, {"a": ["I"], "b": ["I"]}), ({"x": "u", "y": "u", "u": "v"}, {})),
        (({"a": "p", "b": "p"}, {"a": ["I"], "b": ["I"]}), ({"x": "u", "y": "u"}, {})),
        (({}, {"a": ["I", "J"], "b": []}), ({}, {"x": ["L", "M"], "y": []})),
    ],
    ids=["other types", "a longer chain", "an interface became a class", "an interface is gone", "no chain"],
)
def test_supertypes_that_the_numbered_types_do_not_tell_apart_pair_nothing(tmp_path, old, new):
    assert subtype_pairs(tmp_path, old, new) == {}


def test_numbered_subtypes_decide_before_a_fingerprint(tmp_path):
    """The interface of one type lost its methods, and the one of the other type looks like it did."""

    def interface(name: str, *methods: str) -> Spec:
        return Spec(name, access=0x601, methods=[(0x401, m, "()V", None) for m in methods])

    def implementing(specs: list[Spec], **interfaces: str) -> list[Spec]:
        return [replace(s, interfaces=[interfaces[s.name]]) if s.name in interfaces else s for s in specs]

    old = [
        Spec("type", methods=[(0x1, "<init>", NAMED, [RETURN])]),
        *implementing(described_type("d1", "b1", "m1", "send_module", 636), b1="i1"),
        *implementing(described_type("d2", "b2", "m2", "note_clip_lane", 3832), b2="i2"),
        *(interface("i1", "a", "b"), interface("i2", "a", "b", "c")),
    ]
    new = [
        *implementing(factory({636: ("x1", "y1"), 3832: ("x2", "y2")}), x1="j1", x2="j2"),
        *(interface("j1"), interface("j2", "a", "b")),
    ]
    jars = write_jar(tmp_path / "old.jar", old), write_jar(tmp_path / "new.jar", new)
    cm = classmap.build(*map(classfile.read_jar, jars))
    assert (cm.forward["i1"], cm.forward["i2"]) == ("j1", "j2")
    assert (cm.evidence["i1"], cm.status("i1")) == ("numbered-subtypes(2)", "exact")


def test_int_pushes_and_switches_read_as_numbers():
    assert [
        typenumbers.number(t) for t in ("02", "03", "08", "107f", "11ff00", "12 N:00013880", "13 N:00013880", "2a")
    ] == [
        None,
        0,
        5,
        127,
        -256,
        80000,
        80000,
        None,
    ]


ILOAD_2, ILOAD_3, ALOAD_1 = 0x1C, 0x1D, 0x2B
SET = [ALOAD_0, ILOAD_1, RETURN]
SET_IF_CHANGED = [ILOAD_1, ALOAD_0, RETURN]
DISPATCH_OLD, DISPATCH_NEW = "(Lmodel;IZ)V", "(IZ)V"


@dataclass
class Case:
    """How the cases of a synthetic dispatcher reach their setter."""

    before: bytes = b""
    call: str = "invokevirtual"


STRAIGHT = Case()


def dispatcher(name: str, owner: str, cases: dict[int, str], old: bool, form: Case = STRAIGHT) -> tuple:
    """A dispatcher of boolean setters: 6.1.10 hands on the object it is given, 6.2 dispatches on itself."""
    desc = DISPATCH_OLD if old else DISPATCH_NEW
    number, value, target = (ILOAD_2, ILOAD_3, ALOAD_1) if old else (ILOAD_1, ILOAD_2, ALOAD_0)
    size, case = 11 + 8 * len(cases), 6 + len(form.before)  # as in `factory`; a case is two loads, a call and a return
    keys = b"".join(struct.pack(">ii", n, size + case * k) for k, n in enumerate(sorted(cases)))
    code: list = [
        number,
        bytes([0xAB, 0, 0]) + struct.pack(">ii", size + case * len(cases), len(cases)) + keys,
    ]
    for n in sorted(cases):
        code += [form.before, target, value, (form.call, owner, cases[n], "(Z)V"), RETURN]
    passed = [ALOAD_0, *([ALOAD_1] if old else []), number, value]
    return (0x1, name, desc, [*code, *passed, ("invokespecial", "root", name, desc), RETURN])


def numbered_jars(tmp_path, old_type: list[Spec], new_type: list[Spec]) -> Members:
    """Both jars around one class with a plain name, aligned without declaration order."""
    jars = write_jar(tmp_path / "old.jar", old_type), write_jar(tmp_path / "new.jar", new_type)
    old, new = (classfile.read_jar(jar) for jar in jars)
    return Members(classmap.build(old, new), use_order=False)


def setters(names: dict[str, list]) -> list[tuple]:
    return [(0x1, name, "(Z)V", code) for name, code in names.items()]


BASE = "com/acme/NoteBase"
OLD_TYPE = [
    Spec("root"),
    Spec("model", super=BASE),
    Spec(
        "descriptor",
        super="root",
        methods=[
            dispatcher("s1", "model", {10: "aA", 11: "aB"}, old=True),
            dispatcher("s2", "model", {10: "aC", 11: "aD"}, old=True),
        ],
    ),
    Spec(BASE, methods=setters({"aA": SET, "aB": SET, "aC": SET_IF_CHANGED, "aD": SET_IF_CHANGED})),
]


def test_property_numbers_pair_same_shaped_members_of_both_forms(tmp_path):
    new_type = [
        Spec("root"),
        Spec(
            BASE,
            super="root",
            methods=[
                *setters({"xD": SET_IF_CHANGED, "xB": SET, "xA": SET, "xC": SET_IF_CHANGED}),
                dispatcher("t1", BASE, {10: "xA", 11: "xB"}, old=False),
                dispatcher("t2", BASE, {10: "xC", 11: "xD"}, old=False),
            ],
        ),
    ]
    members = numbered_jars(tmp_path, OLD_TYPE, new_type)
    alignment = members.align(BASE)
    assert {a[1]: b[1] for a, b in alignment.pairs.items()} == {"aA": "xA", "aB": "xB", "aC": "xC", "aD": "xD"}
    assert alignment.evidence["m", "aB", "(Z)V"] == "property-number(11)"

    names: table.Table = {
        "classes": {"note": "com.acme.NoteBase"},
        "members": {"note.setMuted": {"owner": "note", "name": "aB", "desc": "(Z)V"}},
    }
    result = run_table(tmp_path / "old.jar", tmp_path / "new.jar", names, use_order=False)
    assert result["table"]["members"]["note.setMuted"] == {"owner": "note", "name": "xB", "desc": "(Z)V"}
    assert result["symbols"]["com.acme.NoteBase.aB(Z)V"]["status"] == "exact"


@pytest.mark.parametrize(
    ("bodies", "first", "second"),
    [
        ({"xA": SET_IF_CHANGED, "xB": SET_IF_CHANGED}, {10: "xA", 11: "xB"}, {}),
        ({"xA": SET, "xB": SET}, {12: "xA", 13: "xB"}, {}),
        ({"xA": SET, "xB": SET}, {10: "xA"}, {10: "xB"}),
        ({"xA": SET, "xB": SET}, {10: "xA", 11: "xA"}, {}),
    ],
    ids=["other opcodes", "other numbers", "two members of one form", "one member for two"],
)
def test_a_number_that_does_not_single_out_a_member_pairs_nothing(tmp_path, bodies, first, second):
    dispatchers = [dispatcher(n, BASE, cases, old=False) for n, cases in (("t1", first), ("t2", second)) if cases]
    new_type = [Spec("root"), Spec(BASE, super="root", methods=[*setters(bodies), *dispatchers])]
    old_type = [
        *OLD_TYPE[:2],
        Spec("descriptor", super="root", methods=[dispatcher("s1", "model", {10: "aA", 11: "aB"}, old=True)]),
        Spec(BASE, methods=setters({"aA": SET, "aB": SET})),
    ]
    assert numbered_jars(tmp_path, old_type, new_type).align(BASE).pairs == {}


def test_a_member_whose_numbers_disagree_pairs_nothing(tmp_path):
    old_type = [
        *OLD_TYPE[:2],
        Spec("descriptor", super="root", methods=[dispatcher("s1", "model", {10: "aA", 11: "aA"}, old=True)]),
        Spec(BASE, methods=setters({"aA": SET, "aB": SET})),
    ]
    new_type = [
        Spec("root"),
        Spec(
            BASE,
            super="root",
            methods=[
                *setters({"xA": SET, "xB": SET}),
                dispatcher("t1", BASE, {10: "xA", 11: "xB"}, old=False),
            ],
        ),
    ]
    assert numbered_jars(tmp_path, old_type, new_type).align(BASE).pairs == {}


def numbers_of(tmp_path, classes: list[Spec], *dispatchers: tuple) -> propertynumbers.Numbers:
    specs = [Spec("root"), *classes, Spec("descriptor", super="root", methods=list(dispatchers))]
    return propertynumbers.numbers(Hierarchy(classfile.read_jar(write_jar(tmp_path / "a.jar", specs))))


def test_numbers_reach_the_declarations_a_member_overrides(tmp_path):
    public, protected, package_private, private, static = 0x1, 0x4, 0x0, 0x2, 0x9

    def declares(name: str, access: int, parent: str = OBJECT) -> Spec:
        return Spec(name, super=parent, methods=[(access, "aA", "(Z)V", SET)])

    def reached(*classes: Spec) -> set[str]:
        return set(numbers_of(tmp_path, list(classes), dispatcher("s1", classes[-1].name, {10: "aA"}, old=True)))

    assert reached(declares("p/Top", public), declares("q/Low", public, "p/Top")) == {"p/Top", "q/Low"}
    assert reached(declares("p/Top", protected), declares("q/Low", public, "p/Top")) == {"p/Top", "q/Low"}
    assert reached(declares("p/Top", private), declares("p/Low", public, "p/Top")) == {"p/Low"}
    assert reached(declares("p/Top", static), declares("p/Low", public, "p/Top")) == {"p/Low"}
    assert reached(declares("p/Top", package_private), declares("q/Low", public, "p/Top")) == {"q/Low"}
    assert reached(declares("p/Top", package_private), declares("p/Low", public, "p/Top")) == {"p/Top", "p/Low"}
    transitive = declares("p/Top", package_private), declares("p/Mid", public, "p/Top")
    assert reached(*transitive, declares("q/Low", public, "p/Mid")) == {"p/Top", "p/Mid", "q/Low"}
    assert reached(declares("p/Top", public), declares("p/Low", private, "p/Top")) == {"p/Low"}
    assert reached(declares("p/Top", public), Spec("q/Low", super="p/Top")) == {"p/Top"}


def test_a_field_is_numbered_in_its_own_class_only(tmp_path):
    specs = [Spec("top", fields=[(0x1, "on", "Z")]), Spec("mid", super="top", fields=[(0x1, "on", "Z")])]
    hierarchy = Hierarchy(classfile.read_jar(write_jar(tmp_path / "a.jar", specs)))
    assert propertynumbers.declarations(hierarchy, ("f", "mid", "on", "Z")) == ["mid"]
    assert propertynumbers.declarations(hierarchy, ("f", "mid", "gone", "Z")) == []


def passing_on(*default: str) -> tuple:
    """A dispatcher whose default case calls `default`."""
    *head, code = dispatcher("s1", "model", {10: "aA"}, old=True)
    return (*head, [*code[:-2], default, RETURN])


@pytest.mark.parametrize(
    "method",
    [
        passing_on("invokevirtual", "root", "s1", DISPATCH_OLD),
        passing_on("invokespecial", "root", "<init>", DISPATCH_OLD),
        passing_on("invokespecial", "root", "s1", "(Lmodel;[IZZ)V"),
        dispatcher("s1", "model", {10: "aA"}, old=True, form=Case(before=bytes([ILOAD_3, 0x99, 0, 3]))),
        dispatcher("s1", "model", {10: "aA"}, old=True, form=Case(call="invokespecial")),
        (0x1, "s1", DISPATCH_OLD, [ILOAD_2, IRETURN]),
        (0x401, "s1", DISPATCH_OLD, None),
    ],
    ids=["no superclass call", "constructor", "no number", "case branches", "special call", "no switch", "abstract"],
)
def test_only_straight_cases_of_dispatchers_number_members(tmp_path, method):
    model = Spec("model", methods=setters({"aA": SET}))
    assert numbers_of(tmp_path, [model], dispatcher("s1", "model", {10: "aA"}, old=True)) == {
        "model": {("m", "aA", "(Z)V"): {10}}
    }
    assert numbers_of(tmp_path, [model], method) == {}


def test_first_switch_reads_both_switches():
    table_switch = bytes([ICONST_1, 0xAA, 0, 0]) + struct.pack(">iiiii", 25, 5, 6, 23, 24) + bytes([RETURN] * 3)
    assert classfile.first_switch(table_switch) == (4, {5: 2, 6: 3})
    lookup = bytes([ICONST_1, 0xAB, 0, 0]) + struct.pack(">iiii", 20, 1, 7, 19) + bytes([RETURN] * 2)
    assert classfile.first_switch(lookup) == (3, {7: 2})
    assert classfile.first_switch(bytes([RETURN])) is None


def test_array_owner_member_refs_translate_in_bytecode_and_canonical_bodies(tmp_path):
    enum_code = [
        ("ldc_class", "[Le1;"),
        ("getstatic", "e1", "arr", "[Le1;"),
        ("invokevirtual", "[Le1;", "clone", "()Ljava/lang/Object;"),
        ("invokevirtual", "[[Le1;", "clone", "()Ljava/lang/Object;"),
        ("invokevirtual", "[I", "clone", "()Ljava/lang/Object;"),
        ARETURN,
    ]
    unmapped_code = [("invokevirtual", "[Lu1;", "clone", "()Ljava/lang/Object;"), ARETURN]
    base_specs = [
        Spec(
            "e1",
            fields=[(0x1A, "arr", "[Le1;")],
            methods=[(0x9, "values", "()[Le1;", enum_code), (0x1, "tag", "()V", [("ldc", "enum-anchor"), RETURN])],
        ),
        Spec(
            "com/acme/Holder",
            methods=[
                (0x1, "cloneMapped", "()Ljava/lang/Object;", enum_code),
                (0x1, "cloneUnmapped", "()Ljava/lang/Object;", unmapped_code),
            ],
        ),
    ]
    old_jar = classfile.read_jar(write_jar(tmp_path / "old.jar", [*base_specs, Spec("u1"), Spec("u2")]))
    new_jar = classfile.read_jar(
        write_jar(
            tmp_path / "new.jar",
            [*base_specs, Spec("u1"), Spec("u2")],
            cls=lambda n: {"e1": "z1", "u1": "v1", "u2": "v2"}.get(n, n),
            member=lambda o, n: "xrr" if (o, n) == ("e1", "arr") else n,
        )
    )
    cm = classmap.build(old_jar, new_jar)
    assert cm.forward["e1"] == "z1"
    assert "u1" not in cm.forward

    # bytecode.tokens and bytecode.class_refs translate array-typed owners.
    old_enum = old_jar["e1"]
    old_values = next(m for m in old_enum.methods if m.name == "values")
    assert old_values.code is not None

    def nc(name: str) -> str:
        return {"e1": "z1"}.get(name, name)

    toks = tokens(old_values.code, old_enum.cp, nc, bytecode.rename_desc(nc), str)
    assert any("R10:[Lz1;.clone:()Ljava/lang/Object;" in t for t in toks)
    assert any("R10:[[Lz1;.clone:()Ljava/lang/Object;" in t for t in toks)
    assert any("R10:[I.clone:()Ljava/lang/Object;" in t for t in toks)
    assert bytecode.class_refs(old_values.code, old_enum.cp) == [
        (0x12, ("e1",)),
        (0xB2, ("e1", "e1")),
        (0xB6, ("e1", "java/lang/Object")),
        (0xB6, ("e1", "java/lang/Object")),
        (0xB6, ("java/lang/Object",)),
        (ARETURN, ()),
    ]

    # Members.canonical, strict_equal, masked, and compare_bodies agree across renamed array owners.
    members = Members(cm, use_order=False)
    members.solve({"e1", "com/acme/Holder"})
    old_h, new_h = old_jar["com/acme/Holder"], new_jar["com/acme/Holder"]
    m_old = next(m for m in old_h.methods if m.name == "cloneMapped")
    m_new = next(m for m in new_h.methods if m.name == "cloneMapped")
    assert members.strict_equal("com/acme/Holder", m_old, m_new)
    assert members.compare_bodies("com/acme/Holder", m_old, m_new) == ("renamed-only", "")

    u_old = next(m for m in old_h.methods if m.name == "cloneUnmapped")
    u_new = next(m for m in new_h.methods if m.name == "cloneUnmapped")
    assert u_old.code is not None
    assert u_new.code is not None
    assert members.masked(old_h, u_old.code, "A") == members.masked(new_h, u_new.code, "B")
    assert not members.strict_equal("com/acme/Holder", u_old, u_new)
    assert any("[L!A:u1;.clone" in t for t in members.canonical(old_h, u_old.code, "A"))
    assert any("[L!B:v1;.clone" in t for t in members.canonical(new_h, u_new.code, "B"))


@pytest.mark.parametrize(
    ("chain", "direction", "expected"),
    [
        # Forbidden propagations: static, private, cross-package package-private, interface static/private/non-public
        ((("p/Base", 0x21, 0x9), ("p/Child", 0x21, 0x9)), "down", False),
        ((("p/Base", 0x21, 0x9), ("p/Child", 0x21, 0x9)), "up", False),
        ((("p/Base", 0x21, 0x1), ("p/Child", 0x21, 0x9)), "down", False),
        ((("p/Base", 0x21, 0x9), ("p/Child", 0x21, 0x1)), "down", False),
        ((("p/Base", 0x21, 0x1), ("p/Child", 0x21, 0x9)), "up", False),
        ((("p/Base", 0x21, 0x2), ("p/Child", 0x21, 0x2)), "down", False),
        ((("p/Base", 0x21, 0x2), ("p/Child", 0x21, 0x2)), "up", False),
        ((("p/Base", 0x21, 0x2), ("p/Child", 0x21, 0x4)), "down", False),
        ((("p/Base", 0x21, 0x4), ("p/Child", 0x21, 0x2)), "up", False),
        ((("p/Base", 0x21, 0x0), ("q/Child", 0x21, 0x1)), "down", False),
        ((("p/Base", 0x21, 0x0), ("q/Child", 0x21, 0x1)), "up", False),
        ((("p/Iface", 0x601, 0xA), ("p/Impl", 0x21, 0xA)), "down", False),
        ((("p/Iface", 0x601, 0xA), ("p/Impl", 0x21, 0xA)), "up", False),
        ((("p/Iface", 0x601, 0x2), ("p/Impl", 0x21, 0x1)), "down", False),
        ((("p/Iface", 0x601, 0x401), ("p/Impl", 0x21, 0x0)), "down", False),
        # Allowed propagations: public, protected, same-package, transitive package-private, interface impl & subiface
        ((("p/Base", 0x21, 0x1), ("q/Child", 0x21, 0x1)), "down", True),
        ((("p/Base", 0x21, 0x1), ("q/Child", 0x21, 0x1)), "up", True),
        ((("p/Base", 0x21, 0x4), ("q/Child", 0x21, 0x1)), "down", True),
        ((("p/Base", 0x21, 0x4), ("q/Child", 0x21, 0x1)), "up", True),
        ((("p/Base", 0x21, 0x0), ("p/Child", 0x21, 0x1)), "down", True),
        ((("p/Base", 0x21, 0x0), ("p/Child", 0x21, 0x1)), "up", True),
        ((("p/Base", 0x21, 0x0), ("p/Middle", 0x21, 0x1), ("q/Child", 0x21, 0x1)), "down", True),
        ((("p/Base", 0x21, 0x0), ("p/Middle", 0x21, 0x1), ("q/Child", 0x21, 0x1)), "up", True),
        ((("p/Iface", 0x601, 0x401), ("q/Impl", 0x21, 0x1)), "down", True),
        ((("p/Iface", 0x601, 0x401), ("q/Impl", 0x21, 0x1)), "up", True),
        ((("p/Iface", 0x601, 0x401), ("q/SubIface", 0x601, 0x401)), "down", True),
    ],
)
def test_override_families_respects_static_private_package_and_interface_rules(tmp_path, chain, direction, expected):
    sup_name, sup_cls_acc, sup_m_acc = chain[0]
    sub_name, sub_cls_acc, sub_m_acc = chain[-1]
    is_iface = bool(sup_cls_acc & 0x200)

    def make_methods(m_acc: int, names: tuple[str, ...]) -> list[tuple]:
        body = None if (m_acc & 0x400) else [RETURN]
        return [(m_acc, n, "()V", body) for n in names]

    sup_names = ("mA",) if direction == "down" else ("mA", "mB")
    sub_names = ("mA", "mB") if direction == "down" else ("mA",)
    target_name = sub_name if direction == "down" else sup_name

    hierarchy_specs = [Spec(sup_name, access=sup_cls_acc, methods=make_methods(sup_m_acc, sup_names))]
    parent = sup_name
    for mid_name, mid_cls_acc, mid_m_acc in chain[1:-1]:
        hierarchy_specs.append(
            Spec(mid_name, access=mid_cls_acc, super=parent, methods=make_methods(mid_m_acc, ("mA", "mC")))
        )
        parent = mid_name
    hierarchy_specs.append(
        Spec(
            sub_name,
            access=sub_cls_acc,
            super=OBJECT if is_iface else parent,
            interfaces=[parent] if is_iface else [],
            methods=make_methods(sub_m_acc, sub_names),
        )
    )
    # Extra subclass without mA ensures override checks skip non-declaring relatives cleanly.
    hierarchy_specs.append(
        Spec("p/EmptyChild", super=OBJECT if is_iface else sup_name, interfaces=[sup_name] if is_iface else [])
    )

    old_jar = classfile.read_jar(write_jar(tmp_path / "old.jar", hierarchy_specs))
    new_jar = classfile.read_jar(
        write_jar(
            tmp_path / "new.jar",
            hierarchy_specs,
            member=lambda _o, n: {"mA": "xA", "mB": "xB", "mC": "xC"}.get(n, n),
        )
    )
    members = Members(classmap.build(old_jar, new_jar), use_order=False)
    for cls_name in (sup_name, sub_name):
        members.align(cls_name)
    members.override_families(target_name)
    paired = members.alignments[target_name].pairs.get(("m", "mA", "()V"))
    assert (paired == ("m", "xA", "()V")) is expected


def test_const_table_requires_owner_declaration_and_matches_descriptor(tmp_path):
    old_specs = [
        Spec("com/acme/Base", fields=[(0x19, "aA", "I")]),
        Spec("com/acme/Iface", access=0x601, fields=[(0x19, "iI", "J")]),
        Spec("com/acme/Child", super="com/acme/Base", interfaces=["com/acme/Iface"]),
        Spec("com/acme/Clash", fields=[(0x19, "aA", "I"), (0x19, "aA", "Ljava/lang/String;")]),
    ]
    new_specs = [
        Spec("com/acme/Base", fields=[(0x19, "xX", "I")]),
        Spec("com/acme/Iface", access=0x601, fields=[(0x19, "yY", "J")]),
        Spec("com/acme/Child", super="com/acme/Base", interfaces=["com/acme/Iface"]),
        Spec("com/acme/Clash", fields=[(0x19, "nI", "I"), (0x19, "nS", "Ljava/lang/String;")]),
    ]
    old_path = write_jar(tmp_path / "old.jar", old_specs)
    new_path = write_jar(tmp_path / "new.jar", new_specs)
    old_jar, new_jar = classfile.read_jar(old_path), classfile.read_jar(new_path)

    # Table field lookups match NativeHost.exactConstant: field must be declared on owner itself.
    inherited_table: table.Table = {
        "classes": {"child": "com.acme.Child"},
        "members": {
            "child.fromBase": {"owner": "child", "name": "aA", "desc": "I"},
            "child.fromIface": {"owner": "child", "name": "iI", "desc": "J"},
        },
    }
    assert table.resolve_errors(inherited_table, old_jar) == [
        "member child.fromBase: aAI does not resolve on its owner",
        "member child.fromIface: iIJ does not resolve on its owner",
    ]

    # Same-name fields with distinct descriptors on the owner resolve and map independently.
    clash_table: table.Table = {
        "classes": {"clash": "com.acme.Clash"},
        "members": {
            "clash.int": {"owner": "clash", "name": "aA", "desc": "I"},
            "clash.str": {"owner": "clash", "name": "aA", "desc": "Ljava/lang/String;"},
        },
    }
    assert table.resolve_errors(clash_table, old_jar) == []
    res = run_table(old_path, new_path, clash_table, use_order=False)
    assert res["errors"] == []
    assert res["table"]["members"] == {
        "clash.int": {"owner": "clash", "name": "nI", "desc": "I"},
        "clash.str": {"owner": "clash", "name": "nS", "desc": "Ljava/lang/String;"},
    }
    assert table.resolve_errors(res["table"], new_jar) == []


def test_const_resolution_uses_jvms_field_order_and_fails_closed_on_unmapped_or_changed_owner(tmp_path):
    old_specs = [
        Spec("com/acme/GrandBase", fields=[(0x19, "gG", "J"), (0x19, "bI", "Z")]),
        Spec("com/acme/BaseIface", access=0x601, fields=[(0x19, "bI", "Z")]),
        Spec(
            "com/acme/Base",
            super="com/acme/GrandBase",
            interfaces=["com/acme/BaseIface"],
            fields=[(0x19, "aA", "I"), (0x19, "sS", "D")],
        ),
        Spec("com/acme/SuperIface", access=0x601, fields=[(0x19, "sS", "D")]),
        Spec("com/acme/Iface", access=0x601, interfaces=["com/acme/SuperIface"], fields=[(0x19, "aA", "I")]),
        Spec("com/acme/Child", super="com/acme/Base", interfaces=["com/acme/Iface"]),
        Spec("com/acme/GoneSub", super="com/acme/Base"),
    ]
    new_specs = [
        Spec("com/acme/GrandBase", fields=[(0x19, "nG", "J"), (0x19, "nB", "Z")]),
        Spec("com/acme/BaseIface", access=0x601, fields=[(0x19, "nBI", "Z")]),
        Spec(
            "com/acme/Base",
            super="com/acme/GrandBase",
            interfaces=["com/acme/BaseIface"],
            fields=[(0x19, "xA", "I"), (0x19, "xS", "D")],
        ),
        Spec("com/acme/SuperIface", access=0x601, fields=[(0x19, "yS", "D")]),
        Spec("com/acme/Iface", access=0x601, interfaces=["com/acme/SuperIface"], fields=[(0x19, "yA", "I")]),
        Spec("com/acme/Child", super="com/acme/Base", interfaces=["com/acme/Iface"]),
    ]
    old_jar = classfile.read_jar(write_jar(tmp_path / "old.jar", old_specs))
    new_jar = classfile.read_jar(write_jar(tmp_path / "new.jar", new_specs))
    cm = classmap.build(old_jar, new_jar)
    mapper = Mapper(cm, Members(cm, use_order=False))

    # JVMS §5.4.3.2 / Class.getField order: owner -> direct superinterfaces recursively -> superclass.
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "aA", "I", "harness")) == (
        "com/acme/Iface",
        ("f", "aA", "I"),
    )
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "sS", "D", "harness")) == (
        "com/acme/SuperIface",
        ("f", "sS", "D"),
    )
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "bI", "Z", "harness")) == (
        "com/acme/BaseIface",
        ("f", "bI", "Z"),
    )
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "gG", "J", "harness")) == (
        "com/acme/GrandBase",
        ("f", "gG", "J"),
    )
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "aA", "", "harness")) == (
        "com/acme/Iface",
        ("f", "aA", "I"),
    )
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "aA", "D", "harness")) == (None, None)
    assert mapper.resolve(inventory.Symbol("CONST", "com/acme/Child", "missing", "", "harness")) == (None, None)

    mapped = mapper.map_all(
        [
            inventory.Symbol("CONST", "com/acme/Child", "aA", "I", "harness"),
            inventory.Symbol("CONST", "com/acme/GoneSub", "aA", "I", "harness"),
        ]
    )
    assert mapped["com.acme.Child.aA:I"]["old_decl"] == "com.acme.Iface"
    assert mapped["com.acme.Child.aA:I"]["new"] == "com.acme.Iface.yA:I"
    assert mapped["com.acme.Child.aA:I"]["status"] == "exact"

    # Unmapped lookup owner fails closed rather than substituting the declaring superclass.
    assert mapped["com.acme.GoneSub.aA:I"]["status"] == "uncertain"
    assert "owner com.acme.GoneSub unmapped" in mapped["com.acme.GoneSub.aA:I"]["evidence"]

    # New-jar resolution also uses JVMS §5.4.3.2 order: a new interface field shadowing a superclass field fails closed.
    shadowed_new = classfile.read_jar(
        write_jar(
            tmp_path / "shadowed_new.jar",
            [
                Spec("com/acme/GrandBase", fields=[(0x19, "nG", "J")]),
                Spec("com/acme/Base", super="com/acme/GrandBase"),
                Spec("com/acme/Iface", access=0x601, fields=[(0x19, "nG", "J")]),
                Spec("com/acme/Child", super="com/acme/Base", interfaces=["com/acme/Iface"]),
            ],
        )
    )
    cm_shadow = classmap.build(old_jar, shadowed_new)
    shadow_map = Mapper(cm_shadow, Members(cm_shadow, use_order=False)).map_all(
        [inventory.Symbol("CONST", "com/acme/Child", "gG", "J", "harness")]
    )
    assert shadow_map["com.acme.Child.gG:J"]["status"] == "uncertain"
    assert "RESOLUTION via com.acme.Child hits com/acme/Iface" in shadow_map["com.acme.Child.gG:J"]["evidence"]

    # Empty-desc CONST validates name-only resolution on new_owner: a differently-typed field of the same name shadows.
    name_shadow_old = classfile.read_jar(
        write_jar(
            tmp_path / "name_shadow_old.jar",
            [Spec("com/acme/Base", fields=[(0x19, "aA", "I")]), Spec("com/acme/Child", super="com/acme/Base")],
        )
    )
    name_shadow_new = classfile.read_jar(
        write_jar(
            tmp_path / "name_shadow_new.jar",
            [
                Spec("com/acme/Base", fields=[(0x19, "xA", "I")]),
                Spec("com/acme/Child", super="com/acme/Base", fields=[(0x19, "xA", "J")]),
            ],
        )
    )
    cm_name = classmap.build(name_shadow_old, name_shadow_new)
    name_map = Mapper(cm_name, Members(cm_name, use_order=False)).map_all(
        [
            inventory.Symbol("CONST", "com/acme/Child", "aA", "", "harness"),
            inventory.Symbol("CONST", "com/acme/Child", "aA", "I", "harness"),
        ]
    )
    assert name_map["com.acme.Child.aA:"]["status"] == "uncertain"
    assert "RESOLUTION via com.acme.Child hits com/acme/Child.xA:J" in name_map["com.acme.Child.aA:"]["evidence"]
    assert name_map["com.acme.Child.aA:I"]["status"] == "exact"
    assert name_map["com.acme.Child.aA:I"]["new"] == "com.acme.Base.xA:I"
