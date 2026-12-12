"""Fastest-possible maze shortest-path solver (Python 3.13, stdlib only).

Two BFS engines, dispatched per maze:

* Bit-parallel BFS: the whole grid is one Python big int (1 bit per cell,
  wall padding on both sides so horizontal shifts cannot wrap).  One BFS
  level is a handful of C-implemented big-int shifts/ORs/ANDs, so the cost
  per level depends on grid size, not on how many cells are in the frontier.
  This wins by a large factor on open grids and random-wall mazes, where
  frontiers are wide and the number of levels is small.

* Level-list BFS ("deque" engine): classic BFS with a Python list as the
  frontier and a bytearray visited/wall map.  Cost is per visited cell, so
  it wins on corridor/perfect mazes where the frontier is 1-3 cells wide
  but the path (and therefore the number of bit-BFS levels) is thousands
  of steps long.  Bidirectional BFS and A* were benchmarked and were
  slower in CPython (per-cell heap/mark overhead outweighs the saved
  visits; for the bit engine bidirectional expansion does not even reduce
  the number of big-int level expansions).

Dispatch: a cheap sampled-density estimate (6 rows, in adjacent pairs so
alternating corridor/wall rows of perfect mazes average out) sends
low-open-density mazes (perfect mazes, snakes, high wall density) straight
to the list engine without building the bit mask; clearly open mazes go
straight to the bit engine; the ambiguous band uses the exact open-cell
count from the mask.  Both engines can hand over mid-search: the bit
engine switches to the list engine if the frontier stays tiny at three
consecutive checks (wide-corridor mazes), and the list engine switches
back to the bit engine if its frontier explodes early (a room reached
through a corridor).  At most one switch each way, so no thrashing.

Input:  T, then per maze "R C" and R rows of '.', '#', one 'S', one 'E'.
Output: T lines, the minimum 4-directional steps from S to E, or -1.
"""

import os
import sys

# '.'/'S'/'E' -> '1', '#' -> '0'  (for int(bitstring, 2) open-cell mask)
_TABLE_BITS = bytes.maketrans(b".SE#", b"1110")
# '.'/'S'/'E' -> 0, '#' -> 1  (visited/wall bytearray for the list engine)
_TABLE_WALL = bytes.maketrans(b".SE#", b"\x00\x00\x00\x01")
# avail bitstring '0' -> 1 (wall/visited), '1' -> 0 (unvisited open)
_TABLE_VIS = bytes.maketrans(b"01", b"\x01\x00")
# visited bytearray 0 -> '1' (unvisited open), 1 -> '0' (wall/visited)
_TABLE_BACK = bytes.maketrans(b"\x00\x01", b"10")


def _bit_pure(f, avail, e_bit, w, d):
    """Bit-parallel BFS to completion.  f = frontier bitmask at distance d,
    avail = unvisited open cells (including E), e_bit = E's bit."""
    while True:
        f = ((f << 1) | (f >> 1) | (f << w) | (f >> w)) & avail
        if not f:
            return -1
        d += 1
        if f & e_bit:
            return d
        avail ^= f


def _bit_phase(f, avail, e_bit, w, d, pc_thresh):
    """Bit-parallel BFS that may hand over to the list engine.

    Returns (ans, f, avail, d); ans is None when the frontier has stayed
    <= pc_thresh cells at three consecutive checks (a corridor maze, where
    per-cell BFS is cheaper than per-level big-int work) and enough cells
    remain for the conversion to pay off.
    """
    next_check = d + 10
    gap = 12
    small = 0
    while True:
        f = ((f << 1) | (f >> 1) | (f << w) | (f >> w)) & avail
        if not f:
            return -1, f, avail, d
        d += 1
        if f & e_bit:
            return d, f, avail, d
        avail ^= f
        if d == next_check:
            next_check = d + gap
            gap = 24
            if f.bit_count() <= pc_thresh:
                small += 1
                if small >= 3 and avail.bit_count() >= 700:
                    return None, f, avail, d
            else:
                small = 0


def _deque_phase(vis, frontier, e, w, d, remaining, allow_switch):
    """Level-list BFS.  vis: bytearray, 1 = wall/visited, 0 = unvisited
    open (E included).  frontier: cell indices at distance d.

    Returns (ans, vis, frontier, d, remaining); ans is None when the
    frontier explodes (>= 32 cells with >= 800 estimated cells remaining)
    during the first 256 levels, meaning bit-parallel BFS will be cheaper
    for the rest.  The switch check is only done in that early segment:
    checking len()/remaining on every one of thousands of corridor levels
    measurably slows the common case.
    """
    if allow_switch:
        limit = d + 256
        while frontier and d < limit:
            d += 1
            nxt = []
            ap = nxt.append
            for idx in frontier:
                nb = idx - 1
                if not vis[nb]:
                    if nb == e:
                        return d, vis, nxt, d, remaining
                    vis[nb] = 1
                    ap(nb)
                nb = idx + 1
                if not vis[nb]:
                    if nb == e:
                        return d, vis, nxt, d, remaining
                    vis[nb] = 1
                    ap(nb)
                nb = idx - w
                if not vis[nb]:
                    if nb == e:
                        return d, vis, nxt, d, remaining
                    vis[nb] = 1
                    ap(nb)
                nb = idx + w
                if not vis[nb]:
                    if nb == e:
                        return d, vis, nxt, d, remaining
                    vis[nb] = 1
                    ap(nb)
            ln = len(nxt)
            remaining -= ln
            frontier = nxt
            if ln >= 32 and remaining >= 800:
                return None, vis, frontier, d, remaining
    while frontier:
        d += 1
        nxt = []
        ap = nxt.append
        for idx in frontier:
            nb = idx - 1
            if not vis[nb]:
                if nb == e:
                    return d, vis, nxt, d, remaining
                vis[nb] = 1
                ap(nb)
            nb = idx + 1
            if not vis[nb]:
                if nb == e:
                    return d, vis, nxt, d, remaining
                vis[nb] = 1
                ap(nb)
            nb = idx - w
            if not vis[nb]:
                if nb == e:
                    return d, vis, nxt, d, remaining
                vis[nb] = 1
                ap(nb)
            nb = idx + w
            if not vis[nb]:
                if nb == e:
                    return d, vis, nxt, d, remaining
                vis[nb] = 1
                ap(nb)
        frontier = nxt
    return -1, vis, frontier, d, remaining


