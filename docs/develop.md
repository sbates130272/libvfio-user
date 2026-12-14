Developing with libvfio-user
============================

The API is currently documented via the [libvfio-user header file](../include/libvfio-user.h),
along with some additional [documentation](./).

The library is actively under development, and should not yet be considered a
stable API/ABI.

The protocol itself can be considered stable and will not break backwards
compatibility. See the QEMU repository for the [canonical protocol
definition](https://www.qemu.org/docs/master/interop/vfio-user.html).

The API is not thread safe, but individual `vfu_ctx_t` handles can be
used separately by each thread: that is, there is no global library state.

One exception is message-based DMA, `vfu_sgl_read()` and `vfu_sgl_write()`
without `VFU_SGL_DIRECT_ACCESS`. When the client negotiated twin-socket mode
(`vfu_has_twin_socket()`), the DMA commands and their replies use a socket that
nothing else reads or writes, and these calls may be made from a thread other
than the one calling `vfu_run_ctx()`, at the same time. A server can then keep
answering client commands while a DMA transfer waits for the client. Calls from
several threads are serialised by the library. Get the `dma_sg_t` from
`vfu_addr_to_sgl()` while no DMA map or unmap can be processed, as for any use
of the DMA lookup functions. If the connection is lost, the transfer fails with
`ENOTCONN` and the thread calling `vfu_run_ctx()` resets the context.

See [Accessing memory with libvfio-user](memory-mapping.md) for more details on
how to manage memory.

See [Examples](examples.md) for some simple examples of using the library.

Supported features
------------------

With the client support found in
[cloud-hypervisor](https://github.com/cloud-hypervisor/cloud-hypervisor/) or
[qemu](https://gitlab.com/qemu-project/qemu), most guest VM use cases will work.

However, guests with an IOMMU (vIOMMU) will not currently work: the number of
DMA regions is strictly limited, and there are also issues with some server
implementations such as SPDK's virtual NVMe controller.

Currently, `libvfio-user` has explicit support for PCI devices only. In
addition, only PCI endpoints are supported (no bridges etc.).

Live migration
--------------

The `master` branch of `libvfio-user` implements live migration with a protocol
based on vfio's v2 protocol. Currently, there is no support for this in any qemu
client. Contributions are welcome!
