# Protocol emulator ASIC design system

A system that designs a reprogrammable protocol emulator chip for the
[Jane Street / Tiny Tapeout competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/).
The architecture and current status are in [docs/design-system.md](docs/design-system.md).

## Setup

Needs Python 3.11 or newer and Icarus Verilog 12.

```bash
sudo apt-get install -y iverilog
pip install -e '.[test]'
```

The first synthesis downloads the IHP SG13CMOS5L cell library and checks its hash.

## Run

```bash
pytest -n 4
```

```bash
python -m asicgen.tio.report
```

The second command mines instructions and writes `results/isa_mining.json`.

The agents need a Kaggle account with GPU access and its API credentials. This starts a
run, and each `step` waits for the job, grades it and submits the next round:

```bash
python -m asicgen.controller my-run start --modules sync_fifo uart_tx
```

```bash
python -m asicgen.controller my-run step
```

The architect runs the same way with `python -m asicgen.architect my-arch start`.

The verifier writes test suites, which can then grade the coder:

```bash
python -m asicgen.verifier my-tests start --modules sync_fifo uart_tx
```

```bash
python -m asicgen.controller my-run start --modules sync_fifo uart_tx --suites my-tests
```

A finished design is a directory with its RTL, `ISA.md`, `asm.py` and `layout.json`, like `designs/four_lane`. To run its own
programs on its RTL, and to let the programming agent write the 11 unseen protocols from its manual:

```bash
python designs/four_lane/check.py
python designs/four_lane/check.py --extra      # USB receive, Ethernet, I2C target, SPI modes 1 to 3, four at once
```

```bash
python -m asicgen.programmer my-programs start designs/four_lane
```

Coder training runs in Colab from `notebooks/train_coder.ipynb`, which explains its setup. It publishes
progress to the `training-results` branch and the adapter as a release. To read a run:

```bash
python -m asicgen.train.watch coder-a1
```

## Layout

| Path | Contents |
|---|---|
| `asicgen/harness.py`, `synth.py`, `score.py`, `validate.py` | Module evaluator |
| `asicgen/tio/` | Timed-I/O language, protocol corpus, simulator and miner |
| `asicgen/kaggle.py`, `worker/` | Batch inference on Kaggle GPUs |
| `asicgen/coder.py`, `controller.py` | RTL coder prompts and the generate, grade, repair loop |
| `asicgen/architect.py`, `isa.py`, `chip.py` | Architect agent and the checks on its instruction sets and chip specs |
| `asicgen/verifier.py`, `suite.py`, `sandbox.py` | Verification agent, frozen test suites and the sandbox for generated models |
| `asicgen/train/`, `notebooks/` | Coder training, hardware settings, result reporting and the Colab notebook |
| `asicgen/bench/`, `programmer.py` | Chip evaluator, unseen protocols and the programming agent |
| `designs/four_lane/` | The directly designed chip: RTL, manual, assembler, model and programs |
| `layout/`, `.github/workflows/layout.yaml` | Tiny Tapeout project assembly and the layout run |
| `tools/protohost.py` | Loads programs and exchanges values from the demo board |
| `runs/` | State and results of each run |
| `contracts/` | Module contracts with reference models and test scenarios |

## License

[Apache 2.0](LICENSE). `layout/vendor/` holds files from Tiny Tapeout under the same license.
