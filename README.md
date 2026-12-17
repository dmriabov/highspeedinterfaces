# highspeedinterfaces (hf-masks) — IL / RL / Eye-Diagram Masks for High-Speed Interfaces

A compact, scriptable database of **insertion-loss (IL), return-loss (RL) and eye-diagram masks** for 36 high-speed interface configurations, with PCB design rules, spec revisions and links. It includes tools for checking Touchstone files against a mask and for drawing limit lines in **Ansys AEDT (HFSS / HFSS 3D Layout / SIwave / Circuit)**.

Built for day-to-day pre-layout and post-layout SI work in Cadence Allegro, HFSS and SIwave.

![PCIe Gen5 masks](docs/plots/PCIe5.png)

## What's inside

| Family | Interfaces | Content |
|---|---|---|
| PCI Express | Gen3, Gen4, Gen5, Gen6 (PAM4), Gen7 | Channel and segment budgets (package / board / CEM / AIC), post-EQ eye, RL template |
| USB | USB 3.2 Gen1/Gen2, USB4 v2 Gen4 (PAM3) | Host / cable / device split, TP1 eye |
| Ethernet (IEEE 802.3) | 10GBASE-KR, 100GBASE-KR4, 50GBASE-KR, 100GBASE-KR1/CR1, 200GBASE-KR1 (802.3dj-2026) | Channel IL, CR budget, Tx/Rx RL equations |
| OIF CEI | 56G-LR, 112G-LR, 112G-VSR, 224G-LR | Die-to-die IL |
| Pluggables | SFP+ (SFI), SFP28/QSFP28 C2M, QSFP-DD/OSFP 112G, OSFP 224G | Host IL, host RL, host/module eye |
| JESD204 | B, C (C-S / C-M / C-R), D | Channel classes, JCOM notes |
| Memory | DDR4-2400/2666/3200, DDR5, LPDDR4, LPDDR5X/6 | Rx masks (VdIVW × TdIVW), routing rules |
| Storage / video / MIPI | SATA 6G, SAS-4, HDMI 2.1/2.2, DP 2.1b, MIPI D-PHY/C-PHY | Versions, guide values, routing rules |

The full reference with tables, design rules and sources is in **[docs/HighSpeed_IL_RL_Eye_Masks.pdf](docs/HighSpeed_IL_RL_Eye_Masks.pdf)**.

## Confidence grades — read this first

Most interface specifications (PCI-SIG, USB-IF, JEDEC, VESA, HDMI, MIPI, SFF) are member-only. Every value therefore carries a grade:

| Grade | Meaning |
|---|---|
| **A** | Confirmed in a public source (app note, IEEE task-force material, vendor documentation) |
| **B** | Published spec value, not checked against the spec document itself — verify before sign-off |
| **C** | Engineering envelope / estimate — for preliminary checks only |

Fields marked `None` exist only in member-only specs and are left for the user to fill in. For IL, the grade applies to the value at Nyquist. Between DC and 1.5·fN the curve is the envelope `IL(f) = IL_N · (0.3·√(f/fN) + 0.7·f/fN)` unless an exact spec equation is coded.

> For ≥ 25 Gb/s links, compliance is decided by COM/ERL (IEEE, OIF), JCOM (JESD204C) or SeaSim (PCIe). These masks are a fast pre-check, not a compliance tool.

## Repository layout

```
hs-masks/
├── src/
│   ├── hs_masks.py          # mask database, CSV/PNG export, Touchstone checker (no deps except matplotlib)
│   └── aedt_add_masks.py    # PyAEDT: limit lines + eye masks on AEDT reports
├── data/
│   ├── il_rl/*.csv          # freq_GHz, IL_max_<variant>_dB, RL_min_<name>_dB (positive dB)
│   ├── eye/*.csv            # eye-mask polygons: t_UI, t_ps, v_mV (centre-referenced)
│   ├── masks_summary.csv    # one row per interface: spec, year, link, Zdiff, masks, rules
│   └── masks_summary.json
├── docs/
│   ├── HighSpeed_IL_RL_Eye_Masks.pdf
│   └── plots/*.png
├── examples/
│   ├── example_channel.s4p        # synthetic 4-port channel
│   └── example_check_PCIe5.txt    # checker output
└── .github/workflows/ci.yml       # regenerates data and runs the example check
```

## Quick start

```bash
pip install -r requirements.txt

python src/hs_masks.py list                       # all interfaces and IL variants
python src/hs_masks.py export out                 # regenerate CSV / JSON / PNG
python src/hs_masks.py check examples/example_channel.s4p PCIe5 --variant channel --ports 1,3,2,4
```

`--ports` takes `in+, in-, out+, out-` (1-based). Allegro/SIwave exports often use `1,2` for the input pair and `3,4` for the output pair; pass `--ports 1,2,3,4` in that case.

### In Ansys AEDT

With a design open and differential ports `Diff1` (input) and `Diff2` (output) defined:

```bash
pip install pyaedt
python src/aedt_add_masks.py il  PCIe5 --variant system_board --diff Diff1,Diff2
python src/aedt_add_masks.py eye PCIe5 --report "Eye Diagram 1"
```

The script uses PyAEDT's `add_limit_line_from_points` and `eye_mask`. It has not been validated against every AEDT/PyAEDT release, so check it on your version.

## Conventions

* IL and RL are **positive dB**. Pass: `IL_meas ≤ IL_max(f)` and `RL_meas ≥ RL_min(f)`.
* Mask variants: `channel` (TX to RX), segments (`package`, `system_board`, `connector`, `aic`, `host`, `module`, `cable_assembly_*`), and `*_design_target` (channel −10 % for temperature / humidity drift).
* Eye masks are differential and centre-referenced. For PAM4 the dimensions are per eye (three eyes).

## Extending

Add or correct an interface in `_db()` in `src/hs_masks.py` (an `Interface` with `ILMask`, `RLMask` and `EyeMask` entries), then run `python src/hs_masks.py export out` and copy the results into `data/` and `docs/plots/`.

## Key sources

* PCIe budgets and eye: [TI SNLA426](https://www.ti.com/lit/an/snla426/snla426.pdf), [Tektronix PCIe 6.0](https://www.tek.com/en/documents/whitepaper/pcie-6-phy-validation), [Astera Labs](https://www.asteralabs.com/insights/pci-express-5-0-architecture-channel-insertion-loss-budget/)
* USB 3.2 budget: [Synopsys](https://www.synopsys.com/blogs/chip-design/usb3-2-cable-length-water-delivery.html)
* IEEE 802.3: [802.3dj objectives](https://grouper.ieee.org/groups/802/3/dj/projdoc/objectives_P802d3dj_240314.pdf), [802.3ck CR budget](https://grouper.ieee.org/groups/802/3/ck/public/19_11/diminico_3ck_01_1119.pdf), [IEEE GET program](https://ieeexplore.ieee.org/browse/standards/get-program/page/series?id=68)
* LPDDR4 masks: [TI SPRACN9](https://www.ti.com/lit/an/spracn9f/spracn9f.pdf); DDR5: [IBIS Summit 2023](https://ibis.org/summits/feb23/leslie.pdf)

The complete list is in the PDF.

## Disclaimer

The values are collected from public material and engineering practice for reference. They are not a substitute for the official specifications or compliance test procedures. Specification names are trademarks of their respective owners.

## Author

**Dmitry Ryabov** — PCB / signal-integrity design (Cadence Allegro, Ansys HFSS / SIwave), Вулкан EDA, Almaty.

## License

[MIT](LICENSE)
