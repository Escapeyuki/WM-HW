"""Run the v1/v2 tests on every world model, against the real game, on maps no model saw in training.

Writes ../screenshots/v3-*.png and .gif, and results.json.
"""

import json
import os
import time

import matplotlib
import matplotlib.ticker
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFont

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from collect import Policy
from env import BACK, FORWARD, HEADINGS, LEFT, MOVE, RIGHT, SIZE, Maze
from model import Dreamer, load

MODELS = [("short", "A  4-frame context"), ("long", "B  16-frame context"), ("memory", "C  4 frames + memory")]
COLORS = {"short": "#257de0", "long": "#f47230", "memory": "#00b894"}
SEED0 = 200_000  # test maps: not in training (0-299) or validation (100000+)
OUT = "../screenshots/v3-"
FONT = ImageFont.load_default(size=13)


def psnr(a, b):
	mse = np.mean((a.astype(np.float32) / 255 - b.astype(np.float32) / 255) ** 2)
	return 10 * np.log10(1 / max(mse, 1e-10))


def rollout(env, actions, dreamers, shown=()):
	"""Play the same key presses in the real game and in every model.

	The models first watch the real game for the `shown` key presses (none by default,
	so the first frame is the only real frame they see), then draw every frame themselves.
	"""
	f0 = env.render()
	for d in dreamers.values():
		d.reset(f0)
	for a in shown:
		f = env.step(a)
		for d in dreamers.values():
			d.observe(a, f)
	f0 = env.render()
	out = {"real": [f0], **{name: [f0] for name in dreamers}}
	for a in actions:
		out["real"].append(env.step(a))
		for name, d in dreamers.items():
			out[name].append(d.step(a))
	return out


