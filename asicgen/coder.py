"""Prompts for the RTL coder and extraction of its answer."""
import re

from .train import data

SYSTEM = ("You are an RTL engineer. You write synthesizable SystemVerilog for a 130 nm ASIC. "
          "Rules: one module only. No initial blocks, delays, system tasks, latches or compiler "
          "directives. Use only the ports given. Every register is reset by rst_n. "
          "A registered output changes one clock after the condition that sets it, so assign the output of a new "
          "state in the branch that enters the state, and count its first clock. "
          "Answer with one ```systemverilog code block that holds the whole module.")


def generate(contract):
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Behavior:\n{contract.behavior}\n\nInterface, which must not "
             f"change:\n```systemverilog\n{contract.header()}\n```\n\nThink briefly about the state you "
             "need and the edge cases, then write the module."}]


def repair(contract, rtl, feedback):
    return [*generate(contract),
            {"role": "assistant", "content": f"```systemverilog\n{rtl}\n```"},
            {"role": "user", "content": "The tools reported these problems. Values are binary, and x means "
             f"unknown.\n{feedback[:3000]}\n\nExplain the cause in one or two sentences, then give the "
             "corrected full module. Change only what the fix needs."}]


def generate_tuned(contract):
    """The prompt form that the tuned coder was trained on."""
    return data.contract_prompt(contract)


def repair_tuned(contract, rtl, feedback):
    return [*generate_tuned(contract),
            {"role": "assistant", "content": f"```systemverilog\n{rtl}\n```"},
            {"role": "user", "content": "The tools reported these problems. Values are binary, and x means "
             f"unknown.\n{feedback[:3000]}\n\nReason about the cause, then give the corrected full module."}]


def extract(text, name):
    """The last code block that defines the module, or None."""
    blocks = re.findall(r"```(?:systemverilog|verilog|sv)?\s*\n(.*?)```", text, re.S)
    for b in reversed(blocks):
        if re.search(rf"\bmodule\s+{name}\b", b):
            return b.strip()
    return None
