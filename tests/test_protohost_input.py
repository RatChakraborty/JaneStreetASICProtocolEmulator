"""What the host tool refuses, on an SPI bus that only records its frames."""
import sys

import pytest

from asicgen.contract import ROOT

sys.path.insert(0, str(ROOT / "tools"))
from protohost import PUSH, Chip  # noqa: E402

PROGRAM = {"image": [1, 2, 3], "in": 0, "out": 0, "lanes": [{"channel": 0, "entry": 0}]}


class Bus:
    """SPI and chip select at once. Every status read finds 15 free places."""

    def __init__(self, broken=False):
        self.level, self.frames, self.broken = 1, [], broken

    def value(self, level):
        self.level = level

    def write_readinto(self, data, back):
        if self.broken:
            raise OSError("bus error")
        self.frames.append(bytes(data))
        back[-1] = 15


@pytest.mark.parametrize("value", [-1, 65536, 1.5, "7"])
def test_values_that_do_not_fit_are_refused(value):
    bus = Bus()
    with pytest.raises(ValueError):
        Chip(bus, bus).send(1, value)
    assert bus.frames == []


@pytest.mark.parametrize("image", [[0] * 1025, [1, 65536], [-1]])
def test_an_image_that_does_not_fit_is_refused_before_the_lanes_stop(image):
    bus = Bus()
    with pytest.raises(ValueError):
        Chip(bus, bus).load(dict(PROGRAM, image=image))
    assert bus.frames == []


def test_largest_values_and_image_pass():
    bus = Bus()
    chip = Chip(bus, bus)
    chip.load(dict(PROGRAM, image=[65535] * 1024))
    chip.send(0, 65535)
    assert bus.frames[-1] == bytes([PUSH << 4, 0, 0, 255, 255])


def test_chip_select_goes_high_after_a_bus_error():
    bus = Bus(broken=True)
    with pytest.raises(OSError):
        Chip(bus, bus).status()
    assert bus.level == 1