def strip(frames, labels, cols, path, scale=3):
	"""Rows of frames (real game first, then each model) at the chosen steps, labelled."""
	cell, pad, left, top = SIZE * scale, 4, 170, 22
	img = Image.new("RGB", (left + len(cols) * (cell + pad), top + len(labels) * (cell + pad)), "white")
	d = ImageDraw.Draw(img)
	for c, step in enumerate(cols):
		d.text((left + c * (cell + pad) + 4, 4), f"step {step}", fill="#0b0b0b", font=FONT)
	for r, (key, label) in enumerate(labels):
		y = top + r * (cell + pad)
		d.text((6, y + cell // 2 - 8), label, fill="#0b0b0b", font=FONT)
		for c, step in enumerate(cols):
			img.paste(Image.fromarray(frames[key][step]).resize((cell, cell), Image.NEAREST), (left + c * (cell + pad), y))
	img.save(path)


def gif(frames, labels, path, scale=3, ms=140):
	cell, pad, top = SIZE * scale, 4, 22
	pics = []
	for t in range(len(frames["real"])):
		img = Image.new("RGB", (len(labels) * (cell + pad), top + cell), "white")
		d = ImageDraw.Draw(img)
		for i, (key, label) in enumerate(labels):
			d.text((i * (cell + pad) + 4, 4), label, fill="#0b0b0b", font=FONT)
			img.paste(Image.fromarray(frames[key][t]).resize((cell, cell), Image.NEAREST), (i * (cell + pad), top))
		d.text((4, top + cell - 18), f"step {t}", fill="white", font=FONT)
		pics.append(img)
	pics[0].save(path, save_all=True, append_images=pics[1:], duration=ms, loop=0)


def clear_walk(env, x, y, h, n):
	"""True if n forward steps from this pose are never blocked."""
	env.set_pose(x, y, h)
	for _ in range(n):
		before = env.pose
		env.step(FORWARD)
		if abs(np.hypot(*(env.pose[:2] - before[:2])) - MOVE) > 1e-4:
			return False
	return True


def find_walk_pose(env, rng, n):
	cells = np.argwhere(env.grid == 0)
	for i in rng.permutation(len(cells)):
		cy, cx = cells[i]
		for h in rng.permutation(HEADINGS):
			if clear_walk(env, cx + 0.5, cy + 0.5, h, n):
				env.set_pose(cx + 0.5, cy + 0.5, h)
				return True
	return False


def find_wall_pose(env, rng):
	"""Facing a wall square-on, about 1.5 tiles away."""
	cells = np.argwhere(env.grid == 0)
	for i in rng.permutation(len(cells)):
		cy, cx = cells[i]
		for h in (0, 6, 12, 18):
			env.set_pose(cx + 0.5, cy + 0.5, h)
			env.render()
			if 1.3 < env.depth[SIZE // 2] < 1.7 and env.depth.min() > 1.0:
				return True
	return False


def find_door_pose(env, n):
	"""Two tiles before a doorway, facing through it, with a clear walk of n steps."""
	for dx, dy in env.doors:
		for h, (sx, sy) in ((0, (-2, 0)), (12, (2, 0)), (6, (0, -2)), (18, (0, 2))):
			x, y = dx + sx + 0.5, dy + sy + 0.5
			if 0 < x < 10 and 0 < y < 10 and env.grid[int(y), int(x)] == 0 and clear_walk(env, x, y, h, n):
				env.set_pose(x, y, h)
				return True
	return False


def mean(xs):
	return float(np.mean(xs))


if __name__ == "__main__":
	import argparse
	ap = argparse.ArgumentParser()
	ap.add_argument("--maps", type=int, default=50, help="test maps per scripted test")
	ap.add_argument("--rollouts", type=int, default=60, help="random-play rollouts for the error chart")
	ap.add_argument("--out", default=OUT, help="prefix for the images")
	ap.add_argument("--suffix", default="-sf", help="checkpoint name suffix: -sf for the self-forced models, empty for the first round")
	ap.add_argument("--results", default="results.json")
	args = ap.parse_args()
	OUT = args.out
	device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
	ckpts, dreamers = {}, {}
	for name, _ in MODELS:
		model, ckpts[name] = load(f"checkpoints/{name}{args.suffix}.pt", device)
		dreamers[name] = Dreamer(model, device)
	labels = [("real", "Real game")] + MODELS
	results = {name: dict(params=ckpts[name]["params"], train_minutes=round(ckpts[name]["minutes"], 1),
		one_step_psnr=round(ckpts[name]["val"]["model_psnr"], 2),
		after_8_own_frames_psnr=round(ckpts[name]["val"].get("after_8_own_frames_psnr", float("nan")), 2)) for name, _ in MODELS}
	results["copy_last_frame"] = dict(one_step_psnr=round(ckpts["short"]["val"]["copy_last_frame_psnr"], 2))
	N = args.maps

	# 1. Turn-around: two full turns to the left.
	acc = {name: dict(end=[], mid=[], lap2=[]) for name, _ in MODELS}
	shown = False
	for i in range(N):
		env = Maze(SEED0 + i)
		fr = rollout(env, [LEFT] * 2 * HEADINGS, dreamers)
		for name, _ in MODELS:
			acc[name]["end"].append(psnr(fr[name][HEADINGS], fr["real"][HEADINGS]))
			acc[name]["mid"].append(psnr(fr[name][HEADINGS // 2], fr["real"][HEADINGS // 2]))
			acc[name]["lap2"].append(psnr(fr[name][2 * HEADINGS], fr["real"][2 * HEADINGS]))
		env.render()
		if not shown and env.depth[SIZE // 2] > 2:
			shown = True
			strip(fr, labels, [0, 6, 12, 18, 24, 36, 48], OUT + "turnaround.png")
			gif(fr, labels, OUT + "turnaround.gif")
	for name, _ in MODELS:
		results[name]["turnaround"] = dict(
			back_at_start_vs_real=round(mean(acc[name]["end"]), 2),
			half_turn_vs_real=round(mean(acc[name]["mid"]), 2),
			two_turns_vs_real=round(mean(acc[name]["lap2"]), 2))

	# 1b. Shown the room first: the models watch one full real turn, then turn left and right on their own.
	acc = {name: dict(all=[], end=[]) for name, _ in MODELS}
	shown = False
	for i in range(N):
		env = Maze(SEED0 + i)
		rng = np.random.default_rng(i)
		turns = []
		while len(turns) < 48:
			turns += [int(rng.choice([LEFT, RIGHT]))] * int(rng.integers(1, 9))
		fr = rollout(env, turns[:48], dreamers, shown=[LEFT] * HEADINGS)
		for name, _ in MODELS:
			acc[name]["all"].append(mean([psnr(fr[name][t], fr["real"][t]) for t in range(1, 49)]))
			acc[name]["end"].append(psnr(fr[name][48], fr["real"][48]))
		env.render()
		if not shown and env.depth[SIZE // 2] > 2:
			shown = True
			example_1b = (i, turns[:48])
			strip(fr, labels, [0, 4, 8, 16, 24, 32, 40, 48], OUT + "shown-room.png")
			gif(fr, labels, OUT + "shown-room.gif")
	for name, _ in MODELS:
		results[name]["shown_room_first"] = dict(
			mean_over_48_turns_vs_real=round(mean(acc[name]["all"]), 2),
			after_48_turns_vs_real=round(mean(acc[name]["end"]), 2))

	# 2. Walk away and return: 10 steps forward, 10 back.
	acc = {name: [] for name, _ in MODELS}
	shown = False
	for i in range(N):
		env = Maze(SEED0 + i)
		if not find_walk_pose(env, np.random.default_rng(i), 10):
			continue
		fr = rollout(env, [FORWARD] * 10 + [BACK] * 10, dreamers)
		for name, _ in MODELS:
			acc[name].append(psnr(fr[name][20], fr["real"][20]))
		if not shown:
			shown = True
			strip(fr, labels, [0, 5, 10, 15, 20], OUT + "walk-return.png")
	for name, _ in MODELS:
		results[name]["walk_return_vs_real"] = round(mean(acc[name]), 2)
	results["walk_return_maps"] = len(acc["short"])

	# 3. Solid walls: walk into a wall 1.5 tiles ahead for 15 steps. The real game stops after 8.
	acc = {name: dict(change=[], end=[]) for name, _ in MODELS}
	shown = False
	for i in range(N):
		env = Maze(SEED0 + i)
		if not find_wall_pose(env, np.random.default_rng(i)):
			continue
		fr = rollout(env, [FORWARD] * 15, dreamers)
		blocked = [t for t in range(1, 16) if (fr["real"][t] == fr["real"][t - 1]).all()]
		for name, _ in MODELS:
			acc[name]["change"].append(mean([np.abs(fr[name][t].astype(int) - fr[name][t - 1]).mean() for t in blocked]))
			acc[name]["end"].append(psnr(fr[name][15], fr["real"][15]))
		if not shown:
			shown = True
			strip(fr, labels, [0, 4, 8, 12, 15], OUT + "wall.png")
	for name, _ in MODELS:
		results[name]["wall"] = dict(
			change_per_blocked_step=round(mean(acc[name]["change"]), 2),
			end_vs_real=round(mean(acc[name]["end"]), 2))
	results["wall_maps"] = len(acc["short"])

	# 4. Doorway: walk through a doorway into the next room.
	acc = {name: dict(start=[], end=[]) for name, _ in MODELS}
	shown = False
	for i in range(N):
		env = Maze(SEED0 + i)
		if not find_door_pose(env, 26):
			continue
		fr = rollout(env, [FORWARD] * 26, dreamers)
		for name, _ in MODELS:
			acc[name]["start"].append(psnr(fr[name][3], fr["real"][3]))
			acc[name]["end"].append(psnr(fr[name][26], fr["real"][26]))
		if not shown:
			shown = True
			strip(fr, labels, [0, 7, 13, 20, 26], OUT + "doorway.png")
	for name, _ in MODELS:
		results[name]["doorway"] = dict(
			three_steps_in_vs_real=round(mean(acc[name]["start"]), 2),
			next_room_vs_real=round(mean(acc[name]["end"]), 2))
	results["doorway_maps"] = len(acc["short"])

	# 5. Errors pile up: random play, 200 steps, PSNR against the real game at every step.
	R, T = args.rollouts, 200
	curves = {name: np.zeros((R, T + 1)) for name in [n for n, _ in MODELS] + ["frozen"]}
	for r in range(R):
		env = Maze(SEED0 + 1000 + r)
		policy = Policy(np.random.default_rng(r))
		f0 = env.render()
		for d in dreamers.values():
			d.reset(f0)
		frames = {name: f0 for name, _ in MODELS}
		for t in range(T + 1):
			if t:
				a = policy(env)
				real = env.step(a)
				for name, d in dreamers.items():
					frames[name] = d.step(a)
			else:
				real = f0
			for name, _ in MODELS:
				curves[name][r, t] = psnr(frames[name], real)
			curves["frozen"][r, t] = psnr(f0, real)
	for name, _ in MODELS:
		m = curves[name].mean(0)
		results[name]["random_play_psnr"] = {f"step_{t}": round(float(m[t]), 2) for t in (1, 5, 10, 25, 50, 100, 200)}
	m = curves["frozen"].mean(0)
	results["frozen_first_frame"] = {f"step_{t}": round(float(m[t]), 2) for t in (1, 5, 10, 25, 50, 100, 200)}

	fig, ax = plt.subplots(figsize=(8, 4.6), dpi=150)
	steps = np.arange(T + 1)
	ax.plot(steps[1:], curves["frozen"].mean(0)[1:], color="#9c9c9c", lw=1.5, ls=(0, (4, 3)), label="First frame, never updated")
	for name, label in MODELS:
		ax.plot(steps[1:], curves[name].mean(0)[1:], color=COLORS[name], lw=2, label=label.replace("  ", ": "))
	for name, label in MODELS + [("frozen", "First frame")]:
		y = curves[name].mean(0)[-1]
		ax.annotate(label.split("  ")[0] if name != "frozen" else "First frame", (T, y), xytext=(6, 0),
			textcoords="offset points", va="center", fontsize=9, color="#0b0b0b")
	ax.set_xscale("log")
	ax.set_xlim(1, T * 1.25)
	ax.set_xticks([1, 2, 5, 10, 20, 50, 100, 200])
	ax.xaxis.set_major_formatter(matplotlib.ticker.ScalarFormatter())
	ax.xaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
	ax.set_xlabel("Steps since the model last saw the real game (log scale)", color="#6b6b6b")
	ax.set_ylabel("PSNR against the real game (dB)", color="#6b6b6b")
	ax.set_title(f"Random play on {R} unseen maps: higher is closer to the real game", loc="left", fontsize=11, color="#0b0b0b")
	ax.grid(True, color="#e7e7e7", lw=0.8)
	for s in ("top", "right"):
		ax.spines[s].set_visible(False)
	for s in ("left", "bottom"):
		ax.spines[s].set_color("#c2c2c2")
	ax.tick_params(colors="#6b6b6b")
	ax.legend(frameon=False, fontsize=9, loc="upper center", bbox_to_anchor=(0.5, -0.17), ncol=4)
	fig.tight_layout()
	fig.savefig(OUT + "error-vs-steps.png")

	# 6. Speed: milliseconds per frame.
	env = Maze(SEED0)
	t0 = time.perf_counter()
	for _ in range(500):
		env.step(np.random.randint(5))
	results["real_game_ms_per_frame"] = round((time.perf_counter() - t0) / 500 * 1000, 2)
	for name, _ in MODELS:
		d = dreamers[name]
		d.reset(env.render())
		for _ in range(10):
			d.step(FORWARD)
		t0 = time.perf_counter()
		for _ in range(200):
			d.step(np.random.randint(5))
		results[name]["ms_per_frame"] = round((time.perf_counter() - t0) / 200 * 1000, 2)

	# Before and after self forcing: model C on the "shown the room first" example.
	if args.suffix and os.path.exists("checkpoints/memory.pt"):
		pair = {"before": Dreamer(load("checkpoints/memory.pt", device)[0], device), "after": dreamers["memory"]}
		i, turns = example_1b
		fr = rollout(Maze(SEED0 + i), turns, pair, shown=[LEFT] * HEADINGS)
		strip(fr, [("real", "Real game"), ("before", "C before self forcing"), ("after", "C after self forcing")],
			[0, 4, 8, 16, 24, 32, 40, 48], OUT + "self-forcing.png")

	with open(args.results, "w") as f:
		json.dump(results, f, indent=2)
	print(json.dumps(results, indent=2))
