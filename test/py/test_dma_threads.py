#
# Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
#
#  Redistribution and use in source and binary forms, with or without
#  modification, are permitted provided that the following conditions are met:
#      * Redistributions of source code must retain the above copyright
#        notice, this list of conditions and the following disclaimer.
#      * Redistributions in binary form must reproduce the above copyright
#        notice, this list of conditions and the following disclaimer in the
#        documentation and/or other materials provided with the distribution.
#      * Neither the name of Nutanix nor the names of its contributors may be
#        used to endorse or promote products derived from this software without
#        specific prior written permission.
#
#  THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
#  AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
#  IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
#  ARE DISCLAIMED. IN NO EVENT SHALL <COPYRIGHT HOLDER> BE LIABLE FOR ANY
#  DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
#  (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
#  SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
#  CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
#  LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY
#  OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH
#  DAMAGE.
#

"""
Message-based DMA (vfu_sgl_read/vfu_sgl_write) from a thread other than the one
calling vfu_run_ctx, with twin-socket mode: it works while client commands are
handled, and a lost connection is reset once, by the thread calling vfu_run_ctx.
"""

from libvfio_user import *
import mmap
import select
import socket
import threading

MAP_ADDR = 0x10000000
MAP_SIZE = 16 << PAGE_SHIFT

TWIN_CAPS = {
    "capabilities": {
        "max_data_xfer_size": PAGE_SIZE,
        "twin_socket": {
            "supported": True,
        },
    }
}

ctx = None
client = None
responder = None
resets = []


@vfu_reset_cb_t
def count_reset(ctx, reset_type):
    resets.append(reset_type)
    return 0


class Responder:
    """
    Services the server's DMA commands arriving on the twin socket, against an
    internal buffer, on a thread of its own.
    """

    def __init__(self, sock):
        # A duplicate, so that closing the client's socket at disconnect does
        # not end the thread.
        self.sock = socket.socket(fileno=os.dup(sock.fileno()))
        (self.pipe_r, self.pipe_w) = os.pipe()
        self.data = bytearray(MAP_SIZE)
        self.count = 0
        self.thread = threading.Thread(target=self.__run)
        self.thread.start()

    def __run(self):
        while True:
            (ready, _, _) = select.select([self.sock, self.pipe_r], [], [])
            if self.pipe_r in ready:
                break

            _, msg_id, cmd, payload = get_msg_fds(self.sock,
                                                  VFIO_USER_F_TYPE_COMMAND)
            assert cmd in [VFIO_USER_DMA_READ, VFIO_USER_DMA_WRITE]
            access, data = vfio_user_dma_region_access.pop_from_buffer(payload)
            offset = access.addr - MAP_ADDR

            if cmd == VFIO_USER_DMA_READ:
                data = self.data[offset:offset + access.count]
            else:
                self.data[offset:offset + access.count] = data
                data = bytearray()
            self.count += 1

            send_msg(self.sock, cmd, VFIO_USER_F_TYPE_REPLY,
                     payload=payload[:c.sizeof(access)] + data,
                     msg_id=msg_id)

        os.close(self.pipe_r)
        self.sock.close()

    def shutdown(self):
        # Closing the write end of the pipe ends the thread.
        os.close(self.pipe_w)
        self.thread.join()


def map_dma_region():
    flags = VFIO_USER_F_DMA_REGION_READ | VFIO_USER_F_DMA_REGION_WRITE
    payload = vfio_user_dma_map(argsz=len(vfio_user_dma_map()),
                                flags=flags,
                                offset=0,
                                addr=MAP_ADDR,
                                size=MAP_SIZE)
    # No file descriptor: the region can only be reached with DMA messages.
    msg(ctx, client.sock, VFIO_USER_DMA_MAP, payload)


def write_thread(sg, data, count, results):
    for _ in range(count):
        ret = vfu_sgl_write(ctx, sg, 1, data, 0)
        results.append((ret, c.get_errno() if ret != 0 else 0))


