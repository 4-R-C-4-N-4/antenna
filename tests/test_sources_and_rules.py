import ast
from pathlib import Path

from antenna.encoding import bits_to_str, msb_bits, pack_bits, str_to_bits, unpack_bits
from antenna.sources import OsEntropySource, SimulatedSenderSource

SRC = Path(__file__).resolve().parents[1] / "src" / "antenna"


def test_pack_unpack_vectors():
    bits = [1, 0, 1, 1, 0, 0, 0, 1, 1]
    assert pack_bits(bits) == b"\xb1\x80"
    assert unpack_bits(b"\xb1\x80", 9) == bits
    assert msb_bits(b"\x80\x7f\xff\x00") == [1, 0, 1, 0]
    assert str_to_bits(bits_to_str(bits)) == bits


def test_os_entropy_shape():
    bits = OsEntropySource().read_bits(64)
    assert len(bits) == 64 and set(bits) <= {0, 1}


def test_simulated_sender_extremes():
    s = SimulatedSenderSource(1.0, seed=1, declared=lambda: 1)
    assert s.read_bits(50) == [1] * 50
    s = SimulatedSenderSource(0.0, seed=1, declared=lambda: 1)
    assert s.read_bits(50) == [0] * 50


def _modules():
    for p in sorted(SRC.glob("*.py")):
        yield p.stem, ast.parse(p.read_text(), filename=str(p))


def _imports(tree) -> set[str]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module.split(".")[0])
    return out


def test_only_ui_and_doctor_import_tkinter():
    for name, tree in _modules():
        if "tkinter" in _imports(tree):
            assert name in ("ui_hold", "cli"), name


def test_engine_is_tk_free():
    tree = dict(_modules())["engine"]
    assert "tkinter" not in _imports(tree)


def test_no_network_in_phase0():
    for name, tree in _modules():
        assert not (_imports(tree) & {"socket", "urllib", "http", "requests"}), name


WRITE_ATTRS = {"write_bytes", "write_text", "truncate", "unlink", "rename", "write_new_file", "append_raw"}


def test_only_store_writes_files():
    for name, tree in _modules():
        if name == "store":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Name) and f.id == "open":
                    mode = node.args[1] if len(node.args) > 1 else next(
                        (k.value for k in node.keywords if k.arg == "mode"), None
                    )
                    m = mode.value if isinstance(mode, ast.Constant) else "r"
                    assert not set(m) & set("wax+"), f"{name}: open(..., {m!r})"
                if isinstance(f, ast.Attribute) and f.attr in WRITE_ATTRS:
                    # dd.truncate / dd.write_new_file etc. are store methods called via DataDir
                    owner = f.value
                    is_datadir = isinstance(owner, ast.Name) and owner.id in ("dd", "self")
                    # only DataDir helpers (defined in store.py) may be called, via `dd`
                    assert is_datadir and owner.id == "dd", f"{name}: .{f.attr}()"
