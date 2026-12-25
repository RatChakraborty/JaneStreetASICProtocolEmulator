"""GPU choice for training: settings, speed and cost in Colab compute units."""
import dataclasses
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Gpu:
    name: str
    vram_gb: int
    units_per_hour: float  # measured March 2026 by mccormickml.com; None if not listed there
    quantize: bool         # 4-bit base model, slower but fits small GPUs
    dtype: str
    batch: int             # sequences per forward pass
    accumulate: int        # passes per optimizer step
    eval_batch: int
    max_tokens: int = 4096


# One optimizer step always sees 16 sequences, so runs on different GPUs are comparable. Batches are
# small because the loss needs about 2.4 GB per 4096-token sequence for each of several copies of the logits.
GPUS = {
    "H100": Gpu("H100", 80, None, False, "bfloat16", 4, 4, 48),
    "G4": Gpu("G4", 96, None, False, "bfloat16", 4, 4, 48),
    "A100-80": Gpu("A100-80", 80, 7.52, False, "bfloat16", 4, 4, 48),
    "A100": Gpu("A100", 40, 5.40, False, "bfloat16", 2, 8, 24),
    "L4": Gpu("L4", 24, 1.71, True, "bfloat16", 1, 16, 12),
    "T4": Gpu("T4", 16, 1.19, True, "float16", 1, 16, 6, 3072),
}
UNKNOWN_RATE = 15.0  # deliberately high, so an unlisted GPU cannot overrun the budget


def detect():
    """(device name, memory in GB) of the attached GPU, or (None, 0)."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True).stdout.strip().splitlines()
    except FileNotFoundError:
        return None, 0
    if not out:
        return None, 0
    name, mib = out[0].rsplit(",", 1)
    return name.strip(), round(int(mib) / 1024)


def match(name, vram_gb):
    """Settings for a detected device, or None if it is too small or missing."""
    if not name:
        return None
    if "A100" in name:
        return GPUS["A100-80" if vram_gb > 60 else "A100"]
    for key, text in (("H100", "H100"), ("G4", "RTX PRO 6000"), ("L4", "L4"), ("T4", "T4")):
        if text in name:
            return GPUS[key]
    fits = [g for g in GPUS.values() if g.vram_gb <= vram_gb + 1]
    return max(fits, key=lambda g: g.vram_gb) if fits else None


def select(wanted):
    """Compare the attached GPU with the wanted one. Returns (settings, message)."""
    name, vram = detect()
    got = match(name, vram)
    if got is None:
        return None, ("No usable GPU is attached. Open Runtime > Change runtime type, "
                      f"pick {'A100' if wanted == 'auto' else wanted}, save, then run again.")
    family = got.name.split("-")[0]
    if wanted != "auto" and family != wanted.split("-")[0]:
        return None, (f"You chose {wanted} but the runtime has {name}. Open Runtime > Change runtime type and pick "
                      f"{wanted}, or set GPU to auto to use what is attached.")
    rate = f"{got.units_per_hour} units/hour" if got.units_per_hour else "rate not known, check Resources in Colab"
    return got, f"Using {name} with {vram} GB ({rate}), {'4-bit' if got.quantize else 'full precision'} base model."


def hours(gpu, units):
    return units / (gpu.units_per_hour or UNKNOWN_RATE)


def table():
    rows = ["GPU       memory  units/hour  base model  100 units last"]
    for g in GPUS.values():
        u = g.units_per_hour
        rows.append(f"{g.name:9} {g.vram_gb:3} GB  {u if u else 'unknown':>10}  "
                    f"{'4-bit' if g.quantize else 'full':>10}  {f'{100 / u:.0f} h' if u else '':>14}")
    return "\n".join(rows)


def for_32b(gpu):
    """Settings for the 32B model. Its 4-bit weights alone take about 18 GB, so a 24 GB card has no room to train it."""
    if gpu.vram_gb < 40:
        raise RuntimeError(f"The 32B model needs at least 40 GB to train and this GPU has {gpu.vram_gb}. Open Runtime > Change "
                           "runtime type and pick A100, then Run all again.")
    return dataclasses.replace(gpu, quantize=True, batch=1, accumulate=16, max_tokens=3584)
