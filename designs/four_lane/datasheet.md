## How it works

Four small processors, called lanes, each run one instruction per clock from their own 256-word memory. Their instructions
name the exact clock at which a pin changes, so a program can speak a serial protocol that did not exist when the chip was made.
A host loads programs and exchanges data over SPI.

## How to test

Load the UART example with the host tool, connect `uio[0]` to a receiver at 115200 baud and send bytes to lane 0.

## External hardware

An SPI host, such as the RP2350 on the demo board, and whatever the loaded protocol talks to.
