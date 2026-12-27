# Copyright 2019 Google, Inc.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met: redistributions of source code must retain the above copyright
# notice, this list of conditions and the following disclaimer;
# redistributions in binary form must reproduce the above copyright
# notice, this list of conditions and the following disclaimer in the
# documentation and/or other materials provided with the distribution;
# neither the name of the copyright holders nor the names of its
# contributors may be used to endorse or promote products derived from
# this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

from m5.objects.SystemC import SystemC_ScModule
from m5.objects.Tlm import (
    TlmInitiatorSocket,
    TlmTargetSocket,
)
from m5.params import *
from m5.proxy import *


class Gem5ToTlmBridgeBase(SystemC_ScModule):
    # gem5 → SystemC，例如 CPU 读 NPU 寄存器。type 是 gem5 的对象类型名。
    type = "Gem5ToTlmBridgeBase"
    # 这是抽象基类，接线时使用下方指定了 socket 位宽的具体类。
    abstract = True
    # cxx_class 和 cxx_header 指定对应的 C++ 类及其声明所在的头文件。
    cxx_class = "sc_gem5::Gem5ToTlmBridgeBase"
    cxx_header = "systemc/tlm_bridge/gem5_to_tlm.hh"

    # Parent.any 默认从父对象层级查找所属的 System，桥通过它调度响应事件。
    system = Param.System(Parent.any, "system")

    # CPU 经 XBar 发来请求，桥通过这个端口接收，再把设备响应送回上游。
    gem5 = ResponsePort("gem5 response port")
    # 桥向 XBar 公布的地址范围，可填写多个。地址命中时，XBar 把请求送到此桥。
    addr_ranges = VectorParam.AddrRange(
        [], "Addresses served by this port's TLM side"
    )


class TlmToGem5BridgeBase(SystemC_ScModule):
    # SystemC → gem5，例如 NPU 的 DMA 引擎读取 gem5 内存。
    type = "TlmToGem5BridgeBase"
    abstract = True
    cxx_class = "sc_gem5::TlmToGem5BridgeBase"
    cxx_header = "systemc/tlm_bridge/tlm_to_gem5.hh"

    # 同样通过 Parent.any 获取所属的 gem5 System。
    system = Param.System(Parent.any, "system")

    # 桥通过这个端口向 XBar 发起请求并接收响应。目标地址来自每笔 TLM 事务。
    gem5 = RequestPort("gem5 request port")


class Gem5ToTlmBridge32(Gem5ToTlmBridgeBase):
    type = "Gem5ToTlmBridge32"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::Gem5ToTlmBridge<32>"
    cxx_header = "systemc/tlm_bridge/gem5_to_tlm.hh"
    override_create = True

    # 桥通过此 socket 向 SystemC 设备发起请求。32 表示总线位宽，单位为 bit。
    tlm = TlmInitiatorSocket(32, "TLM initiator socket")


class Gem5ToTlmBridge64(Gem5ToTlmBridgeBase):
    type = "Gem5ToTlmBridge64"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::Gem5ToTlmBridge<64>"
    cxx_header = "systemc/tlm_bridge/gem5_to_tlm.hh"
    override_create = True

    tlm = TlmInitiatorSocket(64, "TLM initiator socket")


class Gem5ToTlmBridge128(Gem5ToTlmBridgeBase):
    type = "Gem5ToTlmBridge128"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::Gem5ToTlmBridge<128>"
    cxx_header = "systemc/tlm_bridge/gem5_to_tlm.hh"
    override_create = True

    tlm = TlmInitiatorSocket(128, "TLM initiator socket")


class Gem5ToTlmBridge256(Gem5ToTlmBridgeBase):
    type = "Gem5ToTlmBridge256"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::Gem5ToTlmBridge<256>"
    cxx_header = "systemc/tlm_bridge/gem5_to_tlm.hh"
    override_create = True

    tlm = TlmInitiatorSocket(256, "TLM initiator socket")


class Gem5ToTlmBridge512(Gem5ToTlmBridgeBase):
    type = "Gem5ToTlmBridge512"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::Gem5ToTlmBridge<512>"
    cxx_header = "systemc/tlm_bridge/gem5_to_tlm.hh"
    override_create = True

    tlm = TlmInitiatorSocket(512, "TLM initiator socket")


class TlmToGem5Bridge32(TlmToGem5BridgeBase):
    type = "TlmToGem5Bridge32"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::TlmToGem5Bridge<32>"
    cxx_header = "systemc/tlm_bridge/tlm_to_gem5.hh"
    override_create = True

    # 桥通过此 socket 接收 SystemC 发起方的请求，再从 gem5 端口转发。
    tlm = TlmTargetSocket(32, "TLM target socket")


class TlmToGem5Bridge64(TlmToGem5BridgeBase):
    type = "TlmToGem5Bridge64"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::TlmToGem5Bridge<64>"
    cxx_header = "systemc/tlm_bridge/tlm_to_gem5.hh"
    override_create = True

    tlm = TlmTargetSocket(64, "TLM target socket")


class TlmToGem5Bridge128(TlmToGem5BridgeBase):
    type = "TlmToGem5Bridge128"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::TlmToGem5Bridge<128>"
    cxx_header = "systemc/tlm_bridge/tlm_to_gem5.hh"
    override_create = True

    tlm = TlmTargetSocket(128, "TLM target socket")


class TlmToGem5Bridge256(TlmToGem5BridgeBase):
    type = "TlmToGem5Bridge256"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::TlmToGem5Bridge<256>"
    cxx_header = "systemc/tlm_bridge/tlm_to_gem5.hh"
    override_create = True

    tlm = TlmTargetSocket(256, "TLM target socket")


class TlmToGem5Bridge512(TlmToGem5BridgeBase):
    type = "TlmToGem5Bridge512"
    cxx_template_params = ["unsigned int BITWIDTH"]
    cxx_class = "sc_gem5::TlmToGem5Bridge<512>"
    cxx_header = "systemc/tlm_bridge/tlm_to_gem5.hh"
    override_create = True

    tlm = TlmTargetSocket(512, "TLM target socket")
