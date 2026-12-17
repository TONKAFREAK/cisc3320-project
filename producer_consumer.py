"""HW4: run the same bounded-buffer workload with threads and processes."""

import argparse
import multiprocessing
import queue
import threading
from time import monotonic


def produce(buffer, producer, count):
    for serial in range(count):
        buffer.put((producer, serial))


def consume(buffer, results, work):
    while (item := buffer.get()) is not None:
        # Pure Python work makes the CPU-bound part of the comparison visible.
        digest = item[0] + item[1]
        for _ in range(work):
            digest = (1664525 * digest + 1013904223) & 0xFFFFFFFF
        results.put((item, digest))


def run(mode, producers, consumers, capacity, count, work=0):
    if min(producers, consumers, capacity) < 1 or min(count, work) < 0:
        raise ValueError("producers, consumers and capacity must be positive; count and work must be nonnegative")
    if mode == "processes":
        context = multiprocessing.get_context("spawn")
        make_worker, make_queue = context.Process, context.Queue
    elif mode == "threads":
        make_worker, make_queue = threading.Thread, queue.Queue
    else:
        raise ValueError(f"unknown mode: {mode}")

    buffer = make_queue(capacity)
    results = make_queue()
    readers = [make_worker(target=consume, args=(buffer, results, work))
               for _ in range(consumers)]
    writers = [make_worker(target=produce, args=(buffer, number, count))
               for number in range(producers)]
    started = monotonic()
    for worker in readers + writers:
        worker.start()
    received = {}
    duplicates = 0
    # Drain the result queue while the workers run. Multiprocessing workers
    # can otherwise block at exit while their queue feeder flushes the pipe.
    for _ in range(producers * count):
        item, digest = results.get()
        duplicates += item in received
        received[item] = digest
    for writer in writers:
        writer.join()
    for _ in readers:
        buffer.put(None)
    for reader in readers:
        reader.join()
    if mode == "processes":
        for channel in (buffer, results):
            channel.close()
            channel.join_thread()

    elapsed = monotonic() - started
    expected = {(producer, serial) for producer in range(producers) for serial in range(count)}
    if duplicates or received.keys() != expected:
        raise RuntimeError("missing, unexpected or duplicate items")
    return len(received), sum(received.values()), elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("threads", "processes", "both"), default="both")
    parser.add_argument("--producers", type=int, default=3)
    parser.add_argument("--consumers", type=int, default=3)
    parser.add_argument("--capacity", type=int, default=2)
    parser.add_argument("--items", type=int, default=10, help="items per producer")
    parser.add_argument("--work", type=int, default=0, help="CPU iterations per item")
    parser.add_argument("--stress", action="store_true", help="repeat the four small-buffer cases 20 times per mode")
    args = parser.parse_args()
    modes = ("threads", "processes") if args.mode == "both" else (args.mode,)
    try:
        for mode in modes:
            if args.stress:
                for workers in (1, 3):
                    for capacity in (1, 2):
                        for _ in range(20):
                            run(mode, workers, workers, capacity, 10)
                        print(f"{mode:<9} {workers} + {workers}, capacity {capacity}: 20/20 passed", flush=True)
            else:
                count, checksum, elapsed = run(mode, args.producers, args.consumers,
                                               args.capacity, args.items, args.work)
                print(f"{mode:<9} produced={args.producers * args.items} consumed={count} "
                      f"checksum={checksum} elapsed={elapsed:.3f}s")
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
