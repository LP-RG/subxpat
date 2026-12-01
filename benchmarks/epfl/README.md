# EPFL combinational benchmarks

The 20 combinational circuits of the [EPFL benchmark suite](https://github.com/lsils/benchmarks)
(10 arithmetic, 10 random/control), vendored as the upstream Verilog netlists so the
experiments of #144 run offline and reproducibly.

| | |
|---|---|
| upstream | <https://github.com/lsils/benchmarks> |
| pinned commit | `82d8cc6910419298e713a46644ed59fd3df53038` (2026-08-13) |
| license | MIT, see [LICENSE](LICENSE) (copied from upstream) |
| local change | the file names only — the content is byte-identical to upstream (`SHA256SUMS` holds the upstream digests) |

The MtM circuits (millions of gates) are *not* here: upstream hosts them on Zenodo and
they are far beyond what the pipeline can load.

## Layout and naming

```
benchmarks/epfl/
├── arithmetic/       adder bar div hyp log2 max multiplier sin sqrt square
├── random_control/   arbiter cavlc ctrl dec i2c int2float mem_ctrl priority router voter
├── LICENSE
├── SHA256SUMS        upstream path -> upstream sha256
└── stage.py          verify the tree, or re-stage it from the pinned commit
```

Every file is named `<upstream-name>_i<inputs>_o<outputs>.v`, matching `benchmarks/v/`.
**The `_o<N>` suffix is mandatory**: `Specifications.__post_init__` parses the number of
outputs from the benchmark file name and raises `Unable to parse the number of outputs
from benchmark name …` otherwise. The counts are *bits* (not ports) and were read from the
netlist with yosys, so they agree with the module the loader builds.

## The circuits

Port counts and sizes are measured on the vendored files (`stage.py` recomputes the counts
from the netlists). The `cells` column is `yosys stat` after `read_verilog; hierarchy`, i.e.
the gates the file declares: the suite is AND-inverter style (`$and` plus `$not` for the
inverted inputs), so a circuit is 7–15× the LUT-6 count of the upstream README.

| circuit | dir | in | out | file size | cells |
|---|---|---:|---:|---:|---:|
| adder | arithmetic | 256 | 129 | 46 K | 2 541 |
| bar | arithmetic | 135 | 128 | 139 K | 6 672 |
| div | arithmetic | 128 | 128 | 2.5 M | 143 119 |
| hyp | arithmetic | 256 | 128 | 10 M | 483 682 |
| log2 | arithmetic | 32 | 32 | 1.3 M | 68 817 |
| max | arithmetic | 512 | 130 | 135 K | 6 110 |
| multiplier | arithmetic | 128 | 128 | 1.1 M | 59 148 |
| sin | arithmetic | 24 | 25 | 210 K | 11 437 |
| sqrt | arithmetic | 128 | 64 | 1.1 M | 57 104 |
| square | arithmetic | 64 | 128 | 775 K | 41 850 |
| arbiter | random_control | 256 | 129 | 483 K | 23 873 |
| cavlc | random_control | 10 | 11 | 30 K | 1 600 |
| ctrl | random_control | 7 | 26 | 7 K | 409 |
| dec | random_control | 8 | 256 | 20 K | 320 |
| i2c | random_control | 147 | 142 | 54 K | 2 728 |
| int2float | random_control | 11 | 7 | 9 K | 545 |
| mem_ctrl | random_control | 1204 | 1231 | 2.0 M | 103 337 |
| priority | random_control | 128 | 8 | 39 K | 2 349 |
| router | random_control | 60 | 30 | 13 K | 490 |
| voter | random_control | 1001 | 1 | 595 K | 34 103 |

All 20 are combinational (no flops, no `always` blocks), which is what the AIGER/IOGraph
path requires. `dec`, `i2c` and `mem_ctrl` declare their own module name instead of `top`;
the loader lets yosys pick the top module, so this is harmless.

The whole tree is 21 MB, of which `hyp` alone is 10 MB. `hyp` (484 K cells) is not a
realistic SubXPAT target — it is vendored for completeness only.

## Verifying and re-staging

```sh
python3 benchmarks/epfl/stage.py            # no network: hash every file against SHA256SUMS and
                                            # re-read its port counts, expecting the name to match
python3 benchmarks/epfl/stage.py --fetch    # re-download the pinned commit, re-hash, re-stage
```

Both modes need `yosys` (`.deps/bin` first, then `PATH`) because the `_iN_oM` suffix is
derived from the netlist rather than from a hard-coded table. `--fetch` also needs network.

## Load cost

The loader's yosys recipe is `read_verilog; synth -flatten; opt; opt_clean -purge; abc -g NAND;
opt; opt_clean -purge; splitnets -ports; …`, and these files are already gate-level netlists,
so `synth` re-synthesises a netlist that is already mapped. Measured on an M-series MacBook,
yosys 0.45, one circuit at a time, seconds to the loader's final `write_verilog`:

| circuit | s | circuit | s | circuit | s |
|---|---:|---|---:|---|---:|
| adder | 0 | hyp | 379 | dec | 0 |
| bar | 2 | log2 | 395 | i2c | 1 |
| div | 35 | max | 1 | int2float | 0 |
| multiplier | 18 | sin | 4 | mem_ctrl | 35 |
| sqrt | 16 | square | 14 | priority | 1 |
| arbiter | 9 | cavlc | 1 | router | 1 |
| ctrl | 0 | voter | 10 | | |

`hyp` and `log2` dominate, and it is the NAND mapping after `synth` that costs the time, not
the read: on `log2`, `read_verilog; synth -flatten` alone is 15 s, adding `abc -g NAND` after
it makes it 6 m 37 s, while `read_verilog; opt; abc -g NAND; splitnets -ports` (no `synth`)
takes 5.3 s in total. Whether that lean path is equivalent for the pipeline has not been
verified, so the loader is left as it is here.

## Running them

Nothing here is specific to a run configuration — `main.py` takes the file directly:

```sh
. .venv/bin/activate
python3 main.py benchmarks/epfl/random_control/cavlc_i10_o11.v \
  --subxpat --imax=6 --omax=3 --max-lpp=8 --max-ppo=10 --max-error=512
```

`--max-error` is in the same unit as the reported error (a word distance over the output
bits), so it has to be chosen per circuit: `2**(outputs-2)` is the convention used for
`benchmarks/v`, which for these circuits means 2^126 for the 128-output ones. Picking the
error budget for the wide benchmarks is an open question of #144, not something this
directory decides.

For reference, on the current tree the smallest random/control circuit did not finish its
first iteration: `cavlc_i10_o11.v` with `--subxpat --imax=6 --omax=3 --max-lpp=8 --max-ppo=10
--max-error=512` spent 134 s labelling and then hit a 20-minute wall clock inside iteration 1
(no `run_stats.csv` row). The EPFL experiments therefore still wait on the speed work, as
expected.
