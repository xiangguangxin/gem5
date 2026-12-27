"""Drive two MSI L1 controllers with one isolated access per time slot."""

import argparse
from pathlib import Path

import m5
from m5.objects import (
    AddrRange,
    PyTrafficGen,
    Root,
    RubyPortProxy,
    RubySequencer,
    SimpleMemory,
    SrcClockDomain,
    System,
    VoltageDomain,
)

repo = Path(__file__).resolve().parents[3]
m5.util.addToPath(str(repo / "configs/learning_gem5/part3"))
from msi_caches import DirController, L1Cache, MyCacheSystem, MyNetwork

CASES = {
    "cold": ["AR"],
    "shared": ["AR", "BR"],
    "upgrade": ["AR", "BR", "AW"],
    "transfer": ["AW", "BW"],
}
ADDRESS = 0x1200
SLOT = 500_000  # 500 ns at 1 ps per tick


def traffic(source, name, operations):
    for actor, operation in operations:
        if actor != name:
            yield source.createIdle(SLOT)
            continue
        # An eight-byte data limit allows exactly one packet per active slot.
        read_percent = 100 if operation == "R" else 0
        yield source.createLinear(
            SLOT, ADDRESS, ADDRESS + 64, 8, 1000, 1000, read_percent, 8
        )
    yield source.createIdle(2 * SLOT)


def connect(system):
    ruby = system.caches
    ruby.network = MyNetwork(ruby)
    ruby.number_of_virtual_networks = 3
    ruby.network.number_of_virtual_networks = 3
    ruby.controllers = [
        L1Cache(system, ruby, source) for source in system.sources
    ] + [DirController(ruby, system.mem_ranges, [system.memory])]
    ruby.sequencers = [
        RubySequencer(
            version=i, dcache=ruby.controllers[i].cacheMemory, ruby_system=ruby
        )
        for i in range(len(system.sources))
    ]
    ruby.num_of_sequencers = len(ruby.sequencers)
    for i, source in enumerate(system.sources):
        ruby.controllers[i].sequencer = ruby.sequencers[i]
        source.port = ruby.sequencers[i].in_ports
    ruby.network.connectControllers(ruby.controllers)
    ruby.network.setup_buffers()
    ruby.sys_port_proxy = RubyPortProxy(ruby_system=ruby)
    system.system_port = ruby.sys_port_proxy.in_ports


parser = argparse.ArgumentParser()
parser.add_argument("case", choices=CASES)
operations = CASES[parser.parse_args().case]
m5.ticks.setGlobalFrequency("1ps")
system = System(mem_mode="timing", mem_ranges=[AddrRange("512MiB")])
system.clk_domain = SrcClockDomain(clock="1GHz", voltage_domain=VoltageDomain())
system.sources = [PyTrafficGen(clk_domain=system.clk_domain) for _ in "AB"]
system.memory = SimpleMemory(
    range=system.mem_ranges[0], latency="50ns", bandwidth="0GiB/s"
)
system.caches = MyCacheSystem()
connect(system)
root = Root(full_system=False, system=system)
m5.instantiate()
for source, name in zip(system.sources, "AB"):
    source.start(traffic(source, name, operations))
limit = (len(operations) + 1) * SLOT
event = m5.simulate(limit)
if m5.curTick() != limit:
    raise RuntimeError(event.getCause())
print("Completed time slots:", *operations)
