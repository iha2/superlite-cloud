"""How many runs may be active at once: the configured number, or an automatic size from the machine."""

FLOOR = 10
BYTES_PER_SLOT = 4_000_000_000


def limit(max_runs: int | None, machine: tuple | None) -> tuple:
    """Return (max_runs, source). `machine` is (cpus, memory_bytes), or None when unknown."""
    if max_runs is not None:
        return max_runs, "SLCLOUD_MAX_RUNS"
    if machine is None:
        return FLOOR, "automatic, machine size unknown"
    cpus, memory = machine
    value = max(FLOOR, min(cpus // 2, memory // BYTES_PER_SLOT))
    return value, f"automatic, {cpus} CPUs and {memory / 1e9:.1f} GB"
