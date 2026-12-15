"""Offline matching only. Run from the project root."""
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from time import perf_counter, process_time
import argparse
import numpy as np
import config
from core import template_match as tm


def compare():
    rng = np.random.default_rng(60)
    frame = rng.integers(0, 256, (1080, 1920, 3), dtype=np.uint8)
    templates = {str(i): rng.integers(0, 256, (44, 60, 3), dtype=np.uint8) for i in range(3)}
    config.STATIC_MISS_CACHE = False
    for count in (1, 2, 3):
        with ThreadPoolExecutor(count) as pool:
            timings = []
            for _ in range(8):
                start, cpu = perf_counter(), process_time()
                if count == 1:
                    results = tm.match_all_templates(frame, templates)
                else:
                    futures = [pool.submit(tm.match_all_templates, frame, {k: v}) for k,v in templates.items()]
                    results = {k:v for f in futures for k,v in f.result().items()}
                assert len(results) == 3 and all(p is None for p, _ in results.values())
                timings.append(((perf_counter()-start)*1000, (process_time()-cpu)*1000))
            print("workers, wall ms, CPU ms", count, *(round(median(t), 2) for t in zip(*timings[1:])))
    config.STATIC_MISS_CACHE = True


def soak(rounds):
    rng = np.random.default_rng(60)
    tpl = rng.integers(0, 256, (44, 60, 3), dtype=np.uint8)
    frame = np.zeros((540, 960, 3), np.uint8)
    start = perf_counter()
    for i in range(rounds):
        frame[100:144, 200:260] = tpl if i % 100 < 90 else 0
        frame[5:10, 20:30] = i % 255
        pos, _ = tm.match_all_templates(frame, {"target": tpl})["target"]
        assert pos == ((230, 122) if i % 100 < 90 else None), (i, pos)
    print("frames, seconds, cached scales", rounds, round(perf_counter()-start, 2), len(tm._SCALED_CACHE))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--frames", type=int, default=0)
    args = parser.parse_args()
    if args.frames:
        soak(args.frames)
    else:
        compare()
