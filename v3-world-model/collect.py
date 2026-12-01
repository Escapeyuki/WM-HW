"""Play the real game with a random policy and record what it sees.

Writes data/<split>_frames.npy (episodes x steps x 64 x 64 x 3, uint8) and
data/<split>_meta.npz (actions, true poses, dead-reckoned poses, memory indices).
Each episode is a new map, so the model cannot memorize one level.
"""

import argparse
import os

import numpy as np

from env import BACK, FORWARD, HEADINGS, LEFT, MOVE, NOOP, RIGHT, SIZE, TURN, Maze

MEM_SKIP = 4  # memory never offers one of the last 4 frames, which are already in the context


class Policy:
	"""Sticky random actions, occasional long spins, and usually turning away from walls."""

	def __init__(self, rng):
		self.rng = rng
		self.queue = []

	def __call__(self, env):
		rng = self.rng
		if self.queue and self.queue[0] == FORWARD and env.depth[SIZE // 2] < 0.6 and rng.random() < 0.8:
			self.queue = [rng.choice([LEFT, RIGHT])] * int(rng.integers(2, 9))
		if not self.queue:
			if rng.random() < 0.1:
				self.queue = [rng.choice([LEFT, RIGHT])] * int(rng.integers(12, 33))
			else:
				a = rng.choice([NOOP, FORWARD, BACK, LEFT, RIGHT], p=[0.05, 0.45, 0.1, 0.2, 0.2])
				self.queue = [a] * int(rng.integers(1, 9))
		return int(self.queue.pop(0))


def dead_reckon(actions):
	"""Where the player thinks it is from the keys alone, ignoring walls. Starts at (0, 0, heading 0)."""
	x = y = 0.0
	h = 0
	out = [(x, y, 0.0)]
	for a in actions:
		if a in (FORWARD, BACK):
			s = MOVE if a == FORWARD else -MOVE
			x += s * np.cos(h * TURN)
			y += s * np.sin(h * TURN)
		elif a == LEFT:
			h -= 1
		elif a == RIGHT:
			h += 1
		out.append((x, y, (h % HEADINGS) * TURN))
	return np.array(out, np.float32)


def pose_distance(a, b):
	"""Distance between poses: tiles apart plus radians of heading apart."""
	dang = np.abs((a[..., 2] - b[..., 2] + np.pi) % (2 * np.pi) - np.pi)
	return np.hypot(a[..., 0] - b[..., 0], a[..., 1] - b[..., 1]) + dang


def memory_indices(dr):
	"""For each step t, the earlier frame j <= t - MEM_SKIP whose pose is nearest the pose at t + 1."""
	T = len(dr) - 1
	d = pose_distance(dr[1:, None], dr[None, :])  # d[t, j]: target t + 1 against frame j
	t = np.arange(T)[:, None]
	j = np.arange(T + 1)[None, :]
	d = np.where(j <= t - MEM_SKIP, d, np.inf)
	idx = d.argmin(1)
	idx[np.isinf(d.min(1))] = 0
	return idx.astype(np.int16), d.min(1)


def collect(seeds, steps):
	E = len(seeds)
	frames = np.zeros((E, steps + 1, SIZE, SIZE, 3), np.uint8)
	actions = np.zeros((E, steps), np.int8)
	poses = np.zeros((E, steps + 1, 3), np.float32)
	drposes = np.zeros((E, steps + 1, 3), np.float32)
	mem = np.zeros((E, steps), np.int16)
	mem_dist = np.zeros((E, steps), np.float32)
	blocked = np.zeros((E, steps), bool)
	for e, seed in enumerate(seeds):
		env = Maze(seed)
		policy = Policy(np.random.default_rng(seed + 7))
		frames[e, 0] = env.render()
		poses[e, 0] = env.pose
		for t in range(steps):
			a = policy(env)
			before = env.pose
			frames[e, t + 1] = env.step(a)
			poses[e, t + 1] = env.pose
			actions[e, t] = a
			blocked[e, t] = a in (FORWARD, BACK) and np.allclose(before[:2], env.pose[:2])
		drposes[e] = dead_reckon(actions[e])
		mem[e], mem_dist[e] = memory_indices(drposes[e])
	return dict(actions=actions, poses=poses, drposes=drposes, mem=mem, mem_dist=mem_dist, blocked=blocked), frames


if __name__ == "__main__":
	ap = argparse.ArgumentParser()
	ap.add_argument("--episodes", type=int, default=300)
	ap.add_argument("--val-episodes", type=int, default=20)
	ap.add_argument("--steps", type=int, default=500)
	args = ap.parse_args()
	os.makedirs("data", exist_ok=True)
	for split, seeds in (("train", range(args.episodes)), ("val", range(100_000, 100_000 + args.val_episodes))):
		meta, frames = collect(list(seeds), args.steps)
		np.save(f"data/{split}_frames.npy", frames)
		np.savez(f"data/{split}_meta.npz", **meta)
		counts = np.bincount(meta["actions"].ravel(), minlength=5)
		print(f"{split}: {frames.shape[0] * frames.shape[1]:,} frames, {frames.nbytes / 1e9:.2f} GB")
		print("  actions (noop, forward, back, left, right):", (counts / counts.sum()).round(3).tolist())
		print(f"  move actions blocked by a wall: {meta['blocked'].sum() / ((meta['actions'] == 1) | (meta['actions'] == 2)).sum():.1%}")
		print(f"  steps whose memory frame is within 0.3 of the next pose (a revisit): {(meta['mem_dist'] < 0.3).mean():.1%}")
