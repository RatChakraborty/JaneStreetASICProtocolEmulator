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

## Layout

| Path | Contents |
|---|---|
| `asicgen/harness.py`, `synth.py`, `score.py`, `validate.py` | Module evaluator |
| `asicgen/tio/` | Timed-I/O language, protocol corpus, simulator and miner |
| `asicgen/llm.py` | DeepSeek client with a spending cap |
| `contracts/` | Module contracts with reference models and test scenarios |
