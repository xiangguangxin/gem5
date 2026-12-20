"""Trace 64-byte reads through two TLM bridges without an external model."""

import argparse

import m5
from m5.objects import (
    AddrRange,
    Gem5ToTlmBridge32,
    PyTrafficGen,
    Root,
    SimpleMemory,
    SrcClockDomain,
    System,
    SystemC_Kernel,
    TlmToGem5Bridge32,
    VoltageDomain,
)

parser = argparse.ArgumentParser()
parser.add_argument("--bandwidth", default="8GiB/s")
parser.add_argument("--latency", default="10ns")
args = parser.parse_args()

system = System(mem_mode="timing")
system.clk_domain = SrcClockDomain(clock="1GHz", voltage_domain=VoltageDomain())
system.gen = PyTrafficGen()
system.g2t = Gem5ToTlmBridge32()
system.t2g = TlmToGem5Bridge32()
system.mem = SimpleMemory(
    range=AddrRange("1MiB"), latency=args.latency, bandwidth=args.bandwidth
)
system.gen.port = system.g2t.gem5
system.g2t.tlm = system.t2g.tlm
system.t2g.gem5 = system.mem.port
kernel = SystemC_Kernel(system=system)
root = Root(full_system=False, systemc_kernel=kernel)
m5.instantiate()

# Issue a 64-byte read every 50,000 ticks. Stop between requests 10 and 11.
gen = system.gen
gen.start([gen.createLinear(1000000, 0, 4096, 64, 50000, 50000, 100, 0)])
print(m5.simulate(525000).getCause())
