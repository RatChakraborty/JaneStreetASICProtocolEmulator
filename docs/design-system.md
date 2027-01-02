# Design system architecture

Status: in progress. See the README for setup.

| Part | State |
|---|---|
| Module evaluator (simulation, synthesis, test validation, scoring) | Working |
| Timed-I/O language and 15 training programs in 12 families | Working |
| ISA mining (section 1) | Working, with the limits noted there |
| Kaggle worker, coder agent and controller | Working. Untuned 7B coder: 0 of 96 samples correct for a FIFO and a UART after two repair rounds |
| Chip-level evaluator and hidden protocols | Working |
| Architect agent | Instruction set done after three rounds, at cost 92,288 (120k without new instructions, 52k mined). The first block plan to pass the checks, in the sixth round, left the ALU result and program counter unread. The checker now requires a reader for every output, and planning continues |
| Verifier agent | Two live runs failed: one accepted a wrong FIFO model, the next accepted nothing. A new step asks single questions where the models disagree. With right answers it finds the correct FIFO and UART models in the failed run, and a live run has to show how often the 32B model answers right |
| Coder training | Done. On 40 held-out designs it solves 27, up from 14. On the FIFO and UART it has 0 of 95 correct after two repair rounds. The untuned 32B model wrote 2 correct FIFOs in 16 tries and no correct UART in 48 |
| Track B | RTL, assembler and model working. 15 of 15 visible and 11 of 11 hidden protocols pass in simulation |
| Programming agent | Finished on Track B. The 32B model solved 1 of 11 hidden protocols (8080 display bus) in 3 rounds of 8 programs |
| Layout | The four-lane design passes the whole flow and the Tiny Tapeout precheck at 60 MHz, with 0.3 ns to spare in the worst corner. All 26 of its programs pass on the routed netlist, now as part of every layout run (`layout/gates.py`) |
| Combined system | Written and tested without a model (`asicgen/system.py`). `system-1` waits for GPU time |
| Chip improver | Working (`asicgen/improver.py`). Its first run with Qwen4, on `generated_c1`, made the logic 1.6% smaller and 0.6% faster before layout. On `evolved_e643` the slowest path before layout got 1.7% faster |
| Processor generator (Track C) | Working (`asicgen/gen`). A table with only the base instructions runs 14 of 15 training protocols |
| Repair adapter (Track C) | 3,064 examples and a held-out set of 60 built (`runs/repair-1`). The plain 32B model already repairs 72% of the held-out bugs, so harder examples are needed before training |
| Layout optimizer | Written (`asicgen/optimizer.py`). In 24 layouts, `opt-1` brought the four-lane design from 16.28 ns to 13.43 ns with no rule violations |

The goal is a system of agents that designs a protocol emulator ASIC for the
[Jane Street / Tiny Tapeout competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/)
(IHP CMOS5L, 8x4 tiles, submissions close January 18, 2027). Its output is compared
with a directly designed four-lane chip under one frozen evaluator.

| Run | Design source | Question answered |
|---|---|---|
| A0 | Pipeline with an untuned coder | Baseline. Stopped on December 27, before any module was written |
| A1 | Pipeline with our tuned coder | Did training help? Not run, because A0 stopped |
| A-Q4 | The same pipeline with plain Qwen4-35B-A3B as architect, verifier and coder | What do better models add? |
| B | Directly designed four-lane engine | Does the pipeline beat a direct design? |
| C | Design table chosen by a model and turned into a chip by a generator | Does a narrower job make the models useful? |

## 1. ISA mining (starting point for the architect)

