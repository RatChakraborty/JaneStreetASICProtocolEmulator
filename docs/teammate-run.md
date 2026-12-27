# Run one of our chip design experiments

We are building a system that designs a protocol emulator chip for the
[Jane Street / Tiny Tapeout competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/).
A language model (Qwen4) proposes designs on Kaggle's free GPUs, and tools on your computer check every proposal.
We have more experiments than free GPU hours, so you can help by running one on your own Kaggle account.

You can do the steps yourself, or give this whole file to a coding assistant that can run commands on your computer.

## What you need

- Linux, or Windows with WSL. macOS does not work, because the tools use a Linux program to limit memory.
- Python 3.11 or newer, Git, and about 2 GB of free disk space
- Your own Kaggle account with a verified phone number, which Kaggle asks for before it gives GPU and internet access.
  Use the one account that you have. Kaggle does not allow several accounts for one person.
- A computer that can stay on. It mostly waits, and after an interruption you can go on where it stopped.

It costs nothing. Kaggle gives each account a number of free GPU hours a week.

## Choose one experiment

The person who sent you this file may have told you which one. If not, take the first.

| Name | What it does | GPU time, estimated |
|---|---|---|
| `improve` | Qwen4 rewrites parts of our finished chip to make it smaller or faster. A rewrite stays only if it is proven to behave the same. This has not been run yet | about 3 hours |
| `hidden` | Qwen4 reads the manual of our finished chip and writes programs for 11 protocols that the chip was not designed for | 4 to 9 hours |
| `design` | Qwen4 designs a processor from an empty table, in 5 rounds, and sees each result measured. It shows whether our first run was luck | about 5 hours |
| `architect` | Qwen4 finishes an instruction set and plans the whole chip in blocks, without our hand-written generator | 2 to 6 hours |
| `tracka` | The same, and then Qwen4 also writes the tests and the Verilog of every module. Needs `--push`, see below | 15 to 30 hours |

Run one experiment at a time on an account.

## Steps

Install the tools, on Ubuntu or Debian:

```bash
sudo apt-get install -y git iverilog python3-venv
```

Get the code:

```bash
git clone https://github.com/RatChakraborty/JaneStreetASICProtocolEmulator
```

```bash
cd JaneStreetASICProtocolEmulator
```

```bash
python3 -m venv .venv
```

```bash
. .venv/bin/activate
```

```bash
pip install -e '.[test,bench]'
```

Add your Kaggle key. On kaggle.com, open Settings, find API, and create a **legacy API key**. Your browser downloads `kaggle.json`.
Put it at `~/.kaggle/kaggle.json` and make it private:

```bash
chmod 600 ~/.kaggle/kaggle.json
```

Check your computer. This uses no GPU time and takes a few minutes. It has to end with `Ready.`

```bash
python tools/run_experiment.py check
```

Start the experiment. Replace `alex` with a short word for yourself, in small letters. It sets the random numbers, so your run is
independent of other people's.

```bash
python tools/run_experiment.py run improve alex
```

The script submits a private job to your Kaggle account, waits, checks the answers on your computer, and submits the next round. Messages
that say `waiting for Kaggle` are normal, and jobs can stay in Kaggle's queue for hours. If it stops, or if you restart the computer, run the same
command again. If you use up your weekly GPU hours, run it again after Kaggle resets them.

## With write access to the repository

The script can also commit every step under your own GitHub name and push it to the branch `results-alex`. Sign in with `gh auth login` first.
Then there is no file to send back.

```bash
python tools/contributor.py setup
```

```bash
python tools/run_experiment.py run improve alex --push
```

## Send back

At the end the script writes `team-improve-alex-results.zip` in the project folder. Send that file to the person who gave you this one.
It holds the model's answers and the measurements. It does not hold your key, and your Kaggle account name is taken out.

If the run fails or you have to give up, pack what there is. Partial and bad results are useful too:

```bash
python tools/run_experiment.py pack improve alex
```

Also send:

- What went wrong, with the last 30 lines of output, if anything did
- Anything that you or your assistant changed
- The name to use if we credit you in the write-up, or that you prefer not to be named

We compute the results again before we use them.

## Rules for a coding assistant

If you are an assistant that was given this file, your job is to run one experiment and hand over its zip file.

1. Ask the user which experiment and which short name to use, unless they have said so. Then follow the steps above.
2. Ask before you install system packages. Never ask for the Kaggle key in the chat, and never print `kaggle.json`. The user puts the file in place.
3. Do not change files under `asicgen/`, `designs/` or `tools/`, the model, the prompts or the number of rounds. If something does not work,
   report the error instead of working around it.
4. Never edit the files in `runs/` or the zip by hand, and never fill in missing results. A failed run is a valid result.
5. Do not give the model extra hints, and do not show it other designs in this repository.
6. Do not open pull requests or issues. Push only through `--push`, and only if the user asks for it. Commits carry the user's name and no mention of an assistant.
7. Run the experiment as a long background process and look at it now and then. Do not start a second copy of it.
8. At the end, tell the user where the zip file is, what the last lines of output say, and every problem that came up.

## For the person who collects the results

This computes the costs, proofs, area, speed and programs again and reports every difference. `--save` keeps a good run under `runs/`.

```bash
python tools/check_result.py team-improve-alex-results.zip --save
```

For pushed runs, name the branch:

```bash
python tools/check_result.py results-alex
```
