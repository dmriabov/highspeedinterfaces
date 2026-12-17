"""
hs_masks.py — IL / RL / eye-mask library for high-speed interfaces.

Author: Dmitry Ryabov (Вулкан EDA), 2026-12-17. License: MIT.

Conventions
-----------
* Frequencies in GHz. Loss values are POSITIVE dB (IL = -SDD21 dB, RL = -SDD11 dB).
  A channel passes the IL mask when measured IL(f) <= IL_max(f),
  and passes the RL mask when measured RL(f) >= RL_min(f).
* Every mask carries a confidence grade:
    A = value confirmed in a public source during research (link in `src`)
    B = value from the spec as commonly published; verify against the spec table cited in `ref`
    C = engineering envelope (shape and/or value derived, not a normative spec line)
* Eye masks: vertices (t [UI], v [mV]) relative to the eye centre (t=0, v=0),
  differential, measured where `ref_point` says (usually after reference CTLE/DFE).

Usage
-----
    python hs_masks.py export  out_dir          # CSV/JSON/PNG for all masks
    python hs_masks.py check   file.s4p PCIe5 [--variant channel] [--ports 1,3,2,4]
    python hs_masks.py list
"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from dataclasses import dataclass, field, asdict
from typing import Callable, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Generic shapes
# ---------------------------------------------------------------------------

def loss_shape(il_nyq: float, f_nyq: float, k_skin: float = 0.3) -> Callable[[float], float]:
    """Envelope IL(f) = IL_nyq * (k*sqrt(f/fn) + (1-k)*(f/fn)). Grade C shape anchored at Nyquist."""
    def il(f: float) -> float:
        x = max(f, 1e-6) / f_nyq
        return il_nyq * (k_skin * math.sqrt(x) + (1.0 - k_skin) * x)
    return il


def piecewise_rl(segments: Sequence[Tuple[float, float, Callable[[float], float]]]) -> Callable[[float], float]:
    """segments = [(f_lo, f_hi, func(f) -> RL_min dB), ...]; outside range -> NaN (no requirement)."""
    def rl(f: float) -> float:
        for lo, hi, fn in segments:
            if lo <= f <= hi:
                return fn(f)
        return float("nan")
    return rl


def const(v: float) -> Callable[[float], float]:
    return lambda f: v


def log_slope(a: float, b: float, f0: float) -> Callable[[float], float]:
    """RL = a - b*log10(f/f0)"""
    return lambda f: a - b * math.log10(f / f0)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class ILMask:
    variant: str            # channel / system_board / aic / package / connector / cable / host / module ...
    il_nyq: Optional[float]  # dB at f_nyq (None = not public)
    grade: str
    note: str = ""
    func: Optional[Callable[[float], float]] = field(default=None, repr=False)

    def value(self, f: float, f_nyq: float) -> float:
        if self.func is not None:
            return self.func(f)
        if self.il_nyq is None:
            return float("nan")
        return loss_shape(self.il_nyq, f_nyq)(f)


@dataclass
class RLMask:
    name: str
    grade: str
    func: Callable[[float], float] = field(repr=False)
    f_range: Tuple[float, float] = (0.05, 20.0)
    note: str = ""


@dataclass
class EyeMask:
    name: str
    shape: str                    # diamond / hexagon / rectangle / pam4-diamond
    ew_ui: Optional[float]        # full width at centre line
    eh_mv: Optional[float]        # full height at centre time
    ber: str
    ref_point: str
    grade: str
    x2_ui: Optional[float] = None  # hexagon flat-top half-width (UI) — only for hexagon
    note: str = ""

    def vertices(self) -> List[Tuple[float, float]]:
        if self.ew_ui is None or self.eh_mv is None:
            return []
        w, h = self.ew_ui / 2.0, self.eh_mv / 2.0
        if self.shape in ("diamond", "pam4-diamond"):
            return [(-w, 0), (0, h), (w, 0), (0, -h), (-w, 0)]
        if self.shape == "rectangle":
            return [(-w, -h), (-w, h), (w, h), (w, -h), (-w, -h)]
        if self.shape == "hexagon":
            x2 = self.x2_ui if self.x2_ui is not None else w / 2
            return [(-w, 0), (-x2, h), (x2, h), (w, 0), (x2, -h), (-x2, -h), (-w, 0)]
        raise ValueError(self.shape)


@dataclass
class Interface:
    key: str
    family: str
    name: str
    rate: str
    modulation: str
    f_nyq: float                  # GHz
    spec: str                     # latest spec revision + year
    spec_year: int
    link: str
    z_diff: str
    il: List[ILMask]
    rl: List[RLMask]
    eye: List[EyeMask]
    rules: List[str]
    src: List[str] = field(default_factory=list)
    notes: str = ""


# ---------------------------------------------------------------------------
# RL templates (positive dB)
# ---------------------------------------------------------------------------

RL_IEEE_93 = piecewise_rl([          # 802.3bj Cl.93 Tx/Rx diff RL (also 92/94 family)
    (0.05, 4.1, lambda f: 12.05 - f),
    (4.1, 19.0, log_slope(6.5, 13.33, 5.5)),
])
RL_IEEE_72 = piecewise_rl([          # 10GBASE-KR Tx diff output RL, 72.7.1.5
    (0.05, 2.5, const(9.0)),
    (2.5, 7.5, log_slope(9.0, 12.0, 2.5)),
])
RL_SFI_HOST = piecewise_rl([         # SFF-8431/8418 host SDD22 at B (approx.)
    (0.01, 2.0, const(12.0)),
    (2.0, 11.1, log_slope(6.68, 12.1, 5.5)),
])
RL_CAUI4_C2M = piecewise_rl([        # 802.3bm 83E host/module diff RL (approx.)
    (0.01, 8.0, lambda f: 9.5 - 0.37 * f),
    (8.0, 19.0, log_slope(4.75, 7.4, 14.0)),
])


def rl_pcie(f_nyq: float) -> Callable[[float], float]:
    """PCIe Base Tx/Rx package-pin diff RL template — grade B/C (verify per gen in Base spec 8.x)."""
    return piecewise_rl([
        (0.05, f_nyq / 4, const(10.0)),
        (f_nyq / 4, f_nyq / 2, const(8.0)),
        (f_nyq / 2, f_nyq, const(6.0)),
    ])


def rl_flat(levels: Sequence[Tuple[float, float, float]]) -> Callable[[float], float]:
    return piecewise_rl([(lo, hi, const(v)) for lo, hi, v in levels])


# Common design rules
R_DIFF = "Diff pair: continuous reference plane, no splits; layer transitions with GND stitching vias nearby (≤ 30–40 mil)"
R_STUB = "Via stub: back-drill to ≤ 10 mil (≥ 25 Gbps), ≤ 15–20 mil (10–16 Gbps)"
R_WEAVE = "Fiber weave: 2116/1078/1067 spread glass or 10–15° trace rotation"
R_ANTIPAD = "Antipads under AC caps and connector pads — cut-out in 1–2 adjacent layers, tune impedance in 3D (HFSS)"


# ---------------------------------------------------------------------------
# Interface database
# ---------------------------------------------------------------------------

def _pcie(gen: int) -> Interface:
    d = {
        3: dict(rate="8 GT/s", f=4.0, mod="NRZ 128b/130b", total=23.5, seg=dict(package=3.5, system_board=13, connector=0.5, aic=6.5),
                eye=EyeMask("Rx after ref. CTLE/DFE", "diamond", 0.30, 25, "1e-12", "Rx die (post-EQ, SigTest/SeaSim)", "A"),
                spec="PCIe Base 3.0 (2010)", year=2010, z="85 Ω ±10% (CEM: 85 Ω), 100 Ω acceptable"),
        4: dict(rate="16 GT/s", f=8.0, mod="NRZ 128b/130b", total=28.0, seg=dict(package=5, system_board=14, connector=0.5, aic=8.5),
                eye=EyeMask("Rx after ref. CTLE/DFE", "diamond", 0.30, 15, "1e-12", "Rx die (post-EQ)", "A"),
                spec="PCIe Base 4.0 (2017)", year=2017, z="85 Ω ±10%"),
        5: dict(rate="32 GT/s", f=16.0, mod="NRZ 128b/130b, precoding", total=36.0, seg=dict(package=9, system_board=16, connector=1.5, aic=9.5),
                eye=EyeMask("Rx after ref. CTLE/DFE", "diamond", 0.30, 15, "1e-12", "Rx die (post-EQ)", "A"),
                spec="PCIe Base 5.0 (2019); CEM 5.0", year=2019, z="85 Ω ±10% (±7% recommended)"),
        6: dict(rate="64 GT/s", f=16.0, mod="PAM4 + FLIT/FEC", total=32.0, seg=dict(root_complex_side=23.5, system_board=15.7, non_rc_side_aic=8.5, ep_package=4.6),
                eye=EyeMask("Rx PAM4 per eye (x3)", "pam4-diamond", 0.10, 6, "1e-6 FBER", "Rx die (post-EQ, 16-tap DFE)", "A",
                            note="EW 3.125 ps = 0.1 UI, EH 6 mV per eye (top eye in tests)"),
                spec="PCIe Base 6.0 (2022), 6.0.1; CEM 6.0", year=2022, z="85 Ω ±7–10%"),
    }[gen]
    il = [ILMask("channel", d["total"], "A", "bump-to-bump / pad-to-pad, full budget")]
    for k, v in d["seg"].items():
        il.append(ILMask(k, float(v), "A", "budget allocation (typical platform + CEM AIC)"))
    il.append(ILMask("channel_design_target", round(d["total"] * 0.9, 2), "C", "−10% margin for T/RH (Tek: ±10% IL variation)"))
    rules = [
        f"Impedance: {d['z']}",
        "Intra-pair skew: ≤ 5 mil (≈ 1 ps) static, compensate near the source of mismatch" if gen >= 5 else "Intra-pair skew: ≤ 5 mil",
        "Lane-to-lane skew: not critical (lane deskew), keep ≤ 1–2 inch",
        "TX AC caps: 176–265 nF (Gen3–Gen5), 0201/01005, symmetric, near TX or connector" if gen >= 3 else "",
        "Pair spacing: ≥ 3–4W (TX↔RX ≥ 5W or different layers), NEXT/FEXT ≤ −40/−35 dB at Nyquist",
        "Material: Gen3–4 mid-loss (Df≈0.008–0.012), Gen5 low-loss (Megtron 6 / Tachyon 100G), Gen6 ultra-low-loss (M7N/M8)",
        R_STUB, R_WEAVE, R_ANTIPAD,
        "Retimer/redriver if computed IL > budget or COM/SeaSim EH < mask",
        "Verification: SeaSim/Phoenix (PCI-SIG) or IBIS-AMI in SystemSI/ADS/HyperLynx, statistical eye at BER 1e-12 (Gen6: FBER 1e-6)",
    ]
    return Interface(
        key=f"PCIe{gen}", family="PCIe", name=f"PCI Express Gen{gen}", rate=d["rate"], modulation=d["mod"], f_nyq=d["f"],
        spec=d["spec"] + "; latest family revision — PCIe 7.0 (June 2025)", spec_year=d["year"],
        link="https://pcisig.com/specifications", z_diff=d["z"], il=il,
        rl=[RLMask("Tx/Rx diff RL (template)", "B", rl_pcie(d["f"]), (0.05, d["f"]), "verify against the Base spec Tx/Rx RL table for your data rate")],
        eye=[d["eye"]], rules=[r for r in rules if r],
        src=["https://www.ti.com/lit/an/snla426/snla426.pdf", "https://www.tek.com/en/documents/whitepaper/pcie-6-phy-validation",
             "https://www.asteralabs.com/insights/pci-express-5-0-architecture-channel-insertion-loss-budget/"],
    )


def _db() -> List[Interface]:
    out: List[Interface] = [_pcie(g) for g in (3, 4, 5, 6)]

    out.append(Interface(
        key="PCIe7", family="PCIe", name="PCI Express Gen7", rate="128 GT/s", modulation="PAM4", f_nyq=32.0,
        spec="PCIe Base 7.0 v1.0 (June 2025)", spec_year=2025, link="https://pcisig.com/specifications", z_diff="85 Ω ±7%",
        il=[ILMask("channel", None, "C", "budget is in the member-only spec; mask not built — fill from Base 7.0 §8")],
        rl=[], eye=[EyeMask("Rx PAM4", "pam4-diamond", None, None, "FBER", "Rx die", "C", note="fill from Base 7.0")],
        rules=["Ultra-low-loss (Df ≤ 0.0015), HVLP/HVLP4 copper, back-drill ≤ 6–8 mil, optics/cable (CopprLink) for long reach"],
        src=["https://www.businesswire.com/news/home/20250611299049/en"]))

    # ---------------- USB ----------------
    out.append(Interface(
        key="USB3_Gen2", family="USB", name="USB 3.2 Gen 2 (SuperSpeed+ 10 Gb/s)", rate="10 Gb/s", modulation="NRZ 128b/132b", f_nyq=5.0,
        spec="USB 3.2 Rev 1.1 (2022)", spec_year=2022, link="https://www.usb.org/document-library/usb-32-revision-11-june-2022", z_diff="90 Ω ±10%",
        il=[ILMask("channel", 23.0, "A", "host 8.5 + cable 6 + device 8.5 @5 GHz"),
            ILMask("host", 8.5, "A", "die → receptacle, incl. package and AC cap"),
            ILMask("cable", 6.0, "A", "mated cable assembly"),
            ILMask("device", 8.5, "A", "receptacle → die"),
            ILMask("host_design_target", 7.5, "C", "≈1 dB margin for redriver/ESD")],
        rl=[RLMask("Rx/Tx diff RL (template)", "B", rl_flat([(0.05, 1.25, 10.0), (1.25, 5.0, 7.0)]), (0.05, 5.0), "verify against USB 3.2 §6")],
        eye=[EyeMask("TP1 far-end, ref CTLE", "diamond", 0.48, 70, "1e-12", "TP1 after compliance channel + ref CTLE", "A", note="EW 48 ps, EH 70 mV")],
        rules=["Impedance 90 Ω ±10% (85 Ω acceptable)", "Intra-pair skew ≤ 5 mil (≈ 0.7 ps)",
               "TX AC cap: 75–265 nF (typically 220 nF 0201)", "ESD: ≤ 0.3 pF, on-line without stubs (flow-through)",
               "Type-C: antipad compensation under connector pins, A/B orientation symmetry, mux/redriver close to the connector",
               R_STUB],
        src=["https://www.synopsys.com/blogs/chip-design/usb3-2-cable-length-water-delivery.html"]))

    out.append(Interface(
        key="USB3_Gen1", family="USB", name="USB 3.2 Gen 1 (5 Gb/s)", rate="5 Gb/s", modulation="NRZ 8b/10b", f_nyq=2.5,
        spec="USB 3.2 Rev 1.1 (2022)", spec_year=2022, link="https://www.usb.org/document-library/usb-32-revision-11-june-2022", z_diff="90 Ω ±10%",
        il=[ILMask("host", 6.5, "C", "estimate: same host/cable/device split; verify against USB 3.2 §6.7 reference channel")],
        rl=[RLMask("Rx/Tx diff RL (template)", "B", rl_flat([(0.05, 1.25, 10.0), (1.25, 2.5, 6.0)]), (0.05, 2.5))],
        eye=[EyeMask("TP1 far-end, ref CTLE", "diamond", 0.34, 100, "1e-12", "TP1 + ref CTLE", "A", note="EH ≥ 100 mV; EW = 1 − TJ(0.66 UI)")],
        rules=["Same rules as Gen2; mid-loss FR-4 acceptable"]))

    out.append(Interface(
        key="USB4_Gen4", family="USB", name="USB4 v2.0 Gen 4 (80 Gb/s, PAM3)", rate="25.6 GBd / 40 Gb/s per lane", modulation="PAM3 11b/7t + FEC", f_nyq=12.8,
        spec="USB4 v2.0 (2022, updates 2024–2025)", spec_year=2022, link="https://www.usb.org/document-library/usb4r-specification-v20", z_diff="85 Ω ±10%",
        il=[ILMask("channel", 29.0, "B", "≈29 dB full channel incl. packages (IBIS Summit 2023); verify against USB4 v2 Electrical §3")],
        rl=[], eye=[EyeMask("PAM3 Rx", "pam4-diamond", None, None, "TER", "TP3'", "C", note="PAM3 mask — fill from Gen4 CTS")],
        rules=["Low ESD/connector RL is critical (IRL is a normative test)", "Low-loss material on host, traces to connector ≤ 2–3 inch or a retimer",
               "Intra-pair skew ≤ 0.5 ps after compensation", R_STUB],
        src=["https://www.ibis.org/summits/feb23/rao.pdf", "https://graniteriverlabs.com/en-us/technical-blog/usb4-80-cio80"]))

    # ---------------- Ethernet (IEEE 802.3) ----------------
    eth = [
        ("10GBASE-KR", "10.3125 Gb/s", "NRZ", 5.15625, 25.0, "C", "802.3 Annex 69B (informative), Cl.72", 2022,
         [RL_IEEE_72], None),
        ("100GBASE-KR4", "25.78 Gb/s ×4", "NRZ RS-FEC", 12.89, 35.0, "B", "802.3bj Cl.93 + COM ≥ 3 dB, ERL", 2014, [RL_IEEE_93], None),
        ("50GBASE-KR", "26.56 GBd", "PAM4", 13.28, 30.0, "B", "802.3cd Cl.137, COM ≥ 3 dB", 2018, [], None),
        ("100GBASE-KR1", "53.125 GBd", "PAM4", 26.56, 28.0, "A", "802.3ck Cl.163, COM ≥ 3 dB, ERL", 2022, [], None),
        ("200GBASE-KR1", "106.25 GBd", "PAM4", 53.125, 40.0, "A", "802.3dj (die-to-die), COM", 2026, [], None),
    ]
    for key, rate, mod, fn, il, grade, ref, yr, rls, _ in eth:
        out.append(Interface(
            key=key, family="Ethernet", name=key + " backplane", rate=rate, modulation=mod, f_nyq=fn,
            spec=f"IEEE {ref}; base IEEE 802.3-2022, latest amendment 802.3dj-2026 (9 Dec 2026)", spec_year=yr,
            link="https://ieeexplore.ieee.org/browse/standards/get-program/page/series?id=68", z_diff="100 Ω ±10% (93 Ω in COM models)",
            il=[ILMask("channel", il, grade, "TP0–TP5 (bump-to-bump); compliance via COM/ERL, IL is a guide"),
                ILMask("channel_design_target", round(il * 0.9, 2), "C", "−10% margin")],
            rl=[RLMask("Tx/Rx diff RL", "B", f, (0.05, min(19.0, 1.5 * fn))) for f in rls],
            eye=[], rules=["Compliance via COM (Channel Operating Margin) ≥ 3 dB and ERL — run the IEEE MATLAB COM script on S-parameters (thru + all NEXT/FEXT)",
                           "Impedance 100 Ω ±10% (for 100G/200G per lane target 92–95 Ω on board)",
                           "Minimise ICN/ILD: no resonances up to 1.5×fN", R_STUB, R_WEAVE, R_ANTIPAD],
            src=["https://grouper.ieee.org/groups/802/3/dj/projdoc/objectives_P802d3dj_240314.pdf",
                 "https://grouper.ieee.org/groups/802/3/ck/public/19_09/diminico_3ck_01_0919.pdf"]))

    out.append(Interface(
        key="100GBASE-CR1", family="Ethernet", name="100GBASE-CR1 / 400GBASE-CR4 (DAC, QSFP-DD/OSFP)", rate="53.125 GBd", modulation="PAM4", f_nyq=26.56,
        spec="IEEE 802.3ck-2022 Cl.162", spec_year=2022, link="https://standards.ieee.org/ieee/802.3ck/10014/", z_diff="100 Ω",
        il=[ILMask("channel", 28.5, "A", "= 2×(host 6.875 + MTF/connector 1.6) + 11.55"),
            ILMask("host", 6.875, "A", "host PCB: die → connector pad"),
            ILMask("cable_assembly_max", 19.75, "A", "cable assembly, max"),
            ILMask("cable_assembly_min", 11.15, "A", "cable assembly, min (lower bound!)"),
            ILMask("mcb_pcb", 2.3, "A", "Module Compliance Board PCB")],
        rl=[], eye=[], rules=["COM ≥ 3 dB and ERL are normative", "Host trace ≤ ~4–5 inch on M7/M8 to the connector", R_STUB],
        src=["https://grouper.ieee.org/groups/802/3/ck/public/19_11/diminico_3ck_01_1119.pdf"]))

    # ---------------- Pluggables: SFP / QSFP / OSFP ----------------
    out.append(Interface(
        key="SFPplus_SFI", family="Pluggable", name="SFP+ (SFI, 10G host-to-module)", rate="10.3125 Gb/s", modulation="NRZ", f_nyq=5.156,
        spec="SFF-8418 Rev 1.4 (2015) (formerly SFF-8431 4.1, 2009/2013)", spec_year=2015, link="https://www.snia.org/technology-communities/sff/specifications", z_diff="100 Ω ±10%",
        il=[ILMask("host_pcb", 3.5, "B", "host PCB guide (analogous to 802.3ba nPPI: 5.3 dB incl. HCB 1.3 + connector 0.5)"),
            ILMask("host_incl_hcb", 5.3, "B", "host + HCB + connector (nPPI)")],
        rl=[RLMask("Host SDD22 at B", "B", RL_SFI_HOST, (0.01, 11.1))],
        eye=[EyeMask("Host Tx at B (SFI)", "hexagon", 0.76, 190, "1e-12", "Point B (HCB)", "B", x2_ui=0.17,
                     note="X1=0.12 UI, X2=0.33 UI, Y1=95 mV, Y2=350 mV — verify against SFF-8418 host Tx table")],
        rules=["Impedance 100 Ω ±10%", "100 nF AC cap on module side (inside SFP+), host DC/AC per PHY",
               "Separate TX and RX pairs; solid GND under the cage", R_ANTIPAD]))

    out.append(Interface(
        key="SFP28_QSFP28_C2M", family="Pluggable", name="SFP28 / QSFP28 (25GAUI / CAUI-4 C2M)", rate="25.78 Gb/s", modulation="NRZ", f_nyq=12.89,
        spec="IEEE 802.3bm Annex 83E / 802.3by Annex 109B; OIF CEI-28G-VSR; SFF-8402/8665", spec_year=2015,
        link="https://www.oiforum.com/technical-work/current-oif-implementation-agreements-ias/", z_diff="100 Ω ±10%",
        il=[ILMask("host_channel", 10.0, "B", "CEI-28G-VSR: ≈10 dB @14 GHz die → connector; verify 83E (host ≈ 7.4 dB PCB + HCB)")],
        rl=[RLMask("Host/module diff RL", "B", RL_CAUI4_C2M, (0.01, 19.0))],
        eye=[EyeMask("Host output (TP1a)", "diamond", 0.46, 95, "1e-15", "TP1a, ref CTLE", "B"),
             EyeMask("Module output (TP4)", "diamond", 0.57, 228, "1e-15", "TP4", "B")],
        rules=["Host traces ≤ 5–7 inch on Megtron 6", "TX/RX pairs on different layers or with a GND via fence", R_STUB, R_ANTIPAD]))

    out.append(Interface(
        key="QSFPDD_OSFP_112G_C2M", family="Pluggable", name="QSFP-DD / OSFP 112G (100GAUI-1 C2M)", rate="53.125 GBd", modulation="PAM4", f_nyq=26.56,
        spec="IEEE 802.3ck Annex 120G; OIF CEI-112G-VSR (CEI-5.0, 2022); QSFP-DD MSA / OSFP MSA", spec_year=2022,
        link="https://www.qsfp-dd.com/specification/", z_diff="100 Ω (target 92–95 Ω)",
        il=[ILMask("host_channel", 16.0, "A", "CEI-112G-VSR ≈16 dB die → connector (incl. package)"),
            ILMask("host_design_target", 14.4, "C", "−10%")],
        rl=[], eye=[EyeMask("Host output (TP1a) PAM4", "pam4-diamond", None, 15, "1e-6", "TP1a, ref CTLE", "C",
                            note="specified as EH + VEC ≤ 12 dB; verify 120G tables")],
        rules=["M7N/M8, HVLP, back-drill ≤ 8 mil", "Cage connector: 3D model in HFSS, ERL ≥ limit", "Fly-over (near-chip) cable for reach > ~6 inch"]))

    out.append(Interface(
        key="OSFP_224G_C2M", family="Pluggable", name="OSFP / QSFP-DD 224G (200GAUI-1 C2M)", rate="106.25 GBd", modulation="PAM4", f_nyq=53.125,
        spec="IEEE 802.3dj-2026; OIF CEI-224G-VSR (in progress)", spec_year=2026, link="https://www.osfpmsa.org/specification.html", z_diff="100 Ω (target 92–95 Ω)",
        il=[ILMask("host_channel", None, "C", "fill from 802.3dj Annex 176 / CEI-224G-VSR")], rl=[], eye=[],
        rules=["Practically only CPC/near-package cable or CPO; PCB trace ≤ 1–2 inch", "Df ≤ 0.0012 (M8/M9 class), HVLP4"]))

    # ---------------- OIF CEI ----------------
    for key, rate, fn, il, grade, ia, yr in [
        ("CEI-56G-LR-PAM4", "56 Gb/s", 14.0, 30.0, "B", "CEI-4.0 (2017)", 2017),
        ("CEI-112G-LR-PAM4", "112 Gb/s", 26.56, 28.0, "B", "CEI-5.0 (2022)", 2022),
        ("CEI-112G-VSR-PAM4", "112 Gb/s", 26.56, 16.0, "A", "CEI-5.0 (2022)", 2022),
        ("CEI-224G-LR-PAM4", "224 Gb/s", 56.0, 40.0, "A", "CEI-6.0 (2026)", 2026),
    ]:
        out.append(Interface(
            key=key, family="OIF CEI", name=key, rate=rate, modulation="PAM4", f_nyq=fn, spec=f"OIF {ia}", spec_year=yr,
            link="https://www.oiforum.com/technical-work/current-oif-implementation-agreements-ias/", z_diff="100 Ω",
            il=[ILMask("channel", il, grade, "die-to-die (incl. packages); compliance via COM")], rl=[], eye=[],
            rules=["Same as IEEE equivalent: COM, ERL, ICN"],
            src=["https://oiforum.com/wp-content/uploads/OIF_CEI-112G-Linear_and_CEI-224G_Interop_Demo_ECOC2024.pdf"]))

    # ---------------- JESD204 ----------------
    out.append(Interface(
        key="JESD204C", family="JESD204", name="JESD204C (Class C-S / C-M / C-R)", rate="up to 32 Gb/s", modulation="NRZ 64b/66b", f_nyq=16.0,
        spec="JESD204C (2017), C.01; current revision JESD204D (Dec 2023)", spec_year=2023, link="https://www.jedec.org/standards-documents/docs/jesd204c",
        z_diff="100 Ω ±10%",
        il=[ILMask("C-S", 8.0, "C", "short channel (estimate) — verify JESD204C PHY class table"),
            ILMask("C-M", 20.0, "C", "medium channel (estimate)"),
            ILMask("C-R", None, "C", "reflective channel — JCOM only")],
        rl=[], eye=[EyeMask("Rx (JCOM)", "diamond", None, None, "1e-15", "Rx", "C", note="compliance by JCOM ≥ 3 dB")],
        rules=["Minimum ADC↔FPGA trace length, no connectors for C-S", "SYSREF/DEVCLK: length-matched, jitter < 100 fs RMS",
               "100 nF 0201 AC cap at the receiver", R_STUB]))
    out.append(Interface(
        key="JESD204B", family="JESD204", name="JESD204B (LV-OIF-11G-SR)", rate="up to 12.5 Gb/s", modulation="NRZ 8b/10b", f_nyq=6.25,
        spec="JESD204B.01 (2012)", spec_year=2012, link="https://www.jedec.org/standards-documents/docs/jesd-204b01", z_diff="100 Ω ±20%",
        il=[ILMask("channel", 10.0, "C", "SR estimate; verify against OIF-CEI-02 SR channel")], rl=[], eye=[],
        rules=["Tx/Rx mask per LV-OIF-11G-SR; above 11.1 Gb/s the UI is normalised to 11.1 Gb/s (spec quirk)"],
        src=["https://www.analog.com/en/resources/technical-articles/new-faster-jesd204b-standard-for-high-speed-data-converters-comes-with-verification-challenges.html"]))

    # ---------------- Memory ----------------
    for rate, vd, td in [("2400", 136, 0.20), ("2666", 130, 0.22), ("3200", 130, 0.23)]:
        out.append(Interface(
            key=f"DDR4-{rate}", family="DDR", name=f"DDR4-{rate} DQ write", rate=f"{rate} MT/s", modulation="SE, POD12", f_nyq=int(rate) / 2000,
            spec="JESD79-4D (2021)", spec_year=2021, link="https://www.jedec.org/standards-documents/docs/jesd79-4a", z_diff="SE 40–50 Ω, CK/DQS diff 80–100 Ω",
            il=[], rl=[],
            eye=[EyeMask("DRAM Rx mask (VdIVW × TdIVW)", "rectangle", td, vd, "1e-16 (extrapolated)", "DRAM ball, Vref-centred", "B")],
            rules=["DQ↔DQS within byte lane: ±5 ps (≈ ±25 mil)", "Whole byte lane on one layer, one reference plane", "CA/CMD fly-by, VTT 39 Ω",
                   "DQ↔DQ spacing ≥ 2W, between byte lanes ≥ 3W", "Verification: IBIS + SI (HyperLynx DDRx / Sigrity SystemSI / SIwave)"]))

    out.append(Interface(
        key="DDR5", family="DDR", name="DDR5-4800…8800 DQ", rate="4800–8800 MT/s", modulation="SE POD11, 4-tap DFE in DRAM", f_nyq=4.4,
        spec="JESD79-5C (Apr 2024, up to 8800 MT/s)", spec_year=2024, link="https://www.jedec.org/standards-documents/docs/jesd79-5c", z_diff="SE 40–48 Ω",
        il=[ILMask("channel_guideline", None, "C", "DDR5 defines no IL mask; target: IL @ fN ≤ ~4–6 dB, RL ≥ 10 dB up to fN (practice)")],
        rl=[], eye=[EyeMask("DRAM Rx stressed eye (after DFE)", "rectangle", None, None, "1e-16", "DFE summer output", "C",
                           note="EH/EW per speed bin — from JESD79-5C §8.10; evaluate IBIS-AMI statistical eye")],
        rules=["IBIS-AMI analysis required (DFE + DQS clock-tree delay)", "DQ↔DQS ±3 ps, length-matched per byte lane", "DIMM connector via stubs — back-drill at ≥ 6400 MT/s",
               "PDN: VDDQ ripple drives jitter — target Z(f) per vendor guide"],
        src=["https://ibis.org/summits/feb23/leslie.pdf"]))

    for name, wr_t, wr_v, rd_t, rd_v in [("LPDDR4-3200", 0.25, 140, 0.66, 120)]:
        out.append(Interface(
            key=name, family="DDR", name=name, rate="3200 MT/s", modulation="SE LVSTL", f_nyq=1.6, spec="JESD209-4D", spec_year=2021,
            link="https://www.jedec.org/standards-documents/docs/jesd209-4d", z_diff="SE 40 Ω",
            il=[], rl=[],
            eye=[EyeMask("Write (DRAM)", "rectangle", wr_t, wr_v, "—", "DRAM ball", "A"),
                 EyeMask("Read (SoC die, TI)", "diamond", rd_t, rd_v, "—", "SoC die", "A")],
            rules=["Point-to-point, no board termination (ODT)", "DQ↔DQS ±2 ps"],
            src=["https://www.ti.com/lit/an/spracn9f/spracn9f.pdf"]))

    out.append(Interface(
        key="LPDDR5X_6", family="DDR", name="LPDDR5X / LPDDR6", rate="up to 10 667 / 14 400 MT/s", modulation="SE", f_nyq=7.2,
        spec="JESD209-5C (LPDDR5X); JESD209-6 (July 2025)", spec_year=2025, link="https://www.jedec.org/standards-documents/docs/jesd209-6",
        z_diff="SE 40 Ω", il=[], rl=[], eye=[EyeMask("DRAM Rx", "rectangle", None, None, "—", "DRAM", "C", note="from the JEDEC spec")],
        rules=["PoP / very short traces only, IBIS-AMI with DFE/FFE"]))

    # ---------------- Storage ----------------
    out.append(Interface(
        key="SATA3", family="Storage", name="SATA 6 Gb/s (Gen3)", rate="6 Gb/s", modulation="NRZ 8b/10b", f_nyq=3.0,
        spec="SATA 3.5a (2021)", spec_year=2021, link="https://sata-io.org/developers/purchase-specification", z_diff="100 Ω ±15%",
        il=[ILMask("host_channel", 6.0, "C", "host PCB guide @3 GHz; verify SATA §7 (Gen3i)")],
        rl=[RLMask("Rx/Tx diff RL (template)", "B", rl_flat([(0.15, 0.3, 18.0), (0.3, 0.6, 14.0), (0.6, 1.2, 10.0), (1.2, 2.4, 8.0), (2.4, 3.0, 3.0), (3.0, 5.0, 1.0)]), (0.15, 5.0))],
        eye=[EyeMask("Rx Gen3i", "diamond", 0.40, 240, "1e-12", "Rx connector", "B", note="Vdiff ≥ 240 mVppd, TJ ≤ 0.60 UI")],
        rules=["10 nF AC cap (inside device/host per spec)", "Length ≤ ~6–8 inch FR-4 without redriver"]))
    out.append(Interface(
        key="SAS4", family="Storage", name="SAS-4 24G (22.5 Gb/s)", rate="22.5 Gb/s", modulation="NRZ 128b/150b", f_nyq=11.25,
        spec="INCITS SAS-4 / SPL-4 (2017–2018)", spec_year=2018, link="https://www.incits.org/", z_diff="100 Ω",
        il=[ILMask("channel", 30.0, "C", "estimate ≈30 dB @11.25 GHz; compliance via SAS-4 COM-like method")],
        rl=[], eye=[], rules=[R_STUB, R_WEAVE]))

    # ---------------- Video ----------------
    out.append(Interface(
        key="HDMI2.1_FRL", family="Video", name="HDMI 2.1 FRL / HDMI 2.2 FRL2", rate="12 Gb/s/lane (2.1); up to 24 Gb/s/lane (2.2, 96 Gb/s)", modulation="NRZ 16b/18b",
        f_nyq=6.0, spec="HDMI 2.2 (June 2025); HDMI 2.1b", spec_year=2025, link="https://www.hdmi.org/spec/hdmi2_2", z_diff="100 Ω ±10%",
        il=[ILMask("source_board", None, "C", "source board IL is defined via CTS test channels — fill from HDMI 2.1 CTS")],
        rl=[], eye=[EyeMask("Source TP2 (FRL 12G)", "hexagon", None, None, "1e-9…1e-12", "TP2 after ref. cable + CTLE", "C", note="fill from CTS")],
        rules=["100 Ω ±10%, TMDS/FRL: ESD ≤ 0.3 pF, redriver/retimer at the connector", "Antipad compensation under the Type-A connector", R_STUB],
        src=["https://hdmi.org/download/pressFileId/153"]))
    out.append(Interface(
        key="DP2.1_UHBR20", family="Video", name="DisplayPort 2.1b UHBR10/13.5/20", rate="10/13.5/20 Gb/s/lane", modulation="NRZ 128b/132b",
        f_nyq=10.0, spec="DisplayPort 2.1b (2025)", spec_year=2025, link="https://vesa.org/displayport-developer/", z_diff="100 Ω ±10%",
        il=[ILMask("source_board", None, "C", "fill from DP 2.1 PHY CTS (TP2/TP3 channels)")], rl=[], eye=[],
        rules=["PHY aligned with USB4 — USB4 Gen3 (20G NRZ) rules apply", "75–200 nF AC cap at the source", R_STUB],
        src=["https://vesa.org/wp-content/uploads/2025/06/VESA-SF-Workshop_May-2025.pdf"]))

    # ---------------- MIPI ----------------
    out.append(Interface(
        key="MIPI_DPHY", family="MIPI", name="MIPI D-PHY v3.6", rate="up to 9 Gb/s (standard), 11 Gb/s (short)", modulation="NRZ, DC-coupled SLVS",
        f_nyq=4.5, spec="D-PHY v3.6 (Sept 2025)", spec_year=2025, link="https://www.mipi.org/specifications/d-phy", z_diff="100 Ω ±10% diff, 50 Ω SE",
        il=[ILMask("standard_channel", None, "C", "channel IL/RL mask is in the member spec — fill in")], rl=[], eye=[],
        rules=["Clock lane ↔ data lanes length ±5 ps", "Lane-to-lane skew ≤ 0.1–0.15 UI", "DC-coupled: no AC caps"],
        src=["https://www.mipi.org/specifications/d-phy"]))
    out.append(Interface(
        key="MIPI_CPHY", family="MIPI", name="MIPI C-PHY v3.0", rate="up to 7 Gsps short / 5 Gsps standard (18-wirestate)", modulation="3-phase",
        f_nyq=2.5, spec="C-PHY v3.0 (1Q 2025)", spec_year=2025, link="https://www.mipi.org/specifications/c-phy", z_diff="50 Ω SE (trio)",
        il=[ILMask("standard_channel", None, "C", "fill from C-PHY v3.0 (members)")], rl=[], eye=[],
        rules=["Trio A/B/C: equal length ±1 ps, symmetric coupling (equal spacing)", "No via stubs, same reference plane"],
        src=["https://www.mipi.org/hubfs/Specification-Feature-Tables/MIPI-C-PHY-v3.0-Version-History-Table.pdf"]))

    return out


DB: List[Interface] = _db()
BY_KEY: Dict[str, Interface] = {i.key: i for i in DB}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def freq_grid(f_nyq: float, n: int = 201, f_min: float = 0.05, mult: float = 1.5) -> List[float]:
    f_max = max(f_min * 2, mult * f_nyq)
    return [f_min + (f_max - f_min) * i / (n - 1) for i in range(n)]


def export(out_dir: str, plots: bool = True) -> None:
    os.makedirs(out_dir, exist_ok=True)
    il_dir, eye_dir, png_dir = (os.path.join(out_dir, d) for d in ("il_rl_csv", "eye_csv", "plots"))
    for d in (il_dir, eye_dir, png_dir):
        os.makedirs(d, exist_ok=True)

    summary = []
    for itf in DB:
        fg = freq_grid(itf.f_nyq)
        cols = {m.variant: [m.value(f, itf.f_nyq) for f in fg] for m in itf.il if m.il_nyq is not None or m.func}
        rcols = {r.name: [r.func(f) for f in fg] for r in itf.rl}
        if cols or rcols:
            path = os.path.join(il_dir, f"{itf.key}.csv")
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["freq_GHz"] + [f"IL_max_{k}_dB" for k in cols] + [f"RL_min_{k}_dB" for k in rcols])
                for i, f in enumerate(fg):
                    w.writerow([f"{f:.4f}"] + [f"{cols[k][i]:.3f}" for k in cols] +
                               ["" if math.isnan(rcols[k][i]) else f"{rcols[k][i]:.3f}" for k in rcols])
        for e in itf.eye:
            v = e.vertices()
            if not v:
                continue
            path = os.path.join(eye_dir, f"{itf.key}__{_slug(e.name)}.csv")
            ui_ps = _ui_ps(itf)
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["t_UI", "t_ps", "v_mV"])
                for t, vv in v:
                    w.writerow([f"{t:.4f}", "" if ui_ps is None else f"{t * ui_ps:.3f}", f"{vv:.2f}"])
        summary.append(_summary_row(itf))
        if plots:
            _plot(itf, png_dir)

    with open(os.path.join(out_dir, "masks_summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "masks_summary.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["family", "key", "rate", "modulation", "f_nyq_GHz", "spec", "year", "link", "Zdiff",
                    "IL variants (dB @ Nyquist, grade)", "RL masks", "eye masks", "rules"])
        for r in summary:
            w.writerow([r["family"], r["key"], r["rate"], r["modulation"], r["f_nyq_GHz"], r["spec"], r["year"], r["link"], r["z_diff"],
                        "; ".join(f"{x['variant']}={x['il_nyq_dB']} ({x['grade']})" for x in r["il"]),
                        "; ".join(f"{x['name']} ({x['grade']})" for x in r["rl"]),
                        "; ".join(f"{x['name']}: EW={x['ew_ui']} UI, EH={x['eh_mv']} mV @ {x['ber']} ({x['grade']})" for x in r["eye"]),
                        " | ".join(r["rules"])])


def _slug(s: str) -> str:
    return "_".join("".join(c if (c.isascii() and c.isalnum()) else " " for c in s).split())[:40]


def _ui_ps(itf: Interface) -> Optional[float]:
    # UI from Nyquist: NRZ fN = fb/2 ; PAM4 fN = baud/2 ; same formula: UI = 1/(2 fN)
    return 1000.0 / (2 * itf.f_nyq) if itf.f_nyq else None


def _summary_row(itf: Interface) -> dict:
    return dict(
        family=itf.family, key=itf.key, name=itf.name, rate=itf.rate, modulation=itf.modulation, f_nyq_GHz=itf.f_nyq,
        spec=itf.spec, year=itf.spec_year, link=itf.link, z_diff=itf.z_diff,
        il=[dict(variant=m.variant, il_nyq_dB=m.il_nyq, grade=m.grade, note=m.note) for m in itf.il],
        rl=[dict(name=r.name, grade=r.grade, f_range=r.f_range, note=r.note) for r in itf.rl],
        eye=[dict(name=e.name, shape=e.shape, ew_ui=e.ew_ui, eh_mv=e.eh_mv, ber=e.ber, ref_point=e.ref_point, grade=e.grade,
                  note=e.note, vertices=e.vertices()) for e in itf.eye],
        rules=itf.rules, sources=itf.src)


def _plot(itf: Interface, png_dir: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    has_il = any(m.il_nyq is not None for m in itf.il)
    has_eye = any(e.vertices() for e in itf.eye)
    if not (has_il or itf.rl or has_eye):
        return
    n = 1 + (1 if has_eye else 0)
    fig, axes = plt.subplots(1, n, figsize=(6.2 * n, 3.8))
    axes = axes if n > 1 else [axes]
    ax = axes[0]
    fg = freq_grid(itf.f_nyq)
    for m in itf.il:
        if m.il_nyq is None:
            continue
        ls = "--" if "target" in m.variant else "-"
        ax.plot(fg, [-m.value(f, itf.f_nyq) for f in fg], ls, lw=1.6 if m.variant == "channel" else 1.1, label=f"IL max {m.variant} ({m.grade})")
    for r in itf.rl:
        ax.plot(fg, [-r.func(f) for f in fg], ":", lw=1.4, label=f"RL min ({r.grade})")
    ax.axvline(itf.f_nyq, color="0.6", lw=0.8)
    ax.set_xlabel("f, GHz"); ax.set_ylabel("SDD21 / SDD11 limit, dB")
    ax.set_title(f"{itf.key}: IL/RL masks"); ax.grid(alpha=0.3); ax.legend(fontsize=7, loc="lower left")
    if has_eye:
        ax2 = axes[1]
        for e in itf.eye:
            v = e.vertices()
            if v:
                ax2.plot([p[0] for p in v], [p[1] for p in v], lw=1.6, label=f"{e.name} ({e.grade})")
        ax2.set_xlim(-0.5, 0.5); ax2.set_xlabel("t, UI"); ax2.set_ylabel("V, mV")
        ax2.set_title("Eye mask (centre-referenced)"); ax2.grid(alpha=0.3); ax2.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(png_dir, f"{itf.key}.png"), dpi=110)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Touchstone check (no external dependency; skrf optional)
# ---------------------------------------------------------------------------

def read_touchstone(path: str):
    """Minimal Touchstone v1 reader (.sNp). Returns (freqs_GHz, S[f][i][j] complex)."""
    nports = int(os.path.splitext(path)[1].lower().strip(".sp") or 0)
    unit, fmt = "ghz", "ma"
    mult = {"hz": 1e-9, "khz": 1e-6, "mhz": 1e-3, "ghz": 1.0}
    nums: List[float] = []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.split("!")[0].strip()
            if not line:
                continue
            if line.startswith("#"):
                tok = line[1:].lower().split()
                for t in tok:
                    if t in mult:
                        unit = t
                    if t in ("ma", "db", "ri"):
                        fmt = t
                continue
            if line.startswith("["):
                continue
            nums.extend(float(x) for x in line.split())
    per = 1 + 2 * nports * nports
    freqs, S = [], []
    for k in range(0, len(nums) - per + 1, per):
        row = nums[k:k + per]
        freqs.append(row[0] * mult[unit])
        vals = row[1:]
        m = [[0j] * nports for _ in range(nports)]
        for idx in range(nports * nports):
            a, b = vals[2 * idx], vals[2 * idx + 1]
            if fmt == "ri":
                c = complex(a, b)
            else:
                mag = 10 ** (a / 20) if fmt == "db" else a
                c = mag * complex(math.cos(math.radians(b)), math.sin(math.radians(b)))
            if nports == 2:   # v1 2-port order: S11 S21 S12 S22
                i, j = [(0, 0), (1, 0), (0, 1), (1, 1)][idx]
            else:
                i, j = divmod(idx, nports)
            m[i][j] = c
        S.append(m)
    return freqs, S


def mixed_mode_dd(S, p_plus_in: int, p_minus_in: int, p_plus_out: int, p_minus_out: int):
    """SDD21 and SDD11 from single-ended 4-port. Port indices 0-based."""
    a, b, c, d = p_plus_in, p_minus_in, p_plus_out, p_minus_out
    sdd21 = 0.5 * (S[c][a] - S[c][b] - S[d][a] + S[d][b])
    sdd11 = 0.5 * (S[a][a] - S[a][b] - S[b][a] + S[b][b])
    return sdd21, sdd11


def check(path: str, key: str, variant: str = "channel", ports: Sequence[int] = (1, 3, 2, 4)) -> int:
    """ports = (in+, in-, out+, out-) 1-based. Default: 1,3 = in pair; 2,4 = out pair (Allegro/SIwave typical)."""
    itf = BY_KEY[key]
    mask = next((m for m in itf.il if m.variant == variant), None)
    freqs, S = read_touchstone(path)
    p = [x - 1 for x in ports]
    worst_il, worst_rl, fails = None, None, 0
    print(f"{key} / {variant}  ({mask.grade if mask else '-'})  fN={itf.f_nyq} GHz")
    print(f"{'f GHz':>8} {'IL dB':>8} {'IL lim':>8} {'RL dB':>8} {'RL lim':>8}  status")
    step = max(1, len(freqs) // 40)
    for k, f in enumerate(freqs):
        if f < 0.05 or f > 1.5 * itf.f_nyq:
            continue
        s21, s11 = mixed_mode_dd(S[k], *p) if len(S[k]) >= 4 else (S[k][1][0], S[k][0][0])
        il = -20 * math.log10(max(abs(s21), 1e-12))
        rl = -20 * math.log10(max(abs(s11), 1e-12))
        il_lim = mask.value(f, itf.f_nyq) if mask else float("nan")
        rl_lim = itf.rl[0].func(f) if itf.rl else float("nan")
        bad = (not math.isnan(il_lim) and il > il_lim) or (not math.isnan(rl_lim) and rl < rl_lim)
        fails += bad
        if k % step == 0 or bad:
            print(f"{f:8.3f} {il:8.2f} {il_lim:8.2f} {rl:8.2f} {rl_lim:8.2f}  {'FAIL' if bad else 'ok'}")
    print("RESULT:", "PASS" if fails == 0 else f"FAIL ({fails} points)")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] == "list":
        for i in DB:
            print(f"{i.key:24s} {i.family:10s} fN={i.f_nyq:7.3f} GHz  " + ", ".join(f"{m.variant}={m.il_nyq}" for m in i.il))
    elif sys.argv[1] == "export":
        export(sys.argv[2] if len(sys.argv) > 2 else "out")
    elif sys.argv[1] == "check":
        args = sys.argv[2:]
        var, ports = "channel", (1, 3, 2, 4)
        if "--variant" in args:
            var = args[args.index("--variant") + 1]
        if "--ports" in args:
            ports = tuple(int(x) for x in args[args.index("--ports") + 1].split(","))
        sys.exit(check(args[0], args[1], var, ports))
