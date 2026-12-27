#!/usr/bin/env python3
"""Offline unit tests for guest/origin_api.py pure-Python helpers.

Runs on the HOST (no Origin, no Windows) -- the guest module is importable
because all COM/win32 imports are function-local. Covers the failure
classes that bit real deliveries: project_open verifying the WRONG file,
CSV validation false positives/negatives, and the closed-form linear fit.
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "guest"))
import origin_api  # noqa: E402


def test_open_matches():
    # (path, inv, local_path, monkeypatched titles, expected)
    cases = [
        # real 2026 frame title: "<local copy name> - <dir> - OriginPro 2026"
        ("/u/alpha.opju", {"books": ["Book1"]},
         r"C:\OriginProjects\alpha_004500.opju",
         ["OriginPro 2026 - UNTITLED",
          r"alpha_004500.opju - C:\OriginProjects\ - OriginPro 2026"],
         True),
        # no evidence -> no verification
        ("/u/beta.opju", {"books": []}, None, [], False),
        # book short name equal to stem
        ("/x/fig5a.opju", {"books": ["fig5a", "Book1"]}, None, [], True),
        # THE observed session-restore false positive: asked fig5a,
        # window shows fig5a_easy -- substring matching would say "verified"
        ("/x/fig5a.opju", {"books": []}, None,
         [r"fig5a_easy.opju - C:\OriginProjects\ - OriginPro 2026"], False),
        # the actually-requested file does verify
        ("/x/fig5a_easy.opju", {"books": []}, None,
         [r"fig5a_easy.opju - C:\OriginProjects\ - OriginPro 2026"], True),
        # swapped-in different file -> must fail
        ("/x/fig5a_easy.opju", {"books": ["Book1"]}, None,
         ["fig5a_intermediate.opju - OriginPro 2026"], False),
        # full path in the title still matches the file name segment
        ("/x/gamma.opju", {"books": []}, None,
         [r"C:\Users\dfan\x\gamma.opju - OriginPro 2026"], True),
    ]
    for path, inv, local, titles, expected in cases:
        origin_api._origin_window_titles = lambda t=titles: list(t)
        ok, why = origin_api._open_matches(path, inv, local)
        assert ok == expected, "path=%r got %r (%s)" % (path, ok, why)
    print("PASS test_open_matches (7 cases incl. fig5a false-positive)")


def test_validate_csv():
    def vf(text, name="t.csv"):
        p = os.path.join(tempfile.mkdtemp(), name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return origin_api._validate_csv(p)

    # RFC4180 quoted newlines: one record, must NOT flag ragged, MUST warn
    e, w, s = vf('sample,note,value\nS1,"line one\nline two",1.5\n'
                 'S2,"x, y",2.5\nS3,plain,3.5\n')
    assert not e, e
    assert any("newlines" in x for x in w), w
    assert s["arities"] == {3: 3}, s

    # titled numeric CSV: header must not count as a "mixed" column
    e, w, s = vf('a,b\n1,2\n3,4\n5,6\n')
    assert not e and not w, (e, w)

    # ragged data rows still rejected (the fig1e failure class)
    e, w, s = vf('a,b\nx,y,z\n1,2\n')
    assert e and "ragged" in e[0], e

    # whitespace .dat with comments (MD/XRD flavor)
    e, w, s = vf('# r g\n0.1 0.5\n0.2 0.7\n0.3 0.9\n', name="t.dat")
    assert not e and not w, (e, w)
    assert s["arities"] == {2: 3}, s

    # genuinely mixed text/numeric data column warns, text label col does not
    e, w, s = vf('label,val\nred,1.0\nblue,2.0\ngreen,<LOD>\n')
    assert not e and any("mixed" in x and "col2" in x for x in w), (e, w)

    # semicolon dialect
    e, w, s = vf('a;b\n1;2\n3;4\n')
    assert not e and not w, (e, w)
    print("PASS test_validate_csv (7 cases)")


def test_linfit():
    xs = [1.0, 2.0, 3.0, 4.0]
    ys = [3.0, 5.0, 7.0, 9.0]          # exact y = 2x + 1
    slope, icpt, r, r2, n = origin_api._linfit(xs, ys)
    assert abs(slope - 2.0) < 1e-9 and abs(icpt - 1.0) < 1e-9
    assert abs(r2 - 1.0) < 1e-9 and n == 4
    # noisy data against a closed-form reference
    xs2 = [0.0, 1.0, 2.0, 3.0, 4.0]
    ys2 = [0.2, 1.1, 1.9, 3.2, 3.8]
    mx = sum(xs2) / 5
    my = sum(ys2) / 5
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs2, ys2))
    sxx = sum((a - mx) ** 2 for a in xs2)
    ref = sxy / sxx
    slope2, _, _, _, n2 = origin_api._linfit(xs2, ys2)
    assert abs(slope2 - ref) < 1e-12 and n2 == 5
    try:
        origin_api._linfit([1.0, 1.0], [2.0, 3.0])   # zero X variance
        raise AssertionError("zero-variance X must raise")
    except ValueError:
        pass
    print("PASS test_linfit (3 cases)")


def test_symbol_shape_and_fit_tables():
    # symbol_shape: names, int codes, "auto" rotation, rejections
    assert origin_api._resolve_symbol_shape("circle") == 2
    assert origin_api._resolve_symbol_shape("SQUARE") == 1
    assert origin_api._resolve_symbol_shape(7) == 7
    assert origin_api._resolve_symbol_shape(None) is None
    assert [origin_api._resolve_symbol_shape("auto", i)
            for i in range(7)] == [2, 1, 3, 4, 5, 6, 7]   # auto order
    for bad in ("star", 8, -1, True):
        try:
            origin_api._resolve_symbol_shape(bad)
            raise AssertionError("%r must raise" % (bad,))
        except ValueError:
            pass
    # every FIT_FUNCTIONS entry: non-empty unique canonical param names;
    # tick_dir codes exactly the probe-verified 1/2/3
    for fn, params in origin_api.FIT_FUNCTIONS.items():
        assert params and len(set(params)) == len(params), (fn, params)
    assert origin_api.TICK_DIR_CODES == {"in": 1, "out": 2, "both": 3}
    assert origin_api.SYMBOL_SHAPE_CODES["none"] == 0
    print("PASS test_symbol_shape_and_fit_tables (3 groups)")


if __name__ == "__main__":
    test_open_matches()
    test_validate_csv()
    test_linfit()
    test_symbol_shape_and_fit_tables()
    print("ALL UNIT TESTS PASS")
