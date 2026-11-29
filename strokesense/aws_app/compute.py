"""Server-owned CPU profiles shared by job submission and the worker.

These values describe allocation, not a measured processing-speed guarantee.
Client requests cannot choose a CPU count, memory size, or thread count.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CpuProfile:
    tier: str
    vcpus: int
    memory_mib: int
    threads: int
    max_video_bytes: int


FREE_CPU_PROFILE = CpuProfile("free", 2, 4096, 2, 100_000_000)
PAID_CPU_PROFILE = CpuProfile("paid", 4, 8192, 4, 750_000_000)


def profile_for_tier(tier: str) -> CpuProfile:
    """Return an exact supported profile; an unknown tier never gets compute."""
    if type(tier) is str and tier == "free":
        return FREE_CPU_PROFILE
    if type(tier) is str and tier == "paid":
        return PAID_CPU_PROFILE
    raise ValueError("Unsupported analysis tier")