def solve(data):
    """Solve all mazes in `data` (bytes) and return the output bytes."""
    tok = data.split()
    if not tok:
        return b""
    t = int(tok[0])
    i = 1
    out = []
    ap_out = out.append
    for _ in range(t):
        r = int(tok[i])
        c = int(tok[i + 1])
        i += 2
        rows = tok[i:i + r]
        i += r
        w = c + 2
        cells = r * c
        if cells < 900:
            # Small maze: side padding only, pure bit BFS, no dispatch.
            grid = b"#" + b"##".join(rows) + b"#"
            n = len(grid)
            s = grid.index(83)  # 'S'
            e = grid.index(69)  # 'E'
            om = int(grid.translate(_TABLE_BITS), 2)
            f = 1 << (n - 1 - s)
            ap_out(str(_bit_pure(f, om ^ f, 1 << (n - 1 - e), w, 0)))
            continue
        # Full wall border: list-engine neighbour indices stay in range,
        # and bit shifts cannot wrap between rows.
        border = b"#" * (w + 1)
        grid = border + b"##".join(rows) + border
        n = len(grid)
        s = grid.index(83)
        e = grid.index(69)
        use_deque = False
        remaining = 0
        om = None
        if cells >= 1600 and r >= 8:
            # Sampled open-density from 3 adjacent row pairs.  Counting
            # '#' over the whole grid is surprisingly slow (bytes.count
            # loops per match), and building the mask just to dispatch
            # wastes the mask cost when the list engine wins.
            a = r // 4
            b = r // 2
            g = (3 * r) // 4
            sw = (rows[a].count(35) + rows[a + 1].count(35)
                  + rows[b].count(35) + rows[b + 1].count(35)
                  + rows[g].count(35) + rows[g + 1].count(35))
            sample_open = 6 * c - sw
            if sample_open * 100 <= 6 * c * 56:
                use_deque = True
                remaining = sample_open * cells // (6 * c) - 1
            elif sample_open * 100 > 6 * c * 64:
                pass  # clearly open: bit engine
            else:
                # Ambiguous band: exact open count from the mask.
                om = int(grid.translate(_TABLE_BITS), 2)
                open_count = om.bit_count()
                if open_count * 100 <= cells * 57:
                    use_deque = True
                    remaining = open_count - 1
        pc_thresh = n // 2400
        if pc_thresh < 3:
            pc_thresh = 3
        elif pc_thresh > 6:
            pc_thresh = 6
        d = 0
        if use_deque:
            vis = bytearray(grid.translate(_TABLE_WALL))
            vis[s] = 1
            frontier = [s]
            f = avail = e_bit = None
        else:
            if om is None:
                om = int(grid.translate(_TABLE_BITS), 2)
            e_bit = 1 << (n - 1 - e)
            f = 1 << (n - 1 - s)
            avail = om ^ f
            vis = frontier = None
        while True:
            if use_deque:
                ans, vis, frontier, d, remaining = _deque_phase(
                    vis, frontier, e, w, d, remaining, cells >= 1600)
                if ans is not None:
                    break
                # Frontier exploded: finish with bit-parallel BFS.
                avail = int(bytes(vis).translate(_TABLE_BACK), 2)
                f = 0
                for idx in frontier:
                    f |= 1 << (n - 1 - idx)
                ans = _bit_pure(f, avail, 1 << (n - 1 - e), w, d)
                break
            ans, f, avail, d = _bit_phase(f, avail, e_bit, w, d, pc_thresh)
            if ans is not None:
                break
            # Corridor maze: hand over to the list engine.  avail holds
            # exactly the unvisited open cells, so the visited map is its
            # complement bitstring; the frontier is small by construction.
            vis = bytearray(
                format(avail, "b").zfill(n).encode().translate(_TABLE_VIS))
            frontier = []
            ff = f
            while ff:
                lsb = ff & -ff
                frontier.append(n - lsb.bit_length())
                ff ^= lsb
            remaining = avail.bit_count()
            f = avail = None
            use_deque = True
        ap_out(str(ans))
    return ("\n".join(out) + "\n").encode()


def main():
    # The grader puts exactly one file in /input; take the first regular
    # file scandir yields (no sort, no per-name stat round-trips).
    name = None
    try:
        with os.scandir("/input") as entries:
            for entry in entries:
                if entry.is_file():
                    name = entry.name
                    break
    except OSError:
        name = None
    if name is not None:
        with open(os.path.join("/input", name), "rb") as fh:
            data = fh.read()
        result = solve(data)
        out_name = name[:-3] + ".out" if name.endswith(".in") else name + ".out"
        os.makedirs("/output", exist_ok=True)
        with open(os.path.join("/output", out_name), "wb") as fh:
            fh.write(result)
    else:
        sys.stdout.buffer.write(solve(sys.stdin.buffer.read()))


if __name__ == "__main__":
    main()