Protocols are written in a small timed-I/O language (drive, sample, wait for edge,
wait until deadline, shift, count, branch). Common patterns are mined from that corpus
with e-graph anti-unification, as in [babble](https://arxiv.org/abs/2212.04596) and
[ISAMORE](https://uv-xiao.github.io/projects/isamore), and become candidate instructions.

An instruction set $I$ is chosen by a description-length objective over training
protocols $D$:

$$\min_I \; \lambda \sum_{i \in I} \text{area}(i) + \sum_{p \in D} \text{bits}(p \mid I)
\quad \text{s.t. every } p \in D \text{ meets its timing}$$

Generalization is measured by leaving one protocol family out of $D$, then checking
whether it can be expressed, at what size, and whether it meets timing.

The final hidden protocols never enter $D$. Results are compared with an instruction set
proposed by the architect model alone.

### First result

From `results/isa_mining.json`, at 60 MHz with one instruction per clock:

| Instruction set | Total words, 15 programs | Programs meeting timing |
|---|---|---|
| Base instructions only | 410 | 12 |
| Mined on all programs, 7,587 um^2 per lane | 312 | 12 |

SPI master at 7.5 MHz, 10 Mb/s Manchester transmit and JTAG at 5 MHz stay 2, 4 and 3
clocks late. Mining roughly halves the I2C programs, but with a protocol family held out
the gain on it is much smaller (I2C write goes from 44 to 42 words instead of 23).
Fusing instructions is therefore not enough. The architect should be given these three
deadlines and asked for parallelism, such as automatic FIFO refill or pin changes that
run alongside other instructions.

Limits of the current version:

- It uses anti-unification with operand ordering only, not e-graphs, so it cannot find
  patterns that need a program to be rewritten first.
- Selection is greedy. Some picks merge unrelated operators and look overfitted.
- Datapaths are synthesized. Register-port and sequencing costs are added from separately
  synthesized parts, and nothing is shared between instructions, so area is an estimate.
- Program size and timing come from a compiler cost model, not from running RTL.

## 2. Agents

All models are open Qwen2.5-Coder checkpoints run in batches on Kaggle T4 x2 machines.
The 7B model writes RTL. The 32B model (4-bit) is the architect and takes over modules
the 7B model cannot finish.

| Agent | Input | Output |
|---|---|---|
| Architect | Competition rules, mined instructions | Specification $S = (I, P, M, G)$ |
| Coder | Module contract and ports | RTL candidates, then patches |
| Verifier | Module contract, never the RTL | Tests and a Python reference model |
| Layout optimizer | Netlist and flow reports | Flow configuration |
| Controller | All tool results | Next action. Ordinary code, no model |

$I$ is the instruction set, $P$ the pin map, $M$ the modules and $G$ the acyclic
dependency graph. Each module carries ports, a behavioral contract, an area budget and
a timing budget. The checker rejects $S$ unless ports match and
$\sum_m a_m + A_{\text{SRAM}} \le \eta A_{\text{tile}}$, with $\eta \approx 0.6$ initially.

The architect works in three stages, and tools check each one:

1. **Instruction set.** It writes each instruction's meaning in the timed-I/O language, so
   the cost model from section 1 measures it. Feedback lists area, unused instructions and
   late programs. The CAN, SWD and infrared programs are never shown to it and only count
   in the final pick.
2. **Block plan.** It writes modules, ports and short descriptions. Wiring is by port name,
   and only memories and repeated modules need explicit connections. The checker requires matching
   widths, one driver per bit, all 24 pins handled and a planned area within
   $\eta A_{\text{tile}}$, then generates the top level itself. It does not detect
   combinational loops between modules, which synthesis catches later.
3. **Behaviors.** One prompt per module asks for its exact cycle-level text, with the whole
   plan in view. The verifier's independent reference models then show where a text can be
   read in two ways.

The first live run asked for stages 2 and 3 in one answer. All 8 replies failed, mostly on
one-line behaviors and on wiring lists that did not match the ports, so the stage was split
and given three new rounds. No text from another design was added to the prompts.

The score to beat on the visible programs is 51,629 um^2 (mined instructions), against
119,866 um^2 for base instructions alone.

First live coder round (untuned Qwen2.5-Coder-7B, 16 samples per module): 28 of 32 compile,
21 synthesize and none is correct. The best FIFO passes 8 of 11 scenarios and the best UART
1 of 13. Two rounds of repair with tool feedback gave no correct module, for this model or for the
tuned one, whose best results were a FIFO at 7 of 11 scenarios and a UART at 1 of 13.

The untuned 32B model (`e0-32b`) wrote 2 correct FIFOs in its first 16 answers and no correct UART after one
repair round. Its UARTs were often near misses that changed state one clock late, which the feedback hid because
it showed only the first wrong clock. Since then the feedback gives each wrong output over the whole scenario, the
search ranks near misses by their share of right samples, and the coder prompt has a rule about registered outputs.
In `e1-32b` the best first answer passed 11 of 13 tests but had a latch, and the search ranked it below designs that pass
1 test, so its repair started one round late. That repair
removed the latch but not the other fault. Tests passed now count before synthesis. Runs from `e1-32b` on use this, so A0 and A1 have to be repeated with it before they are compared.

Module states: `SPEC -> TESTS -> GENERATE -> REPAIR -> PASS`, with
`ESCALATE` to a larger coder and then to the architect.

The verifier (`asicgen/verifier.py`) turns a contract into a frozen test suite without
seeing any RTL:

1. The 32B model writes several independent Python reference models, each with its own
   test inputs. The coder uses a different model size, so the two share fewer mistakes.
2. Each reference model runs in a sandbox on the same inputs, which are standard
   sequences (random, single pulses, resets in mid-operation) plus the written ones.
3. Models that agree on every output form a group. The largest group wins if it has at
   least 3 votes, twice the votes of the next and more than half of all votes. A corrected model replaces its original
   and all corrections of one model share one vote, so feedback cannot buy a majority.
4. Models that disagree are shown the shortest input sequence that separates them, told
   that either can be wrong, and asked to decide from the contract's text.
5. Bugs are injected into the winning model. The suite is accepted if the tests catch at
   least 80% of them. No correct RTL is needed for this.
6. Two groups with 3 or more votes each at the end mark the contract as ambiguous. The
   separating inputs are recorded for the architect.

The suite stores expected outputs as data, so grading RTL never runs generated Python.
`check` runs a suite against the coder's samples (the RTL-scenario matrix below), and
`calibrate` compares it with the handwritten contracts. Neither result reaches a prompt.

With the handwritten FIFO and UART models, the standard sequences alone catch 16 of 16
and 15 of 17 bugs injected into known-good RTL, the same as the handwritten tests.

Known limit: agreement does not detect a mistake that most samples share. The first live run (`v0`) showed a milder
form. It accepted a FIFO model backed by 4 of 10 votes, whose authors all let a pop remove the value pushed in the same
cycle into an empty FIFO. `calibrate` found the error, and `check` would have too, since all 16 of the 32B coder's
FIFOs failed the suite, including 2 that are correct. Since then a model needs more than half of the votes, and the
prompt asks for all conditions to be taken from the state before the clock edge. `v0` is kept as a record and its
suites are not used. A suite may only grade a module once `check` finds a coder sample that passes it.

## 3. Test validation

Weak tests make a misleading reward, so tests are validated before they score anything:

1. **RTL-scenario matrix**, from [CorrectBench](https://arxiv.org/abs/2411.08510).
   Many RTL samples run against every test scenario. A scenario that at least 70% of
   samples fail is suspect, unless more than 25% of samples pass every scenario.
2. **Injected bugs.** The kill rate is measured per module. The pass threshold is
   calibrated on known-good modules: [CodeV-R1](https://arxiv.org/abs/2505.24183)
   reports 65% detection on sequential circuits, so a fixed 80% may be unrealistic.
3. **Reset and clock scenarios** are enumerated explicitly.

Samples are also clustered by simulated behavior, as in
[VRank](https://arxiv.org/abs/2502.00028). VRank uses clusters to choose a candidate.
Here, several large clusters that disagree also flag an ambiguous contract, which goes
back to the architect with the input that separates them.

## 4. Search

- **Correctness phase:** tree search over candidates and repairs.
- **Optimization phase:** the model proposes an idea first, then implements it.
  [EvolVE](https://arxiv.org/abs/2601.18067) found tree search better for correctness
  and idea-guided refinement better for optimization.
- **Selection:** Pareto sorting over correctness, area and delay, following
  [COEVO](https://arxiv.org/abs/2604.15001). A candidate stays in the pool in round $t$
  of $T$ if its test score is at least

$$\theta_t = \theta_{\min} + (1 - \theta_{\min})(t/T)^{\alpha}$$

  so partly correct designs with good structure survive early and only fully correct
  ones survive at the end.
- **Repair:** trace the first wrong signal, slice the RTL to the logic that drives it,
  and allow edits only there, following [Veri-Sure](https://arxiv.org/abs/2601.19747).

## 5. Learning

- **Coder, first round:** LoRA on Qwen2.5-Coder-7B with
  [VeriThoughts](https://huggingface.co/datasets/wilyub/VeriThoughtsTrainSet) (MIT licence). Its answers
  were written by DeepSeek-R1, and only those marked formally equivalent to the original design are
  used. Clocked designs come first. The same test runs before and after training: held-out designs
  checked for equivalence with a SAT solver over 16 steps, and the FIFO and UART contracts under the
  project's evaluator. Modules with those two names are removed from training, though similar FIFOs
  and UARTs under other names can remain.
- **Coder, later rounds:** supervised tuning on passing code and successful repairs, then preference
  pairs. Full reinforcement learning is out of budget: CodeV-R1-7B took about 2,656
  A100 GPU-hours.
- **Per-design training (experiment):** [Alpha-RTL](https://arxiv.org/abs/2606.05253)
  updates the model while it optimizes one design. Its ablation runs took about 36
  A800 GPU-hours each. We try a much smaller version on one area-critical module and
  compare it with a frozen model given the same sample budget.
- **Layout:** Bayesian optimization, with starting points suggested by a model reading
  the flow reports. [ORFS-agent](https://arxiv.org/abs/2506.08332) reports 1.0 to 2.7%
  gains over a standard tuner with 40% fewer iterations, so a small gain is expected.

  `asicgen/optimizer.py` searches eight settings: target clock, density, two timing margins, repair margin,
  synthesis script, a second optimization after routing, and timing-driven placement. Each measurement is a full
  build on GitHub Actions, six at a time. The cost is the shortest clock period at which the slowest corner has no slack
  left, plus penalties for routing errors, antenna errors and too little hold slack, and a small term for area. A
  Gaussian process learns the cost, and the batch takes the points with the largest expected improvement. The first run
  starts from 10 builds made by hand. Only builds without errors can win, and the checks themselves are not searched.
  The target clock can be shorter than the clock in the specification, so a winner still has to be built again and
  pass the whole flow, precheck and netlist test at 60 MHz. Starting points from a model are not built yet.

## 6. Evaluation

The evaluator and hidden protocols are frozen before either track has a design. Each
design supplies RTL, an assembler and an instruction set document. One programming
agent, with the same budget for each design, then implements the hidden protocols.
We report protocols passed, area, clock speed, precheck result and cost.

### Hidden protocols

`asicgen/bench/hidden.py` holds 11 protocols that appear nowhere in the mining corpus: PS/2 receive, I2S, DMX512,
MDIO, LIN with computed parity, a quadrature decoder, DHT22, quad SPI flash, an 8080 display bus, Wiegand and a full
duplex UART. Each has a text for the programming agent and a checker written from the protocol's definition. Tests
show that a reference solution passes in the timed-I/O simulator and that deliberate mistakes fail.

`asicgen/bench/chipbench.py` runs a design's Verilog with cocotb and Icarus. It loads each program through a host link
that is the same for every design (`asicgen/hostlink.py`), plays the other device on the pins and compares what the
host receives. A pin with an unknown value, or driven by both sides to different levels, fails the task.

The repository is public, so "hidden" means that no design agent or prompt receives these tasks. The author of Track B
wrote them too, which favors Track B and must be stated with the results.

### Track B

`designs/four_lane/` has four identical processors that each run one instruction per clock from a 256-word memory
(`ISA.md`). The hardware was committed (5178140) before any hidden program was written (a49cd17), and its behavior has not
changed since. Commit 7713402 only moved the memories out of a generate block for the layout. Three things did change after that: the assembler can name the pins of a parallel bus, the evaluator now
gives inputs the idle levels stated in the task, and the quadrature program was rewritten once after it lost steps.
The programs are by the design's author, so the comparison still needs the programming agent with an equal budget.

Random programs run in lockstep on the RTL and on a Python model written from the ISA document. This found a deadline
counter that wrapped after 65535 clocks and could stop a lane forever.

**Added protocols.** After the comparison, eight more programs were written for this chip: SPI modes 1 to 3, a 100 kHz I2C controller with a repeated
start, an I2C target, a low-speed USB receiver, a 10 Mb/s Ethernet frame, and four protocols at the same time on the four lanes. Their checkers
(`asicgen/bench/extra.py`) test the limits of the standards and reject twelve deliberately broken programs. All eight run on the unchanged RTL, but
their author knew the checkers and the chip, so they show what the hardware can do and say nothing about how easy it is to program.

The stricter I2C checker found that the 400 kHz programs kept SCL low for 1.25 us where the standard asks for 1.3. The four-lane programs now run at 375 kHz.
The programs of the generated chips come from the corpus and still have the old timing.

**Stress test.** `tools/stress.py` runs new random programs for as long as it is told, on the lane against its Python model and on whole generated chips
against the simulator of the language. The results are in `runs/stress-1/stress.json`: 909,000 programs on the lane (363 million clocks),
30,997 on `generated_c3` and 30,795 on `generated_c1`, without a difference. Another 848 did not compile for the generated chips and were not run.

## 7. Track C: generated processors and one shared adapter base

Tracks A and B go on unchanged. Track C gives the models smaller jobs with exact checks.

**Processor generator** (`asicgen/gen`). A design is a table: lanes, FIFO depth, pin slots, the seven constants that fit in
an operand, and added instructions written in the timed-I/O language.

| File | Turns the table into |
|---|---|
| `table.py` | Encodings and the steps of each instruction. Bad tables are refused with a reason |
| `rtl.py`, `blocks/` | Verilog of the whole chip |
| `compiler.py` | A compiler from timed-I/O programs to that chip's memory image, with the fewest words |
| `measure.py` | Protocols passed on the generated chip, program words, lane area, logic delay |

The language's simulator is the reference model. 160 random programs give the same values there and on the generated chip,
for a table with only base instructions and for one with rich instructions. An instruction takes one clock per word.

First measurements, one lane, before layout:

| Table | Training protocols | Words | Lane area | Logic delay |
|---|---|---|---|---|
| Base instructions | 14 of 15 | 459 | 42,804 um^2 | 5.6 ns |
| With the architect's two instructions | 14 of 15 | 447 | 43,789 um^2 | 5.8 ns |
| With 12 instructions from the search | 14 of 15 | 368 | 45,199 um^2 | 5.7 ns |

`search.py` finds added instructions by compiling the training programs with each mined pattern and keeping the one that saves
the most words per area. A pattern has to help two protocol families. `design.py` writes a table as a design for the layout
flow. `designs/generated_c1` is the 12-instruction table with four lanes. Its first two layout builds finished without routing or
netlist errors. The build with a 15.4 ns target reaches 15.5 ns in the slow corner with no open problems, against 16.6 ns
needed, and uses 352,190 um^2 of cells. The other one, at 16.6 ns, has one antenna violation. Precheck and programs on the netlist are still to come.

Full check of both chips with the optimizer's settings, through layout, Tiny Tapeout's precheck, and programs on the final netlist:

| | Four lanes, written directly | Generated table with 12 instructions |
|---|---|---|
| Slowest path | 13.43 ns | 14.08 ns |
| Cell area | 361,089 um² | 355,729 um² |
| Routing, wiring and antenna violations | 0 | 0 |
| Slew warnings, slow corner | 13 | 18 |
| Precheck | passed | passed |
| Programs on the netlist | 26 of 26 | 14 of 14, without Manchester, which is too slow in this design |

The two program sets differ, so these counts do not compare how general the designs are. The hidden protocols will do that.

The Manchester transmitter is one or two clocks too slow between bytes in both, as the compiler writes it. (By hand it fits on the chips from the
design agent, see below.) The hidden protocols were compiled once from
the reference solutions to check the generator, with 8 of 11 passing on both tables. Their results must not guide tables.
The choice of table is still open and belongs to the models and the instruction search.

What a person or an assistant designed here: the generator, its pipeline and its encodings were written with an AI
assistant, by the same author as Track B, but no file comes from the four-lane chip. A write-up has to say so.

**Repair adapter.** A LoRA adapter on the 32B coder that all adapters share. An example is a broken module, the feedback our
evaluator gives for it, the cause and the right module. The right modules are VeriThoughts answers, as in section 5. The bugs
are inserted: wrong operator, constant, signal, width or condition, a missing assignment, an output one clock late, a blocking
assignment. An example counts only if the tests show the bug, and half are chosen because most outputs stay right. FIFOs,
UARTs and every module that names a hidden protocol are left out.

The first set has 3,064 examples from 1,382 modules. Most are small, with a median of 17 lines, against 36 in the test.
The test is a set of 60 broken modules whose names are not in the training data. The adapter is kept only if it repairs
clearly more of them than the plain 32B model. If it does not, no second adapter is trained. A second one would write
programs for generated chips.

Inserted bugs are more regular than a model's own mistakes, so a gain on this test does not prove a gain on real failures.
The UART from `e1-32b` is a separate check: after five rounds with the plain 32B model it still passes 11 of 13 tests.

Baseline: the plain 32B model repairs 86 of 120 (72%), and 48 of the 60 modules at least once. It never finished the UART in
five rounds, so inserted bugs are much easier than its own mistakes. This data set leaves little to learn, and the adapter
is not trained on it alone. The next set has to come from modules that a model wrote itself and got wrong.

**Design agent** (`designer.py`). A model proposes whole tables. Every proposal becomes a chip, and its programs, area and delay go
back to the model. CAN, SWD and infrared are not shown and count only in the final choice. The model is not told what the
instruction search found, so the two can be compared.

| Table | Cost shown to the agent | Cost on the three held-out families | Lane, µm² | Queues, µm² | Logic delay | Words, all programs |
|---|---|---|---|---|---|---|
| Design agent, best table after round 5, the last (`t43`) | 12,963 | -1,166 | 43,646 | 11,448 | 5.29 ns | 415 |
| Design agent, best table after round 3 (`t26`) | 13,681 | -512 | 44,740 | 11,448 | 5.94 ns | 362 |
| Instruction search (`generated_c1`) | 14,232 | -200 | 45,199 | 11,448 | 5.69 ns | 368 |
| Design agent, best table after round 2 (`t18`, from `t10`) | 23,873 | 9,569 | 43,084 | 22,672 | 5.56 ns | 444 |
| Design agent, best table after round 1 (`t10`) | 24,762 | 10,450 | 44,368 | 22,672 | 5.64 ns | 390 |
| Base instructions only | 72,479 | 58,175 | 42,804 | 11,448 | 5.61 ns | 459 |

Lower is better, and extra lanes are credited, so a cost can be negative. In the first round all eight replies were empty because
the reasoning used up every token. With a longer limit, five of eight tables in round 1 and seven of eight in round 2 are valid. They pass 14
of 15 programs and miss Manchester.

**Correction.** The first version of this cost counted the lane without its queues to and from the host, and the task did not say what they
cost. All of the agent's tables therefore use queues of 8 words, and `t10` and `t18` seemed to beat the search. With the queues counted they do
not. The mistake was in the measurement and showed only in layout. `t18` with queues of 4 would cost 12,649, slightly
less than the search's table, but the agent has not proposed it. Rounds up to 3 ran with the old cost. Its stored results are corrected, and it
gets one more round, six in all.

In round 3, still with the old cost, the agent proposed queues of 4 itself, and seven of eight tables were valid. The best one, `t26`, costs 551
less than the search's table and 312 less on the held-out families. The lead is small and comes from synthesis estimates. Layout confirms it for
speed and area, by about 1% each. Round 4 is the first to run with the corrected cost.

The last two rounds ran with the corrected cost. The best table of round 4 costs 14,146. In round 5 the agent proposed `t43`, which costs 9% less than the
search's table and is also best on the held-out families. Its lane is smaller and faster, but its programs are 13% longer. It still misses
the Manchester timing. `designs/system-1_t43` is the chip, and its 14 programs pass on the Verilog. The combined system (`runs/system-1`) now waits for
GPU hours to improve it.

The chips after layout, with the same settings. All pass routing, precheck and their 14 programs on the final netlist:

| | Slowest path | Cell area | Slew warnings, slow corner |
|---|---|---|---|
| Instruction search (`generated_c1`) | 14.08 ns | 355,729 µm² | 18 |
| Design agent (`generated_c2`, from `t18`) | 13.39 ns | 410,194 µm² | 22 |
| Design agent (`generated_c3`, from `t26`) | 13.96 ns | 352,371 µm² | 7 |
| Design agent (`system-1_t43`, from `t43`) | 13.57 ns | 341,399 µm² | 14 |

The slowest path of the `t43` chip is 3.7% shorter than the search's and its cells take 4.0% less area. Its hold margin is 0.11 ns.

One layout per chip cannot tell a small difference from chance, because other settings move the period by more than that. `runs/opt-c3` searched the layout
settings of `generated_c3` with 24 more builds. The fastest reaches 13.45 ns with 372,427 µm² and a hold margin of 0.06 ns. The chosen one reaches 13.52 ns
with 359,908 µm² and 0.16 ns, because a chip with a hold failure works at no clock speed. Its complete layout gives the same numbers and passes routing,
precheck and the 14 programs on the final netlist. The other chips were not tuned themselves, so the table above stays the comparison.

`runs/opt-t43` tunes the chip from `t43` the same way, with 24 more builds. It starts from the results of `opt-c3` instead of random settings, because the first
six builds there were wasted on settings that no chip of this kind wants. The rule for the choice was fixed before the first build. A hold margin below
0.10 ns costs 5 ns for each ns that is missing, and the build with the lowest cost is taken.
It reaches 13.02 ns with 351,424 µm² and a hold margin of 0.10 ns, against 13.57 ns, 341,399 µm² and 0.11 ns before. The complete layout gives the same numbers
and passes routing, precheck and the 14 programs on the final netlist, with 15 slew warnings. The value is the best of 24, so part of the gain is luck. Four of
the six builds in the last batch lie between 13.16 and 13.28 ns.

**The extra protocols on the generated chips.** The eight protocols that were added for `four_lane` also have programs for the generated chips
(`asicgen/bench/programs`). I wrote them by hand, after the chips were finished and with the checkers at hand, so they show what the hardware can do and say nothing
about the agents or the compiler. `asicgen/gen/asm.py` adds jumps, labels and loops counted in clocks to the compiler's language.

| | Extra protocols | Manchester stream, by hand |
|---|---|---|
| `system-1_t43` | 8 of 8 | passes |
| `generated_c3` | 8 of 8 | passes |
| `generated_c2` | 7 of 8, USB receive fails | passes |
| `generated_c1` | 7 of 8, the Ethernet frame needs 319 of 256 words | fails |

**Correction.** Earlier notes call Manchester code too fast for the generated chips. For the design agent's chips that is wrong. The compiler loads the next
byte and starts the next loop between two levels, which takes too long there. By hand both fit in the free clocks, and `t43` streams 10 Mb/s from
the host and sends whole Ethernet frames. The score of 14 of 15 programs stays, because it counts what the compiler writes. On `t43` the SPI modes 1 to 3 run at 6 MHz,
against 7.5 MHz on `four_lane`. The nine programs also pass with the foundry's memory model and on the final netlist of the tuned chip.

**The hidden protocols on `t43`.** This ran after the design agent had finished, so it steered no table. All 11 pass. The compiler turns the reference
solutions into working programs for 8 of them. Three needed programs by hand. The display bus has 10 pins and a lane drives 8, so two lanes share it. The
quadrature decoder needs a second lane that remembers directions while the host is slow. The flash reader only needed longer clock phases. The same programs
also give 11 of 11 on `generated_c1` and `generated_c3`, so this set does not tell the generated chips apart. All programs were written by the author of the
tasks, as on Track B. The programming test on `evolved_e643` below asks whether an independent programmer can use such a chip.

All 20 hand-written programs, the 11 hidden protocols included, also pass on the final netlist of the tuned chip (Actions run 52646643656).

**Better tables without a model.** `asicgen/gen/evolve.py` continues where the design agent and the instruction search stopped. It changes good tables
at random, predicts the area of each child with a linear model, synthesizes the promising ones and runs their programs on the generated chip. The loop follows
evolutionary searches such as [EvolVE](https://arxiv.org/abs/2601.18067), with random changes in place of a language model's. The design agent's cost
turned out to be a poor goal with four lanes. By that cost a chip without any added instruction beats every table so far, because the
cost counts area, of which the chip has plenty, and not speed. The search therefore scores the clocks in the busiest loop of each program, which limit its bit rate,
with 70%, and the program words with 30%, both against the chip without added instructions. The held-out families are not part of the score and are reported at the end.
The first run (`runs/evolve-1`, 766 tables in 1.3 hours) improved the score from 75.5 for `t43` to 52.9. Both numbers include 5 points for 10 Mb/s Manchester code, which
the compiler's own program misses with every table. The best chip had given up the instruction that the hand-written Manchester and Ethernet senders used, so these failed on it at first. They
were rewritten to need no added instruction, and all hand-written programs then passed on both chips. The search now uses the hand-written program for that task.
The second run (`runs/evolve-2`) starts from the best tables of the first. With this scoring `t43` has 70.5, the first run's best 47.9 and
the second run's best 47.55 after 523 more tables, so the search has settled. On the held-out families these two have 82 each and `t43` has 93, so about half of the gain carries over to protocols
that the search did not see. The best table by the shown score, with deep queues, is `designs/evolved`. All 22 hand-written programs pass on it in simulation, with 1218 words
in all against 1295 for `t43_deep`. `designs/evolved_e643` is the first run's best, laid out early to see whether such a chip fits. It does: the
layout (run 52664508911) passes the routing, LVS and Tiny Tapeout checks with a slowest path of 13.75 ns, 453,112 µm² of standard cells and one antenna warning, and all 22 hand-written
programs pass on its netlist (run 52679531678). The first layout of `designs/evolved` itself (run 52671529439) failed:
12 paths miss their hold time by up to 0.13 ns in the fast corner, and the slowest path is 14.60 ns. In the first tuning
batch (`runs/opt-evolved`), five of the six layouts have routing errors (7 to 270), and the clean one reaches only 16.20 ns. The two chips score almost
the same (47.55 and 47.9 on the shown programs, 82 on the held-out ones), so tuning goes on with `designs/evolved_e643` (`runs/opt-evolved-e643`).
With the best settings of its first batch, the full layout of `designs/evolved_e643` (run 52715225010) passes the routing, LVS, antenna, precheck and start-up checks. The slowest
path is 13.83 ns, the hold slack 0.15 ns, the cells take 453,299 µm², and there are 16 slew warnings. All 22 hand-written programs pass on this netlist (run 52729177302).
Two more batches found nothing clearly better. The best clean build reaches 13.76 ns with 443,122 µm² of cells, but has 3 capacitance warnings where this layout has none.

**Deep queues.** This is a change to the generator made by hand, not by an agent. With `"fifo": 128` in a table, each lane gets a second memory that holds 128
values in each direction (`asicgen/gen/blocks/deep.sv`). The lane still sees a small queue that answers at once, so programs keep their clocks.
A queue of 4 values cannot bridge the 1000 clocks that the host needs for one value, so data faster than the host link had to lie in program memory.
`designs/t43_deep` is the chip from `t43` with these queues. In simulation it sends Ethernet frames that the host supplies, and it receives three 10BASE-T frames that follow
each other at the shortest allowed distance, from senders whose clocks are off by 200 millionths. The host decodes and checks what was received
(`asicgen/bench/burst.py`). `tests/rtl/deep_tb.v` sends a million clocks of random traffic through the queues.
The first layout with the settings tuned for `t43` passes the routing, LVS, antenna and Tiny Tapeout checks and the start-up program on its netlist (run 52650012085).
Its slowest path is 14.42 ns, against 13.02 ns for the tuned `t43` and 16.67 ns at the specified 60 MHz. The standard cells take 407,971 µm².
Tuning its settings (`runs/opt-t43-deep`, 24 builds) brings the slowest path to 13.89 ns with 0.16 ns of hold slack and 408,721 µm² of cells.
The full layout with these settings (run 52702913412) gives the same numbers and passes the routing, LVS, antenna, precheck and start-up checks, with 24 slew and 2 capacitance warnings.
All 22 hand-written programs pass on its netlist (run 52713379710).
All 22 hand-written programs pass in simulation and on the netlist of the first layout (run 52659496581), among them all 8 extra and 11 hidden protocols.

**SPI targets and CAN.** Four more hand-written programs run on the two chips with deep queues (`asicgen/bench/more.py`). Three make the chip an SPI
target in modes 1 to 3 for a controller at 3 MHz. The fourth is a CAN node in one lane. It removes the stuffed bits, follows the sender's clock, computes the
checksum bit by bit and acknowledges a frame only if it is right. Its checker sends a damaged frame, a frame that another node stops, a remote frame and one
with a stuffed bit after the checksum, and sender clocks are off by up to 0.4%. On `evolved_e643` it also received 160 random frames with clocks off by up to 0.5%. Like the others, these
programs were written by the author of the checkers. All 26 hand-written programs pass on the final netlists of
`evolved_e643` (Actions run 53300375028) and `t43_deep` (run 53300377297).

**Programming test on `evolved_e643`.** Qwen4 wrote programs for the 11 hidden protocols with only the chip's manual and the task texts (`runs/prog-evolved`).
It had 8 programs per protocol in each of three rounds, and from the second round on it saw its own errors. It solved 5 protocols in the first round, 7 after the second and 8
of 11 in all. The manual and the assembler did not change during the test. The display bus, the flash reader and the I2S sender stay open. The display bus has 10 pins,
and every program put them in one lane, which drives 8, or named the wrong pins. Many other failures are syntax, such as a control line (`djnz`, `rep`) in parentheses. The
older 32B model solved 1 of 11 on Track B, but model and chip both differ there, so the two results do not compare the chips.

After the test the assembler was changed to accept control lines in parentheses and several pieces on one line, and its messages and the manual now explain the end
label of `rep` and how two lanes share a protocol with many pins. The images of all hand-written programs stayed the same. Of the 168 programs from the test, 99 assemble now
against 75 before, and one for the flash reader passes as it was written. This does not count towards the 8 of 11. The changes were made after seeing the failures, so
only new protocols could measure what they are worth.

**Manual and assembler.** `asicgen/gen/manual.py` writes `ISA.md` and `asm.py` for any generated chip from its table. The two examples in the manual are tested.

**Choice of base model.** The pipeline started with Qwen2.5-Coder from 2024. Before any training for Track C, two newer open
models are tested on the same work with `asicgen/model_test.py`: Qwen3.8-27B (August 2026) and Qwen4-35B-A3B (December 2026),
both Apache 2.0 and run at 4 bits. Each gets the 60 held-out repairs, and writes the UART and the FIFO from their contracts. They
think before they answer and the older model does not, so this compares models as they are meant to be used, not at equal
cost. Tracks A0 and A1 keep their models.

**A-Q4** uses the same prompts, samples, rounds and checks as A0 and starts from nothing, so it does not see A0's plans. Qwen4 may
write 20,000 tokens of reasoning before each answer, then has to answer, and uses the temperature its makers recommend. The programming agent stays the
same for every design, because it is part of the comparison. The layout optimizer is a search without a language model.
With a limit of 12,000 and nothing that ends the reasoning, its first job gave eight empty answers, so that round is asked again.

First round of A-Q4 with the reasoning limit (`runs/arch-q4`): all eight instruction sets are valid, against three of eight in A0's first
round. Their costs run from 54,227 to 71,428, and A0's final choice costs 92,288 under the same grader (lower is better). The best
one runs the visible programs in 254 words instead of 284. The SPI master, Manchester transmitter and JTAG shifter still miss their
deadlines, by 3, 3 and 4 clocks instead of 5, 5 and 6. The cost on the held-out programs is the same as A0's, 3,186, so the gain
shows only on the programs that the architect sees.

In the second round seven of eight are valid, and the best cost falls to 41,327 with 243 words. It improves one of the first round's
instruction sets by combining each shift with the wait that follows it. The same three programs still miss their deadlines, by 2, 2 and 3
clocks. The held-out cost has not changed. One round is left.

**Descriptions that contradict the plan.** The architect's first complete plan passed every wiring check, but five of its ten
module descriptions could not be built: the deadline unit needs a count that it has no port for, and the execution unit reads bit
88 of a 32-bit bus. `chip.contradictions` finds such cases. The modules are described again with the finished neighbors in view,
three times at most, and then the plan itself goes back with the missing connections, twice at most.

**Settling disagreements in the verifier.** Full models rarely agree as a whole, but most agree on short inputs. The verifier now takes
the earliest sample on which its models differ. A side with four times the votes of the others wins at once. Otherwise the
model answers nine times what that one value has to be, and two thirds have to agree. Models on the losing side are dropped,
and the next disagreement follows. The same checks of test strength apply before a suite is accepted. This was designed on the
FIFO and UART, so the practice modules, whose right behavior is known, have to confirm it.

Live result with the 32B's own rulings (`runs/v2`): the FIFO suite was accepted. Its model agrees with the trusted one, it catches all 16
planted bugs and it raises no false alarm. The UART failed. The model ruled that the output stays high in the cycle after a start,
which left no candidate. One wrong ruling is enough for that, so the reading of contracts is the weakest step.

Practice modules with the 32B (`runs/v3`), after two of three rounds: no suite is accepted yet. Compared with the known behavior, 17 of
its 151 working models are right: 9 for the tick generator, 4 for the glitch filter, 3 for the edge counter and 1 for the PWM. The pulse
train, sampler, watchdog and arbiter have none, so settling disagreements cannot find a right model there unless the last round
writes one. This comparison only measures the agent and never reaches a prompt.

Result for Qwen4-35B-A3B, with 4-bit weights on the same two T4s (`runs/new-qwen4`), and for Qwen3.8-27B (`runs/new-qwen38`):

| Test | Qwen2.5-Coder-32B | Qwen4-35B-A3B | Qwen3.8-27B |
|---|---|---|---|
| Held-out repairs, 2 tries each | 86 of 120 | 111 of 120 | 107 of 120 |
| FIFO from its contract, first tries | 2 of 16 | 8 of 8 | 6 of 8 |
| UART from its contract | 0 correct in five rounds | 8 of 8 first tries | 6 of 8 first tries |

Qwen4 writes 90 tokens per second and Qwen3.8 writes 30, so Qwen4 is the base for further work. FIFOs and UARTs are common on the web, so the practice modules
are the fairer comparison and come next. The new model runs on the hardware that the old one was chosen for. A trained old model is
therefore only useful if it comes close to the new one.

Plain Qwen4 on the held-out practice modules (`runs/practice-q4-test`, 4 answers for each of 32 tasks): 30 tasks solved and 82
of 128 answers right. By family, tasks solved: burst shifter 12 of 12, pulse meter 4 of 4, stack 4 of 4, sequencer 10 of 12.
Of the 46 failed answers, 31 reached the limit of 14,000 tokens before writing a module, 14 were wrong, and 1 had no module.
The limit is therefore the main cause of failure, and an adapter trained on the shorter right answers could help by reasoning
for less. The run took 3 hours, so the size of the adapter test has to fit the same speed.

**Several adapters on Qwen4** (`asicgen/train/skills.py`). One adapter each for writing a module, repairing one, and reading a
contract exactly, plus one adapter trained on all three together. The training data are the model's own answers, with their
reasoning, that the tools proved right, and items that it sometimes gets wrong come first. No second model writes any of it. The test
gives every held-out item to the plain model, the skill's own adapter and the joint one in the same job. A separate adapter
is worth keeping only if it beats both others. Plain Qwen4 already repairs 111 of 120, so repair has little room to improve.

First timings (`runs/adapters-trial2`), for one text on one T4 with a second one idle: 13 s at 2,048 tokens, 21 s at 4,096, and 212 s
at 8,192. A length that was not used before takes far longer once, so texts are padded to multiples of 1,024. A quarter of the right
answers on the held-out modules fit in about 4,096 tokens and nearly half in 6,144. A second trial (`runs/adapters-trial3`) found where
it slows down: 17 s at 4,096 tokens, 126 s at 5,120 and 150 s at 6,144, because GPU memory runs out. The limit is therefore 4,096.

Plain Qwen4's own answers for the training data (`runs/skills-1`, `runs/practice-q4`), all checked by tools:

| Skill | Right answers | Short enough to use | Mean tokens per answer |
|---|---|---|---|
| Write a module | 264 of 336 | 157 | 5,000 |
| Repair a module | 137 of 154 | 118 | 2,900 |
| Read a contract | 159 of 218 | 61 | 8,500 |

Of the 76 failures in repair and reading, 63 reached the token limit. The length limit was checked with an estimate, and the trainer
drops the texts that turn out longer, so slightly fewer are used. It also means that the adapters see only the model's short reasoning.

Training took 3.7 hours. Mean loss over the first and last quarter of the steps:

| Adapter | Texts used | Steps | First quarter | Last quarter |
|---|---|---|---|---|
| Repair | 93 | 40 | 0.412 | 0.387 |
| Read | 57 | 40 | 0.486 | 0.470 |
| Write | 155 | 40 | 0.333 | 0.316 |
| Joint | 305 | 120 | 0.383 | 0.371 |

The texts are the model's own answers, so it already predicts them well and the loss has little room to fall. Only the test shows
whether the adapters help. One of the joint adapter's steps had an invalid gradient, which the trainer skips.

The adapter test (`runs/adapters-test-1`) has six hours: 32 modules to write, twice, 32 questions on contracts, and the 30 repairs with
the most bugs, each for the plain model, the skill's own adapter and the joint one.

Result, with 188 of 378 answers inside the time limit:

| Skill | Own adapter | Joint adapter | All four adapters at once |
|---|---|---|---|
| Write a module | 18 of 24 | 15 of 24 | 7 of 24 |
| Read a contract | 19 of 24 | 16 of 20 | 21 of 24 |
| Repair a module | 14 of 16 | 14 of 16 | 14 of 16 |

The last column was meant to be the plain model. The worker sent an empty list of adapters for it, and `llama-server` then applies
every loaded adapter at full strength. The low score for writing gave the mistake away: plain Qwen4 had been right in 58 of
96 earlier answers on the same 24 modules, which predicts 14.5 of 24. The worker now gives every adapter a scale, and a test checks it.

The run therefore has no plain control. Against those earlier answers, the write adapter's 18 of 24 is better than the expected
14.5, but plain Qwen4 would reach 18 or more by chance in 6% of cases. All failures of the write adapter ran into the limit of 14,000
tokens, and every module that it finished was right. A second run (`runs/adapters-test-2`) asked for the plain answers
again and gave the plain model and the write adapter more tries at the modules. It returned 104 of 168 answers inside its time limit. Both runs together:

| Skill | Plain Qwen4 | Own adapter | Joint adapter | Own adapter better / worse than plain | p, one-sided |
|---|---|---|---|---|---|
| Write a module | 22 of 37 (59%) | 32 of 56 (57%) | 15 of 24 (62%) | 8 / 12 | 0.87 |
| Read a contract | 17 of 24 (71%) | 19 of 24 (79%) | 16 of 20 (80%) | 5 / 3 | 0.36 |
| Repair a module | 15 of 16 (94%) | 14 of 16 (88%) | 14 of 16 (88%) | 0 / 1 | 1.00 |

The better / worse column compares only items that both answered. No adapter is shown to beat the plain model, and the 18 of 24 in the first run was luck.
The test is too small to rule out a modest gain in reading contracts. The adapters learned from a small set of the model's own short answers,
so this says little about adapters trained on more data. The design agent, the improver and Track A therefore keep the plain Qwen4.
This track is paused since December 27, 2026, and the GPU hours go to the improver and the combined system.

**Chip improver** (`asicgen/improver.py`). Qwen4-35B-A3B rewrites the modules of a finished chip to make it smaller or faster. The layout
optimizer only changes the flow's settings, so this fills the gap between a finished layout and the Verilog.

1. The model gets one module, its place in the chip, the share of logic on each source line, the signals along its longest path, and
   what happened to earlier rewrites. Larger modules get more tries.
2. Yosys has to prove that the rewrite behaves the same in every clock, given the same registers. Ports, resets and instances of
   other modules may not change. A failed proof names the registers or outputs that differ.
3. The whole chip is synthesized with each proven rewrite. The cost is the mean of area and slowest path, relative to the original,
   and neither may get more than 0.5% worse.
4. The best rewrites are combined one after the other. Each combination has to help and to pass all of the chip's visible programs.
   The next round starts from the result.

Programs and manuals stay valid, because nothing changes from clock to clock. That also limits the agent: it cannot add a pipeline
stage or an instruction. It works on any design directory, so chips from every track can go through it, and the comparison has to give
each the same number of rounds. The proof takes about 15 seconds for a lane of the four-lane chip and the synthesis of a whole chip about 20.
Proven rewrites are also training data for an adapter later. No live run has happened yet.

**Combined system** (`asicgen/system.py`). It joins the parts into one run that starts without a design and ends with a checked chip:

| Stage | Who does it | What it decides or checks |
|---|---|---|
| Design | Qwen4 (`gen/designer.py`) | Proposes tables of lanes, buffers and instructions, and sees each generated chip measured |
| Build | Generator, no model | Writes the best table as a complete chip. The programs have to pass on its Verilog |
| Improve | Qwen4 (`improver.py`) | Rewrites modules. Only rewrites that are proven equal and help the whole chip stay |
| Layout | TinyTapeout flow | The chip as generated and as improved, each with precheck and its programs on the final netlist |
| Choose | Fixed rule | Smallest sum of area and period, among chips that pass everything at 60 MHz |

Laying out both versions shows what the improver is worth after routing, and the generated chip remains as a fallback. A person still commits
the chips to the repository, where the layout runs, and the generator is written by hand. The layout result does not go back to the design agent
yet. `runs/system-1` continues the design agent's run `design-1`.

**Runs by teammates.** `docs/teammate-run.md` explains how others run a waiting experiment on their own Kaggle account with
`tools/run_experiment.py`, which can commit every step to a branch under the teammate's own name. `tools/check_result.py` computes the results
again. Track A with Qwen4 (`tracka`), the improver on Track B's chip (`improve`) and the hidden protocols on that chip with Qwen4 (`hidden`) are meant
to run this way, so `runs/arch-q4` is not continued here. For a fair comparison every other chip has to be programmed by Qwen4 with the same budget too.
`runs/improve-c1` applied the improver to the generated chip `generated_c1` on January 2, 2027. Of 36 rewrites in three rounds, 12 were proven to behave the same and 3 are
used, one each in the host link, the lane and the top module. The last round added nothing. Before layout the logic went from 251,963 to 247,980 µm² and the slowest path from
5,921 to 5,885 ps. The result is `designs/improved_c1`. Laid out with the settings of `generated_c1` (run 53254843740), it
passes the routing, LVS, antenna, precheck and start-up checks. Its cells take 343,460 µm² against 355,729 µm², 3.4% less, and the slowest path is 14.12 ns against 14.08 ns. This is one layout
of each chip, so the small difference in speed means nothing and part of the one in area may be chance. `runs/improve-evolved`
did the same for `evolved_e643`. Of 36 rewrites, 14 were proven to behave the same and one, of the lane, is used. Before layout the slowest path went from 6,156 to 6,049 ps and the
area from 297,391 to 297,221 µm². The result is `designs/improved_evolved`. The run first threw this rewrite away, because programs failed on it in simulation although the proof had passed.
The rewrite calls a function that reads signals beyond its arguments. Under `always @*` a simulator does not watch those, while synthesis does, so only the simulation was wrong. The improver
now writes such blocks as `always_comb`, and a person then repeated its selection over the same 36 rewrites. All 26 hand-written programs pass on the result in simulation.
Laid out with the settings of `evolved_e643` (run 53321183431), it passes the routing, LVS, antenna, precheck and start-up checks, and all 26 programs pass on its netlist (run 53334662921).
The slowest path is 13.75 ns against 13.83 ns, the cells take 447,681 µm² against 453,299 µm², and the hold margin is 0.11 ns against 0.15 ns. It has 26 slew warnings against 16 and no
capacitance warnings. Repeated layouts of one chip differ by more than this, so the two are about equal. `runs/opt-improved-evolved` searches settings for it.
`docs/submission-checklist.md` compares the chips with the
competition's rules.

**Practice modules** (`asicgen/train/tasks.py`, `practice.py`). 25 families of small clocked modules, such as a timed sampler, an
arbiter and a watchdog, give tasks whose answers a Python model can check. None is one of the evaluation's modules or a hidden
protocol, and four families are kept for tests. A model writes each module several times. Its wrong answers, which are real
mistakes, become repair tasks for Track C, and right answers become training data for Track D.

**Track D, distillation.** A stronger teacher answers design tasks, tools keep only the answers that pass, and the smaller model
trains on those. A teacher has to build the UART and the FIFO itself first. The better of the two new models is the first
candidate. The evaluation's modules and the hidden protocols stay out of the training tasks.

## 8. Build order

1. Evaluator and submission format
2. Timed-I/O language, protocol corpus and ISA mining
3. Controller, contracts and agent interfaces
4. A0 on a FIFO and a UART, then a full chip
5. Coder tuning and A1, with Track B in parallel
6. Around January 8, choose one design for layout and the write-up

If mining has not produced a usable instruction set by December 31, the architect
proposes one directly and mining becomes a side comparison.
