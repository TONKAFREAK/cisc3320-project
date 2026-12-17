"""Simulate a fixed-size heap."""

import argparse
import shlex
from dataclasses import dataclass


@dataclass(frozen=True)
class Block:
    start: int
    size: int
    name: str | None = None


@dataclass(frozen=True)
class HeapStats:
    used: int
    free: int
    largest_hole: int
    holes: int
    fragmentation: float


class Allocator:
    def __init__(self, capacity=1000, policy="first"):
        if capacity < 1:
            raise ValueError("pool size must be positive")
        self.capacity = capacity
        self.blocks = [Block(0, capacity)]
        self.released = set()
        self.set_policy(policy)

    def set_policy(self, policy):
        if policy not in {"first", "best", "worst"}:
            raise ValueError("policy must be first, best or worst")
        self.policy = policy

    def alloc(self, name, size):
        if not name or size < 1:
            raise ValueError("allocation needs a name and a positive size")
        if any(block.name == name for block in self.blocks):
            raise ValueError(f"allocation already exists: {name}")
        candidates = [(index, block) for index, block in enumerate(self.blocks)
                      if block.name is None and block.size >= size]
        if not candidates:
            raise ValueError(f"out of memory: no hole fits {size} bytes")
        if self.policy == "best":
            index, hole = min(candidates, key=lambda candidate: candidate[1].size)
        elif self.policy == "worst":
            index, hole = max(candidates, key=lambda candidate: candidate[1].size)
        else:
            index, hole = candidates[0]
        allocated = Block(hole.start, size, name)
        replacement = [allocated]
        if size < hole.size:
            replacement.append(Block(hole.start + size, hole.size - size))
        self.blocks[index:index + 1] = replacement
        self.released.discard(name)
        return allocated

    def free(self, name):
        for index, block in enumerate(self.blocks):
            if block.name == name and name is not None:
                break
        else:
            if name in self.released:
                raise ValueError(f"double free: {name}")
            raise ValueError(f"unknown allocation: {name}")
        first = index
        last = index
        if first > 0 and self.blocks[first - 1].name is None:
            first -= 1
        if last + 1 < len(self.blocks) and self.blocks[last + 1].name is None:
            last += 1
        start = self.blocks[first].start
        end = self.blocks[last].start + self.blocks[last].size
        self.blocks[first:last + 1] = [Block(start, end - start)]
        self.released.add(name)
        return block

    def stats(self):
        holes = [block.size for block in self.blocks if block.name is None]
        free = sum(holes)
        largest = max(holes, default=0)
        return HeapStats(self.capacity - free, free, largest, len(holes),
                         1 - largest / free if free else 0.0)


def execute(allocator, args):
    command = args[0] if args else ""
    if command == "alloc" and len(args) == 3:
        name, size = args[1:]
        block = allocator.alloc(name, int(size))
        return f"Allocated {name} at {block.start} ({block.size} bytes)"
    if command == "free" and len(args) == 2:
        name = args[1]
        block = allocator.free(name)
        return f"Freed {name} at {block.start} ({block.size} bytes)"
    if command == "stats" and len(args) == 1:
        stats = allocator.stats()
        return (f"Used: {stats.used}, free: {stats.free}, largest hole: {stats.largest_hole}, "
                f"holes: {stats.holes}, fragmentation: {stats.fragmentation:.1%}")
    if command == "map" and len(args) == 1:
        return "\n".join(f"[{block.start}, {block.start + block.size}) "
                         f"{block.name if block.name is not None else 'free'}"
                         for block in allocator.blocks)
    if command == "policy" and len(args) == 2:
        policy = args[1]
        allocator.set_policy(policy)
        return f"Policy: {policy}"
    raise ValueError("commands: alloc NAME SIZE, free NAME, stats, map, policy first|best|worst")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=1000)
    args = parser.parse_args()
    try:
        allocator = Allocator(args.size)
    except ValueError as error:
        parser.error(str(error))
    while True:
        try:
            command = shlex.split(input())
            if command == ["exit"]:
                return
            if command:
                print(execute(allocator, command))
        except EOFError:
            return
        except ValueError as error:
            print(f"Error: {error}")


if __name__ == "__main__":
    main()
