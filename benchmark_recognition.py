"""Offline benchmark. Run with python benchmark_recognition.py."""
from statistics import median
from time import perf_counter

import numpy as np

from core import template_match as tm


def main():
    rng = np.random.default_rng(60)
    frame = rng.integers(0, 256, (1080, 1920, 3), dtype=np.uint8)
    templates = {str(i): rng.integers(0, 256, (40, 50, 3), dtype=np.uint8)
                 for i in range(3)}
    for case in ("miss", "three misses", "static miss", "moving miss", "roi miss", "cold", "stable", "roi"):
        selected = templates if case == "three misses" else {"0": templates["0"]}
        expected = None
        if "miss" not in case:
            frame[400:440, 800:850] = templates["0"]
            expected = (825, 420)
        rect = (700, 300, 1100, 600) if case.startswith("roi") else None
        times = []
        for i in range(10):
            if case == "moving miss":
                frame[100:125, 60:140] = i
            if case not in ("stable", "static miss", "moving miss", "roi miss") or not i:
                tm.clear_last_hits()
            start = perf_counter()
            results = tm.match_all_templates(frame, selected, search_rect=rect)
            times.append((perf_counter() - start) * 1000)
            assert all(results[k][0] == expected for k in selected), results
        print(case, round(median(times[3:]), 2), "ms")


if __name__ == "__main__":
    main()