def lookup_sg(length=64):
    ret, sg = vfu_addr_to_sgl(ctx,
                              dma_addr=MAP_ADDR + 0x1000,
                              length=length,
                              max_nr_sgs=1,
                              prot=mmap.PROT_READ | mmap.PROT_WRITE)
    assert ret == 1
    return sg


def setup_function(function):
    global ctx, client, responder
    resets.clear()
    # No quiesce callback: nothing here stops the DMA thread, as in a server
    # that excludes the lookup itself.
    ctx = prepare_ctx_for_dma(quiesce=None, reset=count_reset)
    assert ctx is not None
    client = connect_client(ctx, TWIN_CAPS)
    assert client.client_cmd_socket is not None
    responder = None


def teardown_function(function):
    if responder is not None:
        responder.shutdown()
    if client.sock is not None:
        client.disconnect(ctx)
    vfu_destroy_ctx(ctx)


def test_has_twin_socket():
    """vfu_has_twin_socket() is true only when twin-socket was negotiated."""
    global client
    assert vfu_has_twin_socket(ctx)

    client.disconnect(ctx)
    client = connect_client(ctx)
    assert client.client_cmd_socket is None
    assert not vfu_has_twin_socket(ctx)


def test_dma_beside_run_ctx():
    """
    Message DMA from another thread completes while this thread handles client
    commands with vfu_run_ctx, and no reset happens.
    """
    global responder
    map_dma_region()
    responder = Responder(client.client_cmd_socket)
    sg = lookup_sg()

    data = bytearray([x & 0xff for x in range(0, sg[0].length)])
    results = []
    count = 200
    thread = threading.Thread(target=write_thread,
                              args=(sg, data, count, results))
    thread.start()

    # Keep the server busy with client commands for as long as it does DMA.
    reads = 0
    while thread.is_alive() or reads < 50:
        read_region(ctx, client.sock, VFU_PCI_DEV_CFG_REGION_IDX, 0, 4)
        reads += 1
    thread.join()

    assert results == [(0, 0)] * count
    responder.shutdown()
    assert responder.count == count
    assert bytes(responder.data[0x1000:0x1000 + len(data)]) == bytes(data)
    assert resets == []
    responder = None


def test_dma_connection_lost():
    """
    A connection lost during a DMA transfer fails the transfer with ENOTCONN,
    and the context is reset once, by the thread calling vfu_run_ctx.
    """
    map_dma_region()
    sg = lookup_sg()

    # Nothing answers the DMA command, so the thread waits for the reply.
    data = bytearray(sg[0].length)
    results = []
    thread = threading.Thread(target=write_thread,
                              args=(sg, data, 1, results))
    thread.start()
    (ready, _, _) = select.select([client.client_cmd_socket], [], [], 10)
    assert ready

    # Closes both sockets, and has vfu_run_ctx notice the loss.
    client.disconnect(ctx)
    thread.join(10)
    assert not thread.is_alive()

    assert results == [(-1, errno.ENOTCONN)]
    assert len(resets) == 1


def test_dma_after_connection_lost():
    """
    A transfer after the connection was lost fails with ENOTCONN without
    resetting the context again, and works once a client attaches again.
    """
    global client, responder
    map_dma_region()
    sg = lookup_sg()
    client.disconnect(ctx)
    assert len(resets) == 1

    results = []
    write_thread(sg, bytearray(sg[0].length), 1, results)
    assert results == [(-1, errno.ENOTCONN)]
    assert len(resets) == 1

    client = connect_client(ctx, TWIN_CAPS)
    assert vfu_has_twin_socket(ctx)
    map_dma_region()
    responder = Responder(client.client_cmd_socket)
    sg = lookup_sg()
    data = bytearray([x & 0xff for x in range(0, sg[0].length)])
    results = []
    write_thread(sg, data, 1, results)
    assert results == [(0, 0)]
    responder.shutdown()
    assert responder.count == 1
    assert bytes(responder.data[0x1000:0x1000 + len(data)]) == bytes(data)
    responder = None


# ex: set tabstop=4 shiftwidth=4 softtabstop=4 expandtab: #
