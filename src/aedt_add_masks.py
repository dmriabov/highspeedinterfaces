"""
aedt_add_masks.py — put IL/RL limit lines and eye masks from hs_masks.py onto AEDT reports
(HFSS, HFSS 3D Layout / SIwave-in-AEDT, Circuit). Requires PyAEDT:  pip install pyaedt

Place next to hs_masks.py (src/). Run from the AEDT Python console (Tools > Run Script) or an external Python with AEDT open.

Examples
--------
# IL + RL limit lines on a new S-parameter report in the active design
python aedt_add_masks.py il  PCIe5 --variant system_board --diff "Diff1,Diff2"

# Eye mask on an existing eye report in a Circuit design
python aedt_add_masks.py eye PCIe5 --report "Eye Diagram 1"

Notes
-----
* Differential ports must already be defined (Diff1 = input pair, Diff2 = output pair).
* IL is drawn as an upper bound on dB(S(Diff2,Diff1)) -> plotted as  -IL_max(f).
  RL is drawn as an upper bound on dB(S(Diff1,Diff1)) -> plotted as  -RL_min(f).
* Masks graded "C" are engineering envelopes — check the grade in hs_masks.py before sign-off.
"""
import argparse
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hs_masks as hm  # noqa: E402


def _app(version: str):
    try:
        import ansys.aedt.core as pyaedt  # PyAEDT >= 0.9
    except ImportError:
        import pyaedt  # older PyAEDT
    d = pyaedt.Desktop(version=version, new_desktop=False) if hasattr(pyaedt, "Desktop") else None
    # attach to the active design whatever its type
    proj = d.odesktop.GetActiveProject()
    des = proj.GetActiveDesign()
    dtype = des.GetDesignType()
    cls = {"HFSS": pyaedt.Hfss, "HFSS 3D Layout Design": pyaedt.Hfss3dLayout, "Circuit Design": pyaedt.Circuit}.get(dtype)
    if cls is None:
        raise SystemExit(f"Unsupported design type: {dtype}")
    return cls(project=proj.GetName(), design=des.GetName(), version=version, new_desktop=False)


def add_il_rl(app, key: str, variant: str, diff_in: str, diff_out: str):
    itf = hm.BY_KEY[key]
    mask = next(m for m in itf.il if m.variant == variant)
    if mask.il_nyq is None and mask.func is None:
        raise SystemExit(f"{key}/{variant}: IL value not public — fill it in hs_masks.py first")
    fg = hm.freq_grid(itf.f_nyq, n=61)
    il_y = [-mask.value(f, itf.f_nyq) for f in fg]

    sdd21 = f"dB(S({diff_out},{diff_in}))"
    sdd11 = f"dB(S({diff_in},{diff_in}))"
    rep = app.post.create_report(expressions=[sdd21], plot_name=f"{key} IL mask ({variant})")
    rpt = app.post.plots[-1] if hasattr(app.post, "plots") else None
    if rpt is not None and hasattr(rpt, "add_limit_line_from_points"):
        rpt.add_limit_line_from_points(fg, il_y, x_units="GHz", y_units="", y_axis="Y1")
    else:
        print("PyAEDT limit-line API not found; CSV export only.")

    if itf.rl:
        r = itf.rl[0]
        pts = [(f, -r.func(f)) for f in fg if not math.isnan(r.func(f))]
        app.post.create_report(expressions=[sdd11], plot_name=f"{key} RL mask")
        rpt2 = app.post.plots[-1] if hasattr(app.post, "plots") else None
        if rpt2 is not None and hasattr(rpt2, "add_limit_line_from_points"):
            rpt2.add_limit_line_from_points([p[0] for p in pts], [p[1] for p in pts], x_units="GHz", y_units="", y_axis="Y1")
    print(f"Done: {key}/{variant} (grade {mask.grade})")


def add_eye(app, key: str, report_name: str, mask_idx: int = 0):
    itf = hm.BY_KEY[key]
    e = itf.eye[mask_idx]
    v = e.vertices()
    if not v:
        raise SystemExit(f"{key}: eye mask values not public — fill in hs_masks.py first")
    ui_ns = 1.0 / (2 * itf.f_nyq)
    # AEDT eye masks are drawn in absolute time around the eye centre (0.5 UI)
    pts = [[(0.5 + t) * ui_ns, vv] for t, vv in v[:-1]]
    rpt = next((p for p in app.post.plots if p.plot_name == report_name), None)
    if rpt is None or not hasattr(rpt, "eye_mask"):
        raise SystemExit("Eye report not found or PyAEDT too old (needs report.eye_mask)")
    rpt.eye_mask(pts, x_units="ns", y_units="mV", enable_limits=False)
    print(f"Eye mask {e.name} ({e.grade}) added to {report_name}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["il", "eye"])
    ap.add_argument("key")
    ap.add_argument("--variant", default="channel")
    ap.add_argument("--diff", default="Diff1,Diff2")
    ap.add_argument("--report", default="Eye Diagram 1")
    ap.add_argument("--version", default="2025.2")
    a = ap.parse_args()
    app = _app(a.version)
    if a.mode == "il":
        di, do = a.diff.split(",")
        add_il_rl(app, a.key, a.variant, di, do)
    else:
        add_eye(app, a.key, a.report)
