import hashlib

from desk.lake.verify import verify


def test_verify_detects_missing_and_mismatch(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    (root / "a.csv").write_bytes(b"x,y\n1,2\n")
    (root / "b.csv").write_bytes(b"tampered")
    good = hashlib.sha256(b"x,y\n1,2\n").hexdigest()
    man = tmp_path / "MANIFEST.sha256"
    man.write_text(f"{good}  a.csv\n{good}  b.csv\n{good}  sub/missing.csv\n")
    res = verify(man, root)
    assert (res.total, res.passed, res.missing, res.mismatched) == (3, 1, ["sub/missing.csv"], ["b.csv"])
    assert not res.ok
