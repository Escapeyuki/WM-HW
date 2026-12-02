"""Play the real game and a world model side by side with the same keys.

Left: the real game. Right: the world model, which has seen only the first frame
and has been imagining every frame since from your key presses.

  W / S move   A / D or Left / Right turn (hold to repeat)   1 / 2 / 3 pick the model   Esc quit
  L look around: the model watches the real game make one full turn, so it has seen the whole room
  R resync   N new map   P save a screenshot to ../screenshots/v3-play-NN.png

python play.py --control moves.txt also takes key presses appended to moves.txt as words
(w s a d l r n p 1 2 3, or w*5 for five presses), plays them in the window at about 8 a second,
and saves the window to moves.txt.png after each batch, so a program can play and look.

python play.py --script out.png runs a fixed key sequence (look around, then 10 turns right
and 4 steps forward) without a window and saves the screen.
"""

import argparse
import os

import numpy as np
import torch

from env import BACK, FORWARD, HEADINGS, LEFT, RIGHT, Maze
from model import Dreamer, load

MODELS = {"1": ("short-sf", "A: 4-frame context"), "2": ("long-sf", "B: 16-frame context"), "3": ("memory-sf", "C: 4 frames + memory")}
SCALE, PAD = 6, 16
PANEL = 64 * SCALE


def main():
	ap = argparse.ArgumentParser()
	ap.add_argument("--seed", type=int, default=300_000)
	ap.add_argument("--model", default="3", choices=MODELS)
	ap.add_argument("--script", metavar="PNG", help="play a fixed key sequence without a window and save the screen here")
	ap.add_argument("--control", metavar="TXT", help="also read key presses appended to this file (see above)")
	args = ap.parse_args()
	if args.script:
		os.environ["SDL_VIDEODRIVER"] = "dummy"
	import pygame

	device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
	dreamers = {k: Dreamer(load(f"checkpoints/{name}.pt", device)[0], device) for k, (name, _) in MODELS.items()}
	pygame.init()
	screen = pygame.display.set_mode((2 * PANEL + 3 * PAD, PANEL + 90))
	pygame.display.set_caption("Real game vs world model")
	font = pygame.font.SysFont("menlo", 14)
	state = dict(seed=args.seed, key=args.model, steps=0)

	def resync(new_map=False):
		if new_map:
			state["seed"] += 1
			state["env"] = Maze(state["seed"])
		state["real"] = state["fake"] = state["env"].render()
		dreamers[state["key"]].reset(state["real"])
		state["steps"] = 0

	def act(a):
		state["real"] = state["env"].step(a)
		state["fake"] = dreamers[state["key"]].step(a)
		state["steps"] += 1

	def look_around():
		for _ in range(HEADINGS):
			state["real"] = state["fake"] = state["env"].step(LEFT)
			dreamers[state["key"]].observe(LEFT, state["real"])
			draw()
		state["steps"] = 0

	def draw():
		screen.fill((18, 18, 18))
		for i, (frame, title) in enumerate(((state["real"], "Real game (the rules)"),
				(state["fake"], f"World model {MODELS[state['key']][1]}"))):
			x = PAD + i * (PANEL + PAD)
			screen.blit(font.render(title, True, (235, 235, 235)), (x, 12))
			surf = pygame.surfarray.make_surface(np.ascontiguousarray(frame.swapaxes(0, 1)))
			screen.blit(pygame.transform.scale(surf, (PANEL, PANEL)), (x, 38))
		help_text = f"W/S move  A/D turn  1/2/3 model  L look  R resync  N new map  P save  steps: {state['steps']}"
		screen.blit(font.render(help_text, True, (160, 160, 160)), (PAD, PANEL + 54))
		pygame.display.flip()

	state["env"] = Maze(state["seed"])
	resync()

	if args.script:
		look_around()
		for a in [RIGHT] * 10 + [FORWARD] * 4:
			act(a)
		draw()
		pygame.image.save(screen, args.script)
		print(f"saved {args.script} after {state['steps']} steps")
		return

	def save_shot():
		folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "screenshots")
		n = 1
		while os.path.exists(os.path.join(folder, f"v3-play-{n:02d}.png")):
			n += 1
		path = os.path.normpath(os.path.join(folder, f"v3-play-{n:02d}.png"))
		pygame.image.save(screen, path)
		print(f"saved {path} (seed {state['seed']}, model {MODELS[state['key']][1]}, step {state['steps']})", flush=True)

	# --control: key words appended to a text file are played as if typed.
	words = {"w": pygame.K_w, "s": pygame.K_s, "a": pygame.K_a, "d": pygame.K_d, "l": pygame.K_l,
		"r": pygame.K_r, "n": pygame.K_n, "p": pygame.K_p, "1": pygame.K_1, "2": pygame.K_2, "3": pygame.K_3}
	pending, seen = [], 0
	if args.control:
		open(args.control, "w").close()

	def read_control():
		nonlocal seen
		with open(args.control) as f:
			f.seek(seen)
			text = f.read()
			seen = f.tell()
		for word in text.split():
			name, _, count = word.partition("*")
			if name in words:
				pending.extend([name] * int(count or 1))

	clock = pygame.time.Clock()
	frame, dirty = 0, True
	pygame.key.set_repeat(250, 100)  # a held key repeats about 10 times a second
	keymap = {pygame.K_w: FORWARD, pygame.K_UP: FORWARD, pygame.K_s: BACK, pygame.K_DOWN: BACK,
		pygame.K_LEFT: LEFT, pygame.K_a: LEFT, pygame.K_RIGHT: RIGHT, pygame.K_d: RIGHT}
	while True:
		for event in pygame.event.get():
			if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
				return
			if event.type == pygame.KEYDOWN:
				if event.key in keymap:
					act(keymap[event.key])
				elif event.unicode in MODELS:
					state["key"] = event.unicode
					resync()
				elif event.key == pygame.K_r:
					resync()
				elif event.key == pygame.K_n:
					resync(new_map=True)
				elif event.key == pygame.K_l:
					look_around()
				elif event.key == pygame.K_p:
					save_shot()
		if args.control:
			frame += 1
			if frame % 4 == 0:
				if pending:
					name = pending.pop(0)
					pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=words[name], unicode=name, mod=0, scancode=0))
					dirty = True
				else:
					if dirty:  # the last key has been handled by now
						draw()
						pygame.image.save(screen, args.control + ".png")
						dirty = False
					read_control()
		draw()
		clock.tick(30)


if __name__ == "__main__":
	main()
