#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
import logging
import os
from dataclasses import dataclass
from typing import Optional

from shared.common.gcp_memory_utils import (
    get_memory_limit_cgroup_bytes,
    get_tmpfs_size_bytes,
)

MIB = 1024**2
# Metaspace, code cache, thread stacks and GC structures, plus this Python process.
DEFAULT_NON_HEAP_MB = 768
MIN_HEAP_MB = 256


@dataclass(frozen=True)
class HeapBudget:
    """What the container has and how much of it the JVM heap gets.

    RLIMIT_AS is not used: the JVM reserves far more address space than it touches and
    fails to start under it. Capping the heap is what keeps a large feed from getting
    the container killed; the JVM then fails with OutOfMemoryError instead.
    """

    cgroup_limit_bytes: Optional[int]
    volume_bytes: Optional[int]
    heap_bytes: Optional[int]

    def as_metadata(self) -> dict:
        return {
            "cgroup_limit_bytes": self.cgroup_limit_bytes,
            "volume_bytes": self.volume_bytes,
            "heap_bytes": self.heap_bytes,
        }


def compute_heap_budget(volume_path: str) -> HeapBudget:
    """Container memory minus the volume minus a non-heap reserve.

    `heap_bytes` is None off Cloud Run, where no limit can be read and the JVM default
    applies.
    """
    limit = get_memory_limit_cgroup_bytes()
    volume = get_tmpfs_size_bytes(volume_path)
    if not limit:
        return HeapBudget(cgroup_limit_bytes=None, volume_bytes=volume, heap_bytes=None)

    non_heap = int(os.getenv("JVM_NON_HEAP_MB", DEFAULT_NON_HEAP_MB)) * MIB
    heap = max(limit - (volume or 0) - non_heap, MIN_HEAP_MB * MIB)
    logging.info(
        "Memory %.0f MiB, volume %.0f MiB, non-heap reserve %.0f MiB: heap %.0f MiB",
        limit / MIB,
        (volume or 0) / MIB,
        non_heap / MIB,
        heap / MIB,
    )
    return HeapBudget(cgroup_limit_bytes=limit, volume_bytes=volume, heap_bytes=heap)
